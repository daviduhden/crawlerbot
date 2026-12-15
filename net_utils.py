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
    proxy_addr = host_resolver(proxy_host) if host_resolver else proxy_host
    sock = socket.create_connection((proxy_addr, int(proxy_port)), timeout=timeout)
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
        request += host_bytes + struct.pack("!H", int(target_port))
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
    EOF or ``max_bytes`` (raising SocksError on overflow), and returns the raw
    body bytes after the first CRLFCRLF header separator. Response bodies are
    not de-chunked or otherwise decoded.
    """
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != "https" or not parsed.hostname:
        raise SocksError("only https URLs are allowed")
    host = parsed.hostname
    port = parsed.port or 443
    path = parsed.path or "/"
    if parsed.query:
        path += "?" + parsed.query

    raw = socks5_connect(proxy_host, int(proxy_port), host, port, timeout=timeout)
    try:
        ctx = ssl.create_default_context()
        sock = ctx.wrap_socket(raw, server_hostname=host)
        try:
            host_header = host if port == 443 else f"{host}:{port}"
            req = (
                f"GET {path} HTTP/1.1\r\n"
                f"Host: {host_header}\r\n"
                "User-Agent: crawlerbot\r\n"
                "Accept: application/json\r\n"
                "Connection: close\r\n\r\n"
            ).encode("ascii", errors="strict")
            sock.sendall(req)
            chunks = []
            total = 0
            while True:
                chunk = sock.recv(65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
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
    status_line = header.split(b"\r\n", 1)[0]
    parts = status_line.split()
    if len(parts) < 2 or parts[1] != b"200":
        status = parts[1].decode("ascii", errors="replace") if len(parts) > 1 else "?"
        raise SocksError(f"unexpected HTTP status {status}")
    return body
