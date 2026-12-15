"""Central configuration validation for crawlerbot.

Security-critical environment variables are validated once at startup so that
invalid or contradictory settings fail closed instead of silently disabling
protections.
"""

from __future__ import annotations

import math
import os
from collections.abc import Mapping
from dataclasses import dataclass
from urllib.parse import urlsplit


class ConfigError(ValueError):
    """Raised when the runtime configuration is invalid or unsafe."""


@dataclass(frozen=True)
class SecurityConfig:
    """Immutable snapshot of validated security-relevant startup settings."""

    role: str
    ws_url: str
    db_path: str
    db_backend: str
    osint_enabled: bool
    member_index_enabled: bool
    rate_limits_enabled: bool
    join_max_attempts: int
    event_queue_maxsize: int
    send_message_min_interval: float
    tor_socks_host: str
    tor_socks_port: int


def _bool(env: Mapping[str, str], name: str, default: str) -> bool:
    """Parse a conservative boolean, rejecting unrecognized values.

    An unset or explicitly empty environment value falls back to ``default``
    so an accidentally blanked variable cannot silently disable a security
    control such as rate limiting. Unknown tokens raise ConfigError.
    """
    raw = (env.get(name, "") or "").strip().lower()
    if raw == "":
        raw = (default or "").strip().lower()
    if raw in ("1", "true", "yes", "on", "enabled"):
        return True
    if raw in ("0", "false", "no", "off", "disabled"):
        return False
    raise ConfigError(f"{name} must be a boolean (0/1/true/false), got {raw!r}")


def _int(env: Mapping[str, str], name: str, default: str, low: int, high: int) -> int:
    """Parse an integer within the closed interval [low, high].

    An unset or explicitly empty value falls back to ``default``.
    """
    raw = (env.get(name) or "").strip() or (default or "").strip()
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be an integer, got {raw!r}") from exc
    if value < low or value > high:
        raise ConfigError(f"{name} must be between {low} and {high}, got {value}")
    return value


def _float(
    env: Mapping[str, str], name: str, default: str, low: float, high: float
) -> float:
    """Parse a finite number within the closed interval [low, high].

    An unset or explicitly empty value falls back to ``default``.
    """
    raw = (env.get(name) or "").strip() or (default or "").strip()
    try:
        value = float(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be a number, got {raw!r}") from exc
    if not math.isfinite(value):
        raise ConfigError(f"{name} must be a finite number, got {raw!r}")
    if value < low or value > high:
        raise ConfigError(f"{name} must be between {low} and {high}, got {value}")
    return value


def validate_ws_url(ws_url: str) -> str:
    """Validate the local SimpleX CLI WebSocket URL.

    The bot must only connect to its own CLI over loopback in the shared
    network namespace, never to an arbitrary remote host. Only unencrypted
    ``ws://`` on 127.0.0.1/localhost/::1 with an explicit valid port is
    accepted; the original string is returned unchanged. Path/query contents
    are not inspected here.
    """
    parsed = urlsplit(ws_url or "")
    if parsed.scheme != "ws":
        raise ConfigError("SIMPLEX_WS_URL must use ws:// (local CLI only)")
    host = (parsed.hostname or "").lower()
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise ConfigError(
            "SIMPLEX_WS_URL must point to loopback (127.0.0.1/localhost/::1)"
        )
    try:
        port = parsed.port
    except ValueError as exc:
        raise ConfigError("SIMPLEX_WS_URL has an invalid port") from exc
    if port is None or not (1 <= port <= 65535):
        raise ConfigError("SIMPLEX_WS_URL must include a valid port")
    return ws_url


def load_security_config(env: Mapping[str, str] | None = None) -> SecurityConfig:
    """Validate and return startup configuration from env (or os.environ).

    Rejects unknown roles/backends, non-loopback or non-ws WebSocket URLs,
    empty DB paths, a missing PostgreSQL DSN when postgres is selected, and
    out-of-range or non-numeric limits. SQLite is the default embedded backend;
    PostgreSQL is optional. Raises ConfigError so startup fails closed. OSINT
    is opt-in (default disabled); MEMBER_INDEX_ENABLED cannot enable indexing
    when OSINT_ENABLED is off.
    """
    e = os.environ if env is None else env
    role = (e.get("BOT_ROLE", "scraper") or "scraper").strip().lower()
    if role not in ("scraper", "frontend"):
        raise ConfigError("BOT_ROLE must be 'scraper' or 'frontend'")
    ws_url = validate_ws_url(e.get("SIMPLEX_WS_URL", "ws://127.0.0.1:5225"))
    db_path = (e.get("BOT_DB_PATH", "/app/data/crawler.db") or "").strip()
    if not db_path or "\x00" in db_path or "\n" in db_path or "\r" in db_path:
        raise ConfigError("BOT_DB_PATH must be a non-empty single-line path")
    db_backend = (e.get("CRAWLER_DB_BACKEND", "sqlite") or "sqlite").strip().lower()
    if db_backend not in ("postgres", "sqlite"):
        raise ConfigError("CRAWLER_DB_BACKEND must be 'sqlite' or 'postgres'")
    if db_backend == "postgres" and not (
        (e.get("CRAWLER_DATABASE_URL") or e.get("DATABASE_URL") or "").strip()
    ):
        raise ConfigError(
            "CRAWLER_DATABASE_URL (or DATABASE_URL) is required when "
            "CRAWLER_DB_BACKEND=postgres"
        )

    # Privacy-sensitive features are opt-in. MEMBER_INDEX_ENABLED is kept for
    # backwards compatibility but OSINT_ENABLED is the authoritative gate: if
    # either is disabled, roster indexing and /osint are disabled together.
    # MEMBER_INDEX_ENABLED is only parsed when OSINT_ENABLED is true.
    osint_enabled = _bool(e, "OSINT_ENABLED", "0")
    member_index_enabled = osint_enabled and _bool(e, "MEMBER_INDEX_ENABLED", "1")

    tor_host = (e.get("TOR_SOCKS_HOST", "tor") or "").strip() or "tor"
    if any(ch.isspace() or ord(ch) < 0x20 for ch in tor_host):
        raise ConfigError("TOR_SOCKS_HOST must not contain whitespace/control chars")
    return SecurityConfig(
        role=role,
        ws_url=ws_url,
        db_path=db_path,
        db_backend=db_backend,
        osint_enabled=osint_enabled,
        member_index_enabled=member_index_enabled,
        rate_limits_enabled=_bool(e, "RATE_LIMITS_ENABLED", "1"),
        join_max_attempts=_int(e, "JOIN_MAX_ATTEMPTS", "5", 1, 50),
        event_queue_maxsize=_int(e, "EVENT_QUEUE_MAXSIZE", "20000", 100, 200000),
        send_message_min_interval=_float(
            e, "SEND_MESSAGE_MIN_INTERVAL", "0.85", 0.05, 30.0
        ),
        tor_socks_host=tor_host,
        tor_socks_port=_int(e, "TOR_SOCKS_PORT", "9050", 1, 65535),
    )
