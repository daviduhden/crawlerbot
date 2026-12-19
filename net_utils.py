"""Minimal SOCKS5 HTTPS client used for non-SimpleX outbound fetches.

The crawler must not leak external requests outside Tor. Standard-library
urllib does not support SOCKS5 proxies without extra packages, so this module
implements the small CONNECT handshake we need (no extra dependencies) and
performs TLS with certificate verification on top of the tunneled socket.

Fail-closed properties: only HTTPS URLs are accepted, target hostnames are sent
to the SOCKS5 proxy as domains (no local DNS lookup for the target), TLS uses
the default verifying context, and any handshake/TLS/HTTP error raises
SocksError without returning partial data. This module does not itself verify
that the configured proxy is Tor or restrict destinations to an allowlist; the
caller owns those policies.
"""

from __future__ import annotations

import socket
import ssl
import struct
import urllib.parse
from collections.abc import Callable

# Cap on total bytes read from the tunneled socket (headers and body).
MAX_RESPONSE_BYTES = 5 * 1024 * 1024


class SocksError(OSError):
    """Raised when the SOCKS5 handshake or outbound request fails."""


def _recv_exact(sock: socket.socket, size: int) -> bytes:
    """Read exactly ``size`` bytes or raise SocksError on unexpected EOF."""
    chunks = []
    remaining = size
    while remaining > 0:
        chunk = sock.recv(remaining)
        if not chunk:
            raise SocksError("unexpected EOF from SOCKS proxy")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def socks5_connect(
    proxy_host: str,
    proxy_port: int,
    target_host: str,
    target_port: int,
    timeout: float = 20.0,
    host_resolver: Callable[[str], str] | None = None,
) -> socket.socket:
    """Open a TCP connection to target via a SOCKS5 proxy.

    Domain names are sent to the proxy (SOCKS5 ATYP=0x03), so no DNS query is
    performed locally. If the proxy itself is given as a hostname, it is
    resolved via the local container resolver (the 'tor' service on the
    internal network); ``host_resolver`` optionally overrides that resolution
    for the proxy host only. Uses no-auth SOCKS5 negotiation, validates the
    reply version/status, drains the bound-address bytes, and closes the
    socket on any failure before re-raising.
    """
    try:
        proxy_port_num = int(proxy_port)
    except (TypeError, ValueError) as exc:
        raise SocksError("invalid proxy port") from exc
    if not (1 <= proxy_port_num <= 65535):
        raise SocksError("invalid proxy port")
    try:
        target_port_num = int(target_port)
    except (TypeError, ValueError) as exc:
        raise SocksError("invalid target port") from exc
    if not (1 <= target_port_num <= 65535):
        raise SocksError("invalid target port")
    proxy_addr = host_resolver(proxy_host) if host_resolver else proxy_host
    sock = socket.create_connection((proxy_addr, proxy_port_num), timeout=timeout)
    try:
        sock.settimeout(timeout)
        sock.sendall(b"\x05\x01\x00")  # version 5, 1 method, no auth
        reply = _recv_exact(sock, 2)
        if reply[0] != 5 or reply[1] != 0:
            raise SocksError(f"SOCKS5 method negotiation failed: {reply!r}")

        host_bytes = target_host.encode("idna")
        if len(host_bytes) > 255:
            raise SocksError("target hostname too long")
        request = struct.pack("!BB", 5, 1) + b"\x00\x03" + bytes([len(host_bytes)])
        request += host_bytes + struct.pack("!H", target_port_num)
        sock.sendall(request)
        head = _recv_exact(sock, 4)
        if head[0] != 5:
            raise SocksError("invalid SOCKS version in reply")
        if head[1] != 0:
            raise SocksError(f"SOCKS5 connect failed with code {head[1]}")
        atyp = head[3]
        if atyp == 1:
            _recv_exact(sock, 4 + 2)
        elif atyp == 3:
            ln = _recv_exact(sock, 1)[0]
            _recv_exact(sock, ln + 2)
        elif atyp == 4:
            _recv_exact(sock, 16 + 2)
        else:
            raise SocksError("invalid SOCKS5 address type")
        return sock
    except Exception:
        try:
            sock.close()
        except OSError:
            pass
        raise


def _decode_chunked_body(body: bytes, max_bytes: int) -> bytes:
    """Decode an HTTP/1.1 chunked body with a strict decoded-size cap."""
    out = bytearray()
    pos = 0
    n = len(body)
    while True:
        line_end = body.find(b"\r\n", pos)
        if line_end < 0:
            raise SocksError("malformed chunked response")
        size_token = body[pos:line_end].split(b";", 1)[0].strip()
        try:
            size = int(size_token, 16)
        except ValueError as exc:
            raise SocksError("invalid chunk size") from exc
        if size < 0:
            raise SocksError("invalid chunk size")
        pos = line_end + 2
        if size == 0:
            return bytes(out)
        if pos + size + 2 > n:
            raise SocksError("truncated chunked response")
        if len(out) + size > max_bytes:
            raise SocksError("response exceeds size limit")
        out.extend(body[pos : pos + size])
        pos += size
        if body[pos : pos + 2] != b"\r\n":
            raise SocksError("malformed chunk delimiter")
        pos += 2


def http_get_via_socks(
    url: str,
    proxy_host: str,
    proxy_port: int,
    timeout: float = 30.0,
    max_bytes: int = MAX_RESPONSE_BYTES,
) -> bytes:
    """Fetch an HTTPS URL through Tor's SOCKS5 proxy.

    Only https URLs with a hostname are accepted; redirects are not followed
    automatically. The caller is responsible for restricting the URL to a fixed
    allowlist. Performs a fixed GET request with a 200-status check, reads until
    EOF with a bounded raw-response cap, validates the status, and returns the
    body after the first CRLFCRLF header separator. HTTP/1.1 chunked transfer
    encoding is decoded; other content encodings are not.
    """
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != "https" or not parsed.hostname:
        raise SocksError("only https URLs are allowed")
    if parsed.username is not None or parsed.password is not None:
        raise SocksError("credentials in URLs are not allowed")
    host = parsed.hostname
    if any(ch in host for ch in "\r\n\x00"):
        raise SocksError("invalid characters in URL host")
    try:
        port = parsed.port or 443
    except ValueError as exc:
        raise SocksError("invalid URL port") from exc
    if not (1 <= int(port) <= 65535):
        raise SocksError("invalid URL port")
    path = parsed.path or "/"
    if parsed.query:
        path += "?" + parsed.query
    if any(ch in path for ch in ("\r", "\n", "\x00")):
        raise SocksError("invalid characters in URL path")

    raw = socks5_connect(proxy_host, int(proxy_port), host, port, timeout=timeout)
    try:
        ctx = ssl.create_default_context()
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        sock = ctx.wrap_socket(raw, server_hostname=host)
        try:
            host_header = host if port == 443 else f"{host}:{port}"
            req = (
                f"GET {path} HTTP/1.1\r\n"
                f"Host: {host_header}\r\n"
                "User-Agent: crawlerbot\r\n"
                "Accept: */*\r\n"
                "Connection: close\r\n\r\n"
            ).encode("ascii", errors="strict")
            sock.sendall(req)
            chunks = []
            total = 0
            # Leave bounded headroom for HTTP headers and chunk framing while
            # still enforcing the decoded body limit below.
            raw_limit = max_bytes + max(65536, max_bytes // 16)
            while True:
                chunk = sock.recv(65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > raw_limit:
                    raise SocksError("response exceeds size limit")
                chunks.append(chunk)
        finally:
            sock.close()
    except Exception:
        try:
            raw.close()
        except OSError:
            pass
        raise

    data = b"".join(chunks)
    header, sep, body = data.partition(b"\r\n\r\n")
    if not sep:
        raise SocksError("malformed HTTP response")
    header_lines = header.split(b"\r\n")
    status_line = header_lines[0]
    parts = status_line.split()
    if len(parts) < 2 or parts[1] != b"200":
        status = parts[1].decode("ascii", errors="replace") if len(parts) > 1 else "?"
        raise SocksError(f"unexpected HTTP status {status}")
    headers: dict[bytes, bytes] = {}
    for line in header_lines[1:]:
        if b":" in line:
            name, value = line.split(b":", 1)
            headers[name.strip().lower()] = value.strip().lower()
    transfer_encoding = headers.get(b"transfer-encoding", b"")
    if b"chunked" in transfer_encoding:
        return _decode_chunked_body(body, max_bytes)
    content_length = headers.get(b"content-length")
    if content_length:
        try:
            declared = int(content_length.decode("ascii"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise SocksError("invalid Content-Length") from exc
        if declared < 0 or declared > max_bytes:
            raise SocksError("response exceeds size limit")
    if len(body) > max_bytes:
        raise SocksError("response exceeds size limit")
    return body
