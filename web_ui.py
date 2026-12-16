"""
SimpleX Crawler — Web Dashboard (FastAPI).

Serves the static dashboard pages (``index.html``, ``queue.html``,
``graph.html``) plus self-hosted CSS/JS/localization assets, and exposes JSON
APIs for group and message inspection, link submission, captcha handling,
outbox-based replies/broadcasts, read-state sync, OSINT member search and
managed permanent address/group-link administration.

Trust boundaries and security:
  - Browser clients are untrusted. Loopback clients are allowed without a
    password; non-loopback clients are denied unless ``WEBUI_PASSWORD`` /
    ``WEBUI_PASSWORD_FILE`` is configured and must send HTTP Basic credentials.
  - State-changing requests must be same-origin (when ``Origin`` is present)
    and carry ``X-Requested-With: XMLHttpRequest``, blocking cross-site form
    CSRF against browser-cached Basic credentials.
  - Global and auth-failure rate limits are in-memory per process, query
    strings and ``Content-Length`` are bounded, and security headers are added
    to every response.
  - SQL is parameterized with allowlisted sort/filter columns; the server
    returns static HTML and the browser renders dynamic data through explicit
    escaping helpers.
  - OSINT/member-search endpoints are opt-in via the shared security config
    (``OSINT_ENABLED=0`` by default) and gated again on avatar/file routes.
"""

import asyncio
import contextlib
import faulthandler
import signal

faulthandler.enable()
faulthandler.register(signal.SIGUSR1)

import logging
import os
import sqlite3
import threading
import time
from collections import deque
from datetime import UTC, datetime
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query

log = logging.getLogger("web_ui")
import base64
import re
import urllib.parse

import uvicorn
from fastapi import Request
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, Field, field_validator
from starlette.responses import Response

import community_model
import db as db_layer
import i18n
import managed_links
from config import ConfigError, load_security_config
from security_utils import (
    MAX_QUERY_LEN,
    clamp,
    escape_sql_like,
    safe_compare,
    safe_regex_search,
)
from simplex_link_parser import extract_simplex_links as _extract_simplex_links
from simplex_link_parser import validate_group_link as _validate_group_link

app = FastAPI(title="SimpleX Crawler Dashboard")

# ── Security configuration (validated at import/startup) ──────────
try:
    _SEC_CFG = load_security_config()
except ConfigError as _cfg_err:
    raise RuntimeError(f"Invalid configuration: {_cfg_err}") from _cfg_err


# Request limits and sliding-window rate-limit state. The buckets are
# process-local (not shared across workers) and keyed by client address.
def _env_int(name: str, default: int, low: int, high: int) -> int:
    try:
        value = int(os.getenv(name, str(default)) or str(default))
    except ValueError:
        value = default
    return max(low, min(high, value))


MAX_REQUEST_BODY_BYTES = _env_int(
    "WEBUI_MAX_BODY_BYTES", 2 * 1024 * 1024, 1024, 64 * 1024 * 1024
)
GLOBAL_RATE_LIMIT_PER_MINUTE = _env_int("WEBUI_RATE_LIMIT_PER_MINUTE", 600, 1, 100000)
AUTH_FAILURE_LIMIT_PER_MINUTE = _env_int("WEBUI_AUTH_FAILURE_LIMIT", 20, 1, 100000)
MAX_PENDING_LINKS = _env_int("MAX_PENDING_LINKS", 5000, 1, 100000)


class _BodyLimitExceeded(Exception):
    pass


class BodySizeLimitMiddleware:
    """Cap request bodies for both Content-Length and chunked uploads.

    The Starlette HTTP middleware only sees the Content-Length header. This
    pure ASGI wrapper counts bytes actually received so a chunked request
    cannot bypass WEBUI_MAX_BODY_BYTES.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        headers = {k.lower(): v for k, v in scope.get("headers", [])}
        limit = MAX_REQUEST_BODY_BYTES
        raw_len = headers.get(b"content-length")
        if raw_len is not None:
            try:
                declared = int(raw_len.decode("ascii"))
            except (UnicodeDecodeError, ValueError):
                await send(
                    {
                        "type": "http.response.start",
                        "status": 400,
                        "headers": [(b"content-type", b"text/plain")],
                    }
                )
                await send(
                    {"type": "http.response.body", "body": b"Invalid Content-Length"}
                )
                return
            if declared < 0:
                await send(
                    {
                        "type": "http.response.start",
                        "status": 400,
                        "headers": [(b"content-type", b"text/plain")],
                    }
                )
                await send(
                    {"type": "http.response.body", "body": b"Invalid Content-Length"}
                )
                return
            if declared > limit:
                await send(
                    {
                        "type": "http.response.start",
                        "status": 413,
                        "headers": [
                            (b"content-type", b"text/plain"),
                            (b"x-content-type-options", b"nosniff"),
                        ],
                    }
                )
                await send({"type": "http.response.body", "body": b"Payload Too Large"})
                return

        received = 0
        response_started = False

        async def limited_receive():
            nonlocal received
            message = await receive()
            if message.get("type") == "http.request":
                received += len(message.get("body", b"") or b"")
                if received > limit:
                    raise _BodyLimitExceeded()
            return message

        async def tracked_send(message):
            nonlocal response_started
            if message.get("type") == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, limited_receive, tracked_send)
        except _BodyLimitExceeded:
            if not response_started:
                await send(
                    {
                        "type": "http.response.start",
                        "status": 413,
                        "headers": [
                            (b"content-type", b"text/plain"),
                            (b"x-content-type-options", b"nosniff"),
                        ],
                    }
                )
                await send({"type": "http.response.body", "body": b"Payload Too Large"})
            else:
                # The response already began; let the server close the
                # connection rather than leaving a truncated/hung stream.
                raise


_AUTH_FAILURES: dict[str, deque[float]] = {}
_AUTH_LOCK = threading.Lock()
_GLOBAL_HITS: dict[str, deque[float]] = {}
_GLOBAL_LOCK = threading.Lock()
app.add_middleware(BodySizeLimitMiddleware)


def _osint_enabled() -> bool:
    """Member search is opt-in and must match the bot-side policy."""
    return bool(_SEC_CFG.member_index_enabled)


def _is_loopback(ip: str) -> bool:
    """Return True only for literal loopback addresses (including IPv4-mapped IPv6)."""
    ip = (ip or "").strip().strip("[]")
    ip = ip.removeprefix("::ffff:")
    return ip in ("127.0.0.1", "::1", "localhost")


def _rate_hit(
    bucket: dict, lock: threading.Lock, key: str, limit: int, window: float = 60.0
) -> bool:
    """Record a hit and return False when ``key`` exceeded ``limit`` in ``window``.

    Uses a per-key deque of monotonic timestamps guarded by ``lock`` and
    opportunistically prunes stale keys when the bucket map grows past 10k.
    """
    now = time.monotonic()
    cutoff = now - window
    with lock:
        if len(bucket) > 10000:
            # Bound memory: drop keys whose newest hit is already stale.
            for k in list(bucket.keys())[:2000]:
                dq = bucket.get(k)
                if not dq or dq[-1] < cutoff:
                    bucket.pop(k, None)
        dq = bucket.get(key)
        if dq is None:
            dq = deque()
            bucket[key] = dq
        while dq and dq[0] < cutoff:
            dq.popleft()
        if len(dq) >= limit:
            return False
        dq.append(now)
        return True


def _webui_password() -> str:
    """Resolve the dashboard password, preferring a file/Podman secret.

    When ``WEBUI_PASSWORD_FILE`` is set but unreadable, returns an empty
    string (fail closed for remote clients) instead of falling back to the
    environment variable.
    """
    path = os.getenv("WEBUI_PASSWORD_FILE", "").strip()
    if path:
        try:
            value = Path(path).read_text(encoding="utf-8", errors="strict").strip()
            return value
        except (OSError, UnicodeError):
            log.warning(
                "WEBUI_PASSWORD_FILE is set but unreadable; remote access denied"
            )
            return ""
    return os.getenv("WEBUI_PASSWORD", "").strip()


_SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "geolocation=(), microphone=(), camera=(), payment=()",
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self' 'unsafe-inline'; "
        "style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
        "connect-src 'self'; font-src 'self'; media-src 'self'; "
        "object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'none'"
    ),
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
}


def _apply_security_headers(resp: Response) -> Response:
    """Attach baseline security headers without overriding endpoint-set values."""
    for k, v in _SECURITY_HEADERS.items():
        resp.headers.setdefault(k, v)
    return resp


@app.middleware("http")
async def security_middleware(request: Request, call_next):
    """Authentication, CSRF, body-size, rate-limit and security headers.

    - Loopback clients are allowed without a password.
    - Non-loopback clients are DENIED unless WEBUI_PASSWORD is configured,
      and must authenticate with constant-time checked HTTP Basic credentials.
    - State-changing requests must carry X-Requested-With: XMLHttpRequest
      (the dashboard's fetch wrapper adds it), preventing cross-site form
      CSRF against browser-cached Basic credentials.
    - Requests with a foreign Origin header are rejected.

    Additional guards: query strings over 16 KiB get 414, the global
    per-client rate limit returns 429, failed Basic auth is separately rate
    limited, and oversized ``Content-Length`` values get 413/400. The ASGI
    ``BodySizeLimitMiddleware`` also counts actual bytes for chunked bodies so
    ``WEBUI_MAX_BODY_BYTES`` cannot be bypassed by omitting Content-Length.
    """
    client_ip = (request.client.host if request.client else "") or ""
    remote = not _is_loopback(client_ip)

    if len(request.url.query or "") > 16384:
        return _apply_security_headers(Response("URI Too Long", status_code=414))

    # Global coarse rate limit (protects against request floods).
    if not _rate_hit(
        _GLOBAL_HITS, _GLOBAL_LOCK, client_ip or "unknown", GLOBAL_RATE_LIMIT_PER_MINUTE
    ):
        return _apply_security_headers(Response("Too Many Requests", status_code=429))

    if remote:
        webui_password = _webui_password()
        if not webui_password:
            return _apply_security_headers(
                Response(
                    "Remote access disabled. Configure WEBUI_PASSWORD to allow non-loopback clients.",
                    status_code=403,
                )
            )
        auth = request.headers.get("Authorization")
        if not auth or not auth.startswith("Basic "):
            return _apply_security_headers(
                Response(
                    "Unauthorized",
                    status_code=401,
                    headers={"WWW-Authenticate": 'Basic realm="Restricted"'},
                )
            )
        try:
            decoded = base64.b64decode(auth[6:]).decode("utf-8")
            _username, password = decoded.split(":", 1)
        except Exception:
            password = ""
        if not safe_compare(password, webui_password):
            if not _rate_hit(
                _AUTH_FAILURES,
                _AUTH_LOCK,
                client_ip or "unknown",
                AUTH_FAILURE_LIMIT_PER_MINUTE,
            ):
                return _apply_security_headers(
                    Response("Too Many Requests", status_code=429)
                )
            return _apply_security_headers(
                Response(
                    "Unauthorized",
                    status_code=401,
                    headers={"WWW-Authenticate": 'Basic realm="Restricted"'},
                )
            )

    # CSRF / same-origin checks for state-changing requests.
    if request.method in ("POST", "PUT", "PATCH", "DELETE"):
        origin = request.headers.get("Origin")
        if origin:
            try:
                from urllib.parse import urlsplit as _urlsplit

                o_url = _urlsplit(origin)
                if o_url.scheme not in ("http", "https") or not o_url.hostname:
                    raise ValueError("invalid origin")
                o_host = o_url.hostname.lower()
                o_port = o_url.port
                r_url = _urlsplit("//" + request.headers.get("Host", ""))
                r_host = (r_url.hostname or "").lower()
                r_port = r_url.port
                port_mismatch = False
                if r_port is not None and o_port is not None:
                    port_mismatch = int(o_port) != int(r_port)
                elif r_port is None and o_port is not None:
                    # A reverse proxy may terminate TLS while the internal
                    # request is HTTP, so default 80/443 origins are accepted
                    # when Host carries no explicit port.
                    port_mismatch = int(o_port) not in (80, 443)
                if not r_host or o_host != r_host or port_mismatch:
                    return _apply_security_headers(
                        Response("Cross-origin request denied", status_code=403)
                    )
            except Exception:
                return _apply_security_headers(
                    Response("Invalid Origin", status_code=403)
                )
        if request.headers.get("X-Requested-With") != "XMLHttpRequest":
            return _apply_security_headers(
                Response(
                    "CSRF protection: X-Requested-With: XMLHttpRequest required",
                    status_code=403,
                )
            )

    # Reject oversized request bodies early.
    content_length = request.headers.get("Content-Length")
    if content_length:
        try:
            if int(content_length) > MAX_REQUEST_BODY_BYTES:
                return _apply_security_headers(
                    Response("Payload Too Large", status_code=413)
                )
        except ValueError:
            return _apply_security_headers(
                Response("Invalid Content-Length", status_code=400)
            )

    response = await call_next(request)
    if request.url.path.startswith("/api/") or request.url.path in (
        "/",
        "/queue",
        "/graph",
    ):
        response.headers.setdefault("Cache-Control", "no-store")
        response.headers.setdefault("Pragma", "no-cache")
    return _apply_security_headers(response)


# Shared bot database location (also used in SQLite mode to
# locate sidecar files such as the OSINT roster and captcha answer queue).
DB_PATH = os.getenv("BOT_DB_PATH", "/app/data/crawler.db")


def _is_short_community_link(link: str) -> bool:
    """True for SimpleX short group (/g#) or channel (/c#) links."""
    low = (link or "").lower()
    return "/g#" in low or "/c#" in low


def _trim_short_group_link_tail(link: str) -> str:
    """Trim prose / glued URLs after short /g# or /c# community links.

    SimpleX short community links pack fixed-length base64url values:
      - the community token after /g# or /c# : 43 chars (32-byte base64url)
      - the ?c= correlation value            : 43 chars
      - the ?h= onion host value             : 56 chars
    When such a link appears inside free text with no whitespace after it,
    following words (or a second pasted URL) get glued on. Because each value
    has a known fixed length, we cut glued prose off every base64url parameter
    while preserving the real link + query string. A final pass also strips a
    glued trailing protocol fragment such as "+https" or "https://...".
    """
    if not _is_short_community_link(link):
        return link

    # 1) Cut prose glued to the 43-char token when there is NO query string.
    m = re.search(r"(/(?:g|c)#)([A-Za-z0-9_-]{43})(.*)$", link, flags=re.IGNORECASE)
    if m:
        tail = m.group(3)
        if not (
            tail.startswith(("?", "&"))
            or tail.lower().startswith("%3f")
            or tail.lower().startswith("%26")
        ):
            link = link[: m.start(3)]

    # 2) Fixed-length base64url params: cut any prose glued past the value.
    def _cut_b64(s: str, name: str, length: int) -> str:
        pat = re.compile(
            r"([?&]"
            + name
            + r"=)([A-Za-z0-9_-]{"
            + str(length)
            + r"})((?:[A-Za-z0-9_-]|\.[A-Za-z0-9_-]+)+)?"
        )
        return pat.sub(lambda mm: mm.group(1) + mm.group(2), s)

    def _cut_host(s: str) -> str:
        pat = re.compile(
            r"([?&]h=)([A-Za-z0-9_-]{56})(\.onion)?(?:[A-Za-z0-9_-]|\.[A-Za-z0-9_-]+)*"
        )
        return pat.sub(lambda mm: mm.group(1) + mm.group(2) + (mm.group(3) or ""), s)

    link = _cut_b64(link, "c", 43)
    link = _cut_host(link)

    # 3) Final guard: strip a glued trailing protocol fragment that survived the
    #    fixed-length cuts (e.g. "?c=<43>+https" or "...?c=<43>https://other").
    #    Operate only on the query tail (after the /g# token) so we never strip
    #    the link's own leading "https://" scheme.
    _mtail = re.search(r"(/(?:g|c)#[A-Za-z0-9_-]{43})(.*)$", link, flags=re.IGNORECASE)
    if _mtail:
        _t = _mtail.group(2)
        _t = re.sub(
            r"[+&](?:https?://\S*|simplex:/?\S*|https?)$", "", _t, flags=re.IGNORECASE
        )
        _t = re.sub(r"(?:https?://\S*|simplex:/?\S*)$", "", _t, flags=re.IGNORECASE)
        link = link[: _mtail.start(2)] + _t
    return link


def clean_link(raw: str) -> str:
    """Remove all whitespace/trailing garbage and normalize the protocol of a simplex link."""
    link = re.sub(r"\s+", "", raw).strip()
    link = re.sub(r"(?:Added|added)+$", "", link)
    m_end = re.search(
        r"(%7D|})(?=[^/?#&=]*$|[A-Z][A-Za-z0-9_.-]*$)", link, flags=re.IGNORECASE
    )
    if m_end and "grouplinkid" in urllib.parse.unquote(link).lower():
        link = link[: m_end.end()]
    link = re.sub(r"(?<=[}\]=0-9A-Za-z])(\d+\.[A-Za-z][A-Za-z0-9_.-]*)$", "", link)
    link = _trim_short_group_link_tail(link)
    if "grouplinkid" in urllib.parse.unquote(link).lower():
        link = re.sub(r"(?<=[}\]=0-9A-Za-z])([A-Z][A-Za-z0-9_.-]{3,})$", "", link)
    link = link.rstrip(".,;:!?)}]>\"'")
    low = link.lower()
    if low.startswith(("http://", "https://")):
        return link
    if low.startswith(("simplex:", "simplex/")):
        if low.startswith("simplex/"):
            return "simplex:" + link[7:].lstrip(":/")
        return link
    return "https://" + link


def canonicalize_link_for_storage(raw: str) -> str:
    """Normalize SimpleX links for storage/display de-duplication."""
    link = clean_link(raw or "")
    changed = True
    while changed:
        old = link
        link = re.sub(
            r"(?:Added|Crawlersimplex)+$", "", link, flags=re.IGNORECASE
        ).strip()
        changed = old != link
    try:
        u = urllib.parse.urlsplit(link)
        if (
            u.scheme in ("http", "https")
            and u.netloc.lower() in ("simplex.chat", "www.simplex.chat")
            and u.path.startswith("/contact")
        ):
            link = "simplex:/contact" + (("#" + u.fragment) if u.fragment else "")
    except Exception:
        pass
    return link.rstrip(".,;:!?)}]>\"'")


_WEB_SCHEMA_LOCK = threading.Lock()
_WEB_SCHEMA_READY = False


def _ensure_web_schema() -> None:
    """Create web-side tables/indexes once instead of on every request.

    Optional PostgreSQL uses the shared versioned migrations. Default SQLite
    mode creates the web-only indexes and ``read_state`` table idempotently and
    ignores errors for pre-existing/incompatible objects. A process-global
    readiness flag suppresses repeat work after the first successful pass.
    """
    global _WEB_SCHEMA_READY
    if _WEB_SCHEMA_READY:
        return
    if db_layer.is_postgres():
        db_layer.ensure_migrations()
        _WEB_SCHEMA_READY = True
        return
    with _WEB_SCHEMA_LOCK:
        if _WEB_SCHEMA_READY:
            return
        conn = sqlite3.connect(DB_PATH, timeout=10, isolation_level=None)
        try:
            conn.execute("PRAGMA busy_timeout=10000")
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA wal_autocheckpoint=4000")
            conn.execute("PRAGMA temp_store=MEMORY")
            for stmt in (
                "CREATE INDEX IF NOT EXISTS idx_messages_contact_id_id ON messages(contact_id, id)",
                "CREATE INDEX IF NOT EXISTS idx_messages_sender ON messages(sender)",
                "CREATE INDEX IF NOT EXISTS idx_messages_group_id_id ON messages(group_id, id)",
                "CREATE INDEX IF NOT EXISTS idx_submitted_links_submitted_by ON submitted_links(submitted_by)",
                "CREATE INDEX IF NOT EXISTS idx_contacts_hidden ON contacts(hidden)",
                "CREATE INDEX IF NOT EXISTS idx_groups_status ON groups(status)",
                "CREATE INDEX IF NOT EXISTS idx_member_presence_display_name ON member_presence(display_name)",
                """CREATE TABLE IF NOT EXISTS read_state (
                    chat_type TEXT NOT NULL,
                    chat_id INTEGER NOT NULL,
                    last_seen_msg_id INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT DEFAULT (datetime('now')),
                    PRIMARY KEY (chat_type, chat_id)
                )""",
                # Non-destructive parity with bot.init_db() for web-only starts.
                "ALTER TABLE groups ADD COLUMN community_type TEXT DEFAULT 'unknown'",
                "ALTER TABLE groups ADD COLUMN member_count_known INTEGER DEFAULT 0",
                "ALTER TABLE managed_links ADD COLUMN community_type TEXT DEFAULT 'unknown'",
                "ALTER TABLE managed_links ADD COLUMN join_role TEXT DEFAULT 'unknown'",
                "ALTER TABLE managed_links ADD COLUMN provenance TEXT DEFAULT 'managed'",
                "ALTER TABLE managed_links ADD COLUMN is_managed INTEGER DEFAULT 1",
                "ALTER TABLE managed_links ADD COLUMN verification_state TEXT DEFAULT 'unknown'",
                "ALTER TABLE managed_links ADD COLUMN availability_state TEXT DEFAULT 'unknown'",
                "ALTER TABLE managed_links ADD COLUMN contributor_publication_authorized INTEGER DEFAULT 0",
                "ALTER TABLE managed_links ADD COLUMN public_evidence TEXT DEFAULT ''",
                "ALTER TABLE managed_link_actions ADD COLUMN join_role TEXT DEFAULT ''",
                "ALTER TABLE managed_link_actions ADD COLUMN contributor_publication_authorized INTEGER DEFAULT 0",
                "DROP INDEX IF EXISTS idx_managed_links_active_group",
                "CREATE INDEX IF NOT EXISTS idx_managed_links_group_active ON managed_links(component, group_id, state)",
                "CREATE INDEX IF NOT EXISTS idx_managed_links_public ON managed_links(link_type, state, publication_authorized)",
                "CREATE INDEX IF NOT EXISTS idx_groups_community_type ON groups(community_type)",
            ):
                try:
                    conn.execute(stmt)
                except sqlite3.Error:
                    pass
        finally:
            conn.close()
        _WEB_SCHEMA_READY = True


def _connect():
    """Return a crawlerbot DB connection (SQLite default, optional PostgreSQL).

    Callers own the connection and must close it (normally in ``finally``).
    Ensures web-only SQLite schema (``read_state``) and PostgreSQL migrations
    have been applied before first use.
    """
    _ensure_web_schema()
    return db_layer.connect()


@contextlib.contextmanager
def _db():
    """Context manager closing the DB connection on every exit path."""
    conn = _connect()
    try:
        yield conn
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _purge_group_member_data(conn, gid: int) -> None:
    """Best-effort removal of member/OSINT correlation rows for a group."""
    try:
        conn.execute("DELETE FROM member_presence WHERE group_id=?", (int(gid),))
        conn.execute("DELETE FROM member_name_history WHERE group_id=?", (int(gid),))
        if db_layer.is_postgres():
            conn.execute("DELETE FROM osint_members WHERE group_id=?", (int(gid),))
            conn.execute("DELETE FROM osint_index_state WHERE group_id=?", (int(gid),))
        else:
            oc = db_layer.connect(osint=True)
            try:
                oc.execute("DELETE FROM osint_members WHERE group_id=?", (int(gid),))
                oc.execute(
                    "DELETE FROM osint_index_state WHERE group_id=?", (int(gid),)
                )
                oc.commit()
            finally:
                oc.close()
    except Exception as exc:
        log.warning(
            "Could not purge OSINT rows for group #%s: %s", gid, type(exc).__name__
        )


def _safe_avatar_path(filename: str) -> Path | None:
    """Resolve an avatar filename strictly inside AVATAR_DIR.

    Rejects empty names, separators, dot names, unexpected parent traversal,
    symlinks pointing outside the avatar root and non-image extensions.
    """
    raw = str(filename or "").strip()
    if (
        not raw
        or raw in (".", "..")
        or raw.startswith(".")
        or not re.fullmatch(r"[A-Za-z0-9._-]{1,200}", raw)
    ):
        return None
    ext = raw.rsplit(".", 1)[-1].lower() if "." in raw else ""
    if ext not in ("png", "jpg", "jpeg", "gif", "webp", "bmp"):
        return None
    root = Path(AVATAR_DIR).resolve()
    try:
        candidate = (root / raw).resolve()
    except OSError:
        return None
    if not candidate.is_relative_to(root) or candidate == root:
        return None
    return candidate if candidate.is_file() else None


# ── Pages and self-hosted assets ──────────────────────────────────
# Static dashboard files are read from the application directory on request
# and served without caching so container redeploys take effect immediately.
@app.get("/shared_styles.css")
async def get_shared_styles():
    import pathlib

    p = pathlib.Path(__file__).parent / "shared_styles.css"
    if p.exists():
        return Response(
            content=p.read_text(),
            media_type="text/css",
            headers={"Cache-Control": "no-cache"},
        )
    return Response(
        "/* shared_styles.css not found */", status_code=404, media_type="text/css"
    )


@app.get("/chart-lite.js")
async def get_chart_lite():
    import pathlib

    p = pathlib.Path(__file__).parent / "chart-lite.js"
    if p.exists():
        return Response(
            content=p.read_text(),
            media_type="application/javascript",
            headers={"Cache-Control": "no-cache"},
        )
    return Response(
        "/* chart-lite.js not found */",
        status_code=404,
        media_type="application/javascript",
    )


@app.get("/i18n.js")
async def get_i18n_js():
    import pathlib

    p = pathlib.Path(__file__).parent / "i18n.js"
    if p.exists():
        return Response(
            content=p.read_text(encoding="utf-8"),
            media_type="application/javascript",
            headers={"Cache-Control": "no-cache"},
        )
    return Response(
        "/* i18n.js not found */",
        status_code=404,
        media_type="application/javascript",
    )


@app.get("/api/i18n/locales")
async def get_locales():
    return {
        "default": i18n.DEFAULT_LOCALE,
        "locales": list(i18n.available_locales()),
    }


@app.get("/api/i18n/{locale}")
async def get_locale_catalog(locale: str):
    """Return a normalized message catalog for the requested locale."""
    loc = i18n.normalize_locale(locale)
    try:
        catalog = i18n._load(loc)
    except i18n.LocalizationError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"locale": loc, "messages": catalog}


_NOSTORE = {"Cache-Control": "no-cache, no-store, must-revalidate"}


@app.get("/", response_class=HTMLResponse)
async def get_index():
    # index.html is desktop-only by design (its mobile CSS/JS paths are disabled).
    content = await asyncio.to_thread(
        lambda: Path(__file__).with_name("index.html").read_text(encoding="utf-8")
    )
    return Response(content=content, media_type="text/html", headers=_NOSTORE)


# ── API: Stats ────────────────────────────────────────────────────
# Process-local 8-second response cache. The payload combines persisted bot
# stats with derived counters and flat directory-import fields expected by the
# dashboard; individual query failures are recorded as partial-error fields
# instead of failing the whole request.
_stats_cache = {"t": 0.0, "v": None}
_STATS_TTL = 8.0


@app.get("/api/stats")
async def get_stats():
    """Return cached dashboard counters, bot address/status and directory import state."""
    now = time.time()
    cached = _stats_cache.get("v")
    if cached is not None and (now - _stats_cache["t"]) < _STATS_TTL:
        return cached
    conn = None
    stats = {}
    try:
        conn = _connect()
        row = conn.execute("SELECT * FROM stats WHERE id = 1").fetchone()
        stats = dict(row) if row else {}
        if stats.get("last_ping"):
            ping_diff = conn.execute(
                "SELECT strftime('%s', 'now') - strftime('%s', ?)",
                (stats["last_ping"],),
            ).fetchone()[0]
            stats["is_online"] = ping_diff is not None and ping_diff <= 30
        else:
            stats["is_online"] = False

        def _c(sql, args=()):
            try:
                return conn.execute(sql, args).fetchone()[0]
            except Exception as e:
                log.warning("stats query failed: %s", type(e).__name__)
                stats.setdefault(
                    "stats_partial_error", "partial statistics unavailable"
                )
                return 0

        stats["total_groups"] = _c(
            "SELECT COUNT(*) FROM groups WHERE status NOT IN ('deleted','deleted_by_creator') AND duplicate_of_group_id IS NULL AND COALESCE(hidden,0)=0"
        )
        stats["total_groups_raw"] = _c(
            "SELECT COUNT(*) FROM groups WHERE status != 'deleted'"
        )
        stats["total_groups_visible"] = stats["total_groups"]
        stats["total_groups_joined"] = _c(
            "SELECT COUNT(*) FROM groups WHERE status='joined' AND duplicate_of_group_id IS NULL"
        )
        stats["total_groups_left"] = _c(
            "SELECT COUNT(*) FROM groups WHERE status IN ('left','leaving','deleted_by_creator') AND duplicate_of_group_id IS NULL"
        )
        stats["total_groups_rejoin_pending"] = _c("""
            SELECT COUNT(*) FROM groups g
            WHERE g.status IN ('left','leaving','deleted_by_creator') AND g.duplicate_of_group_id IS NULL
              AND EXISTS (SELECT 1 FROM submitted_links s WHERE s.status='pending' AND s.link=g.link)
        """)
        stats["total_groups_leaving"] = _c(
            "SELECT COUNT(*) FROM groups WHERE status='leaving'"
        )
        stats["total_groups_duplicates"] = _c(
            "SELECT COUNT(*) FROM groups WHERE status != 'deleted' AND duplicate_of_group_id IS NOT NULL"
        )
        stats["total_groups_pending_review"] = _c(
            "SELECT COUNT(*) FROM groups WHERE status='pending_review' AND duplicate_of_group_id IS NULL"
        )
        stats["total_groups_pending_approval"] = _c(
            "SELECT COUNT(*) FROM groups WHERE status='pending_approval' AND duplicate_of_group_id IS NULL"
        )
        stats["total_groups_left_rejoinable"] = _c("""
            SELECT COUNT(*) FROM groups
            WHERE status IN ('left','deleted_by_creator') AND duplicate_of_group_id IS NULL AND COALESCE(link,'')!=''
        """)
        stats["total_links_requested"] = _c(
            "SELECT COUNT(*) FROM submitted_links WHERE status='requested'"
        )
        stats["total_links_paused"] = _c(
            "SELECT COUNT(*) FROM submitted_links WHERE status LIKE 'paused_%'"
        )
        stats["total_pending"] = _c(
            "SELECT COUNT(*) FROM submitted_links WHERE status='pending'"
        )
        stats["total_joins_queued"] = _c(
            "SELECT COUNT(*) FROM submitted_links WHERE status IN ('pending', 'processing')"
        )
        stats["total_links_connecting"] = _c(
            "SELECT COUNT(*) FROM submitted_links WHERE status IN ('requested','connecting')"
        )
        stats["total_links_failed"] = _c(
            "SELECT COUNT(*) FROM submitted_links WHERE status='failed'"
        )
        stats["total_links_error"] = _c(
            "SELECT COUNT(*) FROM submitted_links WHERE status='error'"
        )
        stats["total_messages"] = _c("SELECT COUNT(*) FROM messages")
        try:
            msg_split = conn.execute("""
                SELECT
                    SUM(CASE WHEN group_id IS NULL THEN 1 ELSE 0 END) as direct_msgs,
                    SUM(CASE WHEN group_id IS NOT NULL THEN 1 ELSE 0 END) as group_msgs
                FROM messages
            """).fetchone()
            stats["direct_messages"] = (
                msg_split["direct_msgs"] if msg_split else 0
            ) or 0
            stats["group_messages"] = (msg_split["group_msgs"] if msg_split else 0) or 0
        except Exception as e:
            log.warning("stats message split failed: %s", type(e).__name__)
            stats["direct_messages"] = 0
            stats["group_messages"] = 0
            stats.setdefault("stats_partial_error", "partial statistics unavailable")
        stats["total_contacts"] = _c("SELECT COUNT(*) FROM contacts")
        stats["total_dm_user_messages"] = _c(
            "SELECT COUNT(*) FROM messages WHERE contact_id IS NOT NULL AND sender != 'Bot'"
        )
        # NOTE: active_users_48h must stay in the cached /api/stats
        # payload — the frontend reads it to render the stat.
        stats["active_users_48h"] = _c(
            "SELECT COUNT(DISTINCT contact_id) FROM messages WHERE contact_id IS NOT NULL AND sender != 'Bot' AND datetime(timestamp) > datetime('now','-48 hours')"
        )
        try:
            run = conn.execute("""
                SELECT * FROM directory_import_runs
                WHERE status IN ('ok','error') AND finished_at IS NOT NULL
                ORDER BY id DESC LIMIT 1
            """).fetchone()
            running = conn.execute("""
                SELECT * FROM directory_import_runs WHERE status='running' ORDER BY id DESC LIMIT 1
            """).fetchone()
            stats["directory_last_run"] = dict(run) if run else None
            stats["directory_running"] = dict(running) if running else None
            # NOTE: the 'SimpleX Directory Import' panel in the frontend
            # (index.html) reads the flat directory_import_* fields; they
            # must all be present in the cached /api/stats payload.
            interval_seconds = 40 * 60 * 60
            stats["directory_import_interval_hours"] = 40
            if run is not None:
                rd = dict(run)
                age = conn.execute(
                    "SELECT strftime('%s','now') - strftime('%s', ?)",
                    (rd.get("finished_at"),),
                ).fetchone()[0]
                remaining = max(0, interval_seconds - int(age or 0))
                stats["directory_import_next_in_seconds"] = remaining
                stats["directory_import_next_at"] = conn.execute(
                    "SELECT datetime(?, '+40 hours')", (rd.get("finished_at"),)
                ).fetchone()[0]
                stats["directory_import_last_new_links"] = rd.get("new_links", 0)
                stats["directory_import_last_entries"] = rd.get("entries_count", 0)
                stats["directory_import_last_status"] = rd.get("status", "unknown")
                stats["directory_import_last_finished_at"] = rd.get("finished_at")
            else:
                stats["directory_import_next_in_seconds"] = 0
                stats["directory_import_next_at"] = None
                stats["directory_import_last_new_links"] = 0
                stats["directory_import_last_entries"] = 0
                stats["directory_import_last_status"] = "never"
                stats["directory_import_last_finished_at"] = None
            stats["directory_import_running"] = dict(running) if running else None
        except Exception as e:
            log.warning("stats directory query failed: %s", type(e).__name__)
            stats["directory_last_run"] = None
            stats["directory_running"] = None
            stats["directory_import_interval_hours"] = 40
            stats["directory_import_last_status"] = "not_initialized"
            stats["directory_import_error"] = "partial statistics unavailable"
    except Exception as e:
        log.warning("stats database query failed: %s", type(e).__name__)
        stats = stats or {}
        stats["error"] = "stats database unavailable"
        stats.setdefault("is_online", False)
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
    _stats_cache["t"] = time.time()
    _stats_cache["v"] = stats
    return stats


# ── API: Health (container status) ────────────────────────────────


@app.get("/api/health")
async def health():
    """Lightweight health probe.

    Container introspection through the Podman/Docker socket was removed: the
    dashboard must never be able to reach the container runtime. Health is
    determined from the shared database and process liveness only.
    """
    try:
        with _db() as conn:
            conn.execute("SELECT 1").fetchone()
        return {"status": "ok", "database": "ok", "container_introspection": "disabled"}
    except Exception:
        log.exception("health check database error")
        return JSONResponse(
            status_code=503,
            content={
                "status": "degraded",
                "database": "error",
                "error": "database unavailable",
            },
        )


# ── API: Analytics ────────────────────────────────────────────────
@app.get("/api/analytics")
async def get_analytics(days: int = Query(default=30, ge=1, le=90)):
    """Return time-series and top-10 aggregates for the dashboard charts.

    ``days`` is clamped to 1..90 and applies to group growth and daily message
    series; top active groups always use a fixed 42-hour window.
    """
    conn = _connect()
    try:
        groups_rows = conn.execute(
            """
            SELECT substr(discovered_at, 1, 10) as join_date, COUNT(*) as count
            FROM groups
            WHERE status != 'deleted' AND duplicate_of_group_id IS NULL
              AND datetime(discovered_at) >= datetime('now', ?)
            GROUP BY substr(discovered_at, 1, 10)
            ORDER BY join_date ASC
        """,
            (f"-{days} days",),
        ).fetchall()

        msg_rows = conn.execute(
            """
            SELECT substr(ts, 1, 10) as msg_date, COUNT(*) as count
            FROM group_activity
            WHERE datetime(ts) >= datetime('now', ?)
            GROUP BY substr(ts, 1, 10)
            ORDER BY msg_date ASC
        """,
            (f"-{days} days",),
        ).fetchall()

        top_members = conn.execute("""
            SELECT name, member_count
            FROM groups
            WHERE status = 'joined' AND duplicate_of_group_id IS NULL AND name != '' AND member_count > 0
            ORDER BY member_count DESC
            LIMIT 10
        """).fetchall()

        top_messages = conn.execute("""
            SELECT g.name, COUNT(a.id) as msg_42h
            FROM groups g
            JOIN group_activity a ON g.group_id = a.group_id
            WHERE g.status = 'joined' AND g.duplicate_of_group_id IS NULL AND g.name != ''
              AND a.ts >= datetime('now', '-42 hours')
            GROUP BY g.group_id, g.name
            ORDER BY msg_42h DESC
            LIMIT 10
        """).fetchall()

        return {
            "groups_by_date": [dict(r) for r in groups_rows],
            "messages_by_date": [dict(r) for r in msg_rows],
            "top_members": [dict(r) for r in top_members],
            "top_messages": [dict(r) for r in top_messages],
        }
    finally:
        conn.close()


# ── API: Groups ───────────────────────────────────────────────────
def _parse_group_query(q: str):
    """Parse the group search query into ``(text, exact, use_regex)``.

    Supports an optional ``-regex`` token and quoted ``"..."`` exact phrases;
    input is URL-decoded and bounded by ``MAX_QUERY_LEN``.
    """
    raw_q = urllib.parse.unquote_plus(q or "")[:MAX_QUERY_LEN].strip()
    exact = None
    use_regex = False
    if re.search(r"(^|\s)-+regex(\s|$)", raw_q, flags=re.IGNORECASE):
        use_regex = True
        raw_q = re.sub(r"(^|\s)-+regex(\s|$)", " ", raw_q, flags=re.IGNORECASE).strip()
    if len(raw_q) >= 2 and raw_q.startswith('"') and raw_q.endswith('"'):
        exact = raw_q[1:-1].strip()
        raw_q = ""
    else:
        m = re.search(r'"([^"]+)"', raw_q)
        if m:
            exact = m.group(1).strip()
            raw_q = re.sub(r'"[^"]+"', " ", raw_q).strip()
    return raw_q, exact, use_regex


def _group_match(row, raw_q: str, exact: str | None, use_regex: bool) -> bool:
    """Case-insensitive substring/regex match over group metadata and link fields."""
    hay = " ".join(
        [
            str(row.get("name") or ""),
            str(row.get("description") or ""),
            str(row.get("short_descr") or ""),
            str(row.get("full_name") or ""),
            str(row.get("link") or ""),
            str(row.get("group_link_id") or ""),
            str(row.get("link_last_error") or ""),
        ]
    )
    if use_regex:
        return safe_regex_search(exact or raw_q or ".*", hay, re.IGNORECASE)
    if exact:
        return exact.lower() in hay.lower()
    if raw_q:
        return raw_q.lower() in hay.lower()
    return True


@app.get("/api/groups")
async def get_groups(
    q: str = Query(default=""),
    sort: str = Query(default="recent"),
    filter: str = Query(default="active"),
    community_type: str = Query(default="all"),
    join_role: str = Query(default=""),
    publication: str = Query(default="all"),
    limit: int = Query(default=2000, ge=1, le=10000),
    offset: int = Query(default=0, ge=0, le=1_000_000),
):
    """List communities for the sidebar with allowlisted sort/filter fields.

    Supports groups/channels (``community_type``), public join-role filtering
    over authorized public links only (``join_role``), and publication status
    (``published``/``unpublished``). Includes latest user/non-Bot message ids,
    review labels, pending link status, and public-link role metadata. Invalid
    filters fall back to permissive defaults; text search happens in Python
    after the bounded SQL query.
    """
    allowed_filters = (
        "active",
        "all",
        "banned",
        "dont_join",
        "hidden",
        "deleted_by_creator",
        "captcha",
    )
    if filter not in allowed_filters:
        filter = "active"
    if len(q) > MAX_QUERY_LEN:
        q = q[:MAX_QUERY_LEN]
    ctype_filter = (
        community_model.normalize_community_type(community_type)
        if community_type
        and community_type.strip().lower()
        in (
            community_model.COMMUNITY_GROUP,
            community_model.COMMUNITY_CHANNEL,
            community_model.COMMUNITY_UNKNOWN,
        )
        else ""
    )
    role_filter = (join_role or "").strip().lower()
    if role_filter not in (
        community_model.JOIN_ROLE_MEMBER,
        community_model.JOIN_ROLE_OBSERVER,
        community_model.JOIN_ROLE_CONTRIBUTOR,
        community_model.JOIN_ROLE_UNKNOWN,
    ):
        role_filter = ""
    pub_filter = (publication or "").strip().lower()
    if pub_filter not in ("published", "unpublished"):
        pub_filter = ""
    conn = _connect()
    msg_42h_subq = "(SELECT COUNT(*) FROM group_activity WHERE group_activity.group_id=g.group_id AND datetime(group_activity.ts) >= datetime('now','-42 hours'))"

    if sort == "popular":
        order_by = "msg_42h DESC, g.member_count DESC"
    elif sort == "members":
        order_by = "g.member_count DESC"
    elif sort == "name":
        order_by = "g.name COLLATE NOCASE ASC"
    else:
        # NOTE: "recent" = FIRST DISCOVERY of the group (MIN(id) of
        # the cluster: the row it was first discovered with), not the id of the
        # current canonical row — on rejoin the canonical row is NEW and with
        # g.id DESC already-known groups jumped back to the top of the list.
        order_by = "(SELECT MIN(c.id) FROM groups c WHERE c.group_id = g.group_id OR c.duplicate_of_group_id = g.group_id) DESC, g.id DESC"

    public_roles_by_key: dict[tuple[int, str], set[str]] = {}
    public_types_by_gid: dict[int, set[str]] = {}
    managed_link_counts: dict[int, int] = {}
    try:
        for pub in managed_links.search_authorized_group_links(conn):
            if pub.get("group_id") is None:
                continue
            try:
                pgid = int(pub["group_id"])
            except (TypeError, ValueError):
                continue
            ctype = community_model.normalize_community_type(
                pub.get("community_type")
            )
            role = community_model.normalize_join_role(
                pub.get("join_role"), pub.get("community_type")
            )
            if role != community_model.JOIN_ROLE_UNKNOWN:
                public_roles_by_key.setdefault((pgid, ctype), set()).add(role)
                public_types_by_gid.setdefault(pgid, set()).add(ctype)
        for mr in conn.execute(
            "SELECT group_id, COUNT(*) AS c FROM managed_links "
            "WHERE link_type='group' AND group_id IS NOT NULL GROUP BY group_id"
        ).fetchall():
            try:
                managed_link_counts[int(mr["group_id"])] = int(mr["c"] or 0)
            except (TypeError, ValueError):
                continue
    except Exception as exc:
        log.debug("group filter metadata lookup failed: %s", type(exc).__name__)

    raw_q, exact, use_regex = _parse_group_query(q)
    # filter: active (default) hides hidden/deleted; banned/dont_join; hidden;
    # all; deleted_by_creator; captcha (pending directory-review captcha groups).
    banned_clause = ""
    if filter in ("banned", "dont_join"):
        banned_clause = "AND COALESCE(g.banned,0)=1"
    elif filter == "hidden":
        banned_clause = "AND COALESCE(g.hidden,0)=1"
    elif filter == "deleted_by_creator":
        banned_clause = "AND g.status='deleted_by_creator'"
    elif filter == "all":
        banned_clause = ""
    # NOTE: 'channels'/'groups' branches REMOVED — channel
    # support is excluded and is_channel is no longer populated: no UI uses it.
    elif filter == "captcha":
        # NOTE: PENDING groups with the SimpleX Directory bot (captcha required).
        # Show ONLY groups in pending_review/pending_approval with has_directory_captcha=1.
        # Do NOT show left (needs rejoin) nor joined (captcha already solved).
        banned_clause = "AND COALESCE(g.has_directory_captcha,0)=1 AND g.status IN ('pending_review','pending_approval')"
    else:  # active - exclude deleted_by_creator too (not just 'deleted')
        # NOTE: dont-join (banned) does NOT hide the group from the default view.
        # Only hidden does. banned=1 prevents the bot from joining but the group stays visible.
        banned_clause = "AND COALESCE(g.hidden,0)=0 AND g.status NOT IN ('deleted','deleted_by_creator')"
    filter_status_clause = (
        "g.status = 'deleted_by_creator' AND g.duplicate_of_group_id IS NULL"
        if filter == "deleted_by_creator"
        else ("g.status NOT IN ('deleted') AND g.duplicate_of_group_id IS NULL")
    )
    base_query = f"""
        SELECT g.*, {msg_42h_subq} as msg_42h,
               (SELECT MAX(m.id) FROM messages m WHERE m.group_id=g.group_id) as last_msg_id,
               (SELECT MAX(m.id) FROM messages m WHERE m.group_id=g.group_id AND m.sender != 'Bot') as last_user_msg_id,
               CASE WHEN g.status IN ('pending_review','pending_approval') THEN 1 ELSE 0 END AS is_review_pending,
               (SELECT ts FROM group_review_events e WHERE e.group_id=g.group_id ORDER BY e.id DESC LIMIT 1) AS review_last_seen,
               (SELECT note FROM group_review_events e WHERE e.group_id=g.group_id ORDER BY e.id DESC LIMIT 1) AS review_note,
               (SELECT s.status FROM submitted_links s WHERE (s.group_id=g.group_id OR (g.group_link_id!='' AND s.group_link_id=g.group_link_id)) AND s.status IN ('pending','processing','requested','connecting','failed','error') ORDER BY (CASE WHEN s.group_id IS NOT NULL THEN 0 ELSE 1 END), s.id DESC LIMIT 1) AS link_status,
               (SELECT s.last_error FROM submitted_links s WHERE (s.group_id=g.group_id OR (g.group_link_id!='' AND s.group_link_id=g.group_link_id)) AND s.status IN ('pending','processing','requested','connecting','failed','error') ORDER BY (CASE WHEN s.group_id IS NOT NULL THEN 0 ELSE 1 END), s.id DESC LIMIT 1) AS link_last_error,
               (SELECT COUNT(*) FROM group_votes WHERE group_id=g.group_id AND vote='like') AS likes,
               (SELECT COUNT(*) FROM group_votes WHERE group_id=g.group_id AND vote='dislike') AS dislikes,
               (SELECT COUNT(*) FROM groups g2
                  WHERE g2.status NOT IN ('deleted','deleted_by_creator','left','leaving')
                    AND (g2.group_id = g.group_id OR g2.duplicate_of_group_id = g.group_id)
               ) AS multi_profile_count
        FROM groups g
        WHERE g.group_id IS NOT NULL
          AND ({filter_status_clause})
          {banned_clause}
        ORDER BY {order_by}
        LIMIT ? OFFSET ?
        """
    wanted = offset + limit
    chunk_size = max(200, min(2000, wanted))
    out = []
    sql_offset = 0
    try:
        # Search happens in Python (including bounded regex support), so fetch
        # in bounded SQL chunks until enough matches for the requested page
        # have been found instead of applying LIMIT before filtering.
        while len(out) < wanted:
            rows = conn.execute(base_query, (chunk_size, sql_offset)).fetchall()
            if not rows:
                break
            sql_offset += len(rows)
            for r in rows:
                d = dict(r)
                if "has_directory_captcha" not in d:
                    d["has_directory_captcha"] = 0
                d["community_type"] = community_model.normalize_community_type(
                    d.get("community_type")
                )
                d["bot_effective_role"] = community_model.normalize_effective_role(
                    d.get("member_role")
                )
                d["is_admin"] = (
                    d["bot_effective_role"] in community_model.ADMIN_ROLES
                    and d.get("status") == "joined"
                )
                try:
                    _gid_val = int(d.get("group_id") or 0)
                except (TypeError, ValueError):
                    _gid_val = 0
                if ctype_filter and d["community_type"] != ctype_filter:
                    continue
                _pub_roles = public_roles_by_key.get(
                    (_gid_val, d["community_type"]), set()
                )
                _has_public = d["community_type"] in public_types_by_gid.get(
                    _gid_val, set()
                )
                if role_filter and role_filter not in _pub_roles:
                    continue
                if pub_filter == "published" and not _has_public:
                    continue
                if pub_filter == "unpublished" and _has_public:
                    continue
                d["public_roles"] = sorted(_pub_roles)
                d["has_public_links"] = _has_public
                d["managed_link_count"] = managed_link_counts.get(_gid_val, 0)
                if d.get("status") in ("pending_review", "pending_approval"):
                    d["member_count_display"] = "N/A"
                    d["msg_42h_display"] = "N/A"
                    d["review_label"] = (
                        "Pending admin review"
                        if d["status"] == "pending_review"
                        else "Pending admin approval"
                    )
                elif d.get("status") == "leaving":
                    d["member_count_display"] = d.get("member_count") or 0
                    d["msg_42h_display"] = d.get("msg_42h") or 0
                    d["review_label"] = "Leaving… (waiting for client confirmation)"
                elif d.get("status") == "connecting":
                    d["member_count_display"] = "N/A"
                    d["msg_42h_display"] = "N/A"
                    d["review_label"] = "Connecting / invitation sent"
                elif d.get("status") == "left":
                    d["member_count_display"] = d.get("member_count") or 0
                    d["msg_42h_display"] = d.get("msg_42h") or 0
                    if d.get("link_status") == "connecting":
                        d["review_label"] = "Connecting / rejoin in progress"
                        d["member_count_display"] = "N/A"
                        d["msg_42h_display"] = "N/A"
                    else:
                        d["review_label"] = "Left"
                elif d.get("status") == "deleted_by_creator":
                    d["member_count_display"] = d.get("member_count") or 0
                    d["msg_42h_display"] = d.get("msg_42h") or 0
                    d["review_label"] = "Deleted by creator"
                elif d.get("link_status") == "connecting" and d.get("status") not in (
                    "joined",
                ):
                    d["member_count_display"] = "N/A"
                    d["msg_42h_display"] = "N/A"
                    d["review_label"] = "Connecting / invitation sent"
                else:
                    d["member_count_display"] = d.get("member_count") or 0
                    d["msg_42h_display"] = d.get("msg_42h") or 0
                    d["review_label"] = ""
                _mc_known = bool(d.get("member_count_known")) or int(
                    d.get("member_count") or 0
                ) > 0
                if (
                    d["community_type"] == community_model.COMMUNITY_CHANNEL
                    and not _mc_known
                ):
                    d["member_count_display"] = "N/A"
                d["member_count_label"] = (
                    "Subscribers"
                    if d["community_type"] == community_model.COMMUNITY_CHANNEL
                    else "Members"
                )
                d["bot_display_name"] = d.get("bot_display_name") or None
                if _group_match(d, raw_q, exact, use_regex):
                    out.append(d)
                    if len(out) >= wanted:
                        break
            if len(rows) < chunk_size:
                break
    finally:
        conn.close()
    return out[offset : offset + limit]


# ── API: Messages (paginated) ────────────────────────────────────
@app.get("/api/messages")
async def get_messages(
    limit: int = Query(default=50, le=200, ge=1),
    before_id: int = Query(default=0, ge=0),
    group_id: int = Query(default=0),
    contact_id: int = Query(default=0),
):
    """Return recent messages, optionally filtered by group/contact and before_id cursor.

    With neither group_id nor contact_id this serves the Live Feed: only real
    incoming group messages (no Bot/System senders, no deleted groups) are
    returned, including duplicates from multiple local profiles.
    """
    sql = """
        SELECT m.*, g.name as group_name, c.display_name as contact_name
        FROM messages m
        LEFT JOIN groups g ON m.group_id = g.group_id
        LEFT JOIN contacts c ON m.contact_id = c.contact_id
        WHERE 1=1
    """
    params = []
    if before_id > 0:
        sql += " AND m.id < ?"
        params.append(before_id)
    if group_id > 0:
        sql += " AND m.group_id = ?"
        params.append(group_id)
    if contact_id > 0:
        sql += " AND m.contact_id = ?"
        params.append(contact_id)

    # Main live feed intentionally shows real incoming group messages, including duplicate local accounts.
    # This makes duplicate-join problems visible instead of hiding them.
    if group_id == 0 and contact_id == 0:
        sql += " AND m.group_id IS NOT NULL AND m.sender NOT IN ('Bot', 'System', 'SafeIntent', 'SafeInternet') AND COALESCE(g.status,'') != 'deleted'"

    sql += " ORDER BY m.timestamp DESC, m.id DESC LIMIT ?"  # NOTE: timestamp instead of id (the catchup worker inserts with non-sequential ids)
    params.append(limit)

    with _db() as conn:
        rows = conn.execute(sql, params).fetchall()
    return [dict(r) for r in rows]


# ── API: Live link feed (origin + status of each received link) ──
@app.get("/api/link_feed")
async def get_link_feed(limit: int = Query(default=50, ge=1, le=200)):
    """Recent submitted links with their processing outcome and origin.

    Drives the right-pane live feed when no group is selected. Derives a
    human-readable origin from ``submitted_by`` and a coarse outcome from
    status/error text, then keeps only the newest row per link URL.
    """
    conn = _connect()
    try:
        return _build_link_feed(conn, limit)
    finally:
        conn.close()


def _build_link_feed(conn, limit: int):
    rows = conn.execute(
        """
        SELECT s.id, s.link, s.status, s.submitted_at, s.submitted_by,
               COALESCE(s.last_error,'') AS last_error,
               s.group_id,
               g.name AS group_name,
               g.status AS group_status
        FROM submitted_links s
        LEFT JOIN groups g ON g.group_id = s.group_id
        ORDER BY s.id DESC
        LIMIT ?
        """,
        (limit,),
    ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        sb = d.get("submitted_by") or ""
        origin_type = "unknown"
        origin_label = sb or "unknown"
        if sb.startswith("contact:"):
            origin_type = "dm"
            try:
                cid = int(sb.split(":")[1])
                c = conn.execute(
                    "SELECT display_name FROM contacts WHERE contact_id=?", (cid,)
                ).fetchone()
                origin_label = (
                    f"DM from {c['display_name']}"
                    if c and c["display_name"]
                    else f"DM from contact #{cid}"
                )
            except Exception:
                origin_label = "DM"
        elif sb.startswith(("group:", "bio_scan:", "desc_scan:", "desc_update_scan:")):
            origin_type = "group"
            try:
                gid = int(sb.split(":")[1])
                g = conn.execute(
                    "SELECT name FROM groups WHERE group_id=?", (gid,)
                ).fetchone()
                tag = (
                    "group"
                    if sb.startswith("group:")
                    else ("bio" if "bio" in sb else "description")
                )
                origin_label = (
                    f"From {tag} in {g['name']}"
                    if g and g["name"]
                    else f"From {tag} in group #{gid}"
                )
            except Exception:
                origin_label = "From group"
        elif sb.startswith(("member_bio:", "member_update:")):
            origin_type = "group"
            try:
                gid = int(sb.split(":")[1])
                g = conn.execute(
                    "SELECT name FROM groups WHERE group_id=?", (gid,)
                ).fetchone()
                origin_label = (
                    f"From member bio in {g['name']}"
                    if g and g["name"]
                    else f"From member bio in group #{gid}"
                )
            except Exception:
                origin_label = "From member bio"
        elif sb == "directory_listing":
            origin_type = "directory"
            origin_label = "SimpleX directory listing"
        elif sb.startswith("scrape_contact:"):
            origin_type = "scrape"
            origin_label = "External crawler bot"
        elif sb.startswith("manual"):
            origin_type = "manual"
            origin_label = "Manual rejoin"
        elif sb in ("web_ui", "webui"):
            origin_type = "manual"
            origin_label = "Submitted via Web UI"

        st = d.get("status") or ""
        gname = d.get("group_name")
        err = (d.get("last_error") or "").lower()
        outcome = "queued"
        outcome_label = "Queued"
        if st == "connected" and gname:
            if "duplicate_auto_left" in err:
                outcome = "joined_duplicate_left"
                outcome_label = "Already in group — link added as alias"
            else:
                outcome = "joined_new"
                outcome_label = "Joined new group"
        elif st == "connected":
            outcome = "joined"
            outcome_label = "Joined"
        elif st in ("requested", "connecting"):
            outcome = "connecting"
            outcome_label = "Connecting…"
        elif st in ("pending", "processing"):
            outcome = "queued"
            outcome_label = "Queued"
        elif st == "failed":
            if "auth" in err or "invalidconnreq" in err or "bad invitation" in err:
                outcome = "failed_invalid"
                outcome_label = "Failed: invalid or expired link"
            elif "blocked" in err:
                outcome = "failed_blocked"
                outcome_label = "Failed: blocked by group admins"
            elif "duplicate_auto_left" in err:
                outcome = "joined_duplicate_left"
                outcome_label = "Already in group — link added as alias"
            else:
                outcome = "failed"
                outcome_label = "Failed"
        elif st == "error":
            outcome = "error"
            outcome_label = "Error"

        d["origin_type"] = origin_type
        d["origin_label"] = origin_label
        d["outcome"] = outcome
        d["outcome_label"] = outcome_label
        out.append(d)

    # Deduplicate: same link URL → keep only the most recent entry (highest id)
    seen_links: dict[str, int] = {}  # link → index in out
    deduped = []
    for item in out:
        lnk = item.get("link") or ""
        if lnk and lnk in seen_links:
            # Keep newer entry (current item has higher id since we ORDER BY id DESC)
            # Already inserted the newer one first, so skip this older duplicate
            continue
        if lnk:
            seen_links[lnk] = 1
        deduped.append(item)

    return deduped


# ── API: Get duplicate profiles for a group (multiple bot profiles) ──
@app.get("/api/groups/{gid}/duplicates")
async def get_group_duplicates(gid: int):
    """Return all duplicate group entries (multiple bot profiles in same group).

    Resolves the canonical group id one hop and lists canonical plus live
    duplicates, flagging non-canonical active rows with ``will_leave``.
    """
    conn = _connect()
    try:
        canonical = gid
        row = conn.execute(
            "SELECT duplicate_of_group_id FROM groups WHERE group_id=?", (gid,)
        ).fetchone()
        if row and row["duplicate_of_group_id"]:
            canonical = row["duplicate_of_group_id"]
        rows = conn.execute(
            """
            SELECT group_id, name, status, membership_status, COALESCE(member_role,'') as member_role,
                   COALESCE(bot_display_name,'') as bot_display_name,
                   discovered_at, group_link_id, link
            FROM groups
            WHERE (group_id = ? OR duplicate_of_group_id = ?)
              AND status NOT IN ('deleted','deleted_by_creator')
            ORDER BY CASE WHEN duplicate_of_group_id IS NULL THEN 0 ELSE 1 END,
                     discovered_at ASC
        """,
            (canonical, canonical),
        ).fetchall()
        profiles = []
        for r in rows:
            profiles.append(
                {
                    "group_id": r["group_id"],
                    "is_canonical": r["group_id"] == canonical,
                    "name": r["name"],
                    "status": r["status"],
                    "membership_status": r["membership_status"] or "",
                    "member_role": r["member_role"] or "",
                    "bot_display_name": r["bot_display_name"] or "",
                    "discovered_at": r["discovered_at"],
                    "link": r["link"] or "",
                    "group_link_id": r["group_link_id"] or "",
                    "will_leave": r["group_id"] != canonical
                    and r["status"]
                    not in ("left", "leaving", "deleted", "deleted_by_creator"),
                }
            )
        return profiles
    finally:
        conn.close()


# ── API: version (hash signature) of a group's state — efficient live updates ──
@app.get("/api/group/{gid}/v")
async def get_group_version(gid: int):
    """Lightweight state signature for the Group Info live-update panel.

    Hashes cluster rows (status/membership/profile/role/link status), message
    count + max id and alias link count with MD5 (change detection only, not
    authentication). The frontend polls it every 6s and re-fetches the full
    payload only when the signature changes.
    """
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT duplicate_of_group_id FROM groups WHERE group_id=?", (gid,)
        ).fetchone()
        canonical = (row["duplicate_of_group_id"] or gid) if row else gid
        rows = conn.execute(
            """
            SELECT g.group_id, g.status, COALESCE(g.membership_status,'') AS ms,
                   COALESCE(g.bot_display_name,'') AS bdn, COALESCE(g.member_count,0) AS mc,
                   COALESCE(g.member_role,'') AS mr, COALESCE(g.last_updated,'') AS lu,
                   (SELECT COALESCE(sl.status,'') FROM submitted_links sl
                     WHERE sl.group_id = g.group_id ORDER BY sl.id DESC LIMIT 1) AS ls,
                   COALESCE(g.banned,0) AS bn, COALESCE(g.hidden,0) AS hd
            FROM groups g
            WHERE g.group_id = ? OR g.duplicate_of_group_id = ?
            ORDER BY g.group_id
        """,
            (canonical, canonical),
        ).fetchall()
        parts = [
            "{}:{}:{}:{}:{}:{}:{}:{}:{}:{}".format(
                r["group_id"],
                r["status"],
                r["ms"],
                r["bdn"],
                r["mc"],
                r["mr"],
                r["lu"],
                r["ls"],
                r["bn"],
                r["hd"],
            )
            for r in rows
        ]
        msg = conn.execute(
            "SELECT COUNT(*) AS n, COALESCE(MAX(id),0) AS mx FROM messages"
            " WHERE group_id IN (SELECT group_id FROM groups WHERE group_id=? OR duplicate_of_group_id=?)",
            (canonical, canonical),
        ).fetchone()
        lnk = conn.execute(
            "SELECT COUNT(*) AS n FROM group_alias_links WHERE canonical_group_id=? OR group_id=?",
            (canonical, canonical),
        ).fetchone()
        raw = (
            "|".join(parts)
            + "|m{}:{}".format(msg["n"], msg["mx"])
            + "|l{}".format(lnk["n"])
        )
        import hashlib as _hl

        return {
            "v": _hl.md5(raw.encode("utf-8", "replace")).hexdigest()[:16],
            "gid": canonical,
        }
    finally:
        conn.close()


# ── API: Reset client-side unread notification state ──
@app.post("/api/notifications/reset")
async def reset_notifications():
    """Return current max message id for every group and contact.
    The client uses this to seed last_seen_msg_id_* in localStorage,
    effectively marking everything as read."""
    with _db() as conn:
        g_rows = conn.execute(
            """SELECT g.group_id, COALESCE((SELECT MAX(m.id) FROM messages m WHERE m.group_id=g.group_id),0) AS max_id
               FROM groups g WHERE g.status NOT IN ('deleted','deleted_by_creator') AND g.duplicate_of_group_id IS NULL"""
        ).fetchall()
        c_rows = conn.execute(
            """SELECT c.contact_id, COALESCE((SELECT MAX(m.id) FROM messages m WHERE m.contact_id=c.contact_id),0) AS max_id
               FROM contacts c WHERE COALESCE(c.hidden,0)=0"""
        ).fetchall()
    return {
        "groups": [dict(r) for r in g_rows],
        "contacts": [dict(r) for r in c_rows],
    }


# ── API: Contacts ─────────────────────────────────────────────────


@app.get("/api/captcha/pending")
async def list_pending_captcha():
    """List groups with pending captchas, including image paths."""
    with _db() as conn:
        rows = conn.execute("""
            SELECT cp.id, cp.group_id, cp.image_path, cp.text_hint, cp.status, cp.created_at,
                   g.name as group_name
            FROM captcha_pending cp
            LEFT JOIN groups g ON g.group_id = cp.group_id
            WHERE cp.status = 'pending'
            ORDER BY cp.created_at DESC
        """).fetchall()
    return [dict(r) for r in rows]


@app.get("/api/groups/{gid}/captcha")
async def get_group_captcha(gid: int):
    """Get latest pending captcha for a group, with image data URL (inline base64).
    Returns: {captcha_id, group_id, image_data_url, created_at} or {pending: false}."""
    with _db() as conn:
        row = conn.execute(
            """
            SELECT id, group_id, image_path, created_at
            FROM captcha_pending
            WHERE group_id=? AND status='pending'
            ORDER BY id DESC LIMIT 1
        """,
            (gid,),
        ).fetchone()
    if not row:
        return {"pending": False}
    # Read image file and convert to data URL
    host_path = _resolve_captcha_path(row["image_path"])
    if not host_path or not host_path.is_file():
        return {"pending": False, "error": "image file missing"}
    try:
        if host_path.stat().st_size > 5 * 1024 * 1024:
            return {"pending": False, "error": "image too large"}
        img_bytes = host_path.read_bytes()
    except OSError:
        return {"pending": False, "error": "image unreadable"}
    import base64

    img_b64 = base64.b64encode(img_bytes).decode()
    return {
        "pending": True,
        "captcha_id": row["id"],
        "group_id": row["group_id"],
        "image_data_url": f"data:image/png;base64,{img_b64}",
        "created_at": row["created_at"],
    }


@app.get("/api/captcha/{captcha_id}/image")
async def get_captcha_image(captcha_id: int):
    """Serve the captcha image."""
    with _db() as conn:
        row = conn.execute(
            "SELECT image_path FROM captcha_pending WHERE id=?", (captcha_id,)
        ).fetchone()
    if not row:
        raise HTTPException(404, "captcha not found")
    host_path = _resolve_captcha_path(row["image_path"])
    if not host_path or not host_path.is_file():
        raise HTTPException(404, "image file not found")
    from fastapi.responses import FileResponse

    return FileResponse(str(host_path), media_type="image/png")


@app.post("/api/captcha/{captcha_id}/solve")
async def solve_captcha(captcha_id: int, req: Request):
    """Mark captcha as solved and queue the answer to be sent to the group's support chat.

    Validates a non-empty answer (max 1000 chars, NUL stripped), writes a JSON
    flag file under ``<data dir>/captcha_answers`` for the bot-side worker and
    stores the answer in ``captcha_pending.text_hint`` with status ``solved``.
    """
    try:
        body = await req.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        body = {}
    answer = str(body.get("answer") or "").strip().replace("\x00", "")
    if not answer:
        return JSONResponse(status_code=400, content={"error": "answer required"})
    if len(answer) > 1000:
        return JSONResponse(
            status_code=400, content={"error": "answer too long (max 1000 chars)"}
        )
    import json as _json
    import os as _os

    def _write_flag(flag_dir: str, flag_path: str, payload: str) -> None:
        _os.makedirs(flag_dir, exist_ok=True)
        tmp_path = f"{flag_path}.{_os.urandom(4).hex()}.tmp"
        fd = _os.open(tmp_path, _os.O_WRONLY | _os.O_CREAT | _os.O_EXCL, 0o600)
        with _os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
        _os.replace(tmp_path, flag_path)

    with _db() as conn:
        row = conn.execute(
            "SELECT group_id FROM captcha_pending WHERE id=?", (captcha_id,)
        ).fetchone()
        if not row:
            raise HTTPException(404, "captcha not found")
        group_id = int(row["group_id"])
        flag_dir = _os.path.join(os.path.dirname(DB_PATH), "captcha_answers")
        flag_path = _os.path.join(flag_dir, f"captcha_answer_{group_id}")
        payload = _json.dumps(
            {"group_id": group_id, "answer": answer, "captcha_id": captcha_id}
        )
        await asyncio.to_thread(_write_flag, flag_dir, flag_path, payload)
        conn.execute(
            "UPDATE captcha_pending SET status='solved', text_hint=? WHERE id=?",
            (answer, captcha_id),
        )
        conn.commit()
    return {"ok": True, "message": f"Answer queued for group {group_id}"}


@app.post("/api/captcha/{captcha_id}/skip")
async def skip_captcha(captcha_id: int):
    """Mark captcha as skipped (user can't solve it)."""
    with _db() as conn:
        conn.execute(
            "UPDATE captcha_pending SET status='skipped' WHERE id=?", (captcha_id,)
        )
        conn.commit()
    return {"ok": True}


@app.get("/api/contacts")
async def get_contacts(
    last_seen: str | None = None,
    limit: int = Query(default=500, ge=1, le=2000),
):
    """List visible contacts with last message, link count and unread counts.

    ``last_seen`` is an optional JSON map of contact id -> message id supplied
    by the browser (localStorage baseline). Server-side ``read_state`` wins
    when present; the baseline is only a fallback for contacts never opened and
    synced, keeping unread badges consistent with chat highlighting.
    """
    last_seen_map = {}
    if last_seen and len(last_seen) <= 65536:
        try:
            import json as _json_contacts

            parsed = _json_contacts.loads(last_seen)
            if isinstance(parsed, dict):
                # Bound accepted baseline entries; malformed/oversized maps are
                # ignored instead of triggering many per-contact queries.
                last_seen_map = dict(list(parsed.items())[:500])
        except Exception:
            pass

    with _db() as conn:
        rows = conn.execute(
            """
            SELECT
                c.contact_id, c.display_name, c.full_name, c.description,
                c.connected_at, c.hidden, c.accept_rank, c.rank_name,
                COALESCE(c.ignored,0) AS ignored,
                COALESCE(c.image_file,'') AS image_file,
                COALESCE(c.rate_limit_exempt,0) AS rate_limit_exempt,
                COALESCE(c.closed_at,'') AS closed_at,
                lm.text as last_msg,
                lm.id as last_msg_id,
                COALESCE(lum.last_user_msg_id, 0) as last_user_msg_id,
                lm.timestamp as last_msg_at
            FROM contacts c
            LEFT JOIN (
                SELECT contact_id, MAX(id) as max_id FROM messages GROUP BY contact_id
            ) lm_max ON lm_max.contact_id = c.contact_id
            LEFT JOIN messages lm ON lm.id = lm_max.max_id
            LEFT JOIN (
                SELECT contact_id, MAX(id) as last_user_msg_id FROM messages WHERE sender != 'Bot' GROUP BY contact_id
            ) lum ON lum.contact_id = c.contact_id
            WHERE c.hidden = 0
            ORDER BY
                CASE WHEN lm.timestamp IS NOT NULL THEN 0 ELSE 1 END,
                lm.timestamp DESC,
                c.connected_at DESC
            LIMIT ?
        """,
            (limit,),
        ).fetchall()

        # Per-submitter counts are parsed in Python so no backend-specific
        # string-to-integer CAST is needed (and prefixes cannot be swallowed
        # in the wrong order).
        link_counts: dict[int, int] = {}
        for lr in conn.execute(
            "SELECT submitted_by, COUNT(*) AS cnt FROM submitted_links "
            "WHERE submitted_by LIKE 'contact:%' OR submitted_by LIKE 'scrape_contact:%' "
            "GROUP BY submitted_by"
        ).fetchall():
            sb = str(lr["submitted_by"] or "")
            for prefix in ("scrape_contact:", "contact:"):
                if sb.startswith(prefix):
                    try:
                        cid = int(sb[len(prefix) :])
                    except ValueError:
                        break
                    link_counts[cid] = link_counts.get(cid, 0) + int(lr["cnt"] or 0)
                    break

        unread_rows = conn.execute("""
            SELECT m.contact_id, COUNT(*) AS cnt
            FROM messages m
            JOIN read_state rs
              ON rs.chat_type = 'contact' AND rs.chat_id = m.contact_id
            WHERE m.sender != 'Bot'
              AND m.contact_id IS NOT NULL
              AND m.id > COALESCE(rs.last_seen_msg_id, 0)
            GROUP BY m.contact_id
        """).fetchall()
        unread_map = {int(r["contact_id"]): int(r["cnt"]) for r in unread_rows}
        if last_seen_map:
            try:
                rs_map = {
                    int(r["chat_id"]): int(r["last_seen_msg_id"] or 0)
                    for r in conn.execute(
                        "SELECT chat_id, last_seen_msg_id FROM read_state WHERE chat_type='contact'"
                    ).fetchall()
                }
            except Exception:
                rs_map = {}
            baselines: dict[int, int] = {}
            for _k, _v in last_seen_map.items():
                try:
                    _cid = int(_k)
                    _baseline = max(0, int(_v or 0))
                except (TypeError, ValueError):
                    continue
                if _cid not in rs_map:
                    baselines[_cid] = _baseline
            if baselines:
                try:
                    items = list(baselines.items())
                    for start in range(0, len(items), 200):
                        chunk = items[start : start + 200]
                        values_sql = ",".join(
                            "(CAST(? AS INTEGER), CAST(? AS INTEGER))" for _ in chunk
                        )
                        params: list[int] = []
                        for cid, baseline in chunk:
                            params.extend([int(cid), int(baseline)])
                        for mr in conn.execute(
                            "WITH baselines(contact_id, min_id) AS (VALUES "
                            + values_sql
                            + ") "
                            "SELECT m.contact_id, COUNT(*) AS cnt "
                            "FROM messages m JOIN baselines b "
                            "ON m.contact_id = b.contact_id "
                            "WHERE m.sender != 'Bot' AND m.id > b.min_id "
                            "GROUP BY m.contact_id",
                            tuple(params),
                        ).fetchall():
                            unread_map[int(mr["contact_id"])] = int(mr["cnt"] or 0)
                except Exception:
                    pass
        contacts = []
        for r in rows:
            d = dict(r)
            cid = int(d["contact_id"])
            d["links_count"] = link_counts.get(cid, 0)
            d["unread_count"] = unread_map.get(cid, 0)
            contacts.append(d)
    return contacts


# ── API: Avatar ───────────────────────────────────────────────────
import os as _os_avatar

from fastapi.responses import FileResponse
from fastapi.responses import Response as _Resp

AVATAR_DIR = _os_avatar.getenv("AVATAR_DIR", str(Path(DB_PATH).parent / "avatars"))

# In-process bounded cache of "image filename -> truncated SHA-256 of bytes".
# Computed lazily when a row has image_file but no image_hash. Regenerated
# avatars are not re-hashed until restart; the cache is capped so arbitrary
# filenames cannot grow memory without bound.
from collections import OrderedDict as _OrderedDict

_OSINT_HASH_CACHE: _OrderedDict[str, str] = _OrderedDict()
_OSINT_HASH_CACHE_MAX = 1024
_AVATAR_MAX_BYTES = 2_000_000


def _hash_avatar_file(image_file: str) -> str:
    """Return the first 32 hex chars of SHA-256(avatar file bytes), or '' on error."""
    if not image_file:
        return ""
    cached = _OSINT_HASH_CACHE.get(image_file)
    if cached is not None:
        _OSINT_HASH_CACHE.move_to_end(image_file)
        return cached
    try:
        import hashlib

        safe_path = _safe_avatar_path(image_file)
        if safe_path is None or safe_path.stat().st_size > _AVATAR_MAX_BYTES:
            digest = ""
        else:
            with safe_path.open("rb") as fh:
                digest = hashlib.sha256(fh.read(_AVATAR_MAX_BYTES)).hexdigest()[:32]
    except Exception:
        digest = ""
    _OSINT_HASH_CACHE[image_file] = digest
    try:
        while len(_OSINT_HASH_CACHE) > _OSINT_HASH_CACHE_MAX:
            _OSINT_HASH_CACHE.popitem(last=False)
    except Exception:
        pass
    return digest


@app.api_route("/api/avatar/contact/{contact_id}", methods=["GET", "HEAD"])
async def get_contact_avatar(contact_id: int, request: Request):
    """Serve a contact's profile picture with ETag/HEAD support.

    Returns 204 when missing, 304 on matching If-None-Match, and refuses
    image filenames containing path separators or ``..``.
    """
    with _db() as conn:
        row = conn.execute(
            "SELECT COALESCE(image_file,'') AS image_file FROM contacts WHERE contact_id=?",
            (int(contact_id),),
        ).fetchone()
    if not row or not row["image_file"]:
        return _Resp(status_code=204)
    fname = row["image_file"]
    safe_path = _safe_avatar_path(fname)
    if safe_path is None:
        return _Resp(status_code=204)
    path = str(safe_path)
    low = fname.lower()
    media_type = "image/jpeg"
    if low.endswith(".png"):
        media_type = "image/png"
    elif low.endswith(".gif"):
        media_type = "image/gif"
    elif low.endswith(".webp"):
        media_type = "image/webp"
    try:
        st = _os_avatar.stat(path)
        etag = '"' + fname + "-" + str(st.st_size) + "-" + str(int(st.st_mtime)) + '"'
    except Exception:
        etag = '"' + fname + '"'
    inm = request.headers.get("if-none-match")
    if inm == etag:
        return _Resp(
            status_code=304, headers={"ETag": etag, "Cache-Control": "no-cache"}
        )
    hdrs = {"ETag": etag, "Cache-Control": "no-cache", "Vary": "Accept"}
    if request.method == "HEAD":
        return _Resp(status_code=200, media_type=media_type, headers=hdrs)
    return FileResponse(path, media_type=media_type, headers=hdrs)


@app.api_route("/api/avatar/group/{group_id}", methods=["GET", "HEAD"])
async def get_group_avatar(group_id: int, request: Request):
    """Serve a group's profile picture with ETag/HEAD support; 204 if absent."""
    with _db() as conn:
        row = conn.execute(
            "SELECT COALESCE(image_file,'') AS image_file FROM groups WHERE group_id=?",
            (group_id,),
        ).fetchone()
    if not row or not row["image_file"]:
        return Response(status_code=204)
    fname = row["image_file"]
    safe_path = _safe_avatar_path(fname)
    if safe_path is None:
        return Response(status_code=204)
    path = str(safe_path)
    low = fname.lower()
    media_type = "image/jpeg"
    if low.endswith(".png"):
        media_type = "image/png"
    elif low.endswith(".gif"):
        media_type = "image/gif"
    elif low.endswith(".webp"):
        media_type = "image/webp"
    try:
        st = _os_avatar.stat(path)
        etag = '"' + fname + "-" + str(st.st_size) + "-" + str(int(st.st_mtime)) + '"'
    except Exception:
        etag = '"' + fname + '"'
    inm = request.headers.get("if-none-match")
    if inm == etag:
        return Response(
            status_code=304, headers={"ETag": etag, "Cache-Control": "no-cache"}
        )
    hdrs = {"ETag": etag, "Cache-Control": "no-cache", "Vary": "Accept"}
    if request.method == "HEAD":
        return Response(status_code=200, media_type=media_type, headers=hdrs)
    return FileResponse(path, media_type=media_type, headers=hdrs)


@app.get("/api/avatar/member-file/{filename}")
async def get_member_avatar_by_file(filename: str):
    """Serve a member avatar directly by filename (e.g. member_abc123.jpg).

    Gated by ``_osint_enabled()`` (404 when disabled); only basenames starting
    with ``member_`` are accepted.
    """
    if not _osint_enabled():
        return Response(status_code=404)
    fname = os.path.basename((filename or "").strip())
    if not fname or "/" in fname or ".." in fname or "\\" in fname:
        return Response(status_code=400)
    if not fname.startswith("member_"):
        return Response(status_code=400)
    safe_path = _safe_avatar_path(fname)
    if safe_path is None:
        return Response(status_code=204)
    full_path = str(safe_path)
    ext = (fname.rsplit(".", 1)[-1] or "jpg").lower()
    mime = {
        "jpg": "image/jpeg",
        "jpeg": "image/jpeg",
        "png": "image/png",
        "webp": "image/webp",
        "gif": "image/gif",
    }.get(ext, "image/jpeg")
    return FileResponse(full_path, media_type=mime)


@app.get("/api/avatar/member/{member_id:path}")
async def get_member_avatar(member_id: str):
    """Serve the cached member profile picture (if any).

    ``member_id`` is the raw SimpleX member identifier (base64, may end in
    ``==`` and is therefore captured as a path). Gated by OSINT opt-in and
    restricted to a basename inside ``AVATAR_DIR``.
    """
    if not _osint_enabled():
        return Response(status_code=404)
    try:
        member_id = (member_id or "").strip()
        if not member_id:
            return JSONResponse(status_code=400, content={"error": "missing member_id"})
        with _db() as conn:
            row = conn.execute(
                "SELECT image_file FROM member_presence WHERE member_id=? "
                "AND COALESCE(image_file,'') != '' "
                "ORDER BY datetime(last_seen) DESC LIMIT 1",
                (member_id,),
            ).fetchone()
        if not row or not row["image_file"]:
            return Response(status_code=204)
        fname = os.path.basename(row["image_file"])
        safe_path = _safe_avatar_path(fname)
        if safe_path is None:
            return Response(status_code=204)
        full_path = str(safe_path)
        ext = (fname.rsplit(".", 1)[-1] or "jpg").lower()
        mime = {
            "jpg": "image/jpeg",
            "jpeg": "image/jpeg",
            "png": "image/png",
            "webp": "image/webp",
            "gif": "image/gif",
            "bmp": "image/bmp",
        }.get(ext, "image/jpeg")
        return FileResponse(full_path, media_type=mime)
    except Exception:
        log.exception("member avatar lookup failed")
        return JSONResponse(status_code=500, content={"error": "avatar unavailable"})


@app.delete("/api/contact/{contact_id}")
async def hide_contact(contact_id: int):
    """Soft-hide a contact (``hidden=1``); messages and contact row are retained."""
    with _db() as conn:
        conn.execute(
            "UPDATE contacts SET hidden = 1 WHERE contact_id = ?", (contact_id,)
        )
        conn.commit()
    return {"status": "ok"}


OSINT_DB_PATH = os.getenv(
    "OSINT_DB_PATH", str(Path(DB_PATH).parent / "osint_roster.db")
)


# ─────────────────────────────────────────────────────────────────────────────
# DM Maintenance Mode (silent): when enabled, ALL user DMs get ONLY the
# maintenance message instead of normal bot responses. Use this when the bot
# is broken / under repair but we want to keep it online so user messages are
# acknowledged. The maintenance message text is stored in a separate file so
# it can be edited from the WebUI without restarting the bot.
# ─────────────────────────────────────────────────────────────────────────────
DM_MAINTENANCE_MODE_FILE = os.getenv(
    "DM_MAINTENANCE_MODE_FILE",
    str(Path(DB_PATH).parent / "dm_maintenance_mode.enabled"),
)
DM_MAINTENANCE_MESSAGE_FILE = os.getenv(
    "DM_MAINTENANCE_MESSAGE_FILE",
    str(Path(DB_PATH).parent / "dm_maintenance_message.txt"),
)
DEFAULT_DM_MAINTENANCE_MESSAGE = (
    "🔧 crawlerbot is currently under repair.\n\n"
    "I can't process your request right now, but I'm still online so you know I'm not gone.\n"
    "Please come back later — the bot will be back to normal as soon as the fix is deployed."
)


def _resolve_captcha_path(img_path: str) -> Path | None:
    """Resolve a stored captcha path strictly inside the bot data directory."""
    raw = str(img_path or "")
    raw = raw.removeprefix("/app/data/")
    base = Path(DB_PATH).parent.resolve()
    try:
        candidate = (base / raw).resolve()
    except OSError:
        return None
    if not candidate.is_relative_to(base) or candidate == base:
        return None
    if candidate.suffix.lower() not in (".png", ".jpg", ".jpeg", ".gif", ".webp"):
        return None
    return candidate


def _dm_maintenance_mode_on() -> bool:
    """Read the maintenance flag file; missing/unreadable means disabled."""
    try:
        flag = Path(DM_MAINTENANCE_MODE_FILE)
        if not flag.exists():
            return False
        value = flag.read_text(encoding="utf-8", errors="ignore").strip().lower()
        return value in ("", "1", "true", "on", "yes", "enabled")
    except Exception:
        return False


def _read_dm_maintenance_message() -> str:
    """Return the custom maintenance message file contents, or the built-in default."""
    try:
        msg_file = Path(DM_MAINTENANCE_MESSAGE_FILE)
        if msg_file.exists():
            text = msg_file.read_text(encoding="utf-8", errors="ignore").strip()
            if text:
                return text
    except Exception:
        pass
    return DEFAULT_DM_MAINTENANCE_MESSAGE


@app.get("/api/dm-maintenance")
async def get_dm_maintenance_mode():
    """Return whether DM maintenance mode is active, and the current message."""
    return {
        "enabled": _dm_maintenance_mode_on(),
        "message": _read_dm_maintenance_message(),
    }


@app.post("/api/dm-maintenance")
async def set_dm_maintenance_mode(request: Request):
    """Set DM maintenance mode state and/or message.

    Accepts a JSON body: {"enabled": bool, "message": str}
    - enabled: if True creates the flag file (enables maintenance mode);
      if False removes it (restores normal bot behavior).
    - message: optional custom message (max 2000 chars). If omitted/empty,
      the existing message file is preserved or the default is used.

    Both fields are optional; you can change just the message without toggling,
    or just toggle without changing the message.
    """
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        body = {}
    enabled_field = body.get("enabled")
    message_field = body.get("message")
    if enabled_field is not None and not isinstance(enabled_field, bool):
        return JSONResponse(
            status_code=400,
            content={"status": "error", "message": "enabled must be a boolean"},
        )
    if message_field is not None and not isinstance(message_field, str):
        return JSONResponse(
            status_code=400,
            content={"status": "error", "message": "message must be a string"},
        )

    # Update message if provided (and non-empty)
    if message_field is not None and message_field.strip():
        if len(message_field) > 2000:
            return JSONResponse(
                status_code=400,
                content={
                    "status": "error",
                    "message": "message too long (max 2000 chars)",
                },
            )
        try:
            msg_path = Path(DM_MAINTENANCE_MESSAGE_FILE)
            msg_path.parent.mkdir(parents=True, exist_ok=True)
            # Truncate to 2000 chars to match bot.py sanitize limit
            await asyncio.to_thread(
                msg_path.write_text,
                message_field.strip()[:2000],
                encoding="utf-8",
            )
        except Exception:
            log.exception("could not write DM maintenance message file")
            return {"status": "error", "message": "Could not write message file"}

    # Toggle enabled state if provided
    if enabled_field is not None:
        flag = Path(DM_MAINTENANCE_MODE_FILE)
        try:

            def _toggle_flag(enable: bool) -> None:
                if enable:
                    flag.parent.mkdir(parents=True, exist_ok=True)
                    flag.write_text("1", encoding="utf-8")
                elif flag.exists():
                    flag.unlink()

            await asyncio.to_thread(_toggle_flag, bool(enabled_field))
        except Exception:
            log.exception("could not toggle DM maintenance flag")
            return {"status": "error", "message": "Could not toggle flag"}

    return {
        "status": "ok",
        "enabled": _dm_maintenance_mode_on(),
        "message": _read_dm_maintenance_message(),
    }


# ── API: Contact chat history ─────────────────────────────────────
def _prepend_outbox_items(results: list, ref_prefix: str, ref_id: int, conn) -> list:
    """Prepend recent pending/failed outbox rows for a chat to a DESC result list.

    Each synthetic row has a negative id, ``outbox_status``/``outbox_error`` and
    ``chat_item_id=None``. The UI renders these as "waiting for client
    confirmation" or "NOT confirmed"; a Bot message is shown as sent only after
    the client confirms it with a real ``chat_item_id``. Only rows from the
    last 24 hours whose target_ref matches ``ref_prefix + ref_id`` are included.
    Requires an open database connection; errors are swallowed and the original
    results returned unchanged.
    """
    try:
        rows = conn.execute(
            """
            SELECT id, target_ref, text, status, COALESCE(last_error,'') AS last_error, created_at
            FROM outbox
            WHERE status IN ('pending','failed')
              AND datetime(created_at) > datetime('now','-24 hours')
              AND target_ref LIKE ?
            ORDER BY id DESC LIMIT 20
        """,
            (ref_prefix + str(ref_id) + "%",),
        ).fetchall()
    except Exception:
        return results
    out = []
    for r in rows:
        try:
            _m = re.match(r"^[@#](\d+)", (r["target_ref"] or "").split("(")[0])
            if not _m or int(_m.group(1)) != ref_id:
                continue
        except (TypeError, ValueError, KeyError, AttributeError):
            continue
        out.append(
            {
                "id": -int(r["id"]),
                "group_id": ref_id if ref_prefix == "#" else None,
                "contact_id": ref_id if ref_prefix == "@" else None,
                "sender": "Bot",
                "text": r["text"],
                "msg_type": "text",
                "file_path": None,
                "is_captcha": 0,
                "timestamp": r["created_at"],
                "chat_item_id": None,
                "deleted_from_cli": 0,
                "outbox_id": int(r["id"]),
                "outbox_status": r["status"],
                "outbox_error": r["last_error"] or "",
            }
        )
    return out + results


@app.get("/api/contact/{contact_id}/messages")
async def get_contact_messages(
    contact_id: int, limit: int = Query(default=1000, ge=1, le=5000)
):
    """Return a DM history newest-first with ``file_url`` and pending outbox rows."""
    with _db() as conn:
        rows = conn.execute(
            """
            SELECT * FROM messages
            WHERE contact_id = ?
            ORDER BY id DESC LIMIT ?
        """,
            (contact_id, limit),
        ).fetchall()
        results = []
        for r in rows:
            d = dict(r)
            if d.get("file_path"):
                d["file_url"] = f"/media/{os.path.basename(d['file_path'])}"
            results.append(d)
        # NOTE: pending/failed outbox rows for this chat.
        results = _prepend_outbox_items(results, "@", contact_id, conn)
    return results


@app.delete("/api/contact/{contact_id}/messages")
async def delete_contact_messages(contact_id: int):
    """Delete stored message history for one contact (not the contact or outbox)."""
    conn = _connect()
    try:
        conn.execute("DELETE FROM messages WHERE contact_id = ?", (contact_id,))
        conn.commit()
        return {"status": "ok"}
    finally:
        conn.close()


@app.get("/api/group/{group_id}/messages")
async def get_group_messages(
    group_id: int,
    limit: int = Query(default=1000, ge=1, le=5000),
    profile_id: int = Query(default=0),
):
    """Get messages for a group chat.

    MULTI-PROFILE: if profile_id > 0, return messages for THAT
    specific crawler profile (different groupId in the local CLI DB for the
    same logical SimpleX group). If profile_id=0 (default), use the canonical
    group_id passed in the URL. Negative group_id values are synthetic
    submitted-link rows and return a single system status message.
    """
    conn = _connect()
    if group_id < 0:
        sid = abs(group_id)
        row = conn.execute(
            "SELECT status, link, COALESCE(last_error,'') AS last_error FROM submitted_links WHERE id=?",
            (sid,),
        ).fetchone()
        conn.close()
        return [
            {
                "id": 0,
                "group_id": group_id,
                "sender": "System",
                "text": f"This link is not a real joined group yet. Status: {(row['status'] if row else 'unknown')}. Members and messages are N/A. {(row['last_error'] if row else '')}",
                "msg_type": "system",
                "timestamp": "",
            }
        ]
    # MULTI-PROFILE: use profile_id if specified, otherwise group_id
    target_gid = profile_id if profile_id else group_id
    # NOTE: pending_review / pending_approval groups are NOT hidden any more.
    try:
        rows = conn.execute(
            """
            SELECT * FROM messages
            WHERE group_id = ?
            ORDER BY id DESC LIMIT ?
        """,
            (target_gid, limit),
        ).fetchall()
        results = []
        for r in rows:
            d = dict(r)
            if d.get("file_path"):
                base = os.path.basename(d["file_path"])
                d["file_url"] = f"/media/{base}"
            results.append(d)
        # NOTE: pending/failed outbox rows for this chat
        # (target #gid or #gid(_support) while knocking).
        results = _prepend_outbox_items(results, "#", group_id, conn)
        return results
    finally:
        conn.close()


@app.get("/api/group/{group_id}/review-events")
async def get_group_review_events(group_id: int):
    """Return the 50 newest review/knocking events for a group."""
    with _db() as conn:
        rows = conn.execute(
            """
            SELECT * FROM group_review_events
            WHERE group_id=?
            ORDER BY id DESC LIMIT 50
        """,
            (group_id,),
        ).fetchall()
    return [dict(r) for r in rows]


def _is_channel_link(lnk: str) -> bool:
    """Return True for a /c# channel link (channels are supported communities)."""
    low = (lnk or "").lower()
    return "/c#" in low


@app.post("/api/rejoin-left")
async def rejoin_left_groups(limit: int = Query(default=2000, ge=1, le=5000)):
    """Force-rejoin every 'left' group (i.e. kicked or left earlier), trying
    the primary link first and every known backup (alias links + previously
    submitted links) newest-first. The link_worker of the bot processes them
    serially and falls through to the next backup automatically on failure.

    Default limit raised to 2000 so every left group can be retried: the
    bot rejoins and (with REVIEW_INTRO_AUTO=1) sends the knocking intro to
    admins it had previously missed. Group and channel links are both eligible;
    existing submitted_links rows in listed statuses are reset to pending via
    upsert.
    """
    conn = _connect()
    try:
        groups = conn.execute(
            """
            SELECT group_id, link, group_link_id
            FROM groups
            WHERE status='left' AND duplicate_of_group_id IS NULL
            ORDER BY last_updated ASC
            LIMIT ?
        """,
            (limit,),
        ).fetchall()
        total_groups = 0
        total_links_queued = 0
        for g in groups:
            gid = g["group_id"]
            primary_link = g["link"] or ""
            primary_glid = g["group_link_id"] or ""
            seen: set[str] = set()
            candidates: list[tuple[str, str]] = []

            def _push(lnk: str, glid: str, _seen=seen, _candidates=candidates) -> None:
                if not lnk:
                    return
                key = (lnk or "").strip()
                if not key or key in _seen:
                    return
                # Validate stored legacy links before queueing an official CLI
                # /connect command; invalid stored values are skipped.
                validated = _validate_group_link(key)
                if not validated:
                    return
                key = canonicalize_link_for_storage(validated)
                if not key or key in _seen:
                    return
                _seen.add(key)
                _candidates.append((key, glid or ""))

            _push(primary_link, primary_glid)
            for ar in conn.execute(
                """
                SELECT link, COALESCE(group_link_id,'') AS group_link_id
                FROM group_alias_links
                WHERE (canonical_group_id=? OR group_id=?) AND COALESCE(link,'') != ''
                ORDER BY COALESCE(discovered_at, datetime('now')) DESC, id DESC
            """,
                (gid, gid),
            ).fetchall():
                _push(ar["link"], ar["group_link_id"])
            for sr in conn.execute(
                """
                SELECT link, COALESCE(group_link_id,'') AS group_link_id
                FROM submitted_links
                WHERE group_id=? AND COALESCE(link,'') != ''
                ORDER BY id DESC
            """,
                (gid,),
            ).fetchall():
                _push(sr["link"], sr["group_link_id"])
            if not candidates:
                continue
            queued_here = 0
            for lnk, glid in candidates:
                cur = conn.execute(
                    """
                    INSERT INTO submitted_links (link, submitted_by, status, group_id, group_link_id)
                    VALUES (?, 'auto_rejoin_left', 'pending', ?, ?)
                    ON CONFLICT(link) DO UPDATE SET
                        status='pending',
                        submitted_by='auto_rejoin_left',
                        group_id=excluded.group_id,
                        group_link_id=COALESCE(NULLIF(excluded.group_link_id,''), submitted_links.group_link_id),
                        processing_started_at=NULL,
                        attempts=0,
                        last_error=''
                    WHERE submitted_links.status IN
                        ('pending','processing','requested','failed','error',
                         'paused_unique_rejoin_after_cleanup','paused_during_leave_cleanup',
                         'connected')
                """,
                    (lnk, gid, glid),
                )
                queued_here += cur.rowcount or 0
            if queued_here:
                total_groups += 1
                total_links_queued += queued_here
        conn.commit()
        return {
            "status": "queued",
            "groups_touched": total_groups,
            "links_queued": total_links_queued,
        }
    finally:
        conn.close()


@app.post("/api/resend-knock-intro-all")
async def resend_knock_intro_all():
    """Re-trigger the polite bot intro for every group still in
    pending_review / pending_approval whose intro was never sent (or whose
    intro queue command was lost). Useful as a catch-up right after
    REVIEW_INTRO_AUTO is enabled globally.

    Implementation: simply clears `intro_sent_at` for matching groups; the
    scraper's review event handler re-checks intro_sent_at when SimpleX sends
    the next periodic group event for them. Combined with a force-rejoin of
    `left` groups this surfaces the bot in every knocking chat where the
    admins are still waiting.
    """
    conn = _connect()
    try:
        cur = conn.execute("""
            UPDATE groups
            SET intro_sent_at=NULL
            WHERE status IN ('pending_review','pending_approval')
              AND (intro_sent_at IS NULL OR intro_sent_at='' OR intro_last_error IS NOT NULL)
        """)
        conn.commit()
        return {"status": "ok", "groups_reset": cur.rowcount or 0}
    finally:
        conn.close()


@app.delete("/api/group/{group_id}/messages")
async def delete_group_messages(group_id: int):
    """Delete stored message history for one group (not the group row)."""
    conn = _connect()
    try:
        conn.execute("DELETE FROM messages WHERE group_id = ?", (group_id,))
        conn.commit()
        return {"status": "ok"}
    finally:
        conn.close()


# ── API: Captchas ─────────────────────────────────────────────────
@app.get("/api/captchas")
async def get_captchas():
    # Fetch messages that are captchas or from chats that recently had a captcha
    # We'll just fetch the most recent messages from any contact/group that has sent a captcha in the last 24h
    with _db() as conn:
        rows = conn.execute("""
            SELECT m.*, c.display_name as contact_name, g.name as group_name
            FROM messages m
            LEFT JOIN contacts c ON m.contact_id = c.contact_id
            LEFT JOIN groups g ON m.group_id = g.group_id
            WHERE m.group_id IN (SELECT group_id FROM messages WHERE is_captcha = 1 AND timestamp > datetime('now', '-1 day'))
               OR m.contact_id IN (SELECT contact_id FROM messages WHERE is_captcha = 1 AND timestamp > datetime('now', '-1 day'))
               OR m.is_captcha = 1
            ORDER BY m.id DESC LIMIT 100
        """).fetchall()
    results = []
    for r in rows:
        d = dict(r)
        if d.get("file_path"):
            base = os.path.basename(d["file_path"])
            d["file_url"] = f"/media/{base}"
        results.append(d)
    return results


# ── API: Send reply (to contact via outbox) ───────────────────────
class ReplyMsg(BaseModel):
    """Outbox reply request: contact_id or group_id selects the chat target."""

    contact_id: int = Field(default=0, ge=0, le=2_147_483_647)
    group_id: int = Field(default=0, ge=0, le=2_147_483_647)
    text: str = Field(min_length=1, max_length=4096)

    @field_validator("text")
    @classmethod
    def no_null_bytes(cls, v):
        return v.replace("\x00", "")


def _group_target_ref(conn, group_id: int) -> str:
    """Build the correct outbox target_ref for a group.

    For pending_review / pending_approval (knocking) groups the bot is not a
    full member yet, so a plain `#<gid>` send fails with "not current member".
    Such messages must go into the bot's member-support chat scope. The pinned
    CLI sendRef syntax for the bot's own support chat is ``#<groupId>(_support)``
    without a member id.
    """
    try:
        row = conn.execute(
            "SELECT status, my_member_id FROM groups WHERE group_id=?",
            (group_id,),
        ).fetchone()
    except Exception:
        row = None
    if row and row["status"] in ("pending_review", "pending_approval"):
        # The bot (this account) is the pending member, so it sends into its
        # OWN support chat. Verified against CLI v6.5.1.1: the own-support scope
        # must NOT carry a member id — `#<gid>(_support:<gmId>)` returns
        # "not current member"; `#<gid>(_support)` works.
        return f"#{group_id}(_support)"
    return f"#{group_id}"


@app.post("/api/reply")
async def reply_message(req: ReplyMsg):
    """Queue a text reply in the outbox for the bot's outbox worker to send.

    ``contact_id`` takes precedence over ``group_id``. Group targets in
    pending_review/pending_approval use the support-chat scope built by
    ``_group_target_ref``. No CLI command is constructed from message text.
    """
    if not req.text.strip():
        raise HTTPException(status_code=400, detail="text must not be empty")
    if not (req.contact_id or req.group_id):
        raise HTTPException(status_code=400, detail="contact_id or group_id required")
    conn = _connect()
    try:
        if req.contact_id:
            target = f"@{req.contact_id}"
        else:
            target = _group_target_ref(conn, req.group_id)
        conn.execute(
            "INSERT INTO outbox (target_ref, text) VALUES (?, ?)", (target, req.text)
        )
        conn.commit()
        return {"status": "queued"}
    finally:
        conn.close()


# ── API: Submit link ──────────────────────────────────────────────
class SubmitLink(BaseModel):
    """Submitted text/value; validator extracts the first valid joinable SimpleX group link."""

    link: str = Field(min_length=10, max_length=4096)

    @field_validator("link")
    @classmethod
    def validate_link(cls, v):
        v = (v or "").strip().replace("\x00", "")
        links = _extract_simplex_links(v)
        if not links:
            raise ValueError(
                "Could not find a valid SimpleX group link in the provided text."
            )
        cleaned = _validate_group_link(links[0])
        if not cleaned:
            raise ValueError("Link is not a valid joinable SimpleX group link.")
        return canonicalize_link_for_storage(cleaned)


@app.post("/api/submit")
async def submit_link(req: SubmitLink):
    """Queue a validated SimpleX group link for the bot's link worker.

    Deduplicates exact links and matching /g# tokens; re-queues archived,
    paused, failed or error rows, reports already queued/connected links
    without duplicating them, and enforces the active-queue cap
    (``MAX_PENDING_LINKS``) with 429. New rows are recorded as submitted via
    ``web_ui`` and increment ``stats.total_submitted``.
    """
    conn = _connect()
    try:
        link = canonicalize_link_for_storage(req.link)
        row = conn.execute(
            "SELECT id, status, group_id, group_link_id, COALESCE(last_error,'') AS last_error FROM submitted_links WHERE link = ?",
            (link,),
        ).fetchone()
        # Same short /g# or /c# token with different ?h=/?c= is the same invite.
        _short_tok = None
        _short_prefix = ""
        for _prefix in ("/g#", "/c#"):
            if _prefix in link:
                _short_prefix = _prefix
                _short_tok = (
                    link.split(_prefix, 1)[1]
                    .split("?", 1)[0]
                    .split("&", 1)[0]
                    .strip()
                )
                break
        if not row and _short_tok and len(_short_tok) >= 20:
            s_tok = escape_sql_like(_short_tok)
            row = conn.execute(
                "SELECT id, status, group_id, group_link_id, COALESCE(last_error,'') AS last_error "
                "FROM submitted_links WHERE link LIKE ? ESCAPE '\\' OR link LIKE ? ESCAPE '\\' "
                "ORDER BY id DESC LIMIT 1",
                (
                    f"%{_short_prefix}{s_tok}",
                    f"%{_short_prefix}{s_tok}?%",
                ),
            ).fetchone()
        if row:
            existing_status = row["status"]
            if (existing_status or "").startswith("archived") or (
                existing_status or ""
            ).startswith("paused"):
                conn.execute(
                    "UPDATE submitted_links SET status='pending', processing_started_at=NULL, last_error='redeploy', attempts=0, group_id=NULL WHERE id=?",
                    (row["id"],),
                )
                conn.commit()
                return {
                    "status": "ok",
                    "new": False,
                    "reset": True,
                    "previous_status": existing_status,
                    "message": "Link re-queued for join.",
                }
            group_info = None
            g_status = None
            if row["group_id"]:
                g = conn.execute(
                    "SELECT group_id, name, status, member_count FROM groups WHERE group_id=?",
                    (row["group_id"],),
                ).fetchone()
                if g:
                    g_status = g["status"]
                    group_info = {
                        "group_id": g["group_id"],
                        "name": g["name"],
                        "status": g["status"],
                        "member_count": g["member_count"],
                    }
            _group_dead = (g_status or "").lower() in (
                "left",
                "removed",
                "deleted",
                "deleted_by_creator",
                "unknown",
                "rejected",
            )
            # Re-queue when group left/removed OR link failed: allow force rejoin from Deploy
            # Deploy requeue only failed/error. Known connected/left → already indexed (use Force rejoin).
            _requeue_statuses = ("failed", "error")
            if existing_status in _requeue_statuses:
                conn.execute(
                    """UPDATE submitted_links SET status='pending', processing_started_at=NULL,
                       last_error='web_ui_resubmit_requeue', attempts=0 WHERE id=?""",
                    (row["id"],),
                )
                conn.commit()
                return {
                    "status": "ok",
                    "new": False,
                    "reset": True,
                    "previous_status": existing_status,
                    "group": group_info,
                    "message": f"Link re-queued (was {existing_status}"
                    + (f", group was {g_status}" if g_status else "")
                    + ").",
                }
            if existing_status in ("pending", "processing"):
                conn.commit()
                return {
                    "status": "ok",
                    "new": False,
                    "reset": False,
                    "previous_status": existing_status,
                    "group": group_info,
                    "last_error": row["last_error"],
                    "message": "Link is already queued and waiting to be processed."
                    if existing_status == "pending"
                    else "Link is currently being processed.",
                }
            if existing_status in ("requested", "connecting") and not _group_dead:
                conn.commit()
                return {
                    "status": "ok",
                    "new": False,
                    "reset": False,
                    "previous_status": existing_status,
                    "group": group_info,
                    "last_error": row["last_error"],
                    "message": "Join already in progress; waiting for SimpleX/group confirmation.",
                }
            if existing_status == "connected" and not _group_dead:
                conn.commit()
                return {
                    "status": "ok",
                    "new": False,
                    "reset": False,
                    "previous_status": existing_status,
                    "group": group_info,
                    "last_error": row["last_error"],
                    "message": f"Link already associated with: {group_info['name'] if group_info else 'group'} (#{row['group_id']}).",
                }
            conn.commit()
            return {
                "status": "ok",
                "new": False,
                "reset": False,
                "previous_status": existing_status,
                "group": group_info,
                "last_error": row["last_error"],
                "message": f"Link already known with status: {existing_status}.",
            }
        active = conn.execute(
            "SELECT COUNT(*) FROM submitted_links WHERE status IN ('pending','processing','requested','connecting')"
        ).fetchone()[0]
        if active >= MAX_PENDING_LINKS:
            raise HTTPException(
                status_code=429, detail="Join queue is full; try again later."
            )
        glid = ""
        try:
            decoded = urllib.parse.unquote(link)
            m = re.search(
                r'groupLinkId["\']?\s*[:=]\s*["\']?([A-Za-z0-9_\-+=/]+)',
                decoded,
                re.IGNORECASE,
            )
            if m:
                glid = m.group(1)
        except Exception:
            pass
        try:
            managed_links.record_discovered_link(
                conn, link, source="web_ui", evidence="submitted_link"
            )
        except Exception as exc:
            log.debug("record_discovered_link skipped: %s", type(exc).__name__)
        cur = conn.execute(
            "INSERT INTO submitted_links (link, submitted_by, status, group_link_id) VALUES (?, ?, 'pending', ?)",
            (link, "web_ui", glid or None),
        )
        if cur.rowcount > 0:
            conn.execute(
                "UPDATE stats SET total_submitted = total_submitted + 1 WHERE id = 1"
            )
        conn.commit()
        return {
            "status": "ok",
            "new": True,
            "message": "New link queued for processing.",
        }
    finally:
        conn.close()


@app.post("/api/chat/send")
async def send_chat_message(req: dict):
    """Queue a generic chat message after manual validation of a restricted target ref.

    Accepts ``target`` of the form ``@<id>`` or ``#<id>`` (optionally
    ``(_support)``), max 80 chars, and ``text`` max 4096 chars (NUL bytes
    stripped). Plain group refs for knocking groups are rewritten to the
    support-chat scope before inserting into the outbox.
    """
    target = req.get("target")
    text = req.get("text")
    if (
        not isinstance(target, str)
        or not isinstance(text, str)
        or not target
        or not text
    ):
        raise HTTPException(status_code=400, detail="Missing or invalid target/text")
    if len(text) > 4096 or len(target) > 80:
        raise HTTPException(status_code=400, detail="Message or target too long")
    if not re.match(r"^[@#][0-9]{1,20}(\(_support\))?$", target):
        raise HTTPException(status_code=400, detail="Invalid target reference")
    text = text.replace("\x00", "")
    if not text.strip():
        raise HTTPException(status_code=400, detail="Message must not be empty")
    conn = _connect()
    try:
        # Rewrite plain group refs to the member-support scope when the group
        # is still in pending_review / pending_approval (knocking) state.
        if (
            isinstance(target, str)
            and target.startswith("#")
            and "(_support" not in target
        ):
            try:
                gid_int = int(target[1:].split("(")[0])
                target = _group_target_ref(conn, gid_int)
            except (ValueError, IndexError):
                pass
        conn.execute(
            "INSERT INTO outbox (target_ref, text, status) VALUES (?, ?, ?)",
            (target, text, "pending"),
        )
        conn.commit()
        return {"status": "ok"}
    finally:
        conn.close()


@app.post("/api/group/{gid}/leave")
async def leave_group(gid: int):
    """NOTE: NEVER an optimistic 'left'. The row goes to 'leaving'
    and stays there until the CLIENT actually confirms the exit (reconcile from
    chat_chat.db in bot.py, rule already documented in queue_leave_duplicates).
    An immediate 'left' would make command_worker discard the
    /_leave command ('already_left_or_deleted') WITHOUT ever sending it to the
    client: the webui said left, the bot stayed in."""
    with _db() as conn, db_layer.transaction(conn):
        conn.execute(
            "INSERT INTO commands (command, status) SELECT ?, 'pending' "
            "WHERE NOT EXISTS (SELECT 1 FROM commands WHERE command=? "
            "AND status IN ('pending','in_progress'))",
            (f"/_leave #{gid}", f"/_leave #{gid}"),
        )
        conn.execute(
            "UPDATE groups SET status='leaving', last_updated=datetime('now')"
            " WHERE group_id=? AND status NOT IN ('left','leaving','deleted','deleted_by_creator')",
            (gid,),
        )
    return {"status": "leaving"}


@app.delete("/api/group/{gid}")
async def delete_group(gid: int):
    """DELETE = BAN. The group is left, marked banned=1, and will not be
    rejoined or listed in the active groups view. It stays in the DB so the
    bot can recognize it (by link/group_link_id) and skip it. Use the
    /unban endpoint to lift the ban."""
    with _db() as conn:
        with db_layer.transaction(conn):
            row = conn.execute(
                "SELECT status FROM groups WHERE group_id = ?", (gid,)
            ).fetchone()
            if row:
                status = row["status"]
                # NOTE: always send /_leave (even when pending_review),
                # to exit the knocking state. Also set membership_status='blocked'.
                if status in (
                    "joined",
                    "pending_review",
                    "pending_approval",
                    "connecting",
                ):
                    conn.execute(
                        "INSERT INTO commands (command, status) SELECT ?, 'pending' "
                        "WHERE NOT EXISTS (SELECT 1 FROM commands WHERE command=? "
                        "AND status IN ('pending','in_progress'))",
                        (f"/_leave #{gid}", f"/_leave #{gid}"),
                    )
                conn.execute(
                    """UPDATE groups SET status='dont_join', banned=1,
                           membership_status='blocked', last_updated=datetime('now')
                       WHERE group_id = ?""",
                    (gid,),
                )
                conn.execute("DELETE FROM messages WHERE group_id = ?", (gid,))
                _purge_group_member_data(conn, gid)
        return {"status": "ok"}


@app.post("/api/group/{gid}/unban")
async def unban_group(gid: int):
    """Lift the ban on a group. Status returns to 'left' so the bot can
    try to rejoin using known links (manual rejoin still required)."""
    conn = _connect()
    try:
        conn.execute(
            "UPDATE groups SET banned=0, status='left', duplicate_of_group_id=NULL, last_updated=datetime('now') WHERE group_id = ?",
            (gid,),
        )
        conn.commit()
        return {"status": "ok"}
    finally:
        conn.close()


@app.post("/api/group/{gid}/hide")
async def hide_group(gid: int):
    """Hide a group from the active list. Stays joined but is filtered out."""
    conn = _connect()
    try:
        conn.execute(
            "UPDATE groups SET hidden=1, last_updated=datetime('now') WHERE group_id = ?",
            (gid,),
        )
        _purge_group_member_data(conn, gid)
        conn.commit()
        return {"status": "ok"}
    finally:
        conn.close()


@app.post("/api/group/{gid}/unhide")
async def unhide_group(gid: int):
    """Clear the hidden flag so the group appears in the active list again."""
    conn = _connect()
    try:
        conn.execute(
            "UPDATE groups SET hidden=0, last_updated=datetime('now') WHERE group_id = ?",
            (gid,),
        )
        conn.commit()
        return {"status": "ok"}
    finally:
        conn.close()


@app.post("/api/group/{gid}/rejoin")
async def rejoin_group(gid: int):
    """Force rejoin: queue the primary link AND every known backup, newest first.

    The link_worker will process them serially. If the primary link is dead
    (auth/invalidConnReq), the next backup gets tried automatically, and so on.
    This works for groups in any state: left / deleted / pending_admin_review /
    connecting. We do NOT change the group's current status here — we only
    enqueue work for the link_worker.
    """
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT status, link, group_link_id FROM groups WHERE group_id=?", (gid,)
        ).fetchone()
        if not row:
            return JSONResponse(status_code=404, content={"detail": "Group not found"})
        primary_link = row["link"]
        primary_glid = row["group_link_id"]

        # If group is currently in 'left' or 'deleted_by_creator', flip back to
        # 'left' so the bot will accept re-joining (avoids 'duplicate_of_group_id'
        # blocking the reconnect). For pending_admin_review / connecting we leave
        # the group alone — they may already be resolving on the SimpleX side.
        if (row["status"] or "") in ("left", "deleted_by_creator", "deleted"):
            conn.execute(
                "UPDATE groups SET status='left', duplicate_of_group_id=NULL, membership_status=NULL WHERE group_id=?",
                (gid,),
            )

        # Collect candidate links: primary first, then every alias link
        # newest first, then every previously submitted link newest first.
        candidates: list[tuple[str, str]] = []
        seen: set[str] = set()

        def _push(lnk: str, glid: str) -> None:
            if not lnk:
                return
            key = (lnk or "").strip()
            if not key or key in seen:
                return
            validated = _validate_group_link(key)
            if not validated:
                return
            key = canonicalize_link_for_storage(validated)
            if not key or key in seen:
                return
            seen.add(key)
            candidates.append((key, glid or ""))

        _push(primary_link or "", primary_glid or "")

        alias_rows = conn.execute(
            """
            SELECT link, COALESCE(group_link_id,'') AS group_link_id
            FROM group_alias_links
            WHERE (canonical_group_id=? OR group_id=?) AND COALESCE(link,'') != ''
            ORDER BY COALESCE(discovered_at, datetime('now')) DESC, id DESC
        """,
            (gid, gid),
        ).fetchall()
        for ar in alias_rows:
            _push(ar["link"], ar["group_link_id"])

        sub_rows = conn.execute(
            """
            SELECT link, COALESCE(group_link_id,'') AS group_link_id
            FROM submitted_links
            WHERE group_id=? AND COALESCE(link,'') != ''
            ORDER BY id DESC
        """,
            (gid,),
        ).fetchall()
        for sr in sub_rows:
            _push(sr["link"], sr["group_link_id"])

        if not candidates:
            return JSONResponse(
                status_code=400,
                content={"detail": "Group has no known links to rejoin"},
            )

        # Queue every candidate as pending. The link_worker will try them
        # serially in the order they were inserted (newest first).
        queued = 0
        for lnk, glid in candidates:
            cur = conn.execute(
                """
                INSERT INTO submitted_links (link, submitted_by, status, group_id, group_link_id)
                VALUES (?, 'manual_rejoin', 'pending', ?, ?)
                ON CONFLICT(link) DO UPDATE SET
                    status='pending',
                    submitted_by='manual_rejoin',
                    group_id=excluded.group_id,
                    group_link_id=COALESCE(NULLIF(excluded.group_link_id,''), submitted_links.group_link_id),
                    processing_started_at=NULL,
                    attempts=0,
                    last_error=''
            """,
                (lnk, gid, glid),
            )
            queued += 1 if cur.rowcount else 0
        conn.commit()
        return {
            "status": "ok",
            "queued": queued,
            "candidates": len(candidates),
            "message": f"Rejoin queued: {queued} link(s) (primary + {len(candidates) - 1} backup) "
            "will be tried newest-first.",
        }
    finally:
        conn.close()


@app.get("/api/group/{gid}")
async def get_group_detail(gid: int):
    """Return one group row for the info panel, including virtual connecting/error rows.

    Negative ids map to synthetic rows derived from ``submitted_links``; real
    rows exclude status ``deleted`` and add computed display/review fields.
    """
    conn = _connect()
    msg_42h_subq = "(SELECT COUNT(*) FROM group_activity WHERE group_activity.group_id=g.group_id AND datetime(group_activity.ts) >= datetime('now','-42 hours'))"
    try:
        if gid < 0:
            sid = abs(gid)
            lr = conn.execute(
                """
                SELECT id, link, status, submitted_by, submitted_at, processing_started_at, attempts,
                       COALESCE(last_error,'') AS last_error, group_link_id
                FROM submitted_links WHERE id=?
            """,
                (sid,),
            ).fetchone()
            if not lr:
                return JSONResponse(status_code=404, content={"detail": "Not found"})
            status = (
                "connecting"
                if lr["status"] in ("requested", "connecting")
                else lr["status"]
            )
            return {
                "id": -int(lr["id"]),
                "group_id": -int(lr["id"]),
                "name": f"Connecting link #{lr['id']}",
                "full_name": "",
                "description": f"SimpleX link is {status}. No group metadata is available yet."
                + ((" Last error: " + lr["last_error"]) if lr["last_error"] else ""),
                "short_descr": "",
                "link": lr["link"],
                "member_count": 0,
                "member_count_display": "N/A",
                "msg_42h": 0,
                "msg_42h_display": "N/A",
                "status": status,
                "membership_status": status,
                "link_status": lr["status"],
                "link_last_error": lr["last_error"],
                "review_label": (
                    "Connecting / invitation sent"
                    if status in ("requested", "connecting")
                    else (
                        "Broken / failed link"
                        if status in ("failed", "error")
                        else "Processing join"
                    )
                ),
                "is_review_pending": 1,
                "review_last_seen": lr["processing_started_at"] or lr["submitted_at"],
                "review_note": lr["last_error"],
                "discovered_at": lr["submitted_at"],
                "last_updated": lr["processing_started_at"] or lr["submitted_at"],
                "duplicate_of_group_id": None,
                "group_link_id": lr["group_link_id"] or "",
            }
        r = conn.execute(
            f"""
            SELECT g.*, {msg_42h_subq} as msg_42h,
                   CASE WHEN g.status IN ('pending_review','pending_approval') THEN 1 ELSE 0 END AS is_review_pending,
                   (SELECT ts FROM group_review_events e WHERE e.group_id=g.group_id ORDER BY e.id DESC LIMIT 1) AS review_last_seen,
                   (SELECT note FROM group_review_events e WHERE e.group_id=g.group_id ORDER BY e.id DESC LIMIT 1) AS review_note,
                   (SELECT s.status FROM submitted_links s WHERE (s.group_id=g.group_id OR (g.group_link_id!='' AND s.group_link_id=g.group_link_id)) AND s.status IN ('pending','processing','requested','connecting','failed','error') ORDER BY s.id DESC LIMIT 1) AS link_status,
                   (SELECT s.last_error FROM submitted_links s WHERE (s.group_id=g.group_id OR (g.group_link_id!='' AND s.group_link_id=g.group_link_id)) AND s.status IN ('pending','processing','requested','connecting','failed','error') ORDER BY s.id DESC LIMIT 1) AS link_last_error
            FROM groups g WHERE g.group_id=? AND g.status!='deleted'
        """,
            (gid,),
        ).fetchone()
        if not r:
            return JSONResponse(status_code=404, content={"detail": "Not found"})
        d = dict(r)
        if d.get("status") in ("pending_review", "pending_approval"):
            d["member_count_display"] = "N/A"
            d["msg_42h_display"] = "N/A"
            d["review_label"] = (
                "Pending admin review"
                if d["status"] == "pending_review"
                else "Pending admin approval"
            )
        # set later from batch lookup
        elif d.get("status") == "leaving":
            d["member_count_display"] = d.get("member_count") or 0
            d["msg_42h_display"] = d.get("msg_42h") or 0
            d["review_label"] = "Leaving… (waiting for client confirmation)"
        elif d.get("status") == "connecting" or d.get("link_status") == "connecting":
            d["member_count_display"] = "N/A"
            d["msg_42h_display"] = "N/A"
            d["review_label"] = "Connecting / invitation sent"
        elif d.get("status") == "deleted_by_creator":
            d["member_count_display"] = d.get("member_count") or 0
            d["msg_42h_display"] = d.get("msg_42h") or 0
            d["review_label"] = "Deleted by creator"
        else:
            d["member_count_display"] = d.get("member_count") or 0
            d["msg_42h_display"] = d.get("msg_42h") or 0
            d["review_label"] = ""
        # Bot display name is stored in groups.bot_display_name (populated from
        # userJoinedGroup/groupUpdated/groupsList membership.localDisplayName)
        _detail_ctype = community_model.normalize_community_type(
            d.get("community_type")
        )
        d["community_type"] = _detail_ctype
        d["bot_effective_role"] = community_model.normalize_effective_role(
            d.get("member_role")
        )
        d["is_admin"] = (
            d["bot_effective_role"] in community_model.ADMIN_ROLES
            and d.get("status") == "joined"
        )
        _detail_mc_known = bool(d.get("member_count_known")) or int(
            d.get("member_count") or 0
        ) > 0
        if _detail_ctype == community_model.COMMUNITY_CHANNEL and not _detail_mc_known:
            d["member_count_display"] = "N/A"
        d["member_count_label"] = (
            "Subscribers"
            if _detail_ctype == community_model.COMMUNITY_CHANNEL
            else "Members"
        )
        d["bot_display_name"] = d.get("bot_display_name") or None
        return d
    finally:
        conn.close()


# ── API: Group Alias Links ────────────────────────────────────────
@app.get("/api/group/{gid}/links")
async def get_group_links(gid: int):
    """Return all known links for a group, newest first, de-duplicated by normalized URI.

    MULTI-PROFILE NOTE: if ``gid`` is a duplicate (duplicate_of_group_id IS NOT
    NULL), resolve to the canonical group_id so the user sees ALL links of that
    group, not just the primary of the duplicate. Also gathers links from
    sibling duplicates. Negative ids return the single link from
    ``submitted_links``. Short /g# links with the same group_link_id collapse
    into one display entry while preserving the best status/error; distinct
    group_link_id values remain separate aliases.
    """
    conn = _connect()
    if gid < 0:
        sid = abs(gid)
        row = conn.execute(
            "SELECT link, group_link_id, submitted_at, status, COALESCE(last_error,'') AS last_error FROM submitted_links WHERE id=?",
            (sid,),
        ).fetchone()
        conn.close()
        if not row:
            return []
        return [
            {
                "link": clean_link(row["link"]),
                "source": row["status"] or "submitted",
                "discovered": row["submitted_at"] or "",
                "group_link_id": row["group_link_id"] or "",
                "status": row["status"] or "",
                "last_error": row["last_error"] or "",
            }
        ]

    # Resolve canonical: if gid is a duplicate, use the canonical group_id
    canonical_gid = gid
    dup_row = conn.execute(
        "SELECT duplicate_of_group_id FROM groups WHERE group_id=?", (gid,)
    ).fetchone()
    if dup_row and dup_row["duplicate_of_group_id"]:
        canonical_gid = dup_row["duplicate_of_group_id"]

    # Collect ALL relevant group_ids: canonical + all its duplicates (still alive)
    # so we show every link the bot ever joined this group with
    all_gids = [canonical_gid]
    dup_rows = conn.execute(
        "SELECT group_id FROM groups WHERE duplicate_of_group_id=? AND status NOT IN ('deleted','deleted_by_creator')",
        (canonical_gid,),
    ).fetchall()
    for r in dup_rows:
        if r["group_id"] not in all_gids:
            all_gids.append(r["group_id"])
    if gid not in all_gids:
        all_gids.append(gid)  # include the requested gid too

    # Primary link: prefer the canonical's primary; if it's empty/long, look for a short /g# in any duplicate
    primary = None
    primary_link = ""
    primary_glid = ""
    primary_discovered = ""
    # Try canonical first, then duplicates, prefer short /g# links over long simplex:/contact#
    candidates = []
    for qgid in [canonical_gid] + [g for g in all_gids if g != canonical_gid]:
        r = conn.execute(
            "SELECT link, group_link_id, discovered_at FROM groups WHERE group_id=?",
            (qgid,),
        ).fetchone()
        if r and r["link"]:
            candidates.append(r)
    # Pick the best candidate: prefer short /g# or /c# links
    for c in candidates:
        if _is_short_community_link(c["link"] or ""):
            primary = c
            primary_link = c["link"]
            primary_glid = c["group_link_id"] or ""
            primary_discovered = c["discovered_at"] or ""
            break
    if not primary and candidates:
        primary = candidates[0]
        primary_link = primary["link"]
        primary_glid = primary["group_link_id"] or ""
        primary_discovered = primary["discovered_at"] or ""

    placeholders = ",".join("?" * len(all_gids))
    aliases = conn.execute(
        f"""
        SELECT link, group_link_id, MAX(discovered_at) AS discovered_at
        FROM group_alias_links
        WHERE canonical_group_id IN ({placeholders}) OR group_id IN ({placeholders})
        GROUP BY link, group_link_id
        ORDER BY discovered_at DESC
    """,
        (*all_gids, *all_gids),
    ).fetchall()
    submitted = conn.execute(
        f"""
        SELECT link, group_link_id, submitted_at as created_at, status, COALESCE(last_error,'') AS last_error
        FROM submitted_links
        WHERE group_id IN ({placeholders}) AND COALESCE(link,'') != ''
        ORDER BY submitted_at DESC, id DESC
    """,
        (*all_gids,),
    ).fetchall()
    try:
        managed_rows = conn.execute(
            f"""
            SELECT * FROM managed_links
            WHERE link_type='group' AND group_id IN ({placeholders})
            ORDER BY id DESC
        """,
            (*all_gids,),
        ).fetchall()
        managed_meta = [dict(r) for r in managed_rows]
    except Exception as exc:
        log.debug("managed link metadata lookup failed: %s", type(exc).__name__)
        managed_meta = []
    conn.close()

    def norm_link(raw: str) -> str:
        l = clean_link(raw or "")
        l = re.sub(r"(?:Added|Crawlersimplex)+$", "", l, flags=re.IGNORECASE).strip()
        try:
            u = urllib.parse.urlsplit(l)
            if (
                u.scheme in ("http", "https")
                and u.netloc.lower() in ("simplex.chat", "www.simplex.chat")
                and u.path.startswith("/contact")
            ):
                l = "simplex:/contact" + (("#" + u.fragment) if u.fragment else "")
        except Exception:
            pass
        return l

    by_key = {}
    status_rank = {
        "failed": 5,
        "error": 5,
        "connected": 4,
        "pending_review": 3,
        "pending_approval": 3,
        "connecting": 2,
        "requested": 2,
        "processing": 1,
        "pending": 1,
    }

    def add(raw, source, discovered, glid="", status="", last_error=""):
        lnk = norm_link(raw)
        if not lnk:
            return
        key = glid or lnk
        source_rank = {"primary": 3, "alias": 2, "submitted": 1}.get(source, 0)
        # Prefer HTTPS short links over raw simplex:/ protocol links for nicer display
        is_nice = lnk.startswith("http") and (
            _is_short_community_link(lnk)
            or "/join" in lnk
            or "/group" in lnk
            or "/g?" in lnk
        )
        format_rank = 10 if is_nice else 0
        rank = source_rank + format_rank
        item = {
            "link": lnk,
            "source": source,
            "discovered": discovered or "",
            "group_link_id": glid or "",
            "status": status or "",
            "last_error": last_error or "",
        }
        old = by_key.get(key)
        if old:
            # Merge status/error information from submitted_links into the display item,
            # even when the nicer alias/primary link wins as the displayed URL.
            if status_rank.get(item["status"], 0) > status_rank.get(
                old.get("status", ""), 0
            ):
                old["status"] = item["status"]
                old["last_error"] = item["last_error"]
            if item["discovered"] > old.get("discovered", ""):
                old["discovered"] = item["discovered"]
            if rank > old.get("_rank", 0):
                old["link"] = item["link"]
                old["source"] = item["source"]
                old["group_link_id"] = item["group_link_id"]
                old["_rank"] = rank
            return
        item["_rank"] = rank
        by_key[key] = item

    for r in aliases:
        add(r["link"], "alias", r["discovered_at"], r["group_link_id"] or "")
    for r in submitted:
        add(
            r["link"],
            "submitted",
            r["created_at"],
            r["group_link_id"] or "",
            r["status"] or "",
            r["last_error"] or "",
        )
    if primary_link:
        add(primary_link, "primary", primary_discovered, primary_glid)

    result = list(by_key.values())

    # Attach managed-link role/publication metadata (authoritative over
    # legacy alias rows). Admin-only view: private links stay visible here
    # with public_visible=false so operators can review and explicitly publish.
    for m in managed_meta:
        m_ctype = community_model.normalize_community_type(m.get("community_type"))
        m_role = community_model.normalize_join_role(
            m.get("join_role"), m_ctype
        )
        if m_role == community_model.JOIN_ROLE_UNKNOWN and m.get(
            "accept_member_role"
        ):
            m_role = community_model.join_role_from_cli_role(
                m_ctype, m.get("accept_member_role")
            )
        m_verification = str(m.get("verification_state") or "unknown")
        m_public_visible = (
            str(m.get("state") or "") == "active"
            and bool(m.get("publication_authorized"))
            and community_model.publication_allowed(
                m_ctype,
                m_role,
                publication_authorized=bool(m.get("publication_authorized")),
                contributor_publication_authorized=bool(
                    m.get("contributor_publication_authorized")
                ),
                verified=m_verification
                not in (
                    community_model.VERIFICATION_REVOKED,
                    community_model.VERIFICATION_ABSENT,
                ),
            )
        )
        meta = {
            "managed_link_id": int(m.get("id") or 0),
            "join_role": m_role,
            "join_role_cli": str(m.get("accept_member_role") or ""),
            "community_type": m_ctype,
            "provenance": str(m.get("provenance") or "managed"),
            "is_managed": bool(m.get("is_managed", 1)),
            "verification_state": m_verification,
            "availability_state": str(m.get("availability_state") or "unknown"),
            "publication_authorized": bool(m.get("publication_authorized")),
            "contributor_publication_authorized": bool(
                m.get("contributor_publication_authorized")
            ),
            "managed_state": str(m.get("state") or "active"),
            "public_visible": m_public_visible,
            "managed_link_id_value": str(m.get("link_id") or ""),
        }
        m_display = norm_link(m.get("short_link") or m.get("full_link") or "")
        m_glid = str(m.get("link_id") or "")
        if m_glid.startswith("h:"):
            m_glid = ""
        matched = None
        for x in result:
            if m_glid and x.get("group_link_id") == m_glid:
                matched = x
                break
            if m_display and norm_link(x.get("link") or "") == m_display:
                matched = x
                break
        if matched is not None:
            matched.update(meta)
        elif m_display:
            result.append(
                {
                    "link": m_display,
                    "source": "managed" if m.get("is_managed", 1) else "discovered",
                    "discovered": str(
                        m.get("created_at") or m.get("last_checked_at") or ""
                    ),
                    "group_link_id": m_glid,
                    "status": str(m.get("state") or ""),
                    "last_error": "",
                    **meta,
                }
            )
    # If a short /g# link exists for this group, show ONLY it: the short form is
    # the canonical shareable link. Long simplex:/contact# alias formats and
    # duplicate contact invitations are collapsed into the single /g# link, while
    # preserving the best status/error info discovered across all links.
    # BUT: links /g# with DIFFERENT group_link_id are DIFFERENT links (aliases)
    # and must ALL be shown. Only collapse links with the SAME group_link_id.
    short = [
        x for x in result if _is_short_community_link(x.get("link", ""))
    ]
    if short:
        # Group short links by group_link_id. Each group_link_id = one real link.
        # Within each group_link_id, pick the best (https short preferred).
        from collections import defaultdict

        by_glid = defaultdict(list)
        no_glid_short = []
        for x in short:
            glid = x.get("group_link_id", "") or ""
            if glid:
                by_glid[glid].append(x)
            else:
                no_glid_short.append(x)
        chosen_list = []
        for glid, items in by_glid.items():
            items.sort(
                key=lambda x: (
                    0 if x.get("link", "").startswith("http") else 1,
                    -status_rank.get(x.get("status", ""), 0),
                )
            )
            chosen = dict(items[0])
            best_rank = -1
            for x in result:
                if x.get("group_link_id", "") != glid:
                    continue
                sr = status_rank.get(x.get("status", ""), 0)
                if sr > best_rank:
                    best_rank = sr
                    chosen["status"] = x.get("status", "")
                    chosen["last_error"] = x.get("last_error", "")
                if (x.get("discovered") or "") > (chosen.get("discovered") or ""):
                    chosen["discovered"] = x.get("discovered", "")
            chosen_list.append(chosen)
        # no_glid short links: keep each as-is (can't dedup without glid)
        for x in no_glid_short:
            chosen_list.append(dict(x))
        # Non-short links (long simplex:/contact#) that have a glid matching
        # a short link are already covered. Keep non-short links with NO
        # matching short glid.
        short_glids = set(by_glid.keys())
        for x in result:
            if not _is_short_community_link(x.get("link", "")):
                glid = x.get("group_link_id", "") or ""
                if glid and glid in short_glids:
                    continue  # already covered by a short link
                chosen_list.append(dict(x))
        result = chosen_list
    result.sort(key=lambda x: x.get("discovered") or "", reverse=True)
    for x in result:
        x.pop("_rank", None)
        x.setdefault("managed_link_id", None)
        x.setdefault("join_role", "")
        x.setdefault("provenance", "")
        x.setdefault("public_visible", False)
        x.setdefault("publication_authorized", False)
        x.setdefault("contributor_publication_authorized", False)
    return result


@app.get("/api/group/{gid}/members")
async def get_group_members(gid: int, limit: int = Query(default=300, ge=1, le=1000)):
    """List members observed in this group, with PFP info for the info panel.

    Requires opt-in OSINT member indexing; returns 403 when disabled. Members
    with a saved image_file are returned first, canonical group only.
    """
    if not _osint_enabled():
        raise HTTPException(
            status_code=403,
            detail="Member search is disabled (set OSINT_ENABLED=1 to enable)",
        )
    conn = _connect()
    try:
        # Resolve canonical group id (follow duplicate_of_group_id one hop).
        row = conn.execute(
            "SELECT COALESCE(duplicate_of_group_id, group_id) AS canon FROM groups WHERE group_id=?",
            (gid,),
        ).fetchone()
        canon = row["canon"] if row else gid
        members = conn.execute(
            """
            SELECT mp.member_id,
                   mp.display_name,
                   COALESCE(mp.full_name,'') AS full_name,
                   COALESCE(mp.bio,'') AS bio,
                   COALESCE(mp.image_file,'') AS image_file,
                   COALESCE(mp.image_hash,'') AS image_hash,
                   COALESCE(mp.last_status,'') AS last_status,
                   mp.first_seen, mp.last_seen
            FROM member_presence mp
            LEFT JOIN groups g ON g.group_id = mp.group_id
            WHERE COALESCE(g.duplicate_of_group_id, mp.group_id) = ?
              AND COALESCE(g.hidden,0)=0
              AND COALESCE(g.banned,0)=0
              AND COALESCE(g.status,'') NOT IN ('deleted','deleted_by_creator')
            ORDER BY (CASE WHEN COALESCE(mp.image_file,'') != '' THEN 0 ELSE 1 END),
                     datetime(mp.last_seen) DESC,
                     mp.id DESC
            LIMIT ?
        """,
            (canon, limit),
        ).fetchall()
        out = []
        for m in members:
            d = dict(m)
            d["has_image"] = bool((d.get("image_file") or "").strip())
            out.append(d)
        return out
    finally:
        conn.close()


# ── Public sanitized groups-only export ───────────────────────────
@app.get("/api/exportdatabase")
async def export_database():
    """Privacy-minimal, versioned public groups export.

    Explicit allowlist: community type, group/channel name/full_name/bio/
    description, public aggregate/member count when known, public discovery/
    update timestamps and active operator-authorized reusable managed links
    (including join role). Channel contributor links require the explicit
    contributor authorization; private invitations, unauthorized/discovered
    links, aliases, DMs, contacts, internal IDs and SimpleX data are excluded.
    The response is a downloadable JSON document (``crawlerbot-groups-export``
    v2) limited to non-hidden, non-duplicate live communities.
    """
    conn = _connect()
    try:
        groups = conn.execute(
            """
            SELECT group_id, name, full_name, description, short_descr,
                   COALESCE(community_type,'unknown') AS community_type,
                   member_count, COALESCE(member_count_known,0) AS member_count_known,
                   discovered_at, last_updated
            FROM groups
            WHERE status != 'deleted' AND status != 'deleted_by_creator'
              AND duplicate_of_group_id IS NULL AND COALESCE(hidden,0)=0
            ORDER BY name COLLATE NOCASE ASC, group_id ASC
            LIMIT 5000
            """
        ).fetchall()
        public_links_by_gid: dict[int, list[dict]] = {}
        for m in managed_links.search_authorized_group_links(conn):
            if m.get("group_id") is None:
                continue
            gid = int(m["group_id"])
            value = (m.get("short_link") or m.get("full_link") or "").strip()
            if not value:
                continue
            public_links_by_gid.setdefault(gid, []).append(
                {
                    "url": value,
                    "community_type": community_model.normalize_community_type(
                        m.get("community_type")
                    ),
                    "join_role": community_model.normalize_join_role(
                        m.get("join_role"), m.get("community_type")
                    ),
                }
            )
        out_groups = []
        for g in groups:
            gid = int(g["group_id"])
            ctype = community_model.normalize_community_type(g["community_type"])
            known = bool(g["member_count_known"]) or int(g["member_count"] or 0) > 0
            out_groups.append(
                {
                    "community_type": ctype,
                    "name": g["name"] or "",
                    "full_name": g["full_name"] or "",
                    "bio": g["short_descr"] or "",
                    "description": g["description"] or "",
                    "welcome_message": "",
                    "member_count": int(g["member_count"]) if known else None,
                    "discovered_at": g["discovered_at"] or "",
                    "last_updated": g["last_updated"] or "",
                    "links": sorted(
                        public_links_by_gid.get(gid, []),
                        key=lambda x: (x["url"], x["join_role"]),
                    ),
                }
            )
        payload = {
            "format": "crawlerbot-groups-export",
            "version": 2,
            "groups": out_groups,
        }
        return JSONResponse(
            content=payload,
            headers={
                "Content-Disposition": 'attachment; filename="groups-export.json"'
            },
        )
    finally:
        conn.close()


# ── API: OSINT/member search ─────────────────────────────────────
@app.get("/api/recent_commands")
async def recent_commands(limit: int = Query(default=100, ge=1, le=500)):
    """Recent /osint and /exportdatabase commands issued by users via DM.

    For /osint commands we also try to parse the bot's immediate reply to
    infer how many results were returned (Found N result(s) / No matches).
    Includes contact display name/avatar metadata for the admin activity pane.
    """
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT m.id AS msg_id, m.contact_id, m.text, m.timestamp, m.sender, "
            "       COALESCE(c.display_name, m.sender, '?') AS display_name, "
            "       COALESCE(c.image_file, '') AS image_file "
            "FROM messages m "
            "LEFT JOIN contacts c ON c.contact_id = m.contact_id "
            "WHERE m.contact_id IS NOT NULL "
            "  AND m.sender != 'Bot' "
            "  AND (m.text LIKE '/osint%' OR m.text LIKE '/exportdatabase%') "
            "ORDER BY m.id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            txt = (d["text"] or "").strip()
            parts = txt.split(None, 1)
            cmd = parts[0] if parts else ""
            args = parts[1] if len(parts) > 1 else ""
            d["command"] = cmd
            d["args"] = args[:200]
            d["n_results"] = None
            if cmd.startswith("/osint"):
                reply = conn.execute(
                    "SELECT text FROM messages WHERE contact_id=? AND sender='Bot' AND id>? "
                    "ORDER BY id ASC LIMIT 1",
                    (d["contact_id"], d["msg_id"]),
                ).fetchone()
                if reply and reply["text"]:
                    t = reply["text"]
                    # Bot may reply with "Found N result(s)" (legacy text search)
                    # or "Found N profile(s)" (new OSINT grouped-by-profile reply).
                    mm = re.search(
                        r"Found\s+(\d+)\s+(?:result|profile|match|user|member|group)s?",
                        t,
                        re.IGNORECASE,
                    )
                    if mm:
                        d["n_results"] = int(mm.group(1))
                    elif (
                        re.search(
                            r"\bno\s+(matches|results|users|members|profile|profiles|groups)\b",
                            t,
                            re.IGNORECASE,
                        )
                        or "No profile found" in t
                    ):
                        d["n_results"] = 0
            del d["text"]
            out.append(d)
        return out
    finally:
        conn.close()


@app.get("/api/member_history/{member_id:path}")
async def member_history(member_id: str, limit: int = Query(default=50, ge=1, le=200)):
    """Return name/bio change history for a member_id (OSINT feature, opt-in).

    Returns 403 unless the shared security config enables member indexing and
    rejects missing or overlong member ids.
    """
    if not _osint_enabled():
        raise HTTPException(
            status_code=403,
            detail="Member search is disabled (set OSINT_ENABLED=1 to enable)",
        )
    if not member_id or len(member_id) > 300:
        raise HTTPException(status_code=400, detail="Invalid member_id")
    conn = _connect()
    try:
        rows = conn.execute(
            """
            SELECT old_display_name, new_display_name,
                   old_full_name, new_full_name,
                   old_bio, new_bio,
                   group_id, changed_at
            FROM member_name_history
            WHERE member_id = ?
              AND group_id NOT IN (
                  SELECT group_id FROM groups
                  WHERE COALESCE(hidden,0)=1 OR COALESCE(banned,0)=1
                     OR status IN ('deleted','deleted_by_creator')
              )
            ORDER BY changed_at DESC
            LIMIT ?
        """,
            (member_id, limit),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


@app.get("/api/members")
async def search_members(
    q: str = Query(default="", min_length=1),
    limit: int = Query(default=200, ge=1, le=500),
):
    """OSINT search: case-insensitive substring match over member names/bios, grouped by profile fingerprint.

    Searches ``member_presence`` and merges the OSINT roster (``osint_members``
    in PostgreSQL or the read-only SQLite roster sidecar). Matching checks
    display name (with trailing ``_N`` suffix stripped), full name and bio.
    Results are grouped by profile fingerprint (base_name lowercased, bio,
    content hash of avatar bytes or a no-PFP marker), so same-name members with
    different bios or avatars remain separate profiles. Empty avatar hashes are
    computed lazily from files on disk via ``_hash_avatar_file``. Requires
    ``_osint_enabled()`` (403 otherwise) and bounds the query term to 100 chars.
    """
    if not _osint_enabled():
        raise HTTPException(
            status_code=403,
            detail="Member search is disabled (set OSINT_ENABLED=1 to enable)",
        )
    if len(q or "") > 100:
        raise HTTPException(status_code=400, detail="Search term too long")
    term = (q or "").strip()
    if not term:
        return []
    term_low = term.lower()
    conn = _connect()
    try:
        like = f"%{escape_sql_like(term_low)}%"
        # NOTE: mirror the bot /osint handler logic by ALSO
        # querying osint_roster.db. The roster DB contains members seen in
        # groups the bot has since left, or that are no longer in crawler.db.
        # Without this query the WebUI shows fewer groups than the bot reply.
        main_rows = conn.execute(
            """
            SELECT mp.id, mp.member_id, mp.group_id AS raw_group_id,
                   COALESCE(cg.group_id, g.group_id, mp.group_id) AS display_group_id,
                   COALESCE(NULLIF(cg.name,''), NULLIF(g.name,''), NULLIF(mp.group_name,''), 'Group #' || mp.group_id) AS group_name,
                   COALESCE(cg.status, g.status, 'unknown') AS group_status,
                   mp.display_name, mp.full_name, mp.bio,
                   mp.first_seen, mp.last_seen,
                   COALESCE(mp.last_status, '') AS last_status,
                   COALESCE(mp.image_file, '') AS image_file,
                   COALESCE(mp.image_hash, '') AS image_hash
            FROM member_presence mp
            LEFT JOIN groups g ON g.group_id = mp.group_id
            LEFT JOIN groups cg ON cg.group_id = COALESCE(g.duplicate_of_group_id, g.group_id)
            WHERE (lower(COALESCE(mp.display_name,'')) LIKE ? ESCAPE '\\'
                   OR lower(COALESCE(mp.full_name,'')) LIKE ? ESCAPE '\\'
                   OR lower(COALESCE(mp.bio,'')) LIKE ? ESCAPE '\\')
              AND COALESCE(cg.status, g.status, '') != 'deleted'
              AND COALESCE(cg.hidden, g.hidden, 0) = 0
              AND COALESCE(cg.banned, g.banned, 0) = 0
            ORDER BY datetime(mp.last_seen) DESC, mp.id DESC
            LIMIT 5000
        """,
            (like, like, like),
        ).fetchall()
        cand = [dict(r) for r in main_rows]

        # Also query OSINT roster rows (same PostgreSQL DB; legacy separate
        # SQLite file retained only for CRAWLER_DB_BACKEND=sqlite).
        try:
            if db_layer.is_postgres():
                roster_rows = conn.execute(
                    """
                    SELECT 0 AS id, member_id, group_id AS raw_group_id,
                           COALESCE(display_group_id, group_id) AS display_group_id,
                           COALESCE(NULLIF(group_name,''), 'Group #' || group_id) AS group_name,
                           COALESCE(group_status, 'unknown') AS group_status,
                           display_name, full_name, bio,
                           first_seen, last_seen,
                           COALESCE(last_status, '') AS last_status,
                           COALESCE(image_file, '') AS image_file,
                           COALESCE(image_hash, '') AS image_hash
                    FROM osint_members
                    WHERE lower(COALESCE(display_name,'')) LIKE ? ESCAPE '\\'
                       OR lower(COALESCE(full_name,'')) LIKE ? ESCAPE '\\'
                       OR lower(COALESCE(bio,'')) LIKE ? ESCAPE '\\'
                    ORDER BY datetime(last_seen) DESC, member_id DESC
                    LIMIT 5000
                """,
                    (like, like, like),
                ).fetchall()
            else:
                import os as _os_mod

                if _os_mod.path.exists(OSINT_DB_PATH):
                    try:
                        _roster_uri = Path(OSINT_DB_PATH).resolve().as_uri()
                    except ValueError:
                        _roster_uri = ""
                    if not _roster_uri:
                        roster_rows = []
                        raise RuntimeError("invalid OSINT roster path")
                    oc = sqlite3.connect(
                        f"{_roster_uri}?mode=ro",
                        uri=True,
                        timeout=10,
                    )
                    try:
                        oc.row_factory = sqlite3.Row
                        roster_rows = oc.execute(
                            """
                            SELECT 0 AS id, member_id, group_id AS raw_group_id,
                                   COALESCE(display_group_id, group_id) AS display_group_id,
                                   COALESCE(NULLIF(group_name,''), 'Group #' || group_id) AS group_name,
                                   COALESCE(group_status, 'unknown') AS group_status,
                                   display_name, full_name, bio,
                                   first_seen, last_seen,
                                   COALESCE(last_status, '') AS last_status,
                                   COALESCE(image_file, '') AS image_file,
                                   COALESCE(image_hash, '') AS image_hash
                            FROM osint_members
                            WHERE lower(COALESCE(display_name,'')) LIKE ? ESCAPE '\\'
                               OR lower(COALESCE(full_name,'')) LIKE ? ESCAPE '\\'
                               OR lower(COALESCE(bio,'')) LIKE ? ESCAPE '\\'
                            ORDER BY datetime(last_seen) DESC, member_id DESC
                            LIMIT 5000
                        """,
                            (like, like, like),
                        ).fetchall()
                    finally:
                        oc.close()
                else:
                    roster_rows = []
            cand.extend(dict(r) for r in roster_rows)
        except Exception as _e:
            # Non-fatal: fall back to crawler-db-only behaviour
            pass

        # Exclude rows belonging to hidden/banned/deleted groups even if they
        # were indexed before the group was hidden/banned.
        try:
            blocked_gids = {
                int(r["group_id"])
                for r in conn.execute(
                    "SELECT group_id FROM groups WHERE COALESCE(hidden,0)=1 "
                    "OR COALESCE(banned,0)=1 OR status IN ('deleted','deleted_by_creator')"
                ).fetchall()
            }
            if blocked_gids:
                cand = [
                    r
                    for r in cand
                    if int(r.get("display_group_id") or r.get("raw_group_id") or 0)
                    not in blocked_gids
                    and str(r.get("group_status") or "")
                    not in ("deleted", "deleted_by_creator")
                ]
        except Exception:
            pass

        def strip_suffix(n):
            return re.sub(r"_\d+$", "", (n or "").strip())

        # Case-insensitive matching (both exact base name & partial/substring matches)
        exact = []
        for r in cand:
            dn = (r.get("display_name") or "").strip().lower()
            bn = strip_suffix(dn).strip().lower()
            fn = (r.get("full_name") or "").strip().lower()
            bio = (r.get("bio") or "").strip().lower()
            if term_low in bn or term_low in dn or term_low in fn or term_low in bio:
                exact.append(r)

        # Group by PROFILE FINGERPRINT: (base_name_lower, bio, content_hash).
        # The content_hash is the SHA-256 of the picture file bytes. We need
        # the *content* hash (not the filename) because `image_file` is unique
        # per member_id (SHA1 of member_id) — two members in two groups sharing
        # the same PFP have different filenames but identical bytes.
        # When the DB column `image_hash` is empty (true for ~98% of pre-fix
        # rows) we lazily compute it from the file on disk via
        # _hash_avatar_file (in-process cache, no DB backfill needed).
        from collections import defaultdict

        profiles = defaultdict(list)
        for r in exact:
            d = dict(r)
            bn = strip_suffix(d["display_name"]).lower()
            bio = (d.get("bio") or "").strip()
            img_hash = (d.get("image_hash") or "").strip()
            img_file = (d.get("image_file") or "").strip()
            if not img_hash and img_file:
                img_hash = _hash_avatar_file(img_file)
            # When there is no picture at all the fingerprint marker is
            # "no_pfp" so the absence of a PFP itself becomes a discriminator
            # (by design: PFP present vs absent → different profiles).
            key = (bn, bio, img_hash or ("no_pfp" if not img_file else img_file))
            profiles[key].append(d)

        out = []
        for (bn, bio, img), members in profiles.items():
            # Representative name: the most common non-suffixed variant
            from collections import Counter

            name_counter = Counter()
            for m in members:
                name_counter[strip_suffix(m["display_name"])] += 1
            primary_name = name_counter.most_common(1)[0][0] if name_counter else term

            # All display_name variants seen (including _N suffixes)
            all_names = sorted(
                {
                    (m["display_name"] or "").strip()
                    for m in members
                    if m.get("display_name")
                }
            )

            # Groups: one entry per logical group
            gmap = {}
            for m in members:
                gid = m["display_group_id"] or m["raw_group_id"]
                cur = gmap.get(gid)
                rec = {
                    "group_id": gid,
                    "group_name": m["group_name"] or "",
                    "group_status": m["group_status"] or "unknown",
                    "last_status": m["last_status"] or "",
                    "last_seen": m["last_seen"] or "",
                }
                if not cur or str(rec["last_seen"]) > str(cur["last_seen"]):
                    gmap[gid] = rec
            groups = sorted(
                gmap.values(), key=lambda x: x["last_seen"] or "", reverse=True
            )

            first_seen = min(
                (m["first_seen"] for m in members if m.get("first_seen")), default=""
            )
            last_seen = max(
                (m["last_seen"] for m in members if m.get("last_seen")), default=""
            )

            # Get the actual image filename from a member that has one
            # (img might be a hash, not a filename, due to fingerprinting)
            actual_image_file = ""
            for _m in members:
                _if = (_m.get("image_file") or "").strip()
                if _if and _if.startswith("member_"):
                    actual_image_file = _if
                    break

            out.append(
                {
                    "primary_name": primary_name,
                    "name": primary_name,
                    "bio": bio if bio else "",
                    "has_bio": bool(bio),
                    "image_file": actual_image_file,
                    "has_image": bool(actual_image_file),
                    "groups": groups,
                    "group_count": len(groups),
                    "all_names": all_names,
                    "first_seen": first_seen,
                    "last_seen": last_seen,
                }
            )

        # Sort: most groups first, then most recent
        out.sort(
            key=lambda x: (-x["group_count"], x.get("last_seen") or ""), reverse=False
        )
        return out[:limit]
    finally:
        conn.close()


@app.get("/api/osint")
async def search_members_alias(
    q: str = Query(default="", min_length=1),
    limit: int = Query(default=200, ge=1, le=500),
):
    """Legacy ``/api/osint`` alias for the ``/api/members`` OSINT search."""
    return await search_members(q=q, limit=limit)


# ── Dynamic media route with fallback ─────────────────────────────


@app.get("/media/{filename}")
async def get_media_file(filename: str):
    """Serve chat/captcha images from fixed data roots with traversal guards.

    Only basename image extensions in the allowlist are served; candidate paths
    must resolve inside one of the configured roots and must not be symlinks.
    """
    # Sanitize to prevent directory traversal; only image files are served.
    filename = os.path.basename((filename or "").strip())
    if not filename or filename.startswith(".") or "/" in filename or "\\" in filename:
        return JSONResponse(status_code=404, content={"detail": "Not Found"})
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    allowed_ext = {"png", "jpg", "jpeg", "gif", "webp", "bmp"}
    if ext not in allowed_ext:
        return JSONResponse(status_code=404, content={"detail": "Not Found"})
    mime = {
        "png": "image/png",
        "jpg": "image/jpeg",
        "jpeg": "image/jpeg",
        "gif": "image/gif",
        "webp": "image/webp",
        "bmp": "image/bmp",
    }.get(ext, "image/jpeg")
    _data_root = Path(DB_PATH).parent
    _media_roots = (
        _data_root / "media-host",
        Path(AVATAR_DIR) / "osint-send",
        _data_root / "captcha_captures",
        Path("/app/data/media-host"),
        Path("/app/data/avatars/osint-send"),
        Path("/app/data/captcha_captures"),
    )
    _seen_roots: set[str] = set()
    for root in _media_roots:
        if str(root) in _seen_roots:
            continue
        _seen_roots.add(str(root))
        if not os.path.isdir(root):
            continue
        try:
            root_resolved = Path(root).resolve()
            raw_candidate = root_resolved / filename
            if raw_candidate.is_symlink():
                continue
            candidate = raw_candidate.resolve()
            if not candidate.is_relative_to(root_resolved):
                continue
            if candidate.is_file():
                return FileResponse(str(candidate), media_type=mime)
        except OSError:
            continue
    return JSONResponse(status_code=404, content={"detail": "Not Found"})


# ── API: Graph — SMP server distribution ─────────────────────────
@app.get("/api/graph/data")
async def graph_data():
    """Return verified groups grouped/deduplicated by SMP server host for the graph page.

    Counts named, non-deleted groups with a group_link_id (one entry per
    link id), prefers a connected/requested submitted /g# link over the group's
    stored link, extracts the SMP host from https or ``simplex:``/smp links,
    classifies servers as custom/standard/onion, and returns descending counts.
    """
    from collections import Counter
    from urllib.parse import unquote, urlparse

    def _extract_server_from_link(link: str) -> str:
        """Extract SMP server hostname from any link format.

        Handles:
        - https://smp4.simplex.im/g#...  (old format)
        - simplex:/contact#/?v=...&smp=smp%3A%2F%2Fkey%40server%2F...  (new format)
        """
        if not link:
            return "unknown"
        # Try standard URL parsing first (works for https:// links)
        try:
            host = urlparse(link).hostname
            if host and "." in host:
                return host
        except Exception:
            pass
        # Try extracting from simplex:/contact# format
        # The smp parameter contains: smp%3A%2F%2Fkey%40server%2F...
        try:
            # Handle simplex:/contact#/?v=...&smp=... format
            decoded = unquote(link)
            # Find smp= parameter
            if "smp=" in decoded:
                # Extract the smp parameter value
                for part in decoded.split("&"):
                    if part.startswith(("smp=", "smp%3D")):
                        smp_val = (
                            part.split("=", 1)[1]
                            if "=" in part
                            else part.split("%3D", 1)[1]
                        )
                        # smp://key@server/...
                        if "://" in smp_val:
                            after_proto = smp_val.split("://", 1)[1]
                            # key@server/path
                            if "@" in after_proto:
                                server = (
                                    after_proto.split("@", 1)[1]
                                    .split("/")[0]
                                    .split(":")[0]
                                )
                                if server and "." in server:
                                    return server
            # Try finding server pattern directly in the decoded link
            import re

            m = re.search(r"@([a-zA-Z0-9][a-zA-Z0-9.-]+\.[a-z]{2,})", decoded)
            if m:
                return m.group(1)
        except Exception:
            pass
        return "unknown"

    def _is_custom(server: str) -> bool:
        """Classify non-official, non-onion SMP hosts as custom servers."""
        s = (server or "").lower()
        if s.endswith(".simplex.im") or s == "simplex.im":
            return False
        if s.endswith(".simplexonflux.com"):
            return False
        return not s.endswith(".onion")

    conn = _connect()
    # Count ALL groups from the groups table (not just submitted_links)
    # This includes groups joined via any method (direct invite, link, etc.)
    # Deduplicate by group_link_id (one entry per group)
    try:
        cur = conn.execute("""
            SELECT g.group_link_id, g.name as group_name, g.link, g.status,
                   (SELECT sl.link FROM submitted_links sl
                     WHERE sl.group_link_id = g.group_link_id
                       AND (sl.link LIKE 'https:/%/g#%' OR sl.link LIKE 'https:/%/c#%')
                       AND sl.status IN ('connected','connecting','sent','requested')
                     ORDER BY CASE WHEN sl.status='connected' THEN 0 ELSE 1 END, sl.id DESC
                     LIMIT 1) AS sl_link,
                   (SELECT sl.status FROM submitted_links sl
                     WHERE sl.group_link_id = g.group_link_id
                       AND (sl.link LIKE 'https:/%/g#%' OR sl.link LIKE 'https:/%/c#%')
                       AND sl.status IN ('connected','connecting','sent','requested')
                     ORDER BY CASE WHEN sl.status='connected' THEN 0 ELSE 1 END, sl.id DESC
                     LIMIT 1) AS sl_status
            FROM groups g
            WHERE g.name IS NOT NULL AND g.name != ''
              AND g.status NOT IN ('deleted','deleted_by_creator')
              AND g.group_link_id IS NOT NULL AND g.group_link_id != ''
              AND g.group_id = (
                  SELECT g2.group_id FROM groups g2
                  WHERE g2.group_link_id = g.group_link_id
                    AND g2.name IS NOT NULL AND g2.name != ''
                    AND g2.status NOT IN ('deleted','deleted_by_creator')
                  ORDER BY CASE WHEN g2.status='joined' THEN 0 ELSE 1 END,
                           g2.group_id ASC
                  LIMIT 1
              )
            ORDER BY g.group_link_id
        """)
        rows = cur.fetchall()
    finally:
        conn.close()

    server_links = {}
    server_counter = Counter()
    for r in rows:
        # Prefer submitted_link (canonical g# format) over group's link
        link = r["sl_link"] or r["link"] or ""
        status = r["sl_status"] or r["status"] or ""
        group_name = r["group_name"] or ""
        server = _extract_server_from_link(link)
        is_custom = _is_custom(server)
        server_counter[server] += 1
        if server not in server_links:
            server_links[server] = []
        server_links[server].append(
            {
                "link": link,
                "status": status,
                "group_name": group_name,
                "is_custom": is_custom,
            }
        )

    result_servers = []
    for server, count in server_counter.most_common():
        links = server_links[server]
        is_custom = links[0]["is_custom"] if links else False
        group_names = list(
            dict.fromkeys(l["group_name"] for l in links if l["group_name"])
        )
        result_servers.append(
            {
                "server": server,
                "count": count,
                "is_custom": is_custom,
                "links": links,
                "group_names": group_names,
            }
        )

    def sort_key(s):
        # Sort ONLY by descending count (descending percentage)
        return (-s["count"], s["server"])

    result_servers.sort(key=sort_key)
    total = sum(s["count"] for s in result_servers)
    return {"servers": result_servers, "total": total}


@app.get("/graph", response_class=HTMLResponse)
async def get_graph():
    """Serve the self-hosted graph page or a minimal fallback message."""
    import pathlib

    # Try reading from the same directory as web_ui.py (mounted in container)
    html_path = pathlib.Path(__file__).parent / "graph.html"
    if html_path.exists():
        return html_path.read_text()
    return "<html><body><h2>Graph page not available</h2><p>graph.html file not found. Place it in the same directory as web_ui.py.</p></body></html>"


@app.post("/api/contact/{contact_id}/ignore")
async def toggle_contact_ignore(contact_id: int):
    """Toggle a contact's ignored flag; returns an error object if not found."""
    conn = _connect()
    row = conn.execute(
        "SELECT ignored FROM contacts WHERE contact_id = ?", (contact_id,)
    ).fetchone()
    if not row:
        conn.close()
        return {"error": "contact not found"}
    new_ignored = 0 if row["ignored"] == 1 else 1
    conn.execute(
        "UPDATE contacts SET ignored = ? WHERE contact_id = ?",
        (new_ignored, contact_id),
    )
    conn.commit()
    conn.close()
    return {"status": "ok", "ignored": new_ignored}


# ── API: Rate limit exempt (unlock per-user) ─────────────────────
@app.post("/api/contact/{contact_id}/rate-limit-exempt")
async def toggle_rate_limit_exempt(contact_id: int):
    """Toggle rate limit exemption for a contact (admin action via WebUI).

    Best-effort adds the ``rate_limit_exempt`` column for legacy databases
    before toggling; returns an error object if the contact does not exist.
    """
    conn = _connect()
    try:
        # Ensure column exists
        try:
            conn.execute(
                "ALTER TABLE contacts ADD COLUMN rate_limit_exempt INTEGER DEFAULT 0"
            )
        except Exception:
            pass
        row = conn.execute(
            "SELECT rate_limit_exempt FROM contacts WHERE contact_id = ?", (contact_id,)
        ).fetchone()
        if not row:
            return {"error": "contact not found"}
        new_val = 0 if (row["rate_limit_exempt"] or 0) == 1 else 1
        conn.execute(
            "UPDATE contacts SET rate_limit_exempt = ? WHERE contact_id = ?",
            (new_val, contact_id),
        )
        conn.commit()
        return {"status": "ok", "rate_limit_exempt": new_val}
    finally:
        conn.close()


# ── API: Broadcast DM to all contacts ────────────────────────────


def _init_broadcast_tables(conn):
    """Create/migrate broadcast tracking tables and ``outbox.broadcast_id`` (idempotent).

    Runs on broadcast requests and progress polls; schema upgrades for legacy
    tables are attempted via best-effort ALTER statements.
    """
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS broadcasts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            contact_ids TEXT DEFAULT '',
            message TEXT NOT NULL,
            total INTEGER DEFAULT 0,
            sent INTEGER DEFAULT 0,
            failed INTEGER DEFAULT 0,
            status TEXT DEFAULT 'pending',
            started_at TEXT,
            finished_at TEXT
        );
    """)
    # NOTE: backwards compatibility for broadcasts.
    # If the table already existed with the old schema (without total/sent/failed/etc),
    # CREATE TABLE IF NOT EXISTS did not upgrade it. Add the missing columns.
    try:
        cols = [r[1] for r in conn.execute("PRAGMA table_info(broadcasts)").fetchall()]
        needed = {
            "contact_ids": "TEXT DEFAULT ''",
            "total": "INTEGER DEFAULT 0",
            "sent": "INTEGER DEFAULT 0",
            "failed": "INTEGER DEFAULT 0",
            "status": "TEXT DEFAULT 'pending'",
            "started_at": "TEXT",
            "finished_at": "TEXT",
        }
        for col, col_type in needed.items():
            if col not in cols:
                conn.execute(f"ALTER TABLE broadcasts ADD COLUMN {col} {col_type}")
    except Exception as e:
        log.warning("init_broadcast_tables: broadcasts migration failed: %s", e)
    try:
        conn.execute("ALTER TABLE outbox ADD COLUMN broadcast_id INTEGER DEFAULT NULL")
    except Exception:
        pass  # already exists


@app.post("/api/broadcast_dm")
async def broadcast_dm(request: Request):
    """Queue a DM to all active contacts (not hidden/ignored/closed) via the outbox table.

    The frontend bot's outbox_worker processes and sends the rows. Message text
    is validated (non-empty, max 4096 chars, NUL stripped) and never turned
    into a CLI command. If a broadcast is already pending/running the new
    broadcast is recorded as ``queued`` so broadcasts run one at a time;
    progress is correlated through ``broadcast_id``. Snapshots up to 5000
    contacts and inserts the broadcast record plus one outbox row per contact.
    """
    try:
        body = await request.json()
        message = body.get("message", "") if isinstance(body, dict) else ""
    except Exception:
        message = ""
    if not isinstance(message, str):
        return JSONResponse(status_code=400, content={"error": "message required"})
    message = message.replace("\x00", "")
    if not message.strip():
        return JSONResponse(status_code=400, content={"error": "message required"})
    if len(message) > 4096:
        return JSONResponse(
            status_code=400, content={"error": "message too long (max 4096 chars)"}
        )

    conn = _connect()
    try:
        _init_broadcast_tables(conn)
        with db_layer.transaction(conn):
            # Check if a broadcast is currently running
            running = conn.execute(
                "SELECT id FROM broadcasts WHERE status IN ('pending','running') ORDER BY id DESC LIMIT 1"
            ).fetchone()
            # Get all active contacts (not closed, not ignored, not hidden)
            rows = conn.execute("""
                SELECT contact_id FROM contacts
                WHERE hidden = 0 AND COALESCE(ignored, 0) = 0
                  AND COALESCE(closed_at, '') = ''
                ORDER BY contact_id ASC
                LIMIT 5000
            """).fetchall()

            # Create broadcast record
            now = datetime.now(UTC).isoformat() + "Z"
            contact_ids_str = ",".join(str(r["contact_id"]) for r in rows)
            cur = conn.execute(
                "INSERT INTO broadcasts (contact_ids, message, total, sent, failed, status, started_at) VALUES (?,?,?,?,?,?,?)",
                (
                    contact_ids_str,
                    message,
                    len(rows),
                    0,
                    0,
                    "pending" if not running else "queued",
                    now,
                ),
            )
            broadcast_id = cur.lastrowid

            queued = 0
            for r in rows:
                cid = r["contact_id"]
                target = f"@{cid}"
                conn.execute(
                    "INSERT INTO outbox (target_ref, text, status, broadcast_id) VALUES (?, ?, 'pending', ?)",
                    (target, message, broadcast_id),
                )
                queued += 1

            conn.commit()
        if running:
            return {
                "ok": True,
                "queued": queued,
                "broadcast_id": broadcast_id,
                "status": "queued",
                "message": f"Broadcast queued — will run after current broadcast (id={running['id']}) finishes",
            }
        return {
            "ok": True,
            "queued": queued,
            "broadcast_id": broadcast_id,
            "status": "pending",
            "message": f"Queued {queued} DMs for sending",
        }
    finally:
        conn.close()


@app.get("/api/broadcast_dm/progress")
async def broadcast_dm_progress():
    """Return current broadcast progress (percent, sent, total, queued).

    Sent/failed counts are derived from the outbox rows for the running
    broadcast; pending broadcasts report ``starting`` with 0% progress.
    """
    conn = _connect()
    try:
        _init_broadcast_tables(conn)
        # Get running broadcast
        running = conn.execute(
            "SELECT * FROM broadcasts WHERE status='running' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        if not running:
            # Check if there's a pending one (about to start)
            pending = conn.execute(
                "SELECT * FROM broadcasts WHERE status='pending' ORDER BY id ASC LIMIT 1"
            ).fetchone()
            if pending:
                return {
                    "running": False,
                    "starting": True,
                    "broadcast_id": pending["id"],
                    "percent": 0,
                    "total": pending["total"],
                    "sent": pending["sent"],
                    "failed": pending["failed"],
                    "queued_count": conn.execute(
                        "SELECT COUNT(*) as c FROM broadcasts WHERE status='queued'"
                    ).fetchone()["c"],
                }
            return {
                "running": False,
                "starting": False,
                "percent": 0,
                "queued_count": 0,
            }
        # Count sent/failed from outbox for this broadcast
        sent = conn.execute(
            "SELECT COUNT(*) as c FROM outbox WHERE broadcast_id=? AND status='sent'",
            (running["id"],),
        ).fetchone()["c"]
        failed = conn.execute(
            "SELECT COUNT(*) as c FROM outbox WHERE broadcast_id=? AND status='failed'",
            (running["id"],),
        ).fetchone()["c"]
        total = running["total"] or 0
        percent = int(sent / total * 100) if total > 0 else 0
        queued_count = conn.execute(
            "SELECT COUNT(*) as c FROM broadcasts WHERE status='queued'"
        ).fetchone()["c"]
        return {
            "running": True,
            "broadcast_id": running["id"],
            "percent": percent,
            "total": total,
            "sent": sent,
            "failed": failed,
            "started_at": running["started_at"],
            "queued_count": queued_count,
        }
    finally:
        conn.close()


# ── API: Read state sync (multi-browser) ─────────────────────────
class ReadStateUpdate(BaseModel):
    """Read-receipt checkpoint for a chat (monotonic last-seen message id)."""

    last_seen_msg_id: int = Field(ge=0, le=9_223_372_036_854_775_807)


@app.post("/api/read_state/{chat_type}/{chat_id}")
async def set_read_state(chat_type: str, chat_id: int, body: ReadStateUpdate):
    """Save last-read message id for a chat (contact or group) across browsers.

    Upsert is monotonic: an update only applies when the incoming id is
    greater than the stored value, so stale tabs cannot regress read state.
    """
    if chat_type not in ("contact", "group"):
        return JSONResponse(
            status_code=400, content={"error": "chat_type must be contact or group"}
        )
    conn = _connect()
    try:
        conn.execute(
            """INSERT INTO read_state(chat_type, chat_id, last_seen_msg_id, updated_at)
               VALUES(?, ?, ?, datetime('now'))
               ON CONFLICT(chat_type, chat_id) DO UPDATE SET
                 last_seen_msg_id=excluded.last_seen_msg_id,
                 updated_at=datetime('now')
               WHERE excluded.last_seen_msg_id > read_state.last_seen_msg_id""",
            (chat_type, int(chat_id), int(body.last_seen_msg_id)),
        )
        conn.commit()
    finally:
        conn.close()
    return {"ok": True}


@app.get("/api/read_state")
async def get_read_state():
    """Return all saved read states so frontend can sync on load."""
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT chat_type, chat_id, last_seen_msg_id FROM read_state"
        ).fetchall()
        return {
            "ok": True,
            "states": [
                {"chat_type": r[0], "chat_id": r[1], "last_seen_msg_id": r[2]}
                for r in rows
            ],
        }
    finally:
        conn.close()


# ── API: Mark all DMs as read ────────────────────────────────────
@app.post("/api/mark_all_read")
async def mark_all_read():
    """Mark all DMs as read: write monotonic read_state rows and return the max-id map for localStorage."""
    conn = _connect()
    try:
        rows = conn.execute("""
            SELECT contact_id, MAX(id) as last_id
            FROM messages
            WHERE contact_id IS NOT NULL AND sender != 'Bot'
            GROUP BY contact_id
        """).fetchall()
        last_seen = {}
        for r in rows:
            cid = int(r["contact_id"])
            lid = int(r["last_id"] or 0)
            last_seen[str(cid)] = lid
            if lid > 0:
                conn.execute(
                    """INSERT INTO read_state(chat_type, chat_id, last_seen_msg_id, updated_at)
                       VALUES ('contact', ?, ?, datetime('now'))
                       ON CONFLICT(chat_type, chat_id) DO UPDATE SET
                         last_seen_msg_id = CASE
                           WHEN excluded.last_seen_msg_id > read_state.last_seen_msg_id
                           THEN excluded.last_seen_msg_id ELSE read_state.last_seen_msg_id END,
                         updated_at = datetime('now')""",
                    (cid, lid),
                )
        conn.commit()
        return {"ok": True, "last_seen": last_seen}
    finally:
        conn.close()


@app.get("/api/queue/links")
async def queue_links(
    status: str | None = None,
    limit: int = 100,
    offset: int = 0,
    search: str | None = None,
    sort: str | None = None,
    dir: str = "desc",
):
    """Return paginated submitted-link rows for the queue detail panel.

    Filters by exact status and escaped substring search over link/error/
    submitter; sort columns are allowlisted and limit/offset clamped. Without a
    valid sort, rows are ordered by queue-stage priority then newest id.
    """
    limit = clamp(limit, 1, 500, 100)
    offset = clamp(offset, 0, 10_000_000, 0)
    con = _connect()
    where_parts = []
    params = []
    if status:
        where_parts.append("status=?")
        params.append(status)
    if search:
        where_parts.append(
            "(link LIKE ? ESCAPE '\\' OR last_error LIKE ? ESCAPE '\\' OR submitted_by LIKE ? ESCAPE '\\')"
        )
        s_search = f"%{escape_sql_like((search or '')[:200])}%"
        params.extend([s_search, s_search, s_search])
    where_clause = "WHERE " + " AND ".join(where_parts) if where_parts else ""

    # Count total
    count_sql = "SELECT count(*) FROM submitted_links " + where_clause
    total = con.execute(count_sql, params).fetchone()[0]

    # Sort
    valid_cols = {
        "id": "id",
        "link": "link",
        "status": "status",
        "attempts": "attempts",
        "last_error": "last_error",
        "submitted_by": "submitted_by",
        "submitted_at": "submitted_at",
        "processing_started_at": "processing_started_at",
    }
    if sort and sort in valid_cols:
        order_col = valid_cols[sort]
        order_dir = "ASC" if dir == "asc" else "DESC"
        order_clause = f" ORDER BY {order_col} {order_dir}"
    else:
        order_clause = (
            " ORDER BY CASE status"
            " WHEN 'pending' THEN 0"
            " WHEN 'processing' THEN 1"
            " WHEN 'requested' THEN 2"
            " WHEN 'connecting' THEN 3"
            " WHEN 'connected' THEN 4"
            " WHEN 'failed_server' THEN 5"
            " WHEN 'failed_channel' THEN 6"
            " WHEN 'failed_quota' THEN 7"
            " WHEN 'failed' THEN 8"
            " ELSE 9 END, id DESC"
        )

    params.extend([limit, offset])
    sql = (
        "SELECT id, link, submitted_by, status, last_error, attempts,"
        " processing_started_at, submitted_at, group_id, group_link_id"
        " FROM submitted_links " + where_clause + order_clause + " LIMIT ? OFFSET ?"
    )
    rows = con.execute(sql, params).fetchall()
    con.close()
    return {"links": [dict(r) for r in rows], "total": total}


@app.post("/api/transient-reset")
async def transient_reset_api():
    """Re-queue processing/error links whose last error looks transient.

    Matches timeout/network/socket/locked/transaction error text and resets to
    pending without changing the attempt counter.
    """
    con = _connect()
    cur = con.execute(
        "UPDATE submitted_links SET status='pending', processing_started_at=NULL, "
        "last_error='manual_transient_reset' WHERE status IN ('processing','error') AND ("
        " lower(COALESCE(last_error,'')) LIKE '%timeout%'"
        " OR lower(COALESCE(last_error,'')) LIKE '%network%'"
        " OR lower(COALESCE(last_error,'')) LIKE '%socket%'"
        " OR lower(COALESCE(last_error,'')) LIKE '%locked%'"
        " OR lower(COALESCE(last_error,'')) LIKE '%transaction%')"
    )
    reset = cur.rowcount
    con.commit()
    con.close()
    return {"reset": reset}


@app.get("/api/queue")
async def get_queue_stats():
    """Return link queue status counts and error breakdown for the /queue page.

    Read-only aggregate over ``submitted_links`` (no writes). Error categories
    are keyword matches on ``last_error`` and may overlap.
    """
    conn = _connect()
    try:
        rows = conn.execute("""
            SELECT status, count(*) as cnt,
                   sum(CASE WHEN lower(COALESCE(last_error,'')) LIKE '%auth%' THEN 1 ELSE 0 END) as auth,
                   sum(CASE WHEN lower(COALESCE(last_error,'')) LIKE '%blocked%' AND lower(COALESCE(last_error,'')) LIKE '%blockinfo%' THEN 1 ELSE 0 END) as blocked,
                   sum(CASE WHEN lower(COALESCE(last_error,'')) LIKE '%expired%' THEN 1 ELSE 0 END) as expired,
                   sum(CASE WHEN lower(COALESCE(last_error,'')) LIKE '%timeout%' THEN 1 ELSE 0 END) as timeout,
                   sum(CASE WHEN lower(COALESCE(last_error,'')) LIKE '%transaction%' THEN 1 ELSE 0 END) as tx_error,
                   sum(CASE WHEN lower(COALESCE(last_error,'')) LIKE '%network%' OR lower(COALESCE(last_error,'')) LIKE '%broker%' THEN 1 ELSE 0 END) as network
            FROM submitted_links
            GROUP BY status
        """).fetchall()
        result = {}
        errors = {}
        for r in rows:
            result[r["status"]] = r["cnt"]
            if r["auth"]:
                errors["auth"] = r["auth"]
            if r["blocked"]:
                errors["blocked"] = r["blocked"]
            if r["expired"]:
                errors["expired"] = r["expired"]
            if r["timeout"]:
                errors["timeout"] = r["timeout"]
            if r["tx_error"]:
                errors["transaction"] = r["tx_error"]
            if r["network"]:
                errors["network"] = r["network"]
        result["errors"] = errors
        return result
    finally:
        conn.close()


@app.post("/api/retry-server-errors")
async def retry_server_errors():
    """Reset all failed_server links to pending (1 attempt each).
    Only resets failed_server, NOT failed_quota or failed_channel."""
    conn = _connect()
    try:
        cur = conn.execute(
            "UPDATE submitted_links SET status='pending', processing_started_at=NULL, attempts=0 WHERE status='failed_server'"
        )
        conn.commit()
        return {"ok": True, "reset": cur.rowcount}
    finally:
        conn.close()


@app.get("/queue", response_class=HTMLResponse)
async def get_queue_page():
    """Serve the self-hosted link queue map page or a 404 fallback."""
    import pathlib

    html_path = pathlib.Path(__file__).parent / "queue.html"
    if html_path.exists():
        return HTMLResponse(html_path.read_text())
    return HTMLResponse("<h1>queue.html not found</h1>", status_code=404)


# ── Managed permanent links and address administration ────────────
# These endpoints only record operator intent / queue asynchronous CLI
# operations; actual address/link creation and revocation are performed by the
# component workers through official SimpleX commands. Publication requires
# explicit authorization recorded in managed_group_publications.


class ManagedLinkActionRequest(BaseModel):
    """Async managed-link action request validated by ``managed_links.enqueue_action``."""

    component: str = Field(pattern="^(scraper|frontend)$")
    action: str = Field(max_length=64)
    group_id: int | None = Field(default=None, ge=1, le=2_147_483_647)
    join_role: str | None = Field(default=None, max_length=32)
    contributor_publication_authorized: bool = False


class ManagedPublicationRequest(BaseModel):
    """Explicit authorization toggle for publishing a managed group link."""

    authorized: bool
    contributor_publication_authorized: bool | None = None


@app.get("/api/managed-links")
async def api_managed_links(
    component: str | None = None,
    group_id: int | None = Query(default=None, ge=1),
    include_revoked: bool = False,
):
    """List managed links plus the latest 50 actions and 200 publication records."""
    if component not in (None, "scraper", "frontend"):
        raise HTTPException(status_code=400, detail="invalid component")
    conn = _connect()
    try:
        rows = managed_links.list_managed_links(
            conn,
            component=component,
            group_id=group_id,
            include_revoked=include_revoked,
        )
        for row in rows:
            ctype = community_model.normalize_community_type(
                row.get("community_type")
            )
            role = community_model.normalize_join_role(
                row.get("join_role"), ctype
            )
            if role == community_model.JOIN_ROLE_UNKNOWN and row.get(
                "accept_member_role"
            ):
                role = community_model.join_role_from_cli_role(
                    ctype, row.get("accept_member_role")
                )
            row["community_type"] = ctype
            row["join_role"] = role
            state = str(row.get("state") or "")
            verification = str(row.get("verification_state") or "unknown")
            row["public_visible"] = (
                state == "active"
                and row.get("link_type") == "group"
                and bool(row.get("publication_authorized"))
                and community_model.publication_allowed(
                    ctype,
                    role,
                    publication_authorized=bool(row.get("publication_authorized")),
                    contributor_publication_authorized=bool(
                        row.get("contributor_publication_authorized")
                    ),
                    verified=verification
                    not in (
                        community_model.VERIFICATION_REVOKED,
                        community_model.VERIFICATION_ABSENT,
                    ),
                )
            )
        actions = conn.execute(
            "SELECT id, component, action, group_id, requested_at, started_at, "
            "completed_at, status, result, last_error, join_role, "
            "contributor_publication_authorized FROM managed_link_actions "
            "ORDER BY id DESC LIMIT 50"
        ).fetchall()
        publications = conn.execute(
            "SELECT component, group_id, publication_authorized, authorized_at, updated_at "
            "FROM managed_group_publications ORDER BY updated_at DESC LIMIT 200"
        ).fetchall()
        return {
            "links": rows,
            "actions": [dict(r) for r in actions],
            "publications": [dict(r) for r in publications],
        }
    finally:
        conn.close()


@app.post("/api/managed-links/actions")
async def api_managed_link_action(req: ManagedLinkActionRequest):
    """Queue a managed address/group-link action; returns its action id.

    Permission and validation errors from ``managed_links.enqueue_action`` map
    to 403 (PermissionError) or 400 (ValueError); execution is asynchronous.
    """
    conn = _connect()
    try:
        try:
            action_id = managed_links.enqueue_action(
                conn,
                req.component,
                req.action,
                req.group_id,
                join_role=req.join_role,
                contributor_publication_authorized=req.contributor_publication_authorized,
            )
            conn.commit()
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True, "action_id": action_id, "status": "queued"}
    finally:
        conn.close()


@app.post("/api/managed-links/{link_id}/publication")
async def api_managed_link_publication(link_id: int, req: ManagedPublicationRequest):
    """Set per-link publication flags for a managed group/channel link.

    Channel contributor links require an explicit second
    ``contributor_publication_authorized`` flag; withdrawing publication also
    clears that flag so consent is never left stale.
    """
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT component, link_type, group_id FROM managed_links WHERE id=?",
            (link_id,),
        ).fetchone()
        if not row or row["link_type"] != "group" or row["group_id"] is None:
            raise HTTPException(status_code=404, detail="group link not found")
        contributor_flag = req.contributor_publication_authorized
        if not req.authorized:
            contributor_flag = False
        updated = managed_links.set_link_publication_authorization(
            conn,
            int(link_id),
            bool(req.authorized),
            contributor_publication_authorized=contributor_flag,
        )
        conn.commit()
        if not updated:
            raise HTTPException(status_code=404, detail="group link not found")
        ctype = community_model.normalize_community_type(
            updated.get("community_type")
        )
        role = community_model.normalize_join_role(
            updated.get("join_role"), ctype
        )
        return {
            "ok": True,
            "component": row["component"],
            "group_id": int(row["group_id"]),
            "link_id": int(link_id),
            "publication_authorized": bool(updated.get("publication_authorized")),
            "contributor_publication_authorized": bool(
                updated.get("contributor_publication_authorized")
            ),
            "community_type": ctype,
            "join_role": role,
        }
    finally:
        conn.close()


class ManagedGroupPublicationRequest(BaseModel):
    """Explicit authorization toggle for publishing links of a component/group."""

    authorized: bool


@app.post("/api/managed-groups/{component}/{group_id}/publication")
async def api_managed_group_publication(
    component: str, group_id: int, req: ManagedGroupPublicationRequest
):
    """Set publication authorization for a component/group pair (explicit operator action)."""
    if component not in ("scraper", "frontend"):
        raise HTTPException(status_code=400, detail="invalid component")
    conn = _connect()
    try:
        managed_links.set_group_publication_authorization(
            conn, component, int(group_id), bool(req.authorized)
        )
        conn.commit()
        return {
            "ok": True,
            "component": component,
            "group_id": int(group_id),
            "publication_authorized": bool(req.authorized),
        }
    finally:
        conn.close()


@app.get("/api/address")
async def api_permanent_address(component: str = "frontend"):
    """Return the active managed permanent address for a component.

    Falls back to the legacy ``stats.bot_address*`` columns when no managed
    address row exists. Read-only; regeneration/revocation use queued actions.
    """
    if component not in ("frontend", "scraper"):
        raise HTTPException(status_code=400, detail="invalid component")
    conn = _connect()
    try:
        row = managed_links.get_active_address(conn, component)
        if not row and component == "frontend":
            stats = conn.execute(
                "SELECT bot_address, bot_address_short FROM stats WHERE id=1"
            ).fetchone()
            if stats and (stats["bot_address"] or stats["bot_address_short"]):
                row = {
                    "link_type": "address",
                    "component": component,
                    "full_link": stats["bot_address"] or "",
                    "short_link": stats["bot_address_short"] or "",
                    "state": "active",
                    "link_id": "address",
                }
        if not row:
            return {"available": False, "component": component}
        return {
            "available": True,
            "component": component,
            "full_link": row.get("full_link", ""),
            "short_link": row.get("short_link", ""),
            "state": row.get("state", "active"),
            "last_checked_at": row.get("last_checked_at"),
        }
    finally:
        conn.close()


@app.get("/api/address/qr.svg")
async def api_permanent_address_qr(short: bool = False):
    """Render the frontend permanent address as an SVG QR code.

    With ``short=true`` prefers ``short_link`` and falls back to ``full_link``.
    Uses the optional ``qrcode`` package lazily; returns 404 when no address
    exists and 503 when QR generation is unavailable. Responses are no-store.
    """
    conn = _connect()
    try:
        row = managed_links.get_active_address(conn, "frontend")
        if not row:
            raise HTTPException(status_code=404, detail="address not available")
        value = (
            (row.get("short_link") if short else "")
            or row.get("full_link")
            or row.get("short_link")
            or ""
        )
        if not value:
            raise HTTPException(status_code=404, detail="address not available")
    finally:
        conn.close()
    try:
        import io

        import qrcode
        import qrcode.image.svg

        img = qrcode.make(
            value, image_factory=qrcode.image.svg.SvgPathImage, box_size=8, border=2
        )
        buf = io.BytesIO()
        img.save(buf)
        return Response(
            content=buf.getvalue(),
            media_type="image/svg+xml",
            headers={
                "Cache-Control": "no-store",
                "Content-Disposition": 'inline; filename="address-qr.svg"',
            },
        )
    except Exception as exc:
        log.warning("QR generation failed: %s", type(exc).__name__)
        raise HTTPException(
            status_code=503, detail="QR generation unavailable"
        ) from exc


if __name__ == "__main__":
    # Default bind is loopback-only; proxy_headers=False avoids trusting
    # forwarded client-IP headers for the loopback/remote auth decision.
    host = os.getenv("WEBUI_HOST", "127.0.0.1")
    port = _env_int("WEBUI_PORT", 8000, 1, 65535)
    uvicorn.run(app, host=host, port=port, proxy_headers=False)
