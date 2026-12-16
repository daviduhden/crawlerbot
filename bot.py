#!/usr/bin/env python3
"""
SimpleX Crawler Bot — secure, event-driven, memory-efficient.

Security:
 - User data reaches SQL only through bound placeholders; dynamic SQL
   fragments are limited to internal allowlisted identifiers.
 - Incoming text is never injected into SQL or shell commands.
 - Group messages are pruned after processing; DMs follow DM_RETENTION_DAYS.
"""

import asyncio
import hashlib
import json
import logging
import math
import os
import random
import re
import signal
import sqlite3
import sys
import time
import unicodedata
import urllib.parse
from datetime import UTC, datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

import websockets

import community_model as community
import db as db_layer
import i18n
import managed_links
from config import ConfigError, load_security_config
from net_utils import http_get_via_socks
from security_utils import (
    MAX_QUERY_LEN,
    MAX_REGEX_TERMS,
    UnsafeRegexError,
    compile_safe_regex,
    escape_sql_like,
    safe_regex_search,
)
from simplex_link_parser import MAX_LINK_LEN as _MAX_LINK_LEN
from simplex_link_parser import classify_link_kind as _classify_link_kind
from simplex_link_parser import extract_simplex_links as _parser_extract_links
from simplex_link_parser import validate_group_link as _validate_group_link

# ── Configuration ─────────────────────────────────────────────────
# Validate security-critical environment variables once, before any
# module-level constant can act on them. Invalid values fail closed.
try:
    _STARTUP_CFG = load_security_config()
except ConfigError as _cfg_err:
    raise RuntimeError(f"Invalid configuration: {_cfg_err}") from _cfg_err


def _env_bool(name: str, default: str = "0") -> bool:
    """Parse a strict boolean environment value; empty falls back to default."""
    raw = (os.getenv(name, "") or "").strip().lower()
    if raw == "":
        raw = (default or "").strip().lower()
    if raw in ("1", "true", "yes", "on", "enabled"):
        return True
    if raw in ("0", "false", "no", "off", "disabled"):
        return False
    raise ConfigError(f"{name} must be a boolean, got {raw!r}")


def _env_int(name: str, default: int, low: int, high: int) -> int:
    raw = (os.getenv(name, str(default)) or str(default)).strip()
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be an integer, got {raw!r}") from exc
    if value < low or value > high:
        raise ConfigError(f"{name} must be between {low} and {high}, got {value}")
    return value


def _env_float(name: str, default: float, low: float, high: float) -> float:
    raw = (os.getenv(name, str(default)) or str(default)).strip()
    try:
        value = float(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be a number, got {raw!r}") from exc
    if not math.isfinite(value) or value < low or value > high:
        raise ConfigError(f"{name} must be a finite value in [{low}, {high}]")
    return value


WS_URL = _STARTUP_CFG.ws_url


def _zombie_flag_paths():
    """PER-CLI zombie flag paths (port-suffixed), in directories
    WRITABLE by the bot and READABLE by the right CLI entrypoint:
      /app/data         = bot-data (main CLI reads it via /bot-data)
      /app/data/exports = bot-data/exports (frontend CLI via /app/shared-exports)
    NOTE: /app/simplex-data is mounted READ-ONLY in the bot, so the flag
    must NOT be written there (the write fails silently)."""
    _m = re.search(r":(\d+)\s*$", WS_URL or "")
    _port = _m.group(1) if _m else "5225"
    _paths = [
        "/app/data/zombie_restart_flag_" + _port,
        "/app/data/exports/zombie_restart_flag_" + _port,
    ]
    _env = os.environ.get("ZOMBIE_RESTART_FLAG")
    if _env and _env not in _paths:
        _paths.insert(0, _env)
    return _paths


def _write_zombie_flag(content):
    """Write the flag to ALL per-CLI paths (best effort)."""
    _ok = False
    for _p in _zombie_flag_paths():
        try:
            with open(_p, "w") as _f:
                _f.write(content)
            _ok = True
        except Exception:
            pass
    return _ok


DB_PATH = _STARTUP_CFG.db_path
LOG_DIR = os.getenv("BOT_LOG_DIR", "/app/logs")
RECONNECT_DELAY = _env_float("RECONNECT_DELAY", 5.0, 1.0, 300.0)
SEARCH_RESULTS_MAX = _env_int("SEARCH_RESULTS_MAX", 10, 1, 50)
# Frontend DM result pages must be small. Large /all,/new,/fastview bursts create
# thousands of pending SimpleX outbound deliveries and starve DM receiving.
DM_PAGE_SIZE = _env_int("DM_PAGE_SIZE", 50, 1, 200)
# Hard global throttle for SimpleX outbound sends. Without this, /all,/new,
# catchup/replay and multiple users can queue hundreds of /_send commands in a
# few seconds, filling simplex-chat's internal snd_messages backlog and starving
# DM receive queues. This is architectural, not a watchdog.
SEND_MESSAGE_MIN_INTERVAL = _STARTUP_CFG.send_message_min_interval
# Per-user rate limit: protects the bot from users
# spamming /all, /next, /hot and flooding the outbound CLI queue.
# Admins can exempt a user via the WebUI (rate_limit_exempt column in contacts).
RATE_LIMIT_MAX_MESSAGES = 250  # max messages per window (non-incognito)
RATE_LIMIT_INCOGNITO_MAX = 150  # max messages per window (incognito)
RATE_LIMIT_WINDOW_SEC = 300  # 5 minutes
# Commands subject to the rate limit (the ones that generate many messages)
RATE_LIMITED_COMMANDS = {
    "/all",
    "/new",
    "/next",
    "/hot",
    "/groups",
    "/channels",
    "/search",
    "/searchlink",
    "/osint",
    "/reportlisting",
    "/rank",
    "/fastview",
    "/source",
}

# Rate limits are enabled by default: a public, free bot needs them. Set RATE_LIMITS_ENABLED=0 (env or code) to disable.
# Guarded by: the heavy-command check in the DM flow and the per-user check
# in send_message. Not user rate limits (left untouched): the global
# outbound throttle (_throttle_outbound_send, CLI reliability protection)
# and the DM maintenance-message cooldown.
RATE_LIMITS_ENABLED = _STARTUP_CFG.rate_limits_enabled
# DM browsing/search is enabled by default again, but bounded by DM_PAGE_SIZE
# and SEND_MESSAGE_MIN_INTERVAL. Do not raise these unless the CLI queue remains low.
HEAVY_DM_COMMANDS_ENABLED = _env_bool("HEAVY_DM_COMMANDS_ENABLED", "1")
MAX_MESSAGES_KEEP = 1000  # keep this many group messages TOTAL globally in crawler.db
MSG_PRUNE_INTERVAL = 300  # seconds between prune runs
LIVEFEED_KEEP = (
    0  # CLI is transport-only; delete everything after bot copies to crawler.db
)
DELETE_BATCH = 80  # messages deleted per delete_worker run (keep CLI pressure low)
EVENT_QUEUE_MAXSIZE = _STARTUP_CFG.event_queue_maxsize  # keep WS reader non-blocking
# DMs are retained for DM_RETENTION_DAYS (configurable; 0 keeps them indefinitely).
# But DMs ARE deleted from the SimpleX CLI to prevent DB bloat.
MAX_TEXT_LEN = 4096  # truncate incoming text beyond this
REVIEW_INTRO_AUTO = _env_bool("REVIEW_INTRO_AUTO", "0")
REVIEW_INTRO_TEST_GROUP_ID = _env_int("REVIEW_INTRO_TEST_GROUP_ID", 0, 0, 2_147_483_647)
REVIEW_INTRO_TEXT = os.getenv(
    "REVIEW_INTRO_TEXT",
    "Hello, I am crawlerbot, an automated SimpleX group crawler/indexer. "
    "I index public group metadata and activity so people can discover active public groups. "
    "Bot contact/link: {bot_link}\nThis is an automatic introduction message.",
)

# Maintenance mode: runtime-switchable user-facing notice.
# Enable without editing code by creating BOT_DB_PATH's sibling flag file:
#   echo 1 > /app/data/maintenance_mode.enabled   (inside container)
#   echo 1 > ./bot-data/maintenance_mode.enabled  (host)
# Disable by deleting the file or writing 0/off/false/disabled/no.
MAINTENANCE_MODE_FILE = os.getenv(
    "MAINTENANCE_MODE_FILE",
    str(Path(DB_PATH).parent / "maintenance_mode.enabled"),
)
MAINTENANCE_NOTICE_TEXT = os.getenv(
    "MAINTENANCE_NOTICE_TEXT",
    "⚠️ Maintenance notice: crawlerbot is currently under maintenance. "
    "Some features, searches and joins may be incomplete or delayed. "
    "Please check back later.",
)

# DM Maintenance Mode (silent): when enabled, ALL user DMs receive ONLY the
# maintenance message instead of normal bot responses. Use this when the bot
# is broken / under repair but you want to keep it online to acknowledge user
# messages. The maintenance message text is stored in a separate file so it
# can be edited from the WebUI without restarting the bot.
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

# This bot is completely free: there is no paid tier, no subscription
# gating and no operator-contact advertising. Every command (including
# /exportdatabase and /osint) is free for everyone, only bounded by the
# generic per-user rate limits above.

# Dedicated member-roster DB. Full `/_members` roster indexing can insert
# hundreds of thousands of rows; keeping it out of crawler.db prevents DM
# handling and the WebUI heartbeat from being blocked by long roster writes.
# Powers the /osint username search (which groups a member is or was in).
OSINT_DB_PATH = os.getenv(
    "OSINT_DB_PATH",
    str(Path(DB_PATH).parent / "osint_roster.db"),
)


# Privacy-sensitive member indexing is opt-in. OSINT_ENABLED is the master
# switch (default off); MEMBER_INDEX_ENABLED must also be on.
OSINT_ENABLED = _STARTUP_CFG.osint_enabled
MEMBER_INDEX_ENABLED = _STARTUP_CFG.member_index_enabled
MEMBER_INDEX_GROUPS_PER_PASS = _env_int("MEMBER_INDEX_GROUPS_PER_PASS", 30, 1, 1000)
MEMBER_INDEX_BATCH_INTERVAL = _env_int("MEMBER_INDEX_BATCH_INTERVAL", 300, 5, 86400)
MEMBER_INDEX_REINDEX_AFTER = _env_int(
    "MEMBER_INDEX_REINDEX_AFTER", 24 * 60 * 60, 60, 90 * 24 * 60 * 60
)
MEMBER_INDEX_GROUP_SLEEP_SECONDS = _env_float(
    "MEMBER_INDEX_GROUP_SLEEP_SECONDS", 3.0, 0.0, 600.0
)
OSINT_RETENTION_DAYS = _env_int("OSINT_RETENTION_DAYS", 90, 0, 3650)

# Join queue handling: requested links older than this are shown as
# "connecting" (N/A metrics) instead of blocking the active queue forever.
REQUESTED_STALE_MINUTES = _env_int("REQUESTED_STALE_MINUTES", 15, 1, 1440)
JOIN_MAX_ATTEMPTS = _STARTUP_CFG.join_max_attempts
JOIN_BACKOFF_BASE_SECONDS = _env_float("JOIN_BACKOFF_BASE_SECONDS", 30.0, 1.0, 3600.0)
JOIN_BACKOFF_MAX_SECONDS = _env_float("JOIN_BACKOFF_MAX_SECONDS", 3600.0, 1.0, 86400.0)
MAX_GROUP_SCAN_ROWS = _env_int("MAX_GROUP_SCAN_ROWS", 20000, 100, 200000)
NOTIFY_MAX_SUBSCRIPTIONS = _env_int("NOTIFY_MAX_SUBSCRIPTIONS", 10, 1, 100)
NOTIFY_MAX_PER_CONTACT_PER_HOUR = _env_int(
    "NOTIFY_MAX_PER_CONTACT_PER_HOUR", 20, 1, 1000
)
DM_RETENTION_DAYS = _env_int("DM_RETENTION_DAYS", 30, 0, 3650)
MAX_INCOMING_FILE_BYTES = _env_int(
    "MAX_INCOMING_FILE_BYTES", 10 * 1024 * 1024, 1024, 100 * 1024 * 1024
)
EXPORT_MAX_AGE_HOURS = _env_int("EXPORT_MAX_AGE_HOURS", 24, 1, 24 * 365)
EXPORT_MAX_GROUPS = _env_int("EXPORT_MAX_GROUPS", 5000, 1, 100000)
MAX_PENDING_LINKS = _env_int("MAX_PENDING_LINKS", 5000, 1, 100000)
DM_WORKER_CONCURRENCY = _env_int("DM_WORKER_CONCURRENCY", 4, 1, 16)
DM_MAX_PENDING_TASKS = _env_int("DM_MAX_PENDING_TASKS", 128, 16, 2000)

# Public export settings. /exportdatabase sends a privacy-minimal file and is rate-limited per contact.
EXPORT_RATE_LIMIT_DAYS = _env_int("EXPORT_RATE_LIMIT_DAYS", 7, 0, 365)
EXPORT_DIR = os.getenv("EXPORT_DIR", "/app/shared-exports")
# /source downloads the public GitHub repository archive through Tor on demand.
SOURCE_ARCHIVE_URL = (
    "https://codeload.github.com/daviduhden/crawlerbot/zip/refs/heads/main"
)
SOURCE_ARCHIVE_MAX_BYTES = _env_int(
    "SOURCE_ARCHIVE_MAX_BYTES", 8 * 1024 * 1024, 1024 * 1024, 16 * 1024 * 1024
)
SOURCE_ARCHIVE_CACHE_SECONDS = _env_int(
    "SOURCE_ARCHIVE_CACHE_SECONDS", 3600, 0, 30 * 86400
)
SOURCE_COOLDOWN_SECONDS = _env_int("SOURCE_COOLDOWN_SECONDS", 3600, 0, 30 * 86400)
TOR_SOCKS_HOST = _STARTUP_CFG.tor_socks_host
TOR_SOCKS_PORT = _STARTUP_CFG.tor_socks_port
SIMPLEX_CHAT_DB_PATH = os.getenv(
    "SIMPLEX_CHAT_DB_PATH", "/app/simplex-data/chat_chat.db"
)
MEDIA_RETENTION_DAYS = _env_int("MEDIA_RETENTION_DAYS", 30, 0, 3650)
CAPTCHA_RETENTION_DAYS = _env_int("CAPTCHA_RETENTION_DAYS", 7, 0, 365)
SCRAPE_ONLY_CONTACT_IDS = {
    int(x)
    for x in os.getenv("SCRAPE_ONLY_CONTACT_IDS", "").replace(" ", "").split(",")
    if x.strip().isdigit()
}
LEAVE_COMMAND_INTERVAL_SECONDS = _env_float(
    "LEAVE_COMMAND_INTERVAL_SECONDS", 1.0, 0.0, 60.0
)


os.makedirs(LOG_DIR, exist_ok=True)

# SSD-friendly logging: stdout remains available via podman logs, file logging is bounded.
BOT_LOG_LEVEL = os.getenv("BOT_LOG_LEVEL", "INFO").upper()
BOT_LOG_TO_FILE = _env_bool("BOT_LOG_TO_FILE", "1")
BOT_LOG_MAX_BYTES = _env_int(
    "BOT_LOG_MAX_BYTES", 25 * 1024 * 1024, 1024 * 1024, 512 * 1024 * 1024
)
BOT_LOG_BACKUP_COUNT = _env_int("BOT_LOG_BACKUP_COUNT", 2, 0, 20)
_log_handlers = [logging.StreamHandler(sys.stdout)]
if BOT_LOG_TO_FILE:
    _log_handlers.append(
        RotatingFileHandler(
            os.path.join(LOG_DIR, "crawler.log"),
            maxBytes=BOT_LOG_MAX_BYTES,
            backupCount=BOT_LOG_BACKUP_COUNT,
            encoding="utf-8",
        )
    )
logging.basicConfig(
    level=getattr(logging, BOT_LOG_LEVEL, logging.INFO),
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=_log_handlers,
)
log = logging.getLogger("crawler")


# ── Link extraction (handles obfuscated spacing) ─────────────────
def classify_simplex_link(link: str) -> str:
    """Returns 'channel', 'group', or 'unknown'."""
    kind = _classify_link_kind(link)
    if kind == "channel":
        return "channel"
    if kind == "group":
        return "group"
    low = (link or "").lower()
    if "/g#" in low:
        return "group"
    return "unknown"


def _is_short_community_link(link: str) -> bool:
    """True for SimpleX short group (/g#) or channel (/c#) links."""
    low = (link or "").lower()
    return "/g#" in low or "/c#" in low


def _trim_short_group_link_tail(link: str) -> str:
    """Trim prose accidentally glued after short /g# group links.

    SimpleX short group links pack fixed-length base64url values:
      - the group token after /g#  : 43 chars (32-byte base64url)
      - the ?c= correlation value  : 43 chars (32-byte base64url)
      - the ?h= onion host value   : 56 chars
      - the ?p= port               : digits only
    When such a link appears inside free text (e.g. a group description) with
    no whitespace after it, the words that follow get glued to the last value.
    Because each value has a known fixed length, we can cut the glued prose off
    every base64url parameter while preserving the real link + query string.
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
            # no proper query string -> everything after 43 chars is prose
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
        # h= is a 56-char onion label optionally followed by ".onion".
        pat = re.compile(
            r"([?&]h=)([A-Za-z0-9_-]{56})(\.onion)?(?:[A-Za-z0-9_-]|\.[A-Za-z0-9_-]+)*"
        )
        return pat.sub(lambda mm: mm.group(1) + mm.group(2) + (mm.group(3) or ""), s)

    link = _cut_b64(link, "c", 43)
    link = _cut_host(link)
    return link


def clean_link(raw: str) -> str:
    """Remove all whitespace/trailing garbage and normalize the protocol of a simplex link."""
    link = re.sub(r"\s+", "", raw).strip()
    # NOTE: strip glued parenthesized suffixes like (Found, (Added, (Discovered
    # The SIMPLEX_LINK_RE regex captures (Found as part of the link when there is no space
    link = re.sub(r"\([^)]*$", "", link)  # remove ( and everything after (if unclosed)
    # Remove common trailing junk accidentally glued after the link.
    link = re.sub(r"(?:Added|added)+$", "", link)
    # If a JSON-encoded groupLinkId is present, keep exactly through the encoded JSON terminator.
    # This prevents tails like `THEIROWNLAWS` or prose from becoming part of the URL.
    m_end = re.search(
        r"(%7D|})(?=[^/?#&=]*$|[A-Z][A-Za-z0-9_.-]*$)", link, flags=re.IGNORECASE
    )
    if m_end and "grouplinkid" in urllib.parse.unquote(link).lower():
        link = link[: m_end.end()]
    link = re.sub(r"(?<=[}\]=0-9A-Za-z])(\d+\.[A-Za-z][A-Za-z0-9_.-]*)$", "", link)
    link = _trim_short_group_link_tail(link)
    if "grouplinkid" in urllib.parse.unquote(link).lower():
        link = re.sub(r"(?<=[}\]=0-9A-Za-z])([A-Z][A-Za-z0-9_.-]{3,})$", "", link)
    # NOTE: cut prose glued after ?c= or ?h= values in short links
    if _is_short_community_link(link):
        for _param in ["c", "h", "p", "srv", "dh", "q", "v"]:
            _pat = re.compile(r"[?&]" + _param + r"=([A-Za-z0-9%._~+-]+)")
            _m = _pat.search(link)
            if _m:
                _end = _m.end()
                if _end < len(link) and link[_end] not in ("&", "/", "#"):
                    link = link[:_end]
                    break
    link = link.rstrip(".,;:!?)}]>\"'")
    low = link.lower()
    if low.startswith(("http://", "https://")):
        return link
    if low.startswith(("simplex:", "simplex/")):
        if low.startswith("simplex/"):
            return "simplex:" + link[7:].lstrip(":/")
        return link
    return "https://" + link


def extract_simplex_links(text: str) -> list[str]:
    """Extract simplex GROUP links using the Haskell-accurate parser.

    Replaces the old regex-based extraction with a parser that replicates
    the exact behavior of SimpleX Chat's attoparsec parser (simplexmq).

    Based on:
    - Markdown.hs:313-336 (wordMD) — split on spaces, strip punctuation
    - Agent/Protocol.hs:1682-1712 (short link strP) — /g# parser
    - Agent/Protocol.hs:1178-1200 (connReqUriP) — full link parser
    - Parsers.hs:65-66 (parseAll) — endOfInput required
    """
    return _parser_extract_links(text)


def sanitize(text: str | None, max_len: int = MAX_TEXT_LEN) -> str:
    """Truncate and strip null bytes from untrusted text."""
    if not text:
        return ""
    return text.replace("\x00", "")[:max_len]


def _read_file_bytes(path: str, max_bytes: int = 4_000_000) -> bytes:
    """Read a small file synchronously (call via asyncio.to_thread from async code)."""
    p = Path(path)
    try:
        if p.stat().st_size > max_bytes:
            return b""
        return p.read_bytes()
    except OSError:
        return b""


def _write_file_bytes(path: str, data: bytes, mode: int = 0o600) -> None:
    """Write a small binary file synchronously (call via asyncio.to_thread)."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)


def _find_bot_profile_image() -> str:
    """Return the configured/default bot profile image file, or an empty string.

    Resolution order: optional BOT_PROFILE_IMAGE override, the mounted data
    directory, the repository checkout path, then the copy baked into the
    bot container image.
    """
    override = os.getenv("BOT_PROFILE_IMAGE", "").strip()
    candidates = [
        override,
        str(Path(DB_PATH).parent / "bot_small.jpg"),
        str(Path(__file__).with_name("bot-data") / "bot_small.jpg"),
        str(Path(__file__).with_name("bot_small.jpg")),
    ]
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return candidate
    return ""


def _read_json_file(path: str):
    def _load():
        import json as _json

        return _json.loads(Path(path).read_text(encoding="utf-8"))

    return _load()


def _response_text(resp: Any) -> str:
    try:
        return json.dumps(resp, default=str).lower()
    except Exception:
        return str(resp).lower()


def _is_error_response(resp: Any) -> bool:
    """True for CLI command error responses (structured error wrappers)."""
    return isinstance(resp, dict) and resp.get("type") in (
        "chatCmdError",
        "chatError",
        "userError",
    )


def _is_explicit_no_user(resp: Any) -> bool:
    if not isinstance(resp, dict):
        return False
    if resp.get("type") not in ("chatCmdError", "chatError", "userError"):
        return False
    text = _response_text(resp)
    return any(
        token in text
        for token in (
            "noactiveuser",
            "no active user",
            "nouser",
            "no users",
            "user not found",
            "usernotfound",
            "no profile",
            "noprofile",
        )
    )


def _is_explicit_no_address(resp: Any) -> bool:
    if not isinstance(resp, dict):
        return False
    if resp.get("type") not in ("chatCmdError", "chatError", "userError"):
        return False
    text = _response_text(resp)
    return any(
        token in text
        for token in (
            "usercontactlinknotfound",
            "seusercontactlinknotfound",
            "no chat address",
            "no address",
            "contact link not found",
        )
    )


def _is_explicit_no_group_link(resp: Any) -> bool:
    if not isinstance(resp, dict):
        return False
    if resp.get("type") not in ("chatCmdError", "chatError"):
        return False
    text = _response_text(resp)
    return any(
        token in text
        for token in (
            "grouplinknotfound",
            "no group link",
            "group link not found",
            "usercontactlinknotfound",
        )
    )


_URL_REDACT_RE = re.compile(
    r'(?:https?://|simplex:/|postgres(?:ql)?://)[^\s"\'<>]+', re.IGNORECASE
)


def build_join_group_command(group_id: Any) -> str:
    """Build the pinned CLI /_join command for a numeric group id."""
    try:
        gid = int(group_id)
    except (TypeError, ValueError) as exc:
        raise ValueError("invalid group id") from exc
    if gid <= 0:
        raise ValueError("invalid group id")
    return f"/_join #{gid}"


def build_delete_item_command(chat_ref: str, item_id: Any) -> str:
    """Build the pinned CLI local-delete command for one chat item.

    The pinned SimpleX Chat 7.2 CLI replaced the old /_delete_chat_item with
    ``/_delete item <chatRef> <itemIds> internal``. Both arguments are
    strictly validated because they become CLI tokens.
    """
    ref = str(chat_ref or "").strip()
    if not re.fullmatch(r"[@#][0-9]{1,20}(?:\(_support(?::[0-9]{1,20})?\))?", ref):
        raise ValueError("invalid chat reference")
    item = str(item_id or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", item):
        raise ValueError("invalid chat item id")
    return f"/_delete item {ref} {item} internal"


def redact_sensitive_text(text: str, max_len: int = 500) -> str:
    """Remove invite links/URLs and bound length before logging errors."""
    if not text:
        return ""
    try:
        redacted = _URL_REDACT_RE.sub("<redacted-link>", str(text))
    except Exception:
        redacted = "<redacted>"
    return redacted[:max_len]


# ── Avatar storage ────────────────────────────────────────────────
AVATAR_DIR = os.getenv("AVATAR_DIR", str(Path(DB_PATH).parent / "avatars"))


def _safe_avatar_path(filename: str) -> Path | None:
    """Resolve a stored avatar basename strictly inside AVATAR_DIR."""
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


def _write_avatar_if_changed(fname: str, raw: bytes) -> bool:
    """Atomically persist an avatar only when its bytes changed."""
    root = Path(AVATAR_DIR)
    try:
        root.mkdir(parents=True, exist_ok=True)
        target = root / fname
        try:
            if (
                target.is_file()
                and not target.is_symlink()
                and target.stat().st_size == len(raw)
                and target.read_bytes() == raw
            ):
                return True
        except OSError:
            pass
        tmp = root / f".{fname}.{os.urandom(4).hex()}.tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(raw)
            os.replace(tmp, target)
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        return True
    except OSError:
        return False


def save_contact_avatar(contact_id: int, image_data_uri: str) -> str:
    """Decode a data URI base64 profile image and save it as a file.

    Returns the relative file name (without directory) or empty string.
    Profile images are E2E-encrypted, small (~15KB), and already client-resized.
    """
    if not image_data_uri or not isinstance(image_data_uri, str):
        return ""
    if not image_data_uri.startswith("data:"):
        return ""
    try:
        # data:image/jpg;base64,XXXX
        head, _, b64 = image_data_uri.partition(",")
        if not b64:
            return ""
        mtype_match = re.match(r"data:image/([a-zA-Z0-9+.-]+);base64", head)
        ext = mtype_match.group(1).lower() if mtype_match else "jpg"
        if ext in ("jpeg", "jpg"):
            ext = "jpg"
        elif ext in ("svg+xml", "svg"):
            return ""
        elif ext not in ("png", "gif", "webp", "bmp"):
            ext = "jpg"
        if len(b64) > 4_000_000:
            return ""

        import base64 as _b64

        raw = _b64.b64decode(b64, validate=False)
        # Guard: only store reasonable-sized profile pictures
        if len(raw) > 2_000_000:  # 2 MB cap
            return ""

        fname = f"contact_{int(contact_id)}.{ext}"
        if not _write_avatar_if_changed(fname, raw):
            return ""
        return fname
    except Exception as e:
        log.warning("save_contact_avatar failed for contact %s: %s", contact_id, e)
        return ""


def make_simplex_image_preview(
    file_path: str, max_dim: int = 400, max_data_size: int = 13000
) -> str:
    """Build a SimpleX-compatible inline image preview (data URI).

    From the SimpleX source code (apps/ios and apps/multiplatform),
    the official clients use:
    - MIME type "data:image/jpg;base64,..." (NOT "jpeg")
    - maxDataSize = 14000 bytes (Android) or MAX_IMAGE_SIZE for full images
    - Iterative approach: they shrink the image until the base64 string fits
      under maxDataSize

    We now use max_dim=400 (was 160, too small) and shrink iteratively
    like the official clients, to get larger, more readable previews.

    Returns a "data:image/jpg;base64,..." string, or "" on failure (caller
    should then fall back to sending as a plain file attachment).
    """
    try:
        import base64 as _b64
        import io as _io

        from PIL import Image

        with Image.open(file_path) as img:
            if img.width <= 0 or img.height <= 0 or img.width * img.height > 25_000_000:
                log.warning("make_simplex_image_preview: image dimensions too large")
                return ""
            img = img.convert("RGB")
            # Iterative resize: start with max_dim, reduce if too big
            cur_dim = max_dim
            while cur_dim >= 80:
                img_resized = img.copy()
                img_resized.thumbnail((cur_dim, cur_dim), Image.LANCZOS)
                # Try decreasing quality
                for q in (85, 75, 65, 55, 45, 35):
                    buf = _io.BytesIO()
                    img_resized.save(buf, format="JPEG", quality=q, optimize=True)
                    jpeg = buf.getvalue()
                    b64_str = _b64.b64encode(jpeg).decode("ascii")
                    data_uri = "data:image/jpg;base64," + b64_str
                    if len(data_uri) <= max_data_size:
                        return data_uri
                # Too big even at lowest quality, reduce dimension
                cur_dim = int(cur_dim * 0.7)
            # Last resort: return smallest version
            return "data:image/jpg;base64," + _b64.b64encode(jpeg).decode("ascii")
    except Exception as e:
        log.warning(
            "make_simplex_image_preview failed for %s: %s",
            os.path.basename(file_path),
            type(e).__name__,
        )
        return ""


def _hash_avatar_bytes(raw: bytes) -> str:
    """Return a stable short hash of the raw image bytes.

    Used as the profile fingerprint for OSINT grouping: two members across
    different groups with byte-identical PFPs share the same hash even though
    their `member_id` (and therefore `image_file` basename) differ.
    """
    import hashlib

    return hashlib.sha256(raw).hexdigest()[:32]


def save_member_avatar(member_id, image_data_uri: str) -> tuple[str, str]:
    """Decode base64 data-URI and cache a member profile picture on disk.

    Returns a (filename, content_hash) tuple. Both may be empty strings on
    failure / no-op. The content hash is what OSINT grouping uses to detect
    "same picture across different groups" — `image_file` is unique per
    member_id (SHA1 of member_id) so cannot be used for cross-group matching.
    """
    if not OSINT_ENABLED:
        return "", ""
    if not image_data_uri or not isinstance(image_data_uri, str):
        return "", ""
    if not image_data_uri.startswith("data:"):
        return "", ""
    if not member_id:
        return "", ""
    try:
        head, _, b64 = image_data_uri.partition(",")
        if not b64:
            return "", ""
        mtype_match = re.match(r"data:image/([a-zA-Z0-9+.-]+);base64", head)
        ext = mtype_match.group(1).lower() if mtype_match else "jpg"
        if ext in ("jpeg", "jpg"):
            ext = "jpg"
        elif ext in ("svg+xml", "svg"):
            return "", ""
        elif ext not in ("png", "gif", "webp", "bmp"):
            ext = "jpg"
        if len(b64) > 4_000_000:
            return "", ""
        import base64 as _b64
        import hashlib

        raw = _b64.b64decode(b64, validate=False)
        if len(raw) > 2_000_000:
            return "", ""
        safe = hashlib.sha1(str(member_id).encode("utf-8", "ignore")).hexdigest()[:24]
        fname = f"member_{safe}.{ext}"
        if not _write_avatar_if_changed(fname, raw):
            return "", ""
        return fname, _hash_avatar_bytes(raw)
    except Exception as e:
        log.warning("save_member_avatar failed: %s", type(e).__name__)
        return "", ""


def save_group_avatar(group_id: int, image_data_uri: str) -> str:
    """Decode base64 data-URI and save a group profile picture on disk."""
    if not image_data_uri or not isinstance(image_data_uri, str):
        return ""
    if not image_data_uri.startswith("data:"):
        return ""
    try:
        head, _, b64 = image_data_uri.partition(",")
        if not b64 or len(b64) > 4_000_000:
            return ""
        import base64 as _b64_ga

        raw = _b64_ga.b64decode(b64, validate=False)
        if len(raw) > 2_000_000:
            return ""
        mtype_match = re.match(r"data:image/([a-zA-Z0-9+.-]+);base64", head)
        ext = mtype_match.group(1).lower() if mtype_match else "jpg"
        if ext in ("jpeg", "jpg"):
            ext = "jpg"
        elif ext in ("svg+xml", "svg"):
            return ""
        elif ext not in ("png", "gif", "webp", "bmp"):
            ext = "jpg"
        fname = f"group_{int(group_id)}.{ext}"
        if not _write_avatar_if_changed(fname, raw):
            return ""
        return fname
    except Exception as e:
        log.warning("save_group_avatar failed for group %s: %s", group_id, e)
        return ""


# ── Database (all queries use parameterised placeholders) ─────────
def _connect():
    """Return a crawlerbot DB connection (SQLite default, optional PostgreSQL)."""
    return db_layer.connect()


def _osint_connect():
    """Return the optional OSINT roster connection (same DB in PostgreSQL mode)."""
    return db_layer.connect(osint=True)


def _user_locale(contact_id: int | None) -> str:
    if not contact_id:
        return i18n.DEFAULT_LOCALE
    try:
        conn = _connect()
        try:
            return i18n.get_user_locale(conn, int(contact_id))
        finally:
            conn.close()
    except Exception:
        return i18n.DEFAULT_LOCALE


def _base_member_name(name: str) -> str:
    """Lower-cased display name with SimpleX disambiguation suffix `_N` removed."""
    return re.sub(r"_\d+$", "", (name or "").strip()).lower()


def init_osint_db():
    """Initialize the OSINT roster tables.

    In optional PostgreSQL mode the tables live in the crawlerbot database and
    are created/updated by versioned migrations. In default SQLite mode the
    dedicated osint_roster.db file is used.
    """
    if db_layer.is_postgres():
        db_layer.ensure_migrations()
        log.info("OSINT tables ready in crawlerbot PostgreSQL database")
        return
    conn = _osint_connect()
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS osint_members (
            member_id        TEXT NOT NULL,
            group_id         INTEGER NOT NULL,
            display_group_id INTEGER,
            group_name       TEXT DEFAULT '',
            group_status     TEXT DEFAULT '',
            display_name     TEXT DEFAULT '',
            name_base        TEXT DEFAULT '',
            full_name        TEXT DEFAULT '',
            bio              TEXT DEFAULT '',
            image_file       TEXT DEFAULT '',
            image_hash       TEXT DEFAULT '',
            first_seen       TEXT DEFAULT (datetime('now')),
            last_seen        TEXT DEFAULT (datetime('now')),
            last_status      TEXT DEFAULT '',
            source           TEXT DEFAULT 'roster',
            PRIMARY KEY(member_id, group_id)
        );
        CREATE INDEX IF NOT EXISTS idx_osint_members_name_base ON osint_members(name_base);
        CREATE INDEX IF NOT EXISTS idx_osint_members_display_name ON osint_members(display_name);
        CREATE INDEX IF NOT EXISTS idx_osint_members_group ON osint_members(group_id);
        CREATE INDEX IF NOT EXISTS idx_osint_members_seen ON osint_members(last_seen);

        CREATE TABLE IF NOT EXISTS osint_index_state (
            group_id        INTEGER PRIMARY KEY,
            group_name      TEXT DEFAULT '',
            last_indexed_at TEXT,
            members_count   INTEGER DEFAULT 0,
            status          TEXT DEFAULT '',
            last_error      TEXT DEFAULT ''
        );
    """)
    conn.commit()
    conn.close()
    log.info("OSINT roster DB initialised at %s", OSINT_DB_PATH)


def init_db():
    """Create or upgrade the crawlerbot schema.

    SQLite is the default and uses the idempotent schema and best-effort
    ALTER TABLE steps below; optional PostgreSQL applies versioned migrations.
    """
    if db_layer.is_postgres():
        db_layer.ensure_migrations()
        try:
            _cleanup_conn = _connect()
            try:
                _cleanup_conn.execute(
                    "UPDATE contacts SET image='' WHERE image LIKE 'data:%'"
                )
                _cleanup_conn.commit()
            finally:
                _cleanup_conn.close()
        except Exception as exc:
            log.warning("Legacy contact image cleanup skipped: %s", type(exc).__name__)
        log.info("Database migrations applied on PostgreSQL")
        return
    conn = _connect()
    conn.execute("PRAGMA journal_mode=WAL")
    try:
        conn.execute(
            "ALTER TABLE member_presence ADD COLUMN image_file TEXT DEFAULT ''"
        )
        conn.commit()
    except sqlite3.OperationalError:
        pass
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS groups (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            group_id        INTEGER UNIQUE,
            name            TEXT DEFAULT '',
            full_name       TEXT DEFAULT '',
            description     TEXT DEFAULT '',
            link            TEXT DEFAULT '',
            member_count    INTEGER DEFAULT 0,
            discovered_at   TEXT DEFAULT (datetime('now')),
            last_updated    TEXT DEFAULT (datetime('now')),
            status          TEXT DEFAULT 'joined',
            community_type  TEXT DEFAULT 'unknown',
            member_count_known INTEGER DEFAULT 0,
            msg_total       INTEGER DEFAULT 0,
            img_total       INTEGER DEFAULT 0,
            vid_total       INTEGER DEFAULT 0,
            file_total      INTEGER DEFAULT 0,
            members_joined  INTEGER DEFAULT 0,
            membership_status TEXT DEFAULT '',
            -- MISNOMER: not SimpleX global id. Stores profile_dedup_id ("profile:<sha256 meta>") or rare protocol publicGroupId.
            public_group_id TEXT DEFAULT '',
            group_link_id   TEXT DEFAULT '',
            duplicate_of_group_id INTEGER
        );

        CREATE TABLE IF NOT EXISTS submitted_links (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            link            TEXT UNIQUE NOT NULL,
            submitted_by    TEXT DEFAULT '',
            submitted_at    TEXT DEFAULT (datetime('now')),
            status          TEXT DEFAULT 'pending',
            group_id        INTEGER,
            processing_started_at TEXT,
            attempts        INTEGER DEFAULT 0,
            last_error      TEXT DEFAULT '',
            group_link_id   TEXT DEFAULT ''
        );

        CREATE TABLE IF NOT EXISTS stats (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            total_searches  INTEGER DEFAULT 0,
            total_submitted INTEGER DEFAULT 0,
            started_at      TEXT DEFAULT (datetime('now')),
            bot_address     TEXT DEFAULT '',
            bot_address_short TEXT DEFAULT '',
            last_ping       TEXT DEFAULT (datetime('now'))
        );
        
        -- In case stats table exists from before, safely add last_ping
        -- We will do this via a separate execute later since executescript doesn't catch ignore errors easily
        
        CREATE TABLE IF NOT EXISTS messages (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            group_id    INTEGER,
            contact_id  INTEGER,
            sender      TEXT,
            text        TEXT,
            msg_type    TEXT DEFAULT 'text',
            file_path   TEXT,
            is_captcha  INTEGER DEFAULT 0,
            timestamp   TEXT DEFAULT (datetime('now'))
        );

        CREATE TABLE IF NOT EXISTS contacts (
            contact_id      INTEGER PRIMARY KEY,
            display_name    TEXT DEFAULT '',
            full_name       TEXT DEFAULT '',
            image           TEXT DEFAULT '',
            description     TEXT DEFAULT '',
            connected_at    TEXT DEFAULT (datetime('now')),
            hidden          INTEGER DEFAULT 0
        );

        CREATE TABLE IF NOT EXISTS outbox (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            target_ref  TEXT NOT NULL,
            text        TEXT NOT NULL,
            status      TEXT DEFAULT 'pending',
            created_at  TEXT DEFAULT (datetime('now'))
        );

        -- /notify: saved searches + notifications.
        -- event-driven matching (group discovery/update), delivered by a worker.
        CREATE TABLE IF NOT EXISTS notify_subscriptions (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            contact_id  INTEGER NOT NULL,
            query       TEXT NOT NULL,
            created_at  TEXT DEFAULT (datetime('now')),
            UNIQUE(contact_id, query)
        );
        CREATE TABLE IF NOT EXISTS notify_sent (
            contact_id  INTEGER NOT NULL,
            cluster_key INTEGER NOT NULL,
            sent_at     TEXT DEFAULT (datetime('now')),
            PRIMARY KEY (contact_id, cluster_key)
        );
        CREATE TABLE IF NOT EXISTS notify_outbox (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            contact_id  INTEGER NOT NULL,
            text        TEXT NOT NULL,
            status      TEXT DEFAULT 'pending',
            attempts    INTEGER DEFAULT 0,
            created_at  TEXT DEFAULT (datetime('now'))
        );

        CREATE TABLE IF NOT EXISTS group_activity (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            group_id    INTEGER,
            event_type  TEXT DEFAULT 'msg',
            ts          TEXT DEFAULT (datetime('now'))
        );

        CREATE TABLE IF NOT EXISTS member_presence (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            member_id   TEXT,
            group_id    INTEGER,
            group_name  TEXT DEFAULT '',
            display_name TEXT DEFAULT '',
            full_name   TEXT DEFAULT '',
            bio         TEXT DEFAULT '',
            image_file  TEXT DEFAULT '',
            image_hash  TEXT DEFAULT '',
            first_seen  TEXT DEFAULT (datetime('now')),
            last_seen   TEXT DEFAULT (datetime('now')),
            last_status TEXT DEFAULT '',
            UNIQUE(member_id, group_id)
        );

        CREATE TABLE IF NOT EXISTS group_alias_links (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            canonical_group_id INTEGER,
            group_id    INTEGER,
            link        TEXT DEFAULT '',
            group_link_id TEXT DEFAULT '',
            discovered_at TEXT DEFAULT (datetime('now'))
        );

        CREATE TABLE IF NOT EXISTS group_review_events (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            group_id    INTEGER,
            status      TEXT DEFAULT '',
            member_count INTEGER DEFAULT 0,
            note        TEXT DEFAULT '',
            ts          TEXT DEFAULT (datetime('now'))
        );

        CREATE TABLE IF NOT EXISTS commands (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            command     TEXT NOT NULL,
            status      TEXT DEFAULT 'pending',
            created_at  TEXT DEFAULT (datetime('now')),
            processing_started_at TEXT,
            attempts    INTEGER DEFAULT 0,
            last_error  TEXT DEFAULT ''
        );

        INSERT OR IGNORE INTO stats (id) VALUES (1);
    """)

    # Safe migration for bot_address_short
    try:
        conn.execute("ALTER TABLE stats ADD COLUMN bot_address_short TEXT DEFAULT ''")
        conn.commit()
    except sqlite3.OperationalError:
        pass  # Column already exists

    # Safe migration for ranking columns in contacts
    try:
        conn.execute("ALTER TABLE contacts ADD COLUMN accept_rank INTEGER DEFAULT 0")
        conn.commit()
    except sqlite3.OperationalError:
        pass
    try:
        conn.execute("ALTER TABLE contacts ADD COLUMN rank_name TEXT DEFAULT NULL")
        conn.commit()
    except sqlite3.OperationalError:
        pass
    try:
        conn.execute("ALTER TABLE groups ADD COLUMN duplicate_of_group_id INTEGER")
        conn.commit()
    except sqlite3.OperationalError:
        pass

    # Safe migration for last_ping
    try:
        conn.execute(
            "ALTER TABLE stats ADD COLUMN last_ping TEXT DEFAULT (datetime('now'))"
        )
        conn.commit()
    except sqlite3.OperationalError:
        pass  # Column already exists

    # Safe migration for hidden contacts
    try:
        conn.execute("ALTER TABLE contacts ADD COLUMN hidden INTEGER DEFAULT 0")
        conn.commit()
    except sqlite3.OperationalError:
        pass  # Column already exists

    # Safe migration for image_file (avatar file path)
    try:
        conn.execute("ALTER TABLE contacts ADD COLUMN image_file TEXT DEFAULT ''")
        conn.commit()
    except sqlite3.OperationalError:
        pass

    # Safe migration for chat_item_id on messages
    try:
        conn.execute("ALTER TABLE messages ADD COLUMN chat_item_id INTEGER")
        conn.commit()
    except sqlite3.OperationalError:
        pass  # Column already exists

    # Safe migration for deleted_from_cli on messages (keeps 42h analytics data after CLI purge)
    try:
        conn.execute(
            "ALTER TABLE messages ADD COLUMN deleted_from_cli INTEGER DEFAULT 0"
        )
        conn.commit()
    except sqlite3.OperationalError:
        pass

    try:
        conn.execute(
            "ALTER TABLE submitted_links ADD COLUMN rewarded INTEGER DEFAULT 0"
        )
        conn.commit()
    except sqlite3.OperationalError:
        pass

    # Safe migration for short_descr on groups
    try:
        conn.execute("ALTER TABLE groups ADD COLUMN short_descr TEXT DEFAULT ''")
        conn.commit()
    except sqlite3.OperationalError:
        pass

    # Safe migrations for richer group state/dedup fields
    for stmt in [
        "ALTER TABLE groups ADD COLUMN membership_status TEXT DEFAULT ''",
        "ALTER TABLE groups ADD COLUMN public_group_id TEXT DEFAULT ''",  # misnomer: profile_dedup_id
        "ALTER TABLE groups ADD COLUMN group_link_id TEXT DEFAULT ''",
        "ALTER TABLE groups ADD COLUMN duplicate_of_group_id INTEGER",
    ]:
        try:
            conn.execute(stmt)
            conn.commit()
        except sqlite3.OperationalError:
            pass

    # Safe migrations for columns referenced by queries but historically only
    # present in databases upgraded from very old versions. Without these,
    # a FRESH database would crash with "no such column" on the first
    # search/stats/contacts query.
    for stmt in [
        "ALTER TABLE groups ADD COLUMN hidden INTEGER DEFAULT 0",
        "ALTER TABLE groups ADD COLUMN has_directory_captcha INTEGER DEFAULT 0",
        "ALTER TABLE contacts ADD COLUMN closed_at TEXT DEFAULT ''",
        "ALTER TABLE contacts ADD COLUMN ignored INTEGER DEFAULT 0",
        "ALTER TABLE groups ADD COLUMN image_file TEXT DEFAULT ''",
        "ALTER TABLE contacts ADD COLUMN rate_limit_exempt INTEGER DEFAULT 0",
        "ALTER TABLE groups ADD COLUMN banned INTEGER DEFAULT 0",
        "ALTER TABLE member_presence ADD COLUMN image_hash TEXT DEFAULT ''",
    ]:
        try:
            conn.execute(stmt)
            conn.commit()
        except sqlite3.OperationalError:
            pass

    # Member name/bio change history (written by upsert_member_presence).
    # Old databases may already have it; fresh ones need it.
    conn.execute("""
        CREATE TABLE IF NOT EXISTS member_name_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            member_id   TEXT,
            group_id    INTEGER,
            old_display_name TEXT DEFAULT '',
            new_display_name TEXT DEFAULT '',
            old_full_name    TEXT DEFAULT '',
            new_full_name    TEXT DEFAULT '',
            old_bio          TEXT DEFAULT '',
            new_bio          TEXT DEFAULT '',
            changed_at  TEXT DEFAULT (datetime('now'))
        )
    """)
    conn.commit()

    # Safe migrations for worker retry bookkeeping
    for stmt in [
        # NOTE: send-confirmation outcome visible in the web UI (honest outbox)
        "ALTER TABLE outbox ADD COLUMN last_error TEXT DEFAULT ''",
        "ALTER TABLE submitted_links ADD COLUMN processing_started_at TEXT",
        "ALTER TABLE submitted_links ADD COLUMN attempts INTEGER DEFAULT 0",
        "ALTER TABLE submitted_links ADD COLUMN last_error TEXT DEFAULT ''",
        "ALTER TABLE submitted_links ADD COLUMN group_link_id TEXT DEFAULT ''",
        "ALTER TABLE commands ADD COLUMN processing_started_at TEXT",
        "ALTER TABLE commands ADD COLUMN attempts INTEGER DEFAULT 0",
        "ALTER TABLE commands ADD COLUMN last_error TEXT DEFAULT ''",
        "ALTER TABLE groups ADD COLUMN intro_sent_at TEXT",
        "ALTER TABLE groups ADD COLUMN intro_last_error TEXT DEFAULT ''",
        "ALTER TABLE groups ADD COLUMN my_member_id INTEGER",
        "ALTER TABLE groups ADD COLUMN bot_display_name TEXT DEFAULT ''",
        "ALTER TABLE groups ADD COLUMN member_role TEXT DEFAULT ''",
        "ALTER TABLE groups ADD COLUMN is_channel INTEGER DEFAULT 0",
        "ALTER TABLE groups ADD COLUMN community_type TEXT DEFAULT 'unknown'",
        "ALTER TABLE groups ADD COLUMN member_count_known INTEGER DEFAULT 0",
        "CREATE TABLE IF NOT EXISTS group_votes (id INTEGER PRIMARY KEY AUTOINCREMENT, group_id INTEGER NOT NULL, contact_id INTEGER NOT NULL, vote TEXT NOT NULL, chat_item_id TEXT, timestamp TEXT DEFAULT (datetime('now')), UNIQUE(group_id, contact_id))",
        "CREATE TABLE IF NOT EXISTS captcha_pending (id INTEGER PRIMARY KEY AUTOINCREMENT, group_id INTEGER NOT NULL, image_path TEXT NOT NULL DEFAULT '', text_hint TEXT DEFAULT '', status TEXT DEFAULT 'pending', created_at TEXT DEFAULT (datetime('now')))",
        "ALTER TABLE groups ADD COLUMN last_chat_item_id INTEGER DEFAULT 0",
        "ALTER TABLE submitted_links ADD COLUMN next_attempt_at TEXT",
        "ALTER TABLE submitted_links ADD COLUMN last_attempt_at TEXT",
    ]:
        try:
            conn.execute(stmt)
            conn.commit()
        except sqlite3.OperationalError:
            pass

    # Collapse duplicate pending raw commands before adding the unique pending/in-progress guard.
    # Duplicated /_leave commands were the main reason duplicate cleanup got stuck/backlogged.
    try:
        conn.execute("""
            DELETE FROM commands
            WHERE status='pending'
              AND id NOT IN (SELECT MIN(id) FROM commands WHERE status='pending' GROUP BY command)
        """)
        conn.commit()
    except Exception:
        pass

    # Indexes for fast queries. Each statement is attempted independently so
    # one legacy duplicate/unsupported index cannot skip all remaining ones.
    index_statements = [
        "CREATE INDEX IF NOT EXISTS idx_messages_group_ts ON messages(group_id, timestamp)",
        "CREATE INDEX IF NOT EXISTS idx_messages_cli_del ON messages(deleted_from_cli, chat_item_id)",
        "CREATE INDEX IF NOT EXISTS idx_group_activity_group_ts ON group_activity(group_id, ts)",
        "CREATE INDEX IF NOT EXISTS idx_member_presence_member ON member_presence(member_id, display_name)",
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_group_alias_links_unique_link ON group_alias_links(link)",
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_review_events_unique_state ON group_review_events(group_id, status, member_count, note)",
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_pending_intro_cmd ON commands(command) WHERE status IN ('pending','in_progress') AND command LIKE '/_send #%'",
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_commands_pending_unique ON commands(command) WHERE status IN ('pending','in_progress')",
        "CREATE INDEX IF NOT EXISTS idx_groups_glid ON groups(group_link_id)",
        "CREATE INDEX IF NOT EXISTS idx_groups_link ON groups(link)",
        "CREATE INDEX IF NOT EXISTS idx_group_alias_links_group_id ON group_alias_links(group_id)",
        "CREATE INDEX IF NOT EXISTS idx_group_alias_links_canonical ON group_alias_links(canonical_group_id)",
        "CREATE INDEX IF NOT EXISTS idx_group_alias_links_glid ON group_alias_links(group_link_id)",
        "CREATE INDEX IF NOT EXISTS idx_submitted_links_group_id ON submitted_links(group_id)",
        "CREATE INDEX IF NOT EXISTS idx_submitted_links_glid ON submitted_links(group_link_id)",
        "CREATE INDEX IF NOT EXISTS idx_submitted_links_status ON submitted_links(status)",
        "CREATE INDEX IF NOT EXISTS idx_submitted_links_next_attempt ON submitted_links(status, next_attempt_at)",
        "CREATE INDEX IF NOT EXISTS idx_messages_timestamp ON messages(timestamp)",
        "CREATE INDEX IF NOT EXISTS idx_group_activity_ts ON group_activity(ts)",
        "CREATE INDEX IF NOT EXISTS idx_notify_outbox_status ON notify_outbox(status, id)",
        "CREATE INDEX IF NOT EXISTS idx_outbox_status ON outbox(status, target_ref, id)",
        "CREATE INDEX IF NOT EXISTS idx_commands_status ON commands(status, id)",
    ]
    for stmt in index_statements:
        try:
            conn.execute(stmt)
        except sqlite3.Error as exc:
            log.warning("SQLite index setup skipped (%s): %s", stmt.split()[5], exc)
    try:
        conn.commit()
    except Exception:
        pass

    # FTS5 index for group search
    conn.execute("""
        CREATE VIRTUAL TABLE IF NOT EXISTS groups_fts USING fts5(
            name, full_name, description, link,
            content='groups', content_rowid='id'
        )
    """)
    conn.executescript("""
        DROP TRIGGER IF EXISTS groups_ai;
        DROP TRIGGER IF EXISTS groups_ad;
        DROP TRIGGER IF EXISTS groups_au;
        CREATE TRIGGER groups_ai AFTER INSERT ON groups BEGIN
            INSERT INTO groups_fts(rowid, name, full_name, description, link)
            VALUES (new.id, new.name, new.full_name, new.description, new.link);
        END;
        CREATE TRIGGER groups_ad AFTER DELETE ON groups BEGIN
            INSERT INTO groups_fts(groups_fts, rowid, name, full_name, description, link)
            VALUES ('delete', old.id, old.name, old.full_name, old.description, old.link);
        END;
        CREATE TRIGGER groups_au AFTER UPDATE ON groups BEGIN
            INSERT INTO groups_fts(groups_fts, rowid, name, full_name, description, link)
            VALUES ('delete', old.id, old.name, old.full_name, old.description, old.link);
            INSERT INTO groups_fts(rowid, name, full_name, description, link)
            VALUES (new.id, new.name, new.full_name, new.description, new.link);
        END;
    """)
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS scrape_contacts (
            contact_id      INTEGER PRIMARY KEY,
            label           TEXT DEFAULT '',
            page_size       INTEGER DEFAULT 10,
            next_offset     INTEGER DEFAULT 10,
            active          INTEGER DEFAULT 1,
            started_at      TEXT DEFAULT (datetime('now')),
            last_seen_at    TEXT,
            last_command_at TEXT,
            done_at         TEXT,
            notes           TEXT DEFAULT ''
        );

        CREATE TABLE IF NOT EXISTS directory_import_runs (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            started_at      TEXT DEFAULT (datetime('now')),
            finished_at     TEXT,
            status          TEXT DEFAULT 'running',
            entries_count   INTEGER DEFAULT 0,
            new_links       INTEGER DEFAULT 0,
            error           TEXT DEFAULT ''
        );

        CREATE TABLE IF NOT EXISTS export_rate_limits (
            contact_id      INTEGER PRIMARY KEY,
            last_export_at  TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS user_reports (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            contact_id      INTEGER NOT NULL,
            group_name_low  TEXT NOT NULL,
            reported_at     TEXT DEFAULT (datetime('now'))
        );
    """)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_user_reports_contact_group ON user_reports(contact_id, group_name_low)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_scrape_contacts_active ON scrape_contacts(active)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_directory_import_runs_started ON directory_import_runs(started_at DESC)"
    )
    # /exportdatabase weekly rate limit table. Some previous builds created an older/broken table,
    # so keep explicit migrations here instead of relying only on CREATE TABLE.
    conn.execute(
        "CREATE TABLE IF NOT EXISTS export_rate_limits (contact_id INTEGER PRIMARY KEY, last_export_at TEXT)"
    )
    try:
        conn.execute("ALTER TABLE export_rate_limits ADD COLUMN last_export_at TEXT")
    except sqlite3.OperationalError:
        pass
    # Schema for the default SQLite backend (optional PostgreSQL uses
    # versioned migrations in migrations/postgres/).
    for stmt in [
        "ALTER TABLE contacts ADD COLUMN language TEXT DEFAULT ''",
        """CREATE TABLE IF NOT EXISTS managed_links (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            link_type TEXT NOT NULL,
            component TEXT NOT NULL,
            owner_id TEXT NOT NULL DEFAULT '',
            group_id INTEGER,
            link_id TEXT NOT NULL DEFAULT '',
            full_link TEXT NOT NULL DEFAULT '',
            short_link TEXT NOT NULL DEFAULT '',
            state TEXT NOT NULL DEFAULT 'active',
            publication_authorized INTEGER NOT NULL DEFAULT 0,
            accept_member_role TEXT DEFAULT '',
            community_type TEXT DEFAULT 'unknown',
            join_role TEXT DEFAULT 'unknown',
            provenance TEXT DEFAULT 'managed',
            is_managed INTEGER DEFAULT 1,
            verification_state TEXT DEFAULT 'unknown',
            availability_state TEXT DEFAULT 'unknown',
            contributor_publication_authorized INTEGER DEFAULT 0,
            public_evidence TEXT DEFAULT '',
            created_at TEXT DEFAULT (datetime('now')),
            last_checked_at TEXT,
            revoked_at TEXT,
            metadata TEXT DEFAULT '',
            UNIQUE(link_type, component, owner_id, link_id)
        )""",
        """CREATE TABLE IF NOT EXISTS managed_link_actions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            component TEXT NOT NULL,
            action TEXT NOT NULL,
            group_id INTEGER,
            requested_at TEXT DEFAULT (datetime('now')),
            started_at TEXT,
            completed_at TEXT,
            status TEXT NOT NULL DEFAULT 'pending',
            attempts INTEGER NOT NULL DEFAULT 0,
            result TEXT DEFAULT '',
            last_error TEXT DEFAULT '',
            join_role TEXT DEFAULT '',
            contributor_publication_authorized INTEGER DEFAULT 0
        )""",
        """CREATE TABLE IF NOT EXISTS managed_group_publications (
            component TEXT NOT NULL,
            group_id INTEGER NOT NULL,
            publication_authorized INTEGER NOT NULL DEFAULT 0,
            authorized_at TEXT,
            updated_at TEXT DEFAULT (datetime('now')),
            PRIMARY KEY(component, group_id)
        )""",
        """CREATE TABLE IF NOT EXISTS read_state (
            chat_type TEXT NOT NULL,
            chat_id INTEGER NOT NULL,
            last_seen_msg_id INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT DEFAULT (datetime('now')),
            PRIMARY KEY (chat_type, chat_id)
        )""",
    ]:
        try:
            conn.execute(stmt)
            conn.commit()
        except sqlite3.OperationalError:
            pass

    # Managed-link indexes are created after the managed_* tables exist.
    # Legacy databases had a partial unique index allowing only one active
    # link per component/community; channels/groups can have multiple known
    # links (managed or discovered), so replace it with a non-unique index and
    # enforce protocol constraints in application logic.
    for stmt in (
        "DROP INDEX IF EXISTS idx_managed_links_active_group",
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
    ):
        try:
            conn.execute(stmt)
        except sqlite3.Error:
            pass
    for stmt in (
        "CREATE INDEX IF NOT EXISTS idx_managed_links_owner ON managed_links(link_type, component, owner_id)",
        "CREATE INDEX IF NOT EXISTS idx_managed_links_state ON managed_links(state)",
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_managed_links_active_address ON managed_links(link_type, component) WHERE link_type='address' AND state='active'",
        "CREATE INDEX IF NOT EXISTS idx_managed_links_group_active ON managed_links(component, group_id, state)",
        "CREATE INDEX IF NOT EXISTS idx_managed_links_public ON managed_links(link_type, state, publication_authorized)",
        "CREATE INDEX IF NOT EXISTS idx_managed_link_actions_pending ON managed_link_actions(component, status, id)",
    ):
        try:
            conn.execute(stmt)
        except sqlite3.Error as exc:
            log.warning("SQLite managed-link index skipped: %s", exc)

    try:
        # Remove legacy profile image data URIs from contacts.image (avatar
        # files are stored separately under AVATAR_DIR image_file basenames).
        conn.execute("UPDATE contacts SET image='' WHERE image LIKE 'data:%'")
    except sqlite3.Error as exc:
        log.warning("Legacy contact image cleanup skipped: %s", type(exc).__name__)
    conn.commit()
    conn.close()
    log.info("Database initialised at %s", DB_PATH)


def canonicalize_link_for_storage(raw: str) -> str:
    """Normalize SimpleX links before storing/aliasing.

    - removes whitespace and common glued suffixes (`Added`, prose after `%7D`)
    - converts simplex.chat/contact to simplex:/contact for display de-duplication
    - keeps short /g# links conservative via clean_link()
    """
    link = sanitize(clean_link(raw or ""), 4096)
    if not link:
        return ""
    # Reject control characters/newlines/quotes before storing (defense in
    # depth against command injection into the SimpleX CLI).
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in link):
        return ""
    if any(ch in link for ch in ('"', "'", "`", ";", "|")):
        return ""
    # Remove any repeated legacy suffixes left by old scraping.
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


def _extract_group_link_id(link: str) -> str:
    if not link:
        return ""
    try:
        decoded = urllib.parse.unquote(link)
    except Exception:
        decoded = link
    m = re.search(
        r'groupLinkId["\']?\s*[:=]\s*["\']?([A-Za-z0-9_\-+=/]+)', decoded, re.IGNORECASE
    )
    if m:
        return m.group(1)
    # fallback for partially truncated / percent-encoded data payloads
    m = re.search(r"groupLinkId%22%3A%22([A-Za-z0-9_\-]+(?:%3D)*)", link, re.IGNORECASE)
    if m:
        try:
            return urllib.parse.unquote(m.group(1))
        except Exception:
            return m.group(1)
    return ""


def _is_short_group_link(link: str) -> bool:
    """True for SimpleX short group/channel invite links (/g# or /c#)."""
    return _is_short_community_link(link)


def _is_long_contact_link(link: str) -> bool:
    """True for long simplex:/contact# (or https contact) forms — NOT short links."""
    if not link:
        return False
    if _is_short_community_link(link):
        return False
    low = link.lower()
    return (
        "simplex:/contact#" in low
        or "/contact#" in low
        or "simplex.chat/contact" in low
    )


def _prefer_short_over_long(candidate: str, existing: str = "") -> str:
    """If either candidate or existing is a short community link, prefer it."""
    c = (candidate or "").strip()
    e = (existing or "").strip()
    if _is_short_group_link(c):
        return c
    if _is_short_group_link(e):
        return e
    return c or e


def _resolve_submitted_link_for_join(
    via_link: str, existing_group_link: str = ""
) -> str:
    """Recover the invite link STRING we submitted for this join.

    PROJECT RULE (critical): group_link_id identifies a SINGLE INVITE,
    NOT the group. Never use it for dedup, searchlink, canonical, or "same group".
    Same remote group can have many invites → many different groupLinkIds.

    Resolution mechanism:
      - Extract group_link_id from the LONG via link (the event's viaGroupLinkUri).
      - Look up the SHORT /g# link in submitted_links by group_link_id.
      - This is a 1-to-1 JOIN: same group_link_id = same invite = same submitted link.
      - Never pick "any connecting short". Empty > wrong.
    """
    via = (via_link or "").strip()
    existing = (existing_group_link or "").strip()
    # Invite-level id from long via only (NOT a group identity)
    invite_id = _extract_group_link_id(via) if via else ""
    if invite_id:
        conn = _connect()
        try:
            row = conn.execute(
                """
                SELECT link FROM submitted_links
                WHERE group_link_id = ?
                  AND status IN ('connecting','requested','processing')
                ORDER BY id DESC LIMIT 1
                """,
                (invite_id,),
            ).fetchone()
            if row and row["link"]:
                return row["link"]
        finally:
            conn.close()
    if _is_short_group_link(existing):
        return existing
    return ""


def _norm_group_text(value: str, max_len: int = 2000) -> str:
    return re.sub(r"\s+", " ", sanitize(value or "", max_len).strip().lower())


# =============================================================================
# PROFILE DEDUP KEY  vs  SimpleX IDs  (READ THIS BEFORE TOUCHING THE DEDUP LOGIC)
# =============================================================================
# SimpleX does NOT assign a global identifier to normal P2P groups.
# - groupId / GroupId: LOCAL to that client's database only (the same group has
#   different groupIds on different clients).
# - group_link_id / link: they identify a LINK, not the group (N links per 1 group).
# - GroupKeys.publicGroupId (protocol): only some public/relay groups have it;
#   for typical P2P groups groupKeys = Nothing → field ABSENT. Do NOT use it as if
#   it always existed.
#
# The SQLite column is still called `public_group_id` for HISTORICAL reasons
# (misleading name). Its REAL meaning is:
#   profile_dedup_id = "profile:" + sha256(name|full_name|description|short_descr)
# i.e. a hash LOCAL to this bot over the profile metadata, NOT a SimpleX network ID.
#
# Limitations:
# - Two different groups with identical metadata → same hash (false positive).
# - Same group if the admin changes the description → different hash (false negative).
# - group_link_id must NOT be used as a group id.
# =============================================================================


def _profile_dedup_key(
    name: str, full_name: str, description: str, short_descr: str
) -> str:
    """Local hash of the profile metadata (sha256 hex). NOT a SimpleX ID.

    Only used to build profile_dedup_id (= "profile:" + this hash), stored in
    the DB column historically called public_group_id.
    Do not include the link: one group can have many links.
    """
    n = _norm_group_text(name, 300)
    f = _norm_group_text(full_name, 300)
    d = _norm_group_text(description, 4000)
    s = _norm_group_text(short_descr, 1000)
    if not n:
        return ""
    return hashlib.sha256(
        f"{n}|{f}|{d}|{s}".encode("utf-8", errors="ignore")
    ).hexdigest()


def _profile_dedup_id(
    name: str, full_name: str, description: str, short_descr: str
) -> str:
    """Local dedup ID: 'profile:<hash>'. Empty when metadata is insufficient.

    This is what we store in groups.public_group_id (a misleading column
    name). Do not confuse with the protocol's GroupKeys.publicGroupId.
    """
    key = _profile_dedup_key(name, full_name, description, short_descr)
    return f"profile:{key}" if key else ""


def _simplex_protocol_public_group_id(
    gi: dict | None, profile: dict | None = None
) -> str:
    """Protocol field GroupKeys.publicGroupId when present; usually EMPTY on P2P.

    Never invent values. When absent, the caller must use _profile_dedup_id().
    """
    gi = gi or {}
    profile = profile or {}
    gk = gi.get("groupKeys") or {}
    if not isinstance(gk, dict):
        gk = {}
    raw = gk.get("publicGroupId") or profile.get("publicGroupId") or ""
    return (raw or "").strip() if isinstance(raw, str) else ""


def _group_community_type_arg(gi: dict | None) -> str:
    """Return verified CLI community type for storage, or empty to preserve old."""
    ctype, verified = community.community_type_from_cli(gi)
    return ctype if verified else ""


def _group_member_count(gi: dict | None, ctype: str) -> tuple[int, bool]:
    """Extract available member/subscriber count without inventing zero stats."""
    if not isinstance(gi, dict):
        return 0, False
    summary = gi.get("groupSummary")
    if not isinstance(summary, dict):
        return 0, False
    if community.normalize_community_type(ctype) == community.COMMUNITY_CHANNEL:
        # SimpleX channel subscriber count is publicMemberCount; currentMembers
        # is only the locally known roster, not subscriber total.
        val = summary.get("publicMemberCount")
        if isinstance(val, int) and not isinstance(val, bool) and val >= 0:
            return val, True
        return 0, False
    val = summary.get("currentMembers")
    if isinstance(val, int) and not isinstance(val, bool) and val >= 0:
        return val, True
    return 0, False


def _update_group_member_count_from_gi(gi: dict | None, gid: int) -> None:
    """Update stored member/subscriber count from a GroupInfo payload safely.

    Channels use publicMemberCount; unknown relay community types are not
    overwritten with the locally known roster size.
    """
    if not gid or not isinstance(gi, dict):
        return
    ctype = _group_community_type_arg(gi)
    if not ctype:
        try:
            conn_t = _connect()
            try:
                row_t = conn_t.execute(
                    "SELECT COALESCE(community_type,'unknown') AS community_type FROM groups WHERE group_id=?",
                    (int(gid),),
                ).fetchone()
                if row_t:
                    ctype = community.normalize_community_type(row_t["community_type"])
            finally:
                conn_t.close()
        except Exception:
            ctype = ""
    if not ctype:
        profile = gi.get("groupProfile")
        if isinstance(profile, dict) and isinstance(profile.get("publicGroup"), dict):
            ctype = community.normalize_community_type(
                profile["publicGroup"].get("groupType")
            )
    if ctype == community.COMMUNITY_UNKNOWN:
        profile = gi.get("groupProfile")
        if (
            isinstance(profile, dict)
            and isinstance(profile.get("publicGroup"), dict)
            and str(profile["publicGroup"].get("groupType") or "").strip()
        ):
            # Explicit unknown/new group type: do not guess subscriber counts.
            return
        if gi.get("useRelays") is True:
            return
    count, known = _group_member_count(gi, ctype)
    if not known:
        return
    conn = _connect()
    try:
        conn.execute(
            "UPDATE groups SET member_count=?, member_count_known=1, last_updated=datetime('now') "
            "WHERE group_id=? AND status NOT IN ('deleted','leaving','left')",
            (int(count), int(gid)),
        )
        conn.commit()
    finally:
        conn.close()


def _status_rank(status: str) -> int:
    return {
        "joined": 0,
        "pending_review": 1,
        "pending_approval": 2,
        "left": 3,
        "duplicate": 4,
    }.get(status or "", 8)


def _member_status_rank(ms: str) -> int:
    return {
        "connected": 0,
        "introduced": 1,
        "accepted": 2,
        "announced": 3,
        "left": 4,
        "removed": 5,
        "deleted": 6,
    }.get(ms or "", 8)


def _choose_existing_canonical(
    conn, group_id: int, public_group_id: str, group_link_id: str = ""
):
    """Find an existing canonical row with the same LOCAL profile_dedup_id.

    The `public_group_id` parameter = DB column value (misnomer) = usually
    this bot's own profile:<hash>, NOT a global SimpleX ID.
    Match ONLY on that string. Do NOT use group_link_id (it is per-link).
    Returns canonical group_id (local crawler DB) or None.
    """
    if not public_group_id:
        return None
    # Check by public_group_id (profile hash) — the only correct way
    row = conn.execute(
        """
        SELECT group_id FROM groups
        WHERE public_group_id = ? AND group_id != ?
          AND status != 'deleted'
          AND duplicate_of_group_id IS NULL
        ORDER BY CASE WHEN status='joined' THEN 0
                      WHEN status IN ('pending_review','pending_approval') THEN 1
                      ELSE 2 END,
                 member_count DESC, id ASC
        LIMIT 1
    """,
        (public_group_id, group_id),
    ).fetchone()
    if row:
        return row["group_id"]
    # NOTE: Fallback — if all groups with same profile are duplicates
    # (no canonical available), find the one with best status among ALL of them
    if public_group_id:
        row = conn.execute(
            """
            SELECT group_id FROM groups
            WHERE public_group_id = ? AND group_id != ?
              AND status != 'deleted'
            ORDER BY CASE WHEN status='joined' THEN 0
                          WHEN status IN ('pending_review','pending_approval') THEN 1
                          WHEN status='left' THEN 2
                          ELSE 3 END,
                     member_count DESC, id ASC
            LIMIT 1
        """,
            (public_group_id, group_id),
        ).fetchone()
        if row:
            return row["group_id"]
    # NOTE: NAME fallback (case-insensitive).
    # If the admin changed the group description, the profile_dedup_key changes
    # and the bot no longer recognizes the group as a duplicate. As a last
    # fallback we search by name. This prevents the same group from being joined
    # multiple times just because its description changed.
    # Extracting the name from public_group_id (format profile:hash) is not possible,
    # so the name is passed as a separate parameter.
    return None  # profile-only match; upsert_group may still try exact-link lookup


def _find_canonical_by_known_link(
    conn, group_id: int, link: str, group_link_id: str = ""
):
    """Find an existing canonical group by the EXACT SAME LINK.
    Same link = same group, plain and simple.
    When the bot rejoins with a link that was already associated with a group
    in submitted_links or group_alias_links, it is the same group.
    Update the existing group instead of creating a new one.

    NOTE: ALSO search groups.link for exact match.
    When the SimpleX CLI caches different display names for the same link
    (the same group appearing under different cached titles), the bot ends up
    with N different group_id rows sharing one link. We recognize them as the
    same group by searching groups.link for an exact match.
    """
    if not link:
        return None
    # NOTE: first search groups.link for an EXACT match.
    # This catches the case where the SimpleX CLI recycled the connection
    # with a different cached name (e.g. the link belongs to one group but the cached name is another's).
    if "/g#" in link:
        row = conn.execute(
            """
            SELECT COALESCE(g.duplicate_of_group_id, g.group_id) as canon_gid
            FROM groups g
            WHERE g.link = ? AND g.group_id != ?
              AND g.status != 'deleted'
            ORDER BY CASE WHEN g.status='joined' THEN 0
                          WHEN g.status IN ('pending_review','pending_approval') THEN 1
                          WHEN g.status='left' THEN 2
                          ELSE 3 END,
                     g.member_count DESC, g.id ASC
            LIMIT 1
        """,
            (link, group_id),
        ).fetchone()
        if row and row["canon_gid"]:
            return row["canon_gid"]
    # Search for an EXACT link in submitted_links
    row = conn.execute(
        """
        SELECT COALESCE(g.duplicate_of_group_id, g.group_id) as canon_gid
        FROM submitted_links s
        JOIN groups g ON g.group_id = s.group_id
        WHERE s.link = ? AND s.group_id IS NOT NULL AND s.group_id != ?
          AND g.status != 'deleted'
        ORDER BY CASE WHEN g.status='joined' THEN 0
                      WHEN g.status IN ('pending_review','pending_approval') THEN 1
                      WHEN g.status='left' THEN 2
                      ELSE 3 END,
                 g.member_count DESC, g.id ASC
        LIMIT 1
    """,
        (link, group_id),
    ).fetchone()
    if row and row["canon_gid"]:
        return row["canon_gid"]
    # Search for an EXACT link in group_alias_links
    row = conn.execute(
        """
        SELECT COALESCE(g.duplicate_of_group_id, g.group_id) as canon_gid
        FROM group_alias_links gal
        JOIN groups g ON g.group_id = COALESCE(gal.canonical_group_id, gal.group_id)
        WHERE gal.link = ? AND COALESCE(gal.canonical_group_id, gal.group_id) != ?
          AND g.status != 'deleted'
        ORDER BY CASE WHEN g.status='joined' THEN 0
                      WHEN g.status IN ('pending_review','pending_approval') THEN 1
                      WHEN g.status='left' THEN 2
                      ELSE 3 END,
                 g.member_count DESC, g.id ASC
        LIMIT 1
    """,
        (link, group_id),
    ).fetchone()
    if row and row["canon_gid"]:
        return row["canon_gid"]

    return None


def _role_score(status: str, membership_status: str, member_role: str) -> int:
    """Compute the priority score of a bot profile in a group.
    LOWER score = leaves first (less important).
    HIGHER score = stays (more important).

    Order: pending_review < pending_approval/pending < observer/empty role < author
    < member < moderator < admin < owner. On equal scores, the older row
    (discovered_at ASC) stays.
    """
    if membership_status in ("pending_review", "pending", "pending_approval"):
        return 0 if membership_status == "pending_review" else 1
    _role_order = {
        "": 2,
        "observer": 2,
        "author": 3,
        "member": 4,
        "moderator": 5,
        "admin": 6,
        "owner": 7,
    }
    return _role_order.get(member_role or "", 2)


def _promote_canonical(conn, keep_id: int, *dup_ids: int) -> None:
    """Enforce single-canonical invariant for a keep + zero or more duplicates.

    - keep_id.duplicate_of = NULL
    - each dup_id.duplicate_of = keep_id
    - anyone who pointed at a dup now points at keep
    - clear self-loops
    Does NOT change status / does NOT queue leave (caller decides).
    """
    if keep_id is None:
        return
    keep_id = int(keep_id)
    conn.execute(
        "UPDATE groups SET duplicate_of_group_id=NULL WHERE group_id=?",
        (keep_id,),
    )
    for raw in dup_ids:
        if raw is None:
            continue
        dup_id = int(raw)
        if dup_id == keep_id:
            continue
        conn.execute(
            "UPDATE groups SET duplicate_of_group_id=? WHERE group_id=?",
            (keep_id, dup_id),
        )
        conn.execute(
            "UPDATE groups SET duplicate_of_group_id=? WHERE duplicate_of_group_id=? AND group_id!=?",
            (keep_id, dup_id, keep_id),
        )
    conn.execute(
        "UPDATE groups SET duplicate_of_group_id=NULL WHERE group_id=duplicate_of_group_id"
    )


def _merge_cluster_extras(conn, canon_gid: int, dup_gids: list) -> int:
    """NOTE: merge into the canonical everything the cluster knows.

    - the canonical's profile is refreshed from the most reliable joined/pending
      row (the freshest): this is the "rejoin after rename" case - the freshly
      rejoined row carries the updated data, the canonical a stale one.
    - the duplicates' primary links become aliases of the canonical (UNIFIED links)
    - submitted_links / group_alias_links / group_activity / messages of the
      duplicates are repointed to the canonical (msg_42h/msg_total counters stay
      on the visible group, links stay attached to the canonical).

    Does NOT change statuses. Returns the number of writes performed.
    """
    if not dup_gids:
        return 0
    dup_gids = [g for g in dup_gids if g != canon_gid]
    if not dup_gids:
        return 0
    qm = ",".join("?" * len(dup_gids))
    all_gids = [canon_gid] + dup_gids
    all_qm = ",".join("?" * len(all_gids))
    changed = 0
    # --- profile: source = the joined/pending row with the highest last_updated ---
    # NOTE: ONLY from joined/pending rows. A 'left' source is often
    # a 1-member zombie holding the name cached at join time: using it
    # overwrites the canonical's good profile. The operator-relevant case is the rejoin
    # (a fresh joined row carrying the new title).
    try:
        src = conn.execute(
            f"""
            SELECT group_id, name, full_name, description, short_descr, member_count,
                   COALESCE(public_group_id,'') AS pgid, COALESCE(image_file,'') AS img
            FROM groups
            WHERE group_id IN ({all_qm}) AND status IN ('joined','pending_review','pending_approval')
            ORDER BY datetime(COALESCE(last_updated,'1970-01-01')) DESC, member_count DESC
            LIMIT 1
        """,
            all_gids,
        ).fetchone()
        if src and src["group_id"] != canon_gid:
            canon = conn.execute(
                "SELECT name, full_name, description, short_descr, member_count,"
                " COALESCE(public_group_id,'') AS pgid, COALESCE(image_file,'') AS img"
                " FROM groups WHERE group_id=?",
                (canon_gid,),
            ).fetchone()
            _sets, _vals = [], []
            if (src["name"] or "") and src["name"] != canon["name"]:
                _sets.append("name=?")
                _vals.append(src["name"])
            if (src["full_name"] or "") and src["full_name"] != canon["full_name"]:
                _sets.append("full_name=?")
                _vals.append(src["full_name"])
            if (src["description"] or "") and src["description"] != canon[
                "description"
            ]:
                _sets.append("description=?")
                _vals.append(src["description"])
            if (src["short_descr"] or "") and src["short_descr"] != (
                canon["short_descr"] or ""
            ):
                _sets.append("short_descr=?")
                _vals.append(src["short_descr"])
            if (src["pgid"] or "") and src["pgid"] != canon["pgid"]:
                _sets.append("public_group_id=?")
                _vals.append(src["pgid"])
            if (src["img"] or "") and src["img"] != canon["img"]:
                _sets.append("image_file=?")
                _vals.append(src["img"])
            if (src["member_count"] or 0) > (canon["member_count"] or 0):
                _sets.append("member_count=?")
                _vals.append(src["member_count"])
            if _sets:
                _vals.append(canon_gid)
                conn.execute(
                    f"UPDATE groups SET {', '.join(_sets)}, last_updated=datetime('now') WHERE group_id=?",
                    _vals,
                )
                changed += 1
                log.info(
                    "repair_dedup: canonical #%s profile refreshed from #%s (name=%r, members=%s)",
                    canon_gid,
                    src["group_id"],
                    (src["name"] or "")[:40],
                    src["member_count"],
                )
    except Exception as e:
        log.warning("repair_dedup: profile refresh failed for #%s: %s", canon_gid, e)
    # --- primary links of the duplicates -> aliases of the canonical ---
    try:
        for r in conn.execute(
            f"""
            SELECT COALESCE(link,'') AS link, COALESCE(group_link_id,'') AS glid
            FROM groups WHERE group_id IN ({qm}) AND COALESCE(link,'') != ''
        """,
            dup_gids,
        ).fetchall():
            if r["link"]:
                conn.execute(
                    """
                    INSERT INTO group_alias_links (canonical_group_id, group_id, link, group_link_id, discovered_at)
                    VALUES (?, ?, ?, ?, datetime('now'))
                    ON CONFLICT(link) DO UPDATE SET canonical_group_id=excluded.canonical_group_id
                """,
                    (canon_gid, canon_gid, r["link"], r["glid"]),
                )
                changed += 1
    except Exception as e:
        log.warning("repair_dedup: alias merge failed for #%s: %s", canon_gid, e)
    # --- repoint everything to the canonical ---
    try:
        changed += (
            conn.execute(
                f"UPDATE submitted_links SET group_id=? WHERE group_id IN ({qm})",
                (canon_gid, *dup_gids),
            ).rowcount
            or 0
        )
        changed += (
            conn.execute(
                f"UPDATE group_alias_links SET canonical_group_id=?, group_id=? WHERE group_id IN ({qm}) OR canonical_group_id IN ({qm})",
                (canon_gid, canon_gid, *dup_gids, *dup_gids),
            ).rowcount
            or 0
        )
        changed += (
            conn.execute(
                f"UPDATE group_activity SET group_id=? WHERE group_id IN ({qm})",
                (canon_gid, *dup_gids),
            ).rowcount
            or 0
        )
        changed += (
            conn.execute(
                f"UPDATE messages SET group_id=? WHERE group_id IN ({qm})",
                (canon_gid, *dup_gids),
            ).rowcount
            or 0
        )
    except Exception as e:
        log.warning("repair_dedup: repoint failed for #%s: %s", canon_gid, e)
    return changed


def repair_dedup_invariants(conn=None) -> int:
    """Restore single-canonical invariants across clusters of local group rows.

    Rows are unioned into clusters by duplicate_of edges, shared profile_dedup_id
    (the historical public_group_id column), and exact shared links. Each cluster
    keeps the best status/link-count/age canonical; extras are merged into it and
    cycles/self-marks are removed. Idempotent and safe to run periodically.
    Returns the number of row fixes performed.
    """
    own = conn is None
    if own:
        conn = _connect()
    fixed = 0
    try:
        STATUS_PRIO = {
            "joined": 0,
            "pending_review": 1,
            "pending_approval": 2,
            "leaving": 3,
            "left": 4,
            "deleted_by_creator": 5,
            "deleted": 6,
        }
        rows = conn.execute("""
            SELECT g.group_id, g.status, g.duplicate_of_group_id,
                   COALESCE(g.public_group_id,'') AS pgid,
                   COALESCE(g.link,'') AS link,
                   (SELECT COUNT(*) FROM submitted_links s WHERE s.group_id=g.group_id) AS nlinks
            FROM groups g
            WHERE g.status NOT IN ('deleted','deleted_by_creator')
        """).fetchall()
        rows = [dict(r) for r in rows]
        by_id = {r["group_id"]: r for r in rows}
        parent = {r["group_id"]: r["group_id"] for r in rows}

        def find(x):
            while parent.get(x, x) != x:
                parent[x] = parent.get(parent[x], parent[x])
                x = parent[x]
            return x

        def union(a, b):
            ra, rb = find(a), find(b)
            if ra != rb:
                parent[rb] = ra

        for r in rows:
            d = r["duplicate_of_group_id"]
            if d is not None and d in by_id:
                union(r["group_id"], d)
        from collections import defaultdict

        pg = defaultdict(list)
        for r in rows:
            if r["pgid"]:
                pg[r["pgid"]].append(r["group_id"])
        for gids in pg.values():
            if len(gids) > 1:
                base = gids[0]
                for g in gids[1:]:
                    union(base, g)
        # NOTE: "sharing the same link necessarily means it is the same group".
        # Union also for an EXACT shared LINK across rows
        # (groups.link, group_alias_links, submitted_links): this covers the rejoin of a
        # RENAMED group (profile hash changes, the link stays) and the multi-join
        # zombies of the same group. group_link_id is NOT used
        # (it identifies the single invitation, not the group - see the mapping notes).
        link_to_gids = defaultdict(set)
        for r in rows:
            if r.get("link"):
                link_to_gids[r["link"]].add(r["group_id"])
        for al in conn.execute(
            "SELECT COALESCE(link,'') AS link, group_id, COALESCE(canonical_group_id,0) AS canon"
            " FROM group_alias_links WHERE COALESCE(link,'') != ''"
        ).fetchall():
            if al["link"]:
                link_to_gids[al["link"]].add(al["group_id"])
                if al["canon"]:
                    link_to_gids[al["link"]].add(al["canon"])
        for sl in conn.execute(
            "SELECT COALESCE(link,'') AS link, group_id FROM submitted_links"
            " WHERE COALESCE(link,'') != '' AND group_id IS NOT NULL"
        ).fetchall():
            if sl["link"]:
                link_to_gids[sl["link"]].add(sl["group_id"])
        for _gids in link_to_gids.values():
            _gids = [g for g in _gids if g in by_id]
            if len(_gids) > 1:
                _base = _gids[0]
                for g in _gids[1:]:
                    union(_base, g)
        comp = defaultdict(list)
        for r in rows:
            comp[find(r["group_id"])].append(r)
        for members in comp.values():
            if len(members) < 2:
                m = members[0]
                if m["duplicate_of_group_id"] is not None:
                    t = m["duplicate_of_group_id"]
                    if t == m["group_id"] or t not in by_id:
                        conn.execute(
                            "UPDATE groups SET duplicate_of_group_id=NULL WHERE group_id=?",
                            (m["group_id"],),
                        )
                        fixed += 1
                continue

            def score(m):
                return (
                    STATUS_PRIO.get(m["status"], 9),
                    -int(m["nlinks"] or 0),
                    int(m["group_id"]),
                )

            members_sorted = sorted(members, key=score)
            canon = members_sorted[0]["group_id"]
            for m in members:
                gid = m["group_id"]
                if gid == canon:
                    if m["duplicate_of_group_id"] is not None:
                        conn.execute(
                            "UPDATE groups SET duplicate_of_group_id=NULL WHERE group_id=?",
                            (gid,),
                        )
                        fixed += 1
                else:
                    if m["duplicate_of_group_id"] != canon:
                        conn.execute(
                            "UPDATE groups SET duplicate_of_group_id=? WHERE group_id=?",
                            (canon, gid),
                        )
                        fixed += 1
            # NOTE: after marking, merge links/activity/profile
            # of the cluster into the canonical (see _merge_cluster_extras). Safe also
            # for already-correct clusters: the writes are idempotent/no-op.
            try:
                # NOTE: build a LIST here (not a generator): a generator evaluated
                # lazily inside the function captured the wrong loop variable and always
                # yielded the last member.
                fixed += _merge_cluster_extras(
                    conn,
                    canon,
                    [mm["group_id"] for mm in members if mm["group_id"] != canon],
                )
            except Exception as e:
                log.warning("repair_dedup: merge extras failed for #%s: %s", canon, e)
        conn.execute(
            "UPDATE groups SET duplicate_of_group_id=NULL WHERE group_id=duplicate_of_group_id"
        )
        if own:
            conn.commit()
    finally:
        if own:
            conn.close()
    return fixed


def _check_dedup_after_update(conn, group_id: int, new_public_group_id: str):
    """After a group is updated (name/description change), re-check whether
    the new profile hash matches another group.
    If so, decide who stays and who leaves based on ROLE (not just age):
    - Higher score (better role) stays as the canonical
    - Lower score (worse role) leaves
    - On equal scores, the older one stays
    For active/pending duplicate states, queue /_leave and mark 'leaving' until
    reconciliation confirms; otherwise only record the duplicate mark.
    """
    if not new_public_group_id:
        return None
    row = conn.execute(
        """
        SELECT group_id, status, membership_status, member_role, discovered_at
        FROM groups
        WHERE public_group_id = ? AND group_id != ?
          AND status NOT IN ('deleted','deleted_by_creator')
          AND duplicate_of_group_id IS NULL
        ORDER BY discovered_at ASC, id ASC
        LIMIT 1
    """,
        (new_public_group_id, group_id),
    ).fetchone()
    if not row:
        return None
    other_id = row["group_id"]
    other_status = row["status"]
    other_ms = row["membership_status"] or ""
    other_role = row["member_role"] or ""
    other_discovered = row["discovered_at"] or ""
    # Read the current group data
    cur_row = conn.execute(
        "SELECT discovered_at, status, membership_status, member_role FROM groups WHERE group_id=?",
        (group_id,),
    ).fetchone()
    if not cur_row:
        return None
    cur_discovered = cur_row["discovered_at"] or ""
    cur_status = cur_row["status"]
    cur_ms = cur_row["membership_status"] or ""
    cur_role = cur_row["member_role"] or ""
    # Compute the scores
    cur_score = _role_score(cur_status, cur_ms, cur_role)
    other_score = _role_score(other_status, other_ms, other_role)
    # Decide who stays and who leaves
    if cur_score > other_score:
        # The current group has the better role -> it stays, the other leaves
        keep_id = group_id
        dup_id = other_id
        dup_status = other_status
        dup_ms = other_ms
    elif cur_score < other_score:
        # The other group has a better role -> the other stays, the current one leaves
        keep_id = other_id
        dup_id = group_id
        dup_status = cur_status
        dup_ms = cur_ms
    else:
        # Same score -> the older one stays
        if cur_discovered <= other_discovered:
            keep_id = group_id
            dup_id = other_id
            dup_status = other_status
            dup_ms = other_ms
        else:
            keep_id = other_id
            dup_id = group_id
            dup_status = cur_status
            dup_ms = cur_ms
    # INVARIANT: exactly one canonical per cluster, via _promote_canonical.
    _promote_canonical(conn, keep_id, dup_id)
    # Migrate submitted_links and group_alias_links from the duplicate to the canonical
    conn.execute(
        "UPDATE submitted_links SET group_id=? WHERE group_id=?", (keep_id, dup_id)
    )
    conn.execute(
        "UPDATE group_alias_links SET canonical_group_id=?, group_id=? WHERE group_id=? OR canonical_group_id=?",
        (keep_id, keep_id, dup_id, dup_id),
    )
    # NOTE (based on the pinned SimpleX source snapshot; verify at runtime):
    # To leave a group in ANY state (pending_review, pending_approval,
    # joined, connected, accepted, etc.), ALWAYS USE /_leave #<gid>.
    #
    # Source: src/Simplex/Chat/Library/Commands.hs lines 3124-3169 (APILeaveGroup)
    # - leaveGroupSendMsg sends XGrpLeave to the memberCurrentOrPending members
    #   (admins/owner receive it even if we are still pending)
    # - deleteMembersConnections' with waitDelivery=True (waits for delivery)
    # - does NOT delete the group from the local DB (kept for history)
    # - Returns CRLeftMemberUser with memberStatus=GSMemLeft
    #
    # DO NOT USE /_delete entity! Source: Commands.hs lines 1298-1360 (APIDeleteChat)
    # For CTGroup the chatDeleteMode is IGNORED, and:
    # - canDelete = isOwner || not memberCurrent → if we are a joined non-owner it THROWS
    # - doSendDel = memberActive && isOwner → if not owner, NO XGrpDel message is sent
    # - Local SMP + DB cleanup, but the real group does NOT know we left
    #
    # memberIncognito is NOT about the role: you can be incognito AND owner/admin.
    # Source: Types/Shared.hs lines 19-28 (GroupMemberRole), Types.hs lines 1214-1218.
    #
    # Status 'leaving' (NOT 'left') until the CLI confirms with CRLeftMemberUser.
    # The reconcile (reconcile_leaving_from_simplex_db_sync) fixes it afterwards.
    if dup_status in (
        "pending_review",
        "pending_approval",
        "joined",
        "connected",
        "accepted",
        "announced",
        "introduced",
        "complete",
    ):
        try:
            queue_command_once_conn(conn, f"/_leave #{dup_id}")
        except Exception:
            pass
        conn.execute(
            "UPDATE groups SET status='leaving', last_updated=datetime('now') WHERE group_id=? AND status NOT IN ('left','deleted')",
            (dup_id,),
        )
        log.info(
            "Dedup post-update: #%s (status=%s, score=%d) /_leave queued, #%s stays canonical (score=%d)",
            dup_id,
            dup_status,
            _role_score(dup_status, dup_ms, ""),
            keep_id,
            max(cur_score, other_score),
        )
    else:
        log.info(
            "Dedup post-update: #%s (status=%s, score=%d) marked as duplicate of #%s (score=%d) — no leave needed",
            dup_id,
            dup_status,
            _role_score(dup_status, dup_ms, ""),
            keep_id,
            max(cur_score, other_score),
        )
    return keep_id


def store_my_member_id(group_id, my_member_id):
    """Persist the bot's own groupMemberId for a group.

    Stored for memberRole target verification and captcha answer support-chat
    refs (`#<gid>(_support:<gmId>)`); review intros use the member-support scope
    without a member id. Written once (first non-zero value wins) so later
    events without membership data cannot erase it.
    """
    if not group_id or not my_member_id:
        return
    try:
        conn = _connect()
        try:
            conn.execute(
                "UPDATE groups SET my_member_id=? WHERE group_id=? AND (my_member_id IS NULL OR my_member_id=0)",
                (str(int(my_member_id)), int(group_id)),
            )
            conn.commit()
        finally:
            conn.close()
    except Exception as e:
        log.debug("store_my_member_id failed for #%s: %s", group_id, e)


def upsert_group(
    group_id: int,
    name: str,
    full_name: str,
    description: str,
    link: str = "",
    member_count: int = 0,
    short_descr: str = "",
    membership_status: str = "",
    public_group_id: str = "",
    image_file: str = "",
    member_role: str = "",
    community_type: str = "",
    member_count_known: bool | None = None,
):
    """Create or update a group row and reconcile dedup/alias state.

    Canonicalizes metadata, derives the local profile_dedup_id, detects recycled
    CLI groupIds, resolves new groupIds against known profiles/links, keeps one
    canonical row per cluster, migrates aliases, queues /_leave for duplicates,
    and emits /notify events after commit. This is the main write path for group
    profile and membership-state updates.
    """
    conn = _connect()
    existing = conn.execute(
        "SELECT status, duplicate_of_group_id, public_group_id, name, full_name, description, short_descr, COALESCE(community_type,'unknown') AS community_type FROM groups WHERE group_id=?",
        (group_id,),
    ).fetchone()
    if existing and existing["status"] == "deleted":
        conn.close()
        return

    clean_name = sanitize(name)
    clean_full_name = sanitize(full_name)
    clean_description = sanitize(description)
    clean_short_descr = sanitize(short_descr)
    clean_link = canonicalize_link_for_storage(link) if link else ""
    clean_community_type = (
        community.normalize_community_type(community_type)
        if community_type
        else ""
    )
    clean_member_role = community.normalize_effective_role(member_role) if member_role else ""
    clean_member_count_known = (
        1
        if member_count_known is True or (member_count_known is None and int(member_count or 0) > 0)
        else 0
    )
    clean_membership_status = sanitize(membership_status, 100)
    clean_group_link_id = sanitize(_extract_group_link_id(clean_link), 300)
    # profile_dedup: prefer rare protocol publicGroupId if present; else OUR profile:<hash>.
    # Stored in column public_group_id (historical name only).
    profile_key = _profile_dedup_key(
        clean_name, clean_full_name, clean_description, clean_short_descr
    )
    clean_public_group_id = sanitize(public_group_id, 300) or (
        f"profile:{profile_key}" if profile_key else ""
    )
    # clean_public_group_id == profile_dedup_id for almost all P2P groups

    # NOTE (recycled groupId bug):
    # The SimpleX CLI uses SQLite AUTOINCREMENT for group_id. When a group is
    # deleted by the CLI (via /_delete entity), SQLite CAN recycle the same group_id
    # for a LATER, different group. This causes a critical bug:
    # - groupId 22 used to be group X (profile hash A) → deleted
    # - a group deleted by its creator and re-created gets a DIFFERENT profile hash
    # - crawler.db still has the old entry with duplicate_of_group_id=21
    # - the code treats the new event as a "replay" → auto-leave of the WRONG group
    #
    # Fix: if the groupId exists but the new profile hash is DIFFERENT from the old
    # stored public_group_id, the groupId was recycled for a different group.
    # In that case:
    # 1. Reset duplicate_of_group_id=NULL (the new group is not a duplicate of the old canonical)
    # 2. Treat the groupId as NEW (existing = None for the dedup logic)
    if (
        existing
        and existing["public_group_id"]
        and clean_public_group_id
        and existing["public_group_id"] != clean_public_group_id
    ):
        # NOTE: the periodic refresh reports, for left rows,
        # a DEGRADED profile from a zombie (displayName only, empty description):
        # the hash changes and this branch mistook a KNOWN duplicate for a
        # "recycled groupId", clearing duplicate_of_group_id. With the mark set to
        # NULL the zombie became the canonical of its own pgid sub-cluster
        # (a lower-priority row became canonical) and the webui showed the group twice
        # until the repair fixed it (a ~5 min oscillation).
        # If the row is left and its canonical is ALIVE, the mark is reliable:
        # do NOT recycle, keep existing (and the mark).
        _zombie_keep = False
        if existing["status"] in ("left",) and existing["duplicate_of_group_id"]:
            _zt = conn.execute(
                "SELECT status FROM groups WHERE group_id=?",
                (existing["duplicate_of_group_id"],),
            ).fetchone()
            if _zt and _zt["status"] in (
                "joined",
                "pending_review",
                "pending_approval",
                "connecting",
            ):
                _zombie_keep = True
        if _zombie_keep:
            log.info(
                "Group #%s profile hash changed (zombie refresh, name=%s) but is a known "
                "duplicate of live #%s: keeping duplicate_of_group_id mark",
                group_id,
                clean_name or "?",
                existing["duplicate_of_group_id"],
            )
        else:
            log.warning(
                "Group #%s recycled by CLI: old profile=%s (name=%s), new profile=%s (name=%s). "
                "Resetting duplicate_of_group_id and treating as new group.",
                group_id,
                existing["public_group_id"][:60],
                existing["name"] or "?",
                clean_public_group_id[:60],
                clean_name or "?",
            )
            conn.execute(
                "UPDATE groups SET duplicate_of_group_id=NULL WHERE group_id=?",
                (group_id,),
            )
            existing = None

    duplicate_of_group_id = None
    # /notify NOTE: profile row of the old canonical when the
    # new groupId is a REJOIN of an already-known cluster (canonical flip branch
    # inactive, typical of auto_rejoin_left after a group kick).
    _notify_rejoin_old_row = None
    existing_duplicate_of = (
        existing["duplicate_of_group_id"]
        if existing and existing["duplicate_of_group_id"] is not None
        else None
    )
    # Post-join dedup: detect if this group matches an existing canonical
    is_already_duplicate = existing_duplicate_of is not None
    # Re-parent: if this group is already flagged as a duplicate but its canonical
    # has since gone inactive (left/leaving/deleted/deleted_by_creator) while this
    # group is still alive, flip canonicality so the live group is the visible one.
    # Without this, re-joined groups stay hidden behind a dead canonical row - the
    # "disappeared groups" bug (many joined groups were hidden this way).
    if (
        is_already_duplicate
        and existing
        and existing["status"]
        not in ("left", "leaving", "deleted", "deleted_by_creator")
    ):
        _canon_row = conn.execute(
            "SELECT status FROM groups WHERE group_id=?", (existing_duplicate_of,)
        ).fetchone()
        if _canon_row and _canon_row["status"] in (
            "left",
            "leaving",
            "deleted",
            "deleted_by_creator",
        ):
            log.info(
                "Dedup: canonical #%s now inactive (%s); re-parenting group #%s as canonical",
                existing_duplicate_of,
                _canon_row["status"],
                group_id,
            )
            _promote_canonical(conn, group_id, existing_duplicate_of)
            conn.execute(
                "UPDATE group_alias_links SET canonical_group_id=? WHERE canonical_group_id=?",
                (group_id, existing_duplicate_of),
            )
            existing_duplicate_of = None
            is_already_duplicate = False
    # CRITICAL NOTE: the _choose_existing_canonical dedup must
    # activate ONLY for NEVER-SEEN groupIds. For known groupIds (existing),
    # treat the event as a 'state confirmation', NOT as a dedup/leave trigger.
    # This prevents massive auto-leaves after a CLI restart, when the CLI
    # re-emits userJoinedGroup events for already-joined groups (SMP re-sync).
    # NOTE: if the group has a /g# link, ALWAYS try _find_canonical_by_known_link
    # even if clean_public_group_id is empty (happens for pending_review with empty profile).
    # This catches the case where SimpleX CLI recycled a connection with a stale cached name
    # (e.g. one group whose link resolves to a different cached name — same group).
    if not is_already_duplicate and not existing:
        canonical = None
        if clean_public_group_id:
            canonical = _choose_existing_canonical(
                conn, group_id, clean_public_group_id, clean_group_link_id
            )
        # NOTE: EXACT-LINK fallback. If the profile hash does not
        # match (because the admin changed the description), check whether the EXACT
        # link is associated with an existing group in submitted_links or
        # appears in group_alias_links. If yes, it is a rejoin with a known link — update
        # the existing group instead of creating a new one.
        if not canonical and clean_link:
            canonical = _find_canonical_by_known_link(conn, group_id, clean_link)
        if canonical:
            # Check status of the canonical group
            canon_row = conn.execute(
                "SELECT status FROM groups WHERE group_id=?", (canonical,)
            ).fetchone()
            if canon_row and canon_row["status"] in ("left", "leaving", "deleted"):
                # Old canonical is inactive; make this new group canonical and mark the old one as duplicate
                log.info(
                    "Dedup: old canonical #%s is inactive (%s). Making new group #%s canonical.",
                    canonical,
                    canon_row["status"],
                    group_id,
                )
                # /notify NOTE: rejoin of an ALREADY-KNOWN cluster
                # (e.g. auto_rejoin_left after a kick): NOT a new discovery,
                # must not generate false 'New group matching'. Capture the
                # old canonical's profile BEFORE the flip: it is only needed
                # for a possible 'Group updated' (if the text changed).
                _notify_rejoin_old_row = conn.execute(
                    "SELECT name, full_name, description, short_descr FROM groups WHERE group_id=?",
                    (canonical,),
                ).fetchone()
                _promote_canonical(conn, group_id, canonical)
                conn.execute(
                    "UPDATE group_alias_links SET canonical_group_id=? WHERE canonical_group_id=?",
                    (group_id, canonical),
                )
                # FIX: migrate submitted_links from the old canonical to the new canonical
                conn.execute(
                    "UPDATE submitted_links SET group_id=? WHERE group_id=?",
                    (group_id, canonical),
                )
                conn.execute(
                    "UPDATE group_alias_links SET group_id=? WHERE group_id=?",
                    (group_id, canonical),
                )
            else:
                duplicate_of_group_id = canonical
                # When a NEW groupId (rejoin via a known link, found by
                # _find_canonical_by_known_link) matches an ACTIVE canonical, the
                # canonical absorbs the fresh profile observed at rejoin: the right
                # behaviour when it discovers a new title through a rejoin is to
                # update the group's info, not to create another one
                # (title/description renamed by the admin while we were out).
                # Otherwise the new row is hidden as a duplicate carrying the NEW
                # profile while the canonical keeps the OLD one -> stale data
                # in webui/search. Only for an actually established membership (not
                # left/removed and not a 1-member join-zombie).
                if clean_membership_status not in (
                    "left",
                    "removed",
                    "deleted",
                    "rejected",
                ) and (
                    clean_membership_status
                    in ("connected", "accepted", "announced", "introduced")
                    or (member_count and int(member_count) > 1)
                ):
                    _canon_prof = conn.execute(
                        "SELECT name, full_name, description, short_descr, member_count,"
                        " COALESCE(public_group_id,'') AS pgid, COALESCE(image_file,'') AS img"
                        " FROM groups WHERE group_id=?",
                        (canonical,),
                    ).fetchone()
                    _sets, _vals = [], []
                    if clean_name and clean_name != _canon_prof["name"]:
                        _sets.append("name=?")
                        _vals.append(clean_name)
                    if clean_full_name and clean_full_name != _canon_prof["full_name"]:
                        _sets.append("full_name=?")
                        _vals.append(clean_full_name)
                    if (
                        clean_description
                        and clean_description != _canon_prof["description"]
                    ):
                        _sets.append("description=?")
                        _vals.append(clean_description)
                    if clean_short_descr and clean_short_descr != (
                        _canon_prof["short_descr"] or ""
                    ):
                        _sets.append("short_descr=?")
                        _vals.append(clean_short_descr)
                    if (
                        clean_public_group_id
                        and clean_public_group_id != _canon_prof["pgid"]
                    ):
                        _sets.append("public_group_id=?")
                        _vals.append(clean_public_group_id)
                    if image_file and image_file != _canon_prof["img"]:
                        _sets.append("image_file=?")
                        _vals.append(image_file)
                    if member_count and int(member_count) > int(
                        _canon_prof["member_count"] or 0
                    ):
                        _sets.append("member_count=?")
                        _vals.append(int(member_count))
                    if _sets:
                        _vals.append(canonical)
                        conn.execute(
                            f"UPDATE groups SET {', '.join(_sets)}, last_updated=datetime('now') WHERE group_id=?",
                            _vals,
                        )
                        log.info(
                            "Dedup: canonical #%s profile refreshed from rejoin of new groupId #%s (name=%r, members=%s)",
                            canonical,
                            group_id,
                            clean_name[:40],
                            member_count,
                        )
                # New row not inserted yet; still force canonical stays visible.
                conn.execute(
                    "UPDATE groups SET duplicate_of_group_id=NULL WHERE group_id=?",
                    (canonical,),
                )
                conn.execute(
                    "UPDATE group_alias_links SET canonical_group_id=? WHERE group_id=? OR canonical_group_id=?",
                    (canonical, group_id, group_id),
                )
                # FIX: also migrate submitted_links from the duplicate to the canonical,
                # otherwise links joined through the duplicate stay attached
                # to the duplicate and never show up as aliases of the canonical.
                conn.execute(
                    "UPDATE submitted_links SET group_id=? WHERE group_id=?",
                    (canonical, group_id),
                )
                # Also migrate the canonical's links towards the duplicate (if the duplicate
                # had primary links the canonical lacks)
                conn.execute(
                    "UPDATE group_alias_links SET group_id=? WHERE group_id=?",
                    (canonical, group_id),
                )
                log.info(
                    "Dedup: group #%s matches active canonical #%s, will auto-leave",
                    group_id,
                    canonical,
                )
    elif existing and not is_already_duplicate:
        # groupId already known: diagnostic log, NO dedup action
        log.debug(
            "Dedup: group #%s already known (status=%s), skipping dedup (replay protection)",
            group_id,
            existing["status"],
        )
    target_status = "joined"
    if clean_membership_status in ("pending_review", "pending_approval"):
        target_status = clean_membership_status
    elif clean_membership_status in ("left", "removed", "deleted", "rejected"):
        target_status = "left"

    # /notify: flag for event-driven matching. A NEW group =
    # a never-seen groupId (or one recycled by the CLI) that is NOT a duplicate
    # and that we keep (joined/pending). The old profile is needed for
    # updates: notify only if the NEW text matches and the
    # OLD one did not (the group only NOW enters the search).
    # /notify NOTE: a new groupId that belongs to an already-known
    # cluster (rejoin) is NOT a new discovery: no false
    # 'New group matching'. The profile comparison stays active.
    _notify_is_new = (
        existing is None
        and duplicate_of_group_id is None
        and _notify_rejoin_old_row is None
        and target_status in ("joined", "pending_review", "pending_approval")
    )
    _notify_profile_changed = False
    _notify_old_row = None
    if existing is not None:
        _notify_old_row = {
            "name": existing["name"] or "",
            "full_name": existing["full_name"] or "",
            "description": existing["description"] or "",
            "short_descr": existing["short_descr"] or "",
        }
        _notify_profile_changed = (
            (clean_name or "") != (existing["name"] or "")
            or (clean_full_name or "") != (existing["full_name"] or "")
            or (clean_description or "") != (existing["description"] or "")
            or (clean_short_descr or "") != (existing["short_descr"] or "")
        )
    if existing is None and _notify_rejoin_old_row is not None:
        # /notify NOTE: rejoin of a known cluster: notify ONLY as
        # 'Group updated, now matching' if the profile really changed
        # (renamed / new description while we were out).
        _notify_old_row = {
            "name": _notify_rejoin_old_row["name"] or "",
            "full_name": _notify_rejoin_old_row["full_name"] or "",
            "description": _notify_rejoin_old_row["description"] or "",
            "short_descr": _notify_rejoin_old_row["short_descr"] or "",
        }
        _notify_profile_changed = (
            (clean_name or "") != _notify_old_row["name"]
            or (clean_full_name or "") != _notify_old_row["full_name"]
            or (clean_description or "") != _notify_old_row["description"]
            or (clean_short_descr or "") != _notify_old_row["short_descr"]
        )

    if clean_link:
        conn.execute(
            """
            INSERT INTO groups (group_id, name, full_name, description, short_descr, link, member_count, status, membership_status, public_group_id, group_link_id, duplicate_of_group_id, image_file, member_role, community_type, member_count_known)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(group_id) DO UPDATE SET
                name=excluded.name, full_name=excluded.full_name,
                description=excluded.description, short_descr=excluded.short_descr,
                link=CASE WHEN excluded.link != '' AND (excluded.link LIKE '%/g#%' OR excluded.link LIKE '%/c#%') THEN excluded.link
                          WHEN excluded.link != '' AND excluded.link NOT LIKE '%/g#%' AND excluded.link NOT LIKE '%/c#%' AND (groups.link = '' OR (groups.link NOT LIKE '%/g#%' AND groups.link NOT LIKE '%/c#%'))
                               AND NOT EXISTS (SELECT 1 FROM submitted_links sl WHERE sl.group_link_id = excluded.group_link_id AND (sl.link LIKE '%/g#%' OR sl.link LIKE '%/c#%'))
                               THEN excluded.link
                          WHEN excluded.link != '' AND groups.link != '' AND EXISTS (
                               SELECT 1 FROM submitted_links sl WHERE sl.link=groups.link AND sl.status='failed')
                               THEN excluded.link
                          ELSE groups.link END,
                member_count=CASE WHEN excluded.member_count_known = 1 THEN excluded.member_count WHEN excluded.member_count > 0 THEN excluded.member_count ELSE groups.member_count END,
                membership_status=excluded.membership_status,
                public_group_id=CASE WHEN excluded.public_group_id != '' THEN excluded.public_group_id ELSE groups.public_group_id END,
                group_link_id=CASE WHEN excluded.group_link_id != '' THEN excluded.group_link_id ELSE groups.group_link_id END,
                duplicate_of_group_id=CASE WHEN groups.duplicate_of_group_id IS NOT NULL THEN groups.duplicate_of_group_id ELSE excluded.duplicate_of_group_id END,
                status=CASE WHEN groups.status IN ('deleted', 'deleted_by_creator') AND excluded.status IN ('left','leaving','deleted','deleted_by_creator') THEN groups.status WHEN groups.status IN ('deleted', 'deleted_by_creator') THEN excluded.status WHEN groups.status='leaving' AND excluded.status NOT IN ('left','deleted','deleted_by_creator') THEN groups.status WHEN groups.status='left' AND groups.duplicate_of_group_id IS NOT NULL AND excluded.status IN ('pending_review','pending_approval') THEN groups.status ELSE excluded.status END,
                image_file=CASE WHEN excluded.image_file != '' THEN excluded.image_file ELSE groups.image_file END,
                member_role=CASE WHEN excluded.member_role != '' THEN excluded.member_role ELSE groups.member_role END,
                community_type=CASE WHEN excluded.community_type != '' THEN excluded.community_type ELSE groups.community_type END,
                is_channel=CASE WHEN excluded.community_type = 'channel' THEN 1 WHEN excluded.community_type = 'group' THEN 0 ELSE groups.is_channel END,
                member_count_known=CASE WHEN excluded.member_count_known = 1 THEN 1 ELSE groups.member_count_known END,
                last_updated=datetime('now')
        """,
            (
                group_id,
                clean_name,
                clean_full_name,
                clean_description,
                clean_short_descr,
                clean_link,
                member_count,
                target_status,
                clean_membership_status,
                clean_public_group_id,
                clean_group_link_id,
                duplicate_of_group_id,
                image_file,
                clean_member_role,
                clean_community_type,
                clean_member_count_known,
            ),
        )
    else:
        conn.execute(
            """
            INSERT INTO groups (group_id, name, full_name, description, short_descr, member_count, status, membership_status, public_group_id, group_link_id, duplicate_of_group_id, image_file, member_role, community_type, member_count_known)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(group_id) DO UPDATE SET
                name=excluded.name, full_name=excluded.full_name,
                description=excluded.description, short_descr=excluded.short_descr,
                member_count=CASE WHEN excluded.member_count_known = 1 THEN excluded.member_count WHEN excluded.member_count > 0 THEN excluded.member_count ELSE groups.member_count END,
                membership_status=excluded.membership_status,
                public_group_id=CASE WHEN excluded.public_group_id != '' THEN excluded.public_group_id ELSE groups.public_group_id END,
                group_link_id=CASE WHEN excluded.group_link_id != '' THEN excluded.group_link_id ELSE groups.group_link_id END,
                duplicate_of_group_id=CASE WHEN groups.duplicate_of_group_id IS NOT NULL THEN groups.duplicate_of_group_id ELSE excluded.duplicate_of_group_id END,
                image_file=CASE WHEN excluded.image_file != '' THEN excluded.image_file ELSE groups.image_file END,
                member_role=CASE WHEN excluded.member_role != '' THEN excluded.member_role ELSE groups.member_role END,
                community_type=CASE WHEN excluded.community_type != '' THEN excluded.community_type ELSE groups.community_type END,
                is_channel=CASE WHEN excluded.community_type = 'channel' THEN 1 WHEN excluded.community_type = 'group' THEN 0 ELSE groups.is_channel END,
                member_count_known=CASE WHEN excluded.member_count_known = 1 THEN 1 ELSE groups.member_count_known END,
                status=CASE WHEN groups.status IN ('deleted', 'deleted_by_creator') AND excluded.status IN ('left','leaving','deleted','deleted_by_creator') THEN groups.status WHEN groups.status IN ('deleted', 'deleted_by_creator') THEN excluded.status WHEN groups.status='leaving' AND excluded.status NOT IN ('left','deleted','deleted_by_creator') THEN groups.status WHEN groups.status='left' AND groups.duplicate_of_group_id IS NOT NULL AND excluded.status IN ('pending_review','pending_approval') THEN groups.status ELSE excluded.status END,
                last_updated=datetime('now')
        """,
            (
                group_id,
                clean_name,
                clean_full_name,
                clean_description,
                clean_short_descr,
                member_count,
                target_status,
                clean_membership_status,
                clean_public_group_id,
                clean_group_link_id,
                duplicate_of_group_id,
                image_file,
                clean_member_role,
                clean_community_type,
                clean_member_count_known,
            ),
        )

    if clean_link:
        # Prefer short /g# links - NEVER save long simplex:/contact# links as alias
        # if a short /g# link already exists for this group.
        # NOTE: search by GROUP_ID (not group_link_id, which is unreliable).
        # A long simplex:/contact# link must NEVER be stored when a
        # short /g# link for the same group already exists.
        _is_short = _is_short_community_link(clean_link)
        _is_long = "simplex:/contact#" in clean_link or (
            "/contact#" in clean_link and not _is_short_community_link(clean_link)
        )
        _skip_alias = False
        if _is_long:
            # This is a long link. Check whether a short /g# link already exists
            # for this group (by group_id, NOT by group_link_id)
            _canon_id = duplicate_of_group_id or group_id
            _has_short = conn.execute(
                "SELECT 1 FROM group_alias_links WHERE (canonical_group_id=? OR group_id=?) AND (link LIKE ? OR link LIKE ?) LIMIT 1",
                (_canon_id, _canon_id, "%/g#%", "%/c#%"),
            ).fetchone()
            if not _has_short:
                _has_short = conn.execute(
                    "SELECT 1 FROM submitted_links WHERE group_id=? AND (link LIKE ? OR link LIKE ?) LIMIT 1",
                    (_canon_id, "%/g#%", "%/c#%"),
                ).fetchone()
            if not _has_short:
                _has_short = conn.execute(
                    "SELECT 1 FROM groups WHERE group_id=? AND (link LIKE ? OR link LIKE ?) LIMIT 1",
                    (_canon_id, "%/g#%", "%/c#%"),
                ).fetchone()
            _skip_alias = bool(_has_short)
            if _skip_alias:
                log.info(
                    "Skipping long link alias for group #%s (short /g# link already exists)",
                    _canon_id,
                )
        if not _skip_alias:
            conn.execute(
                """
            INSERT INTO group_alias_links (canonical_group_id, group_id, link, group_link_id)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(link) DO UPDATE SET
                canonical_group_id=excluded.canonical_group_id,
                group_id=excluded.group_id,
                group_link_id=CASE WHEN excluded.group_link_id!='' THEN excluded.group_link_id ELSE group_alias_links.group_link_id END,
                discovered_at=datetime('now')
            """,
                (
                    duplicate_of_group_id or group_id,
                    group_id,
                    clean_link,
                    clean_group_link_id,
                ),
            )
    old_community_type = (
        community.normalize_community_type(existing["community_type"])
        if existing is not None
        else community.COMMUNITY_UNKNOWN
    )
    if clean_community_type and clean_community_type != old_community_type:
        try:
            managed_links.reconcile_group_community_type(
                conn, group_id, old_community_type, clean_community_type
            )
        except Exception as _type_err:
            log.debug("community type reconcile skipped: %s", type(_type_err).__name__)
    # Post-join dedup: auto-leave duplicate groups and update submitted_links.
    # CRITICAL NOTE: auto-leave ONLY for new groupIds (not existing).
    # For known groupIds, do NOT re-queue /_leave (prevents massive auto-leaves
    # after a CLI restart, when the CLI re-emits events for already-joined groups).
    effective_duplicate_of = duplicate_of_group_id or existing_duplicate_of
    if (
        effective_duplicate_of
        and target_status not in ("left", "leaving")
        and not existing
    ):
        # NOTE: Smart leave — keep the profile with the best role/status.
        # Priority (lower = exits first): pending_review > pending_approval >
        # observer > member > moderator > admin > owner
        # If same role, keep the older one (lower discovered_at).
        _role_order = {
            "": 0,
            "pending_review": 0,
            "pending_approval": 1,
            "observer": 2,
            "member": 3,
            "moderator": 4,
            "admin": 5,
            "owner": 6,
        }
        _my_score = _role_order.get(clean_member_role, 0)
        if target_status in ("pending_review", "pending_approval"):
            _my_score = 0  # pending always exits first
        _canon_row = conn.execute(
            "SELECT status, membership_status, COALESCE(member_role,'') as mr FROM groups WHERE group_id=?",
            (effective_duplicate_of,),
        ).fetchone()
        _canon_score = 0
        if _canon_row:
            _canon_status = _canon_row["status"]
            _canon_ms = _canon_row["membership_status"] or ""
            _canon_mr = _canon_row["mr"] or ""
            if _canon_status in ("pending_review", "pending_approval") or _canon_ms in (
                "pending_review",
                "pending_approval",
            ):
                _canon_score = 0
            else:
                _canon_score = _role_order.get(_canon_mr, 0)

        if _my_score > _canon_score:
            # The NEW group has a better role — keep it, leave the OLD canonical
            log.info(
                "Smart dedup: new #%s (role=%s, score=%d) is better than canonical #%s (role=%s, score=%d) — swapping canonical",
                group_id,
                member_role,
                _my_score,
                effective_duplicate_of,
                _canon_row["mr"] if _canon_row else "?",
                _canon_score,
            )
            # Make the new group the canonical
            _old_canonical = effective_duplicate_of
            # Old canonical becomes duplicate of new
            # NOTE (verified against the Haskell source): ALWAYS /_leave,
            # for any status (pending_review, pending_approval, joined).
            # /_leave sends XGrpLeave to the group's admins/owner.
            # /_delete entity sends NO message to the group (local cleanup only).
            # Status 'leaving' (NOT 'left') until the CLI confirms with CRLeftMemberUser.
            queue_command_once_conn(conn, f"/_leave #{_old_canonical}")
            # ALWAYS use _promote_canonical so keep=NULL and no A<->B cycles
            _promote_canonical(conn, group_id, _old_canonical)
            conn.execute(
                "UPDATE groups SET status='leaving', last_updated=datetime('now') WHERE group_id=?",
                (_old_canonical,),
            )
            # Migrate links from old canonical to new canonical
            conn.execute(
                "UPDATE submitted_links SET group_id=? WHERE group_id=?",
                (group_id, _old_canonical),
            )
            conn.execute(
                "UPDATE group_alias_links SET canonical_group_id=?, group_id=? WHERE group_id=? OR canonical_group_id=?",
                (group_id, group_id, _old_canonical, _old_canonical),
            )
            # Add the new canonical's link as an alias of itself (if not already present)
            if clean_link:
                try:
                    conn.execute(
                        "INSERT OR IGNORE INTO group_alias_links (canonical_group_id, group_id, link, group_link_id) VALUES (?, ?, ?, ?)",
                        (group_id, group_id, clean_link, clean_group_link_id),
                    )
                except Exception:
                    pass
            # Break any residual cycle: anyone pointing at new must not, and keep only old->new
            conn.execute(
                "UPDATE groups SET duplicate_of_group_id=? WHERE duplicate_of_group_id=? AND group_id!=?",
                (group_id, group_id, group_id),
            )
            # (no-op filter: rows that pointed at self shouldn't exist; clear self-loops)
            conn.execute(
                "UPDATE groups SET duplicate_of_group_id=NULL WHERE group_id=duplicate_of_group_id"
            )
            log.info(
                "Smart dedup swap: #%s is NEW canonical, #%s leaves — links migrated",
                group_id,
                _old_canonical,
            )
        else:
            # The OLD canonical has a better or equal role — leave the NEW group.
            # NOTE (verified against the Haskell source): ALWAYS /_leave,
            # for any status. /_leave sends XGrpLeave to the group's admins
            # even if we are pending. /_delete entity sends NO message to the group.
            # Status 'leaving' (NOT 'left') until the CLI confirms.
            queue_command_once_conn(conn, f"/_leave #{group_id}")
            conn.execute(
                "UPDATE groups SET status='leaving', last_updated=datetime('now') WHERE group_id=? AND status NOT IN ('left','deleted')",
                (group_id,),
            )
            log.info(
                "Smart dedup: #%s (status=%s) /_leave queued, #%s stays canonical",
                group_id,
                target_status,
                effective_duplicate_of,
            )
            # NOTE: migrate ALL links from the duplicate to the canonical.
            # It used to migrate only pending links, losing the connected ones (the
            # working, freshly joined ones). Now it migrates all submitted_links
            # and group_alias_links to the canonical group_id.
            # NOTE: effective_duplicate_of here is still the valid canonical (NOT None)
            conn.execute(
                "UPDATE submitted_links SET group_id=? WHERE group_id=?",
                (effective_duplicate_of, group_id),
            )
            conn.execute(
                "UPDATE group_alias_links SET canonical_group_id=?, group_id=? WHERE group_id=? OR canonical_group_id=?",
                (effective_duplicate_of, effective_duplicate_of, group_id, group_id),
            )
            if clean_link:
                # Add the duplicate's link as an alias of the canonical
                try:
                    conn.execute(
                        "INSERT OR IGNORE INTO group_alias_links (canonical_group_id, group_id, link, group_link_id) VALUES (?, ?, ?, ?)",
                        (
                            effective_duplicate_of,
                            effective_duplicate_of,
                            clean_link,
                            clean_group_link_id,
                        ),
                    )
                except Exception:
                    pass
            log.info(
                "Dedup auto-leave: group #%s is duplicate of canonical #%s, migrated links",
                group_id,
                effective_duplicate_of,
            )
    elif effective_duplicate_of and existing:
        # groupId already known: do NOT re-queue /_leave (replay protection)
        log.debug(
            "Dedup: group #%s already known, skip auto-leave (replay protection)",
            group_id,
        )
    conn.commit()
    # NOTE: post-update dedup. If the group was
    # updated (name/description change), the new profile hash might
    # match a different group. Re-check and deduplicate.
    if not effective_duplicate_of and clean_public_group_id:
        _dedup_canon = _check_dedup_after_update(conn, group_id, clean_public_group_id)
        if _dedup_canon:
            conn.commit()
    conn.close()
    # /notify: the post-update dedup above may have marked the
    # group as a duplicate; notify_group_event re-checks visibility
    # (canonical / not deleted / not hidden) before notifying.
    if _notify_is_new:
        notify_group_event(group_id, is_new=True)
    elif (
        existing is not None or _notify_old_row is not None
    ) and _notify_profile_changed:
        notify_group_event(group_id, is_new=False, old_row=_notify_old_row)


def update_group_stats(group_id: int, stat_type: str):
    col_map = {
        "msg": "msg_total",
        "img": "img_total",
        "vid": "vid_total",
        "file": "file_total",
        "join": "members_joined",
    }
    col = col_map.get(stat_type)
    if not col:
        return
    conn = _connect()
    # Never touch deleted/leaving/left groups — prevents resurrection via events
    conn.execute(
        f"UPDATE groups SET {col} = {col} + 1, last_updated=datetime('now') "
        f"WHERE group_id = ? AND status NOT IN ('deleted','leaving','left')",
        (group_id,),
    )
    conn.commit()
    conn.close()
    log.info("Incremented %s for group #%s", col, group_id)


def update_group_metadata(
    group_id: int, member_count=None, name=None, description=None
):
    conn = _connect()
    sets = []
    params = []
    if member_count is not None:
        sets.append("member_count = ?")
        params.append(int(member_count))
    if name:
        sets.append("name = ?")
        params.append(sanitize(name))
    if description:
        sets.append("description = ?")
        params.append(sanitize(description))
    try:
        if sets:
            # Never touch deleted/leaving/left groups — prevents resurrection via member events
            params.append(group_id)
            conn.execute(
                f"UPDATE groups SET {', '.join(sets)}, last_updated=datetime('now') "
                f"WHERE group_id = ? AND status NOT IN ('deleted','leaving','left')",
                params,
            )
            conn.commit()
    finally:
        conn.close()


def record_group_activity(group_id, event_type="msg"):
    if not group_id:
        return
    conn = _connect()
    try:
        conn.execute(
            "INSERT INTO group_activity (group_id, event_type) VALUES (?, ?)",
            (group_id, sanitize(event_type, 50) or "msg"),
        )
        conn.commit()
    finally:
        conn.close()


def record_group_review_state(
    group_id: int, status: str, member_count: int = 0, note: str = ""
):
    if not group_id or status not in ("pending_review", "pending_approval"):
        return
    conn = _connect()
    try:
        last = conn.execute(
            "SELECT status, member_count FROM group_review_events WHERE group_id=? ORDER BY id DESC LIMIT 1",
            (group_id,),
        ).fetchone()
        if (
            not last
            or last["status"] != status
            or (last["member_count"] or 0) != (member_count or 0)
        ):
            conn.execute(
                "INSERT OR IGNORE INTO group_review_events (group_id, status, member_count, note) VALUES (?, ?, ?, ?)",
                (
                    group_id,
                    sanitize(status, 80),
                    int(member_count or 0),
                    sanitize(note, 500),
                ),
            )
            conn.commit()
    finally:
        conn.close()


def queue_review_intro(group_id: int):
    """DEPRECATED — use CrawlerBot._send_review_intro(group_id) instead.

    The old implementation inserted a /_send #GID command into the shared
    `commands` table. Because the scraper and the frontend bot share that
    table but each has a *different* CLI, the scraper often grabbed a command
    meant for a group that only exists in the frontend CLI and got
    "not current member". Replaced by a direct async send via self.ws.
    Kept as a no-op stub so callers compile without error until they are all
    migrated to `await self._send_review_intro(gid)`.
    """


def mark_link_joined(
    link: str, group_id: int, status: str = "connected", group_link_id: str = ""
):
    """Mark submitted link as resolved when SimpleX later reports the group state."""
    conn = _connect()
    try:
        glid = group_link_id or (link and _extract_group_link_id(link)) or ""

        # 1. Update by link string if provided
        if link:
            clean = sanitize(clean_link(link))
            conn.execute(
                "UPDATE submitted_links SET status=?, group_id=?, group_link_id=COALESCE(group_link_id, ?), last_error='' WHERE link=? AND status IN ('pending','processing','requested','failed','error','connected','connecting')",
                (sanitize(status, 50), group_id, glid, clean),
            )

        # 2. Update by group_link_id if we have it
        if glid:
            conn.execute(
                "UPDATE submitted_links SET status=?, group_id=?, last_error='' WHERE group_link_id=? AND status IN ('pending','processing','requested','failed','error','connecting')",
                (sanitize(status, 50), group_id, glid),
            )
        # 3. Preserve the ORIGINAL link (e.g. short /g# form) as an alias of this group.
        # canonicalize_link_for_storage keeps short /g# links intact.
        # NOTE: do not store long simplex:/contact# links as aliases when a
        # /g# link for the same group already exists (it creates visible duplicates in results).
        if link and group_id:
            try:
                canonical_link = canonicalize_link_for_storage(link)
                if canonical_link:
                    managed_links.sync_link_group_id(conn, canonical_link, int(group_id))
                    # Store as an alias only if it is a short community link, or if no
                    # short community link exists yet for this group
                    is_short_g = _is_short_community_link(canonical_link)
                    has_short_alias = (
                        conn.execute(
                            "SELECT 1 FROM group_alias_links WHERE canonical_group_id=? AND (link LIKE '%/g#%' OR link LIKE '%/c#%') LIMIT 1",
                            (group_id,),
                        ).fetchone()
                        if not is_short_g
                        else False
                    )
                    if is_short_g or not has_short_alias:
                        conn.execute(
                            "INSERT INTO group_alias_links (canonical_group_id, group_id, link, group_link_id) VALUES (?, ?, ?, ?) ON CONFLICT(link) DO UPDATE SET canonical_group_id=excluded.canonical_group_id, group_id=excluded.group_id, group_link_id=CASE WHEN COALESCE(group_alias_links.group_link_id,'')='' THEN excluded.group_link_id ELSE group_alias_links.group_link_id END",
                            (group_id, group_id, canonical_link, glid or ""),
                        )
            except Exception:
                pass
        conn.commit()
    except Exception as e:
        log.error("Failed to mark link joined for group %s: %s", group_id, e)
    finally:
        conn.close()


def backfill_duplicate_links_migration():
    """One-shot migration: move submitted_links from duplicate groups to their canonical.

    This fixes historical duplicates where submitted_links.group_id still points
    to a duplicate group instead of the canonical.
    """
    conn = _connect()
    try:
        rows = conn.execute("""
            SELECT g.group_id AS dup_id, g.duplicate_of_group_id AS canon_id
            FROM groups g
            WHERE g.duplicate_of_group_id IS NOT NULL
        """).fetchall()
        n_migrated = 0
        for r in rows:
            dup_id = r["dup_id"]
            canon_id = r["canon_id"]
            cur = conn.execute(
                "UPDATE submitted_links SET group_id=? WHERE group_id=?",
                (canon_id, dup_id),
            )
            if cur.rowcount > 0:
                n_migrated += cur.rowcount
            # Also migrate group_alias_links.group_id AND canonical_group_id
            conn.execute(
                "UPDATE group_alias_links SET group_id=? WHERE group_id=?",
                (canon_id, dup_id),
            )
            conn.execute(
                "UPDATE group_alias_links SET canonical_group_id=? WHERE canonical_group_id=?",
                (canon_id, dup_id),
            )
        if n_migrated > 0:
            log.info(
                "Backfill: migrated %d submitted_links from duplicates to canonicals",
                n_migrated,
            )
        conn.commit()
    except Exception as e:
        log.error("Backfill duplicate links migration error: %s", e)
    finally:
        conn.close()


def upsert_member_presence(
    group_id,
    member_id,
    display_name="",
    full_name="",
    bio="",
    status="",
    image_file="",
    image_hash="",
):
    if not OSINT_ENABLED:
        return
    if not group_id or not member_id:
        return
    if isinstance(member_id, (bytes, bytearray)):
        try:
            member_id = member_id.decode("utf-8", errors="ignore")
        except Exception:
            member_id = str(member_id)
    conn = _connect()
    try:
        gname_row = conn.execute(
            "SELECT name FROM groups WHERE group_id=? ORDER BY id DESC LIMIT 1",
            (group_id,),
        ).fetchone()
        group_name = gname_row["name"] if gname_row and gname_row["name"] else ""
        # Track name/bio changes in history table
        try:
            mid_s = sanitize(str(member_id), 300)
            new_dn = sanitize(display_name, 300)
            new_fn = sanitize(full_name, 300)
            new_bio = sanitize(bio, 2000)
            existing = conn.execute(
                "SELECT display_name, full_name, bio FROM member_presence WHERE member_id=? AND group_id=?",
                (mid_s, group_id),
            ).fetchone()
            if existing:
                old_dn = existing["display_name"] or ""
                old_fn = existing["full_name"] or ""
                old_bio_val = existing["bio"] or ""
                if old_dn != new_dn or old_fn != new_fn or old_bio_val != new_bio:
                    conn.execute(
                        "INSERT INTO member_name_history (member_id, group_id, old_display_name, new_display_name, old_full_name, new_full_name, old_bio, new_bio) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            mid_s,
                            group_id,
                            old_dn,
                            new_dn,
                            old_fn,
                            new_fn,
                            old_bio_val,
                            new_bio,
                        ),
                    )
        except Exception:
            pass
        if image_file:
            # image_hash is the SHA-256 of the picture bytes — used by OSINT to
            # group members across different groups with the same PFP.
            # COALESCE preserves an existing hash if the caller passes "".
            conn.execute(
                """
                INSERT INTO member_presence (member_id, group_id, group_name, display_name, full_name, bio, last_status, image_file, image_hash)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(member_id, group_id) DO UPDATE SET
                    group_name=excluded.group_name,
                    display_name=excluded.display_name,
                    full_name=excluded.full_name,
                    bio=excluded.bio,
                    last_status=excluded.last_status,
                    image_file=excluded.image_file,
                    image_hash=COALESCE(NULLIF(excluded.image_hash,''), member_presence.image_hash),
                    last_seen=datetime('now')
            """,
                (
                    sanitize(str(member_id), 300),
                    group_id,
                    sanitize(group_name, 300),
                    sanitize(display_name, 300),
                    sanitize(full_name, 300),
                    sanitize(bio, 2000),
                    sanitize(status, 100),
                    sanitize(image_file, 256),
                    sanitize(image_hash, 128),
                ),
            )
        else:
            conn.execute(
                """
                INSERT INTO member_presence (member_id, group_id, group_name, display_name, full_name, bio, last_status)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(member_id, group_id) DO UPDATE SET
                    group_name=excluded.group_name,
                    display_name=excluded.display_name,
                    full_name=excluded.full_name,
                    bio=excluded.bio,
                    last_status=excluded.last_status,
                    last_seen=datetime('now')
            """,
                (
                    sanitize(str(member_id), 300),
                    group_id,
                    sanitize(group_name, 300),
                    sanitize(display_name, 300),
                    sanitize(full_name, 300),
                    sanitize(bio, 2000),
                    sanitize(status, 100),
                ),
            )
        conn.commit()
    finally:
        conn.close()


def log_message(
    group_id,
    contact_id,
    sender,
    text,
    msg_type="text",
    file_path=None,
    is_captcha=False,
    chat_item_id=None,
):
    """Insert or update a message row and apply its side effects.

    When chat_item_id is present, SimpleX item ids are local per contact/group,
    so an update matches only the same (chat_item_id, contact_id, group_id)
    scope; this prevents cross-chat overwrites. New DMs also unhide the contact,
    and group messages append a group_activity row.
    """
    conn = _connect()

    if chat_item_id is not None:
        # NOTE (Bug A): chat_item_id in SimpleX CLI is LOCAL PER-CONTACT
        # (resets to 1..N for each contact). The previous WHERE clause matched any
        # row with the same chat_item_id, regardless of which contact/group it
        # belonged to. Result: one user's chat_item_id=12089 matched a row belonging
        # to another contact (who also had chat_item_id=12089 from a different chat),
        # and silently overwrote its text/sender — keeping the wrong contact_id.
        # Now: UPDATE only matches when (chat_item_id, contact_id, group_id) all align.
        cur = conn.execute(
            """UPDATE messages
               SET text=?, msg_type=?, file_path=?, is_captcha=?,
                   group_id=COALESCE(?, group_id),
                   contact_id=CASE WHEN ? IS NOT NULL THEN NULL ELSE contact_id END,
                   sender=CASE WHEN ?='Bot' THEN sender ELSE ? END,
                   timestamp=datetime('now'),
                   deleted_from_cli=CASE WHEN ?='Bot' THEN 1 ELSE deleted_from_cli END
               WHERE chat_item_id=?
                 AND COALESCE(contact_id, -1) = COALESCE(?, contact_id, -1)
                 AND COALESCE(group_id, -1)   = COALESCE(?, group_id, -1)""",
            (
                sanitize(text),
                sanitize(msg_type, 50),
                file_path,
                1 if is_captcha else 0,
                group_id,
                group_id,
                sanitize(sender),
                sanitize(sender),
                sanitize(sender),
                chat_item_id,
                contact_id,
                group_id,
            ),
        )

        if cur.rowcount > 0:
            conn.commit()
            conn.close()
            return

    clean_sender = sanitize(sender)
    conn.execute(
        """
        INSERT INTO messages (group_id, contact_id, sender, text, msg_type, file_path, is_captcha, chat_item_id, deleted_from_cli)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
    """,
        (
            group_id,
            contact_id,
            clean_sender,
            sanitize(text),
            sanitize(msg_type, 50),
            file_path,
            1 if is_captcha else 0,
            chat_item_id,
            1 if clean_sender == "Bot" else 0,
        ),
    )

    if contact_id:
        conn.execute(
            "UPDATE contacts SET hidden = 0 WHERE contact_id = ?", (contact_id,)
        )
    if group_id:
        try:
            ev_type = (
                msg_type if msg_type in ("text", "image", "video", "file") else "msg"
            )
            conn.execute(
                "INSERT INTO group_activity (group_id, event_type) VALUES (?, ?)",
                (group_id, ev_type),
            )
        except Exception:
            pass

    conn.commit()
    conn.close()


def log_outgoing_bot_message_from_ref(
    chat_ref: str, text: str, msg_type: str = "text", chat_item_id=None
) -> None:
    """Persist an outgoing bot reply directly to crawler.db for the WebUI.

    Previously the WebUI saw bot replies only if simplex-chat emitted a sent
    newChatItems event and the bot re-ingested it. After making the CLI
    transport-only (aggressive local deletion/cleanup), sent events are not a
    reliable archive source. The durable archive is crawler.db, so log direct
    outgoing replies here.

    Handles both DM (@contact_id) and group (#group_id) refs.
    Duplicate guard handles the case where a sent event is also received.
    """
    try:
        ref = (chat_ref or "").strip()
        clean = sanitize(text)
        if not clean:
            return

        conn = _connect()
        try:
            if ref.startswith("@"):
                m = re.match(r"^@(\d+)$", ref)
                if not m:
                    return
                contact_id = int(m.group(1))
                dup = conn.execute(
                    """
                    SELECT 1 FROM messages
                    WHERE contact_id=? AND sender='Bot' AND text=?
                      AND timestamp >= datetime('now','-5 seconds')
                    LIMIT 1
                    """,
                    (contact_id, clean),
                ).fetchone()
                if not dup:
                    conn.execute(
                        "INSERT INTO messages (group_id, contact_id, sender, text, msg_type, is_captcha, chat_item_id) VALUES (NULL, ?, 'Bot', ?, ?, 0, ?)",
                        (contact_id, clean, msg_type, chat_item_id),
                    )
            elif ref.startswith("#"):
                # Group message: extract group_id (strip support scope like (_support))
                g_ref = ref.split("(")[0]  # #3102(_support) -> #3102
                m = re.match(r"^#(\d+)", g_ref)
                if not m:
                    return
                group_id = int(m.group(1))
                dup = conn.execute(
                    """
                    SELECT 1 FROM messages
                    WHERE group_id=? AND sender='Bot' AND text=?
                      AND timestamp >= datetime('now','-5 seconds')
                    LIMIT 1
                    """,
                    (group_id, clean),
                ).fetchone()
                if not dup:
                    conn.execute(
                        "INSERT INTO messages (group_id, contact_id, sender, text, msg_type, is_captcha, chat_item_id, deleted_from_cli) VALUES (?, NULL, 'Bot', ?, ?, 0, ?, 1)",
                        (group_id, clean, msg_type, chat_item_id),
                    )
            else:
                return
            conn.commit()
        finally:
            conn.close()
    except Exception as e:
        log.warning("log_outgoing_bot_message_from_ref failed ref=%s: %s", chat_ref, e)


def upsert_contact(
    contact_id, display_name, full_name="", image="", description="", image_file=""
):
    """Store contact metadata. image_file is the relative avatar filename (if any)."""
    conn = _connect()
    try:
        conn.execute(
            """
            INSERT INTO contacts (contact_id, display_name, full_name, image, description, image_file, connected_at)
            VALUES (?, ?, ?, ?, ?, ?, datetime('now'))
            ON CONFLICT(contact_id) DO UPDATE SET
                display_name=excluded.display_name,
                full_name=excluded.full_name,
                image=CASE WHEN excluded.image LIKE 'data:%' THEN '' ELSE excluded.image END,
                description=excluded.description,
                image_file=CASE WHEN excluded.image_file != '' THEN excluded.image_file ELSE contacts.image_file END
        """,
            (
                int(contact_id),
                sanitize(display_name),
                sanitize(full_name),
                sanitize(image),
                sanitize(description),
                sanitize(image_file, 256),
            ),
        )
        conn.commit()
    finally:
        conn.close()


def is_scrape_like_profile(*parts: str) -> bool:
    """Heuristic only for bot/crawler contacts, never for groups.

    NOTE: match only if display name is exactly 'crawler' (lowercase).
    Previous substring match caused false positives (e.g. real users whose
    display name happened to contain 'crawler' were auto-flagged as scrape bots).
    """
    text = " ".join(str(p or "") for p in parts).lower().strip()
    return text == "crawler"


def register_scrape_contact(
    contact_id: int, label: str = "", page_size: int = 10, notes: str = ""
):
    if not contact_id:
        return
    conn = _connect()
    try:
        conn.execute(
            """
            INSERT INTO scrape_contacts (contact_id, label, page_size, next_offset, active, notes, last_seen_at)
            VALUES (?, ?, ?, ?, 1, ?, datetime('now'))
            ON CONFLICT(contact_id) DO UPDATE SET
                label=CASE WHEN excluded.label!='' THEN excluded.label ELSE scrape_contacts.label END,
                page_size=excluded.page_size,
                active=1,
                notes=CASE WHEN excluded.notes!='' THEN excluded.notes ELSE scrape_contacts.notes END,
                last_seen_at=datetime('now')
        """,
            (
                int(contact_id),
                sanitize(label, 200),
                int(page_size or 10),
                int(page_size or 10),
                sanitize(notes, 500),
            ),
        )
        conn.commit()
    finally:
        conn.close()


def get_scrape_contact(contact_id: int):
    if not contact_id:
        return None
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT * FROM scrape_contacts WHERE contact_id=? AND active=1",
            (int(contact_id),),
        ).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def find_contact_id_by_link_token(token: str):
    """Best-effort map a contact invite token to an existing frontend contact id.

    We keep this app-DB only to avoid writing into SimpleX DBs. It is used by
    one-shot helper scripts through imports if needed.
    """
    if not token:
        return None
    if db_layer.is_postgres():
        return None
    try:
        ext_db = Path(DB_PATH).parent.parent / "simplex-data-frontend" / "chat_chat.db"
        if not ext_db.exists():
            return None
        con = sqlite3.connect(
            ext_db.resolve().as_uri() + "?mode=ro", uri=True, timeout=5
        )
        try:
            con.row_factory = sqlite3.Row
            row = con.execute(
                """
                SELECT c.contact_id
                FROM contacts c
                LEFT JOIN contact_profiles cp ON c.contact_profile_id=cp.contact_profile_id
                WHERE CAST(cp.contact_link AS TEXT) LIKE ?
                   OR CAST(c.custom_data AS TEXT) LIKE ?
                ORDER BY c.contact_id DESC LIMIT 1
            """,
                (f"%{token}%", f"%{token}%"),
            ).fetchone()
        finally:
            con.close()
        return int(row["contact_id"]) if row else None
    except Exception:
        return None


def compute_next_scrape_command(
    contact_id: int, text: str, default_page_size: int = 10
) -> str:
    """Return the next /all command for an external crawler bot.

    Supports both formats:
      - `Next page: /all 10` (use exactly what it gives)
      - `Next page:` only (send /all 10, /all 20, ...)
    """
    explicit = re.search(r"Next page:\s*(/all\s+\d+)", text or "", flags=re.IGNORECASE)
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT page_size, next_offset FROM scrape_contacts WHERE contact_id=?",
            (int(contact_id),),
        ).fetchone()
        page_size = int(
            (row["page_size"] if row else default_page_size) or default_page_size
        )
        if explicit:
            cmd = re.sub(r"\s+", " ", explicit.group(1).strip())
            m = re.search(r"(\d+)", cmd)
            next_offset = (int(m.group(1)) + page_size) if m else page_size
        else:
            current = int((row["next_offset"] if row else page_size) or page_size)
            cmd = f"/all {current}"
            next_offset = current + page_size
        conn.execute(
            """
            INSERT INTO scrape_contacts (contact_id, page_size, next_offset, active, last_command_at, last_seen_at)
            VALUES (?, ?, ?, 1, datetime('now'), datetime('now'))
            ON CONFLICT(contact_id) DO UPDATE SET
                page_size=excluded.page_size,
                next_offset=excluded.next_offset,
                active=1,
                last_command_at=datetime('now'),
                last_seen_at=datetime('now')
        """,
            (int(contact_id), page_size, next_offset),
        )
        conn.commit()
        return cmd
    finally:
        conn.close()


def save_submitted_link(link: str, submitted_by: str = "") -> bool:
    """Validate and enqueue a group/channel invite link for link_worker.

    Group (/g#) and channel (/c#/full public-group) links are accepted. The
    link is also recorded in managed_links as discovered with unknown join role
    and publication disabled. Known token families and known communities are
    aliased but not auto-requeued; only explicit rejoin sources reset failed
    rows. New links enter a bounded 'pending' queue.
    """
    conn = _connect()
    try:
        if not link or len(str(link)) > _MAX_LINK_LEN:
            return False
        if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in str(link)):
            return False
        clean = canonicalize_link_for_storage(link)
        if not clean or len(clean) > _MAX_LINK_LEN:
            return False
        glid = _extract_group_link_id(clean)
        validated = _validate_group_link(clean)
        if not validated:
            log.warning("save_submitted_link: rejected invalid community link")
            return False
        clean = canonicalize_link_for_storage(validated)
        glid = _extract_group_link_id(clean) or glid
        try:
            managed_links.record_discovered_link(
                conn,
                clean,
                source=submitted_by,
                evidence="submitted_link",
            )
            conn.commit()
        except Exception as _disc_err:
            log.debug("record_discovered_link skipped: %s", type(_disc_err).__name__)

        # Token-family known short link (bare /g#T and /g#T?c=... are SAME invite).
        # UNIQUE(link) is full-string, so without this a rediscovered bare form of a
        # known ?c= link would INSERT as pending and re-join → pending_review spam.
        try:
            _tok, _ = _short_g_token(clean)
        except Exception:
            _tok = None
        manual_reset = str(submitted_by or "").startswith(
            (
                "manual_rejoin",
                "manual_test",
                "rejoin_visible_unique_left",
                "auto_rejoin_left",
            )
        )
        if _tok and not manual_reset:
            fam = conn.execute(
                """
                SELECT id, status, group_id, link FROM submitted_links
                WHERE link LIKE ?
                ORDER BY id DESC LIMIT 20
                """,
                (f"%{_tok}%",),
            ).fetchall()
            if fam:
                # Any prior row for this token → known. Alias only, never auto-requeue.
                for fr in fam:
                    gid = fr["group_id"]
                    if gid:
                        try:
                            conn.execute(
                                """
                                INSERT INTO group_alias_links (canonical_group_id, group_id, link, group_link_id)
                                VALUES (?, ?, ?, ?)
                                ON CONFLICT(link) DO UPDATE SET
                                    canonical_group_id=excluded.canonical_group_id,
                                    group_id=excluded.group_id,
                                    discovered_at=datetime('now')
                                """,
                                (gid, gid, clean, glid or None),
                            )
                        except Exception:
                            pass
                # Also match via group_alias_links on token
                ar = conn.execute(
                    "SELECT group_id FROM group_alias_links WHERE link LIKE ? LIMIT 1",
                    (f"%{_tok}%",),
                ).fetchone()
                if ar and ar["group_id"]:
                    try:
                        conn.execute(
                            """
                            INSERT INTO group_alias_links (canonical_group_id, group_id, link, group_link_id)
                            VALUES (?, ?, ?, ?)
                            ON CONFLICT(link) DO UPDATE SET discovered_at=datetime('now')
                            """,
                            (ar["group_id"], ar["group_id"], clean, glid or None),
                        )
                    except Exception:
                        pass
                conn.commit()
                return False

        # Try to find an existing group associated with this link
        existing_group = None
        if glid:
            existing_group = conn.execute(
                """
                SELECT group_id, status, COALESCE(membership_status,'') AS membership_status
                FROM groups
                WHERE (group_link_id=? OR link=?) AND status NOT IN ('deleted','leaving')
                ORDER BY duplicate_of_group_id IS NOT NULL,
                         CASE WHEN status='joined' THEN 0 WHEN status='left' THEN 2 ELSE 1 END,
                         id DESC
                LIMIT 1
                """,
                (glid, clean),
            ).fetchone()
        else:
            existing_group = conn.execute(
                """
                SELECT group_id, status, COALESCE(membership_status,'') AS membership_status
                FROM groups
                WHERE link=? AND status NOT IN ('deleted','leaving')
                ORDER BY duplicate_of_group_id IS NOT NULL,
                         CASE WHEN status='joined' THEN 0 WHEN status='left' THEN 2 ELSE 1 END,
                         id DESC
                LIMIT 1
                """,
                (clean,),
            ).fetchone()

        if not existing_group:
            alias_row = None
            if glid:
                alias_row = conn.execute(
                    "SELECT group_id FROM group_alias_links WHERE group_link_id=? OR link=? LIMIT 1",
                    (glid, clean),
                ).fetchone()
            else:
                alias_row = conn.execute(
                    "SELECT group_id FROM group_alias_links WHERE link=? LIMIT 1",
                    (clean,),
                ).fetchone()
            if alias_row:
                existing_group = conn.execute(
                    """
                    SELECT group_id, status, COALESCE(membership_status,'') AS membership_status
                    FROM groups
                    WHERE group_id=? AND status NOT IN ('deleted','leaving')
                    LIMIT 1
                    """,
                    (alias_row["group_id"],),
                ).fetchone()

        if existing_group:
            if glid:
                conn.execute(
                    """
                    INSERT INTO group_alias_links (canonical_group_id, group_id, link, group_link_id)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(link) DO UPDATE SET
                        canonical_group_id=excluded.canonical_group_id,
                        group_id=excluded.group_id,
                        group_link_id=excluded.group_link_id,
                        discovered_at=datetime('now')
                    """,
                    (
                        existing_group["group_id"],
                        existing_group["group_id"],
                        clean,
                        glid,
                    ),
                )
            # Already known group (any status including left): alias only.
            # Do NOT auto-reconnect just because the same link was seen again
            # in a chat/description. That re-created pending_review spam for
            # groups already indexed and intentionally left (dedup). Explicit
            # rejoin only via manual_rejoin / auto_rejoin_left / UI force-rejoin.
            conn.commit()
            return False

        pending_count = conn.execute(
            "SELECT COUNT(*) FROM submitted_links WHERE status IN ('pending','processing','requested','connecting')"
        ).fetchone()[0]
        if pending_count >= MAX_PENDING_LINKS:
            log.warning(
                "save_submitted_link: queue limit %d reached; refusing new link",
                MAX_PENDING_LINKS,
            )
            return False
        cur = conn.execute(
            "INSERT OR IGNORE INTO submitted_links (link, submitted_by, status, group_link_id) VALUES (?, ?, 'pending', ?)",
            (clean, sanitize(submitted_by), glid or None),
        )
        if cur.rowcount > 0:
            conn.execute(
                "UPDATE stats SET total_submitted = total_submitted + 1 WHERE id = 1"
            )
            conn.commit()
            return True

        # Existing submitted link: do NOT reset queued/requested/failed links just because
        # a normal user pasted them again. That caused "already indexed" confusion and
        # re-queued broken links. Only explicit internal/manual rejoin sources may reset.
        row = conn.execute(
            "SELECT id, status, group_id FROM submitted_links WHERE link=? ORDER BY id DESC LIMIT 1",
            (clean,),
        ).fetchone()
        manual_reset = str(submitted_by or "").startswith(
            (
                "manual_rejoin",
                "manual_test",
                "rejoin_visible_unique_left",
                "auto_rejoin_left",
            )
        )
        if row and manual_reset:
            before = conn.total_changes
            conn.execute(
                """
                UPDATE submitted_links
                SET status='pending',
                    submitted_by=CASE WHEN submitted_by='' THEN ? ELSE submitted_by END,
                    group_link_id=CASE WHEN COALESCE(group_link_id,'')='' THEN ? ELSE group_link_id END,
                    processing_started_at=NULL,
                    attempts=0,
                    last_error='manual_retry'
                WHERE id=?
                  AND status IN ('failed','error','connected','done','requested','connecting','processing','paused_unique_rejoin_after_cleanup','paused_during_leave_cleanup')
            """,
                (sanitize(submitted_by), glid or None, row["id"]),
            )
            changed = conn.total_changes > before
            conn.commit()
            return changed
        # Known submitted link: NEVER auto-requeue on rediscovery.
        # Previously, left/duplicate group_id triggered status=pending
        # (reassociate_to_canonical) and the crawler rejoined groups already
        # known for days, creating new pending_review rows. Rule: known
        # links need no action unless an explicit rejoin source is set
        # (manual_rejoin etc).
        conn.commit()
        return False
    finally:
        conn.close()


def reindex_dm_links(limit: int | None = 80):
    """Re-scan stored DM messages for simplex group links.

    Startup scan is intentionally tiny to avoid boot stalls. Use a larger limit offline.
    """
    conn = _connect()
    sql = "SELECT contact_id, text FROM messages WHERE contact_id IS NOT NULL AND text IS NOT NULL AND text != '' ORDER BY id DESC"
    params = ()
    if limit and limit > 0:
        sql += " LIMIT ?"
        params = (limit,)
    rows = conn.execute(sql, params).fetchall()
    conn.close()
    total_added = 0
    for row in rows:
        cid = row["contact_id"]
        text = row["text"]
        links = extract_simplex_links(text)
        for link in links:
            try:
                if save_submitted_link(link, f"contact:{cid}"):
                    total_added += 1
            except sqlite3.OperationalError as e:
                log.warning("DM reindex skipped link because DB was busy: %s", e)
    log.info(
        "DM reindex completed: scanned %d messages, found %d new links",
        len(rows),
        total_added,
    )
    return total_added


def build_public_export_file(contact_id: int | None = None) -> str:
    """Create a privacy-minimal, versioned public catalog export.

    Only explicit allowlisted group metadata and active, operator-authorized
    managed group links are exported. Private one-time invitations, aliases,
    DMs, contacts, member data, internal IDs/timestamps and SimpleX DB data are
    never included.
    """
    os.makedirs(EXPORT_DIR, exist_ok=True)
    conn = _connect()
    try:
        rows = conn.execute(
            """
            SELECT group_id, name, full_name, short_descr, description,
                   COALESCE(community_type,'unknown') AS community_type,
                   member_count, COALESCE(member_count_known,0) AS member_count_known,
                   discovered_at, last_updated
            FROM groups
            WHERE status != 'deleted' AND status != 'deleted_by_creator'
              AND duplicate_of_group_id IS NULL AND COALESCE(hidden,0)=0
            ORDER BY name COLLATE NOCASE ASC, group_id ASC
            LIMIT ?
            """,
            (EXPORT_MAX_GROUPS,),
        ).fetchall()
        public_links_by_gid: dict[int, list[dict]] = {}
        for m in managed_links.search_authorized_group_links(conn):
            if m.get("group_id") is None:
                continue
            gid = int(m["group_id"])
            link_value = (m.get("short_link") or m.get("full_link") or "").strip()
            if not link_value:
                continue
            public_links_by_gid.setdefault(gid, []).append(
                {
                    "url": link_value,
                    "community_type": community.normalize_community_type(
                        m.get("community_type")
                    ),
                    "join_role": community.normalize_join_role(
                        m.get("join_role"), m.get("community_type")
                    ),
                }
            )
        groups = []
        for g in rows:
            gid = int(g["group_id"])
            ctype = community.normalize_community_type(g["community_type"])
            known = bool(g["member_count_known"]) or int(g["member_count"] or 0) > 0
            groups.append(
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
            "groups": groups,
        }
        fn = f"groups-export-{os.urandom(6).hex()}.json"
        path = os.path.join(EXPORT_DIR, fn)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        return path
    finally:
        conn.close()


def _validate_source_archive(raw: bytes) -> None:
    """Validate the downloaded GitHub ZIP is a sane public-source archive.

    Rejects traversal/absolute entry names, excessive entry counts, zip bombs
    (bounded declared uncompressed size) and obvious secret/internal-name
    patterns (VCS metadata, env files, databases, private keys, local secrets).
    """
    import io
    import zipfile

    if not raw or len(raw) > SOURCE_ARCHIVE_MAX_BYTES:
        raise RuntimeError("source archive is empty or exceeds size limit")
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as zf:
            infos = zf.infolist()
            if not infos or len(infos) > 20000:
                raise RuntimeError("source archive entry count out of bounds")
            total_uncompressed = 0
            forbidden_parts = (
                ".git/",
                "secrets/",
            )
            forbidden_suffixes = (
                ".db",
                ".db-wal",
                ".db-shm",
                ".sqlite",
                ".sqlite3",
                ".pem",
                ".key",
                ".p12",
                ".pfx",
            )
            for info in infos:
                name = info.filename.replace("\\", "/")
                if not name or name.startswith("/") or ".." in name.split("/"):
                    raise RuntimeError("source archive contains unsafe path")
                low = name.lower()
                base = low.rsplit("/", 1)[-1]
                if (
                    any(part in low for part in forbidden_parts)
                    or base == ".env"
                    or (base.startswith(".env.") and not base.endswith(".example"))
                ):
                    raise RuntimeError("source archive contains private/secret paths")
                if low.endswith(forbidden_suffixes) or base.startswith("id_rsa"):
                    raise RuntimeError("source archive contains key/database files")
                total_uncompressed += int(info.file_size or 0)
                if total_uncompressed > 64 * 1024 * 1024:
                    raise RuntimeError("source archive uncompressed size too large")
    except zipfile.BadZipFile as exc:
        raise RuntimeError("downloaded source archive is not a valid zip") from exc


def build_source_archive_file() -> str:
    """Download the public crawlerbot GitHub source ZIP via Tor and save a copy.

    The download is bounded and validated as a public-source ZIP before a
    unique 0600 file is placed in EXPORT_DIR for the frontend SimpleX CLI to
    send. A short-lived cache avoids downloading the same archive on every
    /source request.
    """
    os.makedirs(EXPORT_DIR, exist_ok=True)
    cache_path = os.path.join(EXPORT_DIR, "crawlerbot-source-cache.zip")
    data = b""
    if SOURCE_ARCHIVE_CACHE_SECONDS > 0 and os.path.isfile(cache_path):
        try:
            if os.path.islink(cache_path):
                raise OSError("cache path is a symlink")
            age = time.time() - os.path.getmtime(cache_path)
            if 0 <= age < SOURCE_ARCHIVE_CACHE_SECONDS:
                cached = _read_file_bytes(cache_path, SOURCE_ARCHIVE_MAX_BYTES + 1)
                if cached and len(cached) <= SOURCE_ARCHIVE_MAX_BYTES:
                    try:
                        _validate_source_archive(cached)
                        data = cached
                    except RuntimeError:
                        data = b""
        except OSError:
            data = b""
    if not data:
        raw = http_get_via_socks(
            SOURCE_ARCHIVE_URL,
            TOR_SOCKS_HOST,
            TOR_SOCKS_PORT,
            timeout=45,
            max_bytes=SOURCE_ARCHIVE_MAX_BYTES,
        )
        _validate_source_archive(raw)
        tmp_cache = f"{cache_path}.{os.urandom(4).hex()}.tmp"
        fd = os.open(tmp_cache, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(raw)
            os.replace(tmp_cache, cache_path)
        except Exception:
            try:
                os.unlink(tmp_cache)
            except OSError:
                pass
            raise
        data = raw
    fn = f"crawlerbot-source-{os.urandom(6).hex()}.zip"
    path = os.path.join(EXPORT_DIR, fn)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    return path


def export_rate_limit_status(contact_id: int):
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT last_export_at FROM export_rate_limits WHERE contact_id=?",
            (int(contact_id),),
        ).fetchone()
        if not row:
            return True, 0
        remaining = conn.execute(
            "SELECT CAST((strftime('%s', last_export_at) + CAST(? AS INTEGER)*86400) - strftime('%s','now') AS INTEGER)",
            (EXPORT_RATE_LIMIT_DAYS,),
        ).fetchone()[0]
        return (remaining is None or remaining <= 0), max(0, int(remaining or 0))
    finally:
        conn.close()


def mark_export_sent(contact_id: int):
    conn = _connect()
    try:
        conn.execute(
            """
            INSERT INTO export_rate_limits (contact_id, last_export_at)
            VALUES (?, datetime('now'))
            ON CONFLICT(contact_id) DO UPDATE SET last_export_at=datetime('now')
        """,
            (int(contact_id),),
        )
        conn.commit()
    finally:
        conn.close()


def queue_command_once_conn(conn, command: str):
    """Queue a raw SimpleX command only once while it is pending/in_progress.

    Prevents thousands of duplicate /_leave commands when /_groups refreshes keep
    reporting already-known duplicate local group accounts.
    """
    if not command or not str(command).strip():
        return
    command = str(command).strip()
    conn.execute(
        """
        INSERT INTO commands (command, status)
        SELECT ?, 'pending'
        WHERE NOT EXISTS (
            SELECT 1 FROM commands
            WHERE command=? AND status IN ('pending','in_progress')
        )
    """,
        (command, command),
    )


def reconcile_leaving_from_simplex_db_sync() -> int:
    """Sync crawler.db with the REAL state from the SimpleX CLI DB.

    The CLI DB (chat_chat.db) is the SOURCE OF TRUTH for group membership.
    The crawler.db must ALWAYS reflect what the CLI sees, not what we think
    should be. This function:

    1. Reads ALL group_members from the CLI DB (not just left/removed/deleted/connected)
    2. For each group, updates crawler.db to match the CLI's member_status
    3. If the CLI says 'pending_approval' but crawler.db says 'left', the crawler.db
       is WRONG — update it to pending_approval (the /_delete entity was never sent/executed)
    4. If the CLI says 'left'/'removed'/'deleted', mark crawler.db as left
    5. If the CLI says 'connected', mark crawler.db as joined

    This ensures the webUI ALWAYS shows the reality of the CLI.
    """
    if db_layer.is_postgres() or not os.path.exists(SIMPLEX_CHAT_DB_PATH):
        # PostgreSQL-backed SimpleX Chat does not expose an internal SQLite
        # database; rely on the official /_groups API and events instead of
        # inspecting or modifying SimpleX-managed tables directly.
        return 0
    try:
        _sdb_uri = Path(SIMPLEX_CHAT_DB_PATH).resolve().as_uri()
        sdb = sqlite3.connect(f"{_sdb_uri}?mode=ro", uri=True, timeout=10)
        try:
            sdb.row_factory = sqlite3.Row
            rows = sdb.execute("""
                SELECT group_id, member_status
                FROM group_members
                WHERE member_category='user'
                  AND user_id=1
                  AND contact_id=1
            """).fetchall()
        finally:
            sdb.close()
    except Exception as e:
        log.warning("simplex-db reconcile read failed: %s", type(e).__name__)
        return 0
    conn = _connect()
    changed = 0
    try:
        for r in rows:
            gid = int(r["group_id"])
            ms = sanitize(r["member_status"], 80) or "left"
            if ms in ("connected", "accepted", "announced", "complete", "creator"):
                # Bot is a full member — mark as joined/connected
                cur = conn.execute(
                    "UPDATE groups SET status='joined', membership_status=?, has_directory_captcha=0, last_updated=datetime('now') WHERE group_id=? AND status NOT IN ('joined','deleted','deleted_by_creator')",
                    (ms, gid),
                )
            elif ms in ("pending_review", "pending_approval"):
                # Bot is still pending in the CLI. The crawler.db MUST reflect this.
                # NOTE: if the group is in 'leaving' status, do NOT set it back
                # to pending. It means we queued /_leave but the CLI has not
                # executed it yet. The reconcile must NOT overwrite 'leaving' with
                # 'pending', otherwise the /_leave is never executed.
                cur = conn.execute(
                    "UPDATE groups SET status=?, membership_status=?, last_updated=datetime('now') WHERE group_id=? AND status NOT IN ('leaving','left','deleted','deleted_by_creator') AND (status != ? OR membership_status != ?)",
                    (ms, ms, gid, ms, ms),
                )
                # NOTE (verified against the Haskell source): if the group is
                # a duplicate and still pending in the CLI, queue /_leave (NOT /_delete entity).
                # /_leave sends XGrpLeave to the group's admins, /_delete entity does not.
                dup_row = conn.execute(
                    "SELECT duplicate_of_group_id FROM groups WHERE group_id=? AND duplicate_of_group_id IS NOT NULL",
                    (gid,),
                ).fetchone()
                if dup_row:
                    has_cmd = conn.execute(
                        "SELECT 1 FROM commands WHERE command=? AND status IN ('pending','in_progress')",
                        (f"/_leave #{gid}",),
                    ).fetchone()
                    if not has_cmd:
                        conn.execute(
                            "INSERT OR IGNORE INTO commands (command, status) VALUES (?, 'pending')",
                            (f"/_leave #{gid}",),
                        )
                        log.info(
                            "reconcile: queued /_leave #%s (duplicate still pending in CLI)",
                            gid,
                        )
            else:
                # left, removed, deleted, rejected — bot has left
                cur = conn.execute(
                    "UPDATE groups SET status='left', membership_status=?, last_updated=datetime('now') WHERE group_id=? AND status NOT IN ('left','deleted','deleted_by_creator')",
                    (ms, gid),
                )
                # Mark /_leave and /_delete commands as executed
                conn.execute(
                    "UPDATE commands SET status='executed', last_error='confirmed_left_in_simplex_db' WHERE command IN (?, ?) AND status IN ('pending','in_progress')",
                    (f"/_leave #{gid}", f"/_delete #{gid} entity"),
                )
            changed += cur.rowcount
        conn.execute("""
            UPDATE commands
            SET status='executed', last_error='already_left_or_deleted'
            WHERE status IN ('pending','in_progress')
              AND command LIKE '/_leave #%'
              AND CAST(REPLACE(command, '/_leave #', '') AS INTEGER) IN (
                  SELECT group_id FROM groups WHERE status IN ('left','deleted')
              )
        """)
        conn.commit()
        return changed
    finally:
        conn.close()


# Subquery for activity observed in last 42h per group
_MSG42H_SUBQ = "(SELECT COUNT(*) FROM group_activity WHERE group_activity.group_id=g.group_id AND datetime(group_activity.ts) >= datetime('now','-42 hours'))"


def _parse_search_query(query: str):
    safe_q = sanitize(query, MAX_QUERY_LEN).strip()
    sort = "recent"
    for flag, sname in (
        ("-members", "members"),
        ("-popular", "popular"),
        ("-name", "name"),
    ):
        if re.search(
            r"(^|\s)" + re.escape(flag) + r"(\s|$)", safe_q, flags=re.IGNORECASE
        ):
            sort = sname
            safe_q = re.sub(
                r"(^|\s)" + re.escape(flag) + r"(\s|$)",
                " ",
                safe_q,
                flags=re.IGNORECASE,
            ).strip()
    use_regex = False
    if re.search(r"(^|\s)-+regex(\s|$)", safe_q, flags=re.IGNORECASE):
        use_regex = True
        safe_q = re.sub(
            r"(^|\s)-+regex(\s|$)", " ", safe_q, flags=re.IGNORECASE
        ).strip()
    # NOTE: -hidedead flag — hide groups with no working link
    # (no submitted_links with status='connected').
    # Same parsing pattern as -regex and -filterresults.
    hide_dead = False
    if re.search(r"(^|\s)-+hidedead(\s|$)", safe_q, flags=re.IGNORECASE):
        hide_dead = True
        safe_q = re.sub(
            r"(^|\s)-+hidedead(\s|$)", " ", safe_q, flags=re.IGNORECASE
        ).strip()
    # NOTE: quoted phrases are extracted into exact
    # ONLY when there are no AND/OR/NOT operators. With operators the
    # quotes stay in safe_q and the boolean evaluator handles them
    # per term (before, "phrase" AND x only matched "phrase").
    exact = None
    _has_bool = (" AND " in safe_q) or (" OR " in safe_q) or (" NOT " in safe_q)
    if (
        not _has_bool
        and len(safe_q) >= 2
        and safe_q.startswith('"')
        and safe_q.endswith('"')
    ):
        exact = sanitize(safe_q[1:-1].strip(), MAX_QUERY_LEN)
        safe_q = ""
    elif not _has_bool:
        m = re.search(r'"([^"]+)"', safe_q)
        if m:
            exact = sanitize(m.group(1).strip(), MAX_QUERY_LEN)
            safe_q = re.sub(r'"[^"]+"', " ", safe_q).strip()
    return safe_q, exact, use_regex, sort, hide_dead


def _parse_community_search_query(query: str):
    """Parse search flags/phrases plus community type:/role: filters."""
    filters = community.extract_search_filters(sanitize(query, MAX_QUERY_LEN))
    safe_q, exact, use_regex, sort, hide_dead = _parse_search_query(
        filters.clean_query
    )
    return safe_q, exact, use_regex, sort, hide_dead, filters


def _public_roles_by_group(
    conn,
) -> dict[tuple[int, str], set[str]]:
    """Map (group_id, community_type) -> publishable join roles only."""
    roles: dict[tuple[int, str], set[str]] = {}
    try:
        for lnk in managed_links.search_authorized_group_links(conn):
            gid_raw = lnk.get("group_id")
            if gid_raw is None:
                continue
            try:
                gid = int(gid_raw)
            except (TypeError, ValueError):
                continue
            ctype = community.normalize_community_type(lnk.get("community_type"))
            role = community.normalize_join_role(
                lnk.get("join_role"), lnk.get("community_type")
            )
            if role != community.JOIN_ROLE_UNKNOWN:
                roles.setdefault((gid, ctype), set()).add(role)
    except Exception as exc:
        log.debug("public roles lookup failed: %s", type(exc).__name__)
    return roles


def _is_restricted_contributor_link(
    conn, link: str, group_id: int | None = None
) -> bool:
    """True when a link maps to a channel contributor link lacking consent.

    Used by leaderboard aggregation so unauthorized channel contributor links
    remain excluded from rankings even before publication review.
    """
    link = (link or "").strip()
    if not link:
        return False
    token, _ = _short_g_token(link)
    rows = []
    try:
        if group_id:
            rows.extend(
                conn.execute(
                    "SELECT full_link, short_link, community_type, join_role, "
                    "contributor_publication_authorized, state FROM managed_links "
                    "WHERE link_type='group' AND group_id=?",
                    (int(group_id),),
                ).fetchall()
            )
        rows.extend(
            conn.execute(
                "SELECT full_link, short_link, community_type, join_role, "
                "contributor_publication_authorized, state FROM managed_links "
                "WHERE link_type='group' AND (full_link=? OR short_link=?)",
                (link, link),
            ).fetchall()
        )
    except Exception:
        return False
    for row in rows:
        d = dict(row)
        row_links = " ".join(
            str(d.get(k) or "") for k in ("full_link", "short_link")
        )
        if (
            d.get("full_link") != link
            and d.get("short_link") != link
            and (not token or token not in row_links)
        ):
            continue
        ctype = community.normalize_community_type(d.get("community_type"))
        if ctype != community.COMMUNITY_CHANNEL:
            continue
        role = community.normalize_join_role(
            d.get("join_role"), d.get("community_type")
        )
        if role != community.JOIN_ROLE_CONTRIBUTOR:
            continue
        if int(d.get("contributor_publication_authorized") or 0) != 1:
            return True
    return False


def _normalize_search_text(text: str) -> str:
    """Normalize Unicode text for search matching.
    Uses NFKD to convert Mathematical Alphanumeric Symbols (𝕸𝖆𝖌𝖎𝖈) and other
    fancy Unicode to their ASCII equivalents (Magic), then lowercases.
    Without it, searching 'magic' would not match '𝕸𝖆𝖌𝖎𝖈'.
    """
    return unicodedata.normalize("NFKD", text).lower()


def _row_matches_search(r, raw_q: str, exact: str | None, use_regex: bool) -> bool:
    hay = " ".join(
        [
            str(r.get("name") or ""),
            str(r.get("full_name") or ""),
            str(r.get("description") or ""),
            str(r.get("short_descr") or ""),
        ]
    )
    # NOTE: use NFKD normalization so Unicode fancy text matches ASCII search
    hay_norm = _normalize_search_text(hay)
    has_and = " AND " in raw_q
    has_or = " OR " in raw_q
    has_not = " NOT " in raw_q
    has_parens = "(" in raw_q or ")" in raw_q
    if use_regex:
        # NOTE: regex + AND/OR/NOT/parentheses together (before, with
        # -regex the operators were literal text and were ignored).
        # With operators every term is a regex (re.I, raw haystack,
        # like the old mode); without operators the whole query stays ONE
        # regex, exactly as before.
        if has_and or has_or or has_not or has_parens:
            return _eval_boolean_search(raw_q, hay_norm, hay_raw=hay, use_regex=True)
        return safe_regex_search(exact or raw_q or ".*", hay, re.IGNORECASE)
    if exact:
        return _normalize_search_text(exact) in hay_norm
    if not raw_q:
        return True
    # Support uppercase AND/OR/NOT and parenthesized groups with precedence
    # NOT > AND > OR. Grouping lets queries like
    # "(monero OR bitcoin) AND type:channel" work after filter extraction.
    raw_q_norm = _normalize_search_text(raw_q)
    if has_and or has_or or has_not or has_parens:
        return _eval_boolean_search(raw_q, hay_norm)
    # Simple substring match (existing behavior)
    return raw_q_norm in hay_norm


def _boolean_tokenize(query: str) -> list[tuple[str, str]]:
    """Tokenize a search query into parentheses, operators and terms.

    Operators are exact uppercase AND/OR/NOT; quoted phrases stay one term;
    adjacent non-operator words form one substring term (legacy behavior).
    """
    tokens: list[tuple[str, str]] = []
    i = 0
    n = len(query or "")
    while i < n:
        ch = query[i]
        if ch.isspace():
            i += 1
            continue
        if ch in "()":
            tokens.append((ch, ""))
            i += 1
            continue
        if ch == '"':
            end = query.find('"', i + 1)
            if end < 0:
                term = query[i + 1 :]
                i = n
            else:
                term = query[i + 1 : end]
                i = end + 1
            tokens.append(("TERM", term))
            continue
        j = i
        while j < n and not query[j].isspace() and query[j] not in '()"':
            j += 1
        word = query[i:j]
        i = j
        if word in ("AND", "OR", "NOT"):
            tokens.append((word, ""))
        else:
            tokens.append(("TERM", word))
    merged: list[tuple[str, str]] = []
    for kind, value in tokens:
        if kind == "TERM":
            if merged and merged[-1][0] == "TERM":
                merged[-1] = ("TERM", (merged[-1][1] + " " + value).strip())
            elif value:
                merged.append(("TERM", value))
        else:
            merged.append((kind, value))
    return merged


def _boolean_terms(query: str) -> list[str]:
    """Return the normalized term list used by the boolean evaluator."""
    return [value for kind, value in _boolean_tokenize(query) if kind == "TERM" and value]


def _eval_boolean_search(
    query: str, hay_norm: str, hay_raw: str | None = None, use_regex: bool = False
) -> bool:
    """Evaluate a search query with AND/OR/NOT and parentheses.

    Operators must be UPPERCASE; NOT > AND > OR precedence. A term directly
    following another term/group (or NOT) implies AND, preserving the legacy
    "linux NOT arch" behavior. With use_regex=True every term is a regular
    expression matched against the raw haystack.
    """
    if len(query) > MAX_QUERY_LEN:
        return False
    tokens = _boolean_tokenize(query)
    if not tokens or len(tokens) > 256:
        return False
    terms = _boolean_terms(query)
    if use_regex and len(terms) > MAX_REGEX_TERMS:
        return False
    pos = 0
    depth = 0

    def parse_primary() -> bool:
        nonlocal pos, depth
        if pos >= len(tokens):
            return False
        kind, value = tokens[pos]
        if kind == "(":
            if depth >= 32:
                return False
            depth += 1
            pos += 1
            result = parse_or()
            if pos < len(tokens) and tokens[pos][0] == ")":
                pos += 1
            else:
                result = False
            depth -= 1
            return result
        if kind == "TERM":
            pos += 1
            return _term_matches(value, hay_norm, hay_raw, use_regex)
        return False

    def parse_not() -> bool:
        nonlocal pos
        if pos < len(tokens) and tokens[pos][0] == "NOT":
            pos += 1
            return not parse_not()
        return parse_primary()

    def parse_and() -> bool:
        nonlocal pos
        left = parse_not()
        while pos < len(tokens):
            kind = tokens[pos][0]
            if kind == "AND":
                pos += 1
                right = parse_not()
                left = left and right
            elif kind in ("NOT", "TERM", "("):
                right = parse_not()
                left = left and right
            else:
                break
        return left

    def parse_or() -> bool:
        nonlocal pos
        left = parse_and()
        while pos < len(tokens) and tokens[pos][0] == "OR":
            pos += 1
            right = parse_and()
            left = left or right
        return left

    result = parse_or()
    return bool(result and pos == len(tokens))


def _term_matches(
    term: str, hay_norm: str, hay_raw: str | None = None, use_regex: bool = False
) -> bool:
    """Check if a single search term matches the haystack.
    Supports quoted exact phrases: "linux arch".
    With use_regex=True the term is a regular expression (re.I) matched
    against the RAW haystack; an invalid regex matches nothing.
    """
    term = term.strip().strip('"')
    if not term:
        return True
    if use_regex:
        return safe_regex_search(
            term, hay_raw if hay_raw is not None else hay_norm, re.IGNORECASE
        )
    return _normalize_search_text(term) in hay_norm


# ------------------------------------------------------------------
# /notify: notifications for saved searches.
# EVENT-DRIVEN matching: notify_group_event() runs at the exact moment
# of the discovery (upsert_group, NEW non-duplicate group) or
# of the profile update (newChatItems groupProfile). The process
# that sees the event writes notify_outbox; the FRONTEND delivers with
# notify_delivery_worker (same pace as the outbox, ~2s: immediate
# delivery, no extra timer). A group is notified to a
# user ONLY ONCE, ever (notify_sent, key = MIN(id) of the
# cluster: stable across re-parenting). Expired subscription: subscriptions
# are SAVED but silent, without recording notify_sent (so that after renewal
# a future update of the group can still trigger a notification).
# ------------------------------------------------------------------

NOTIFY_ZWSP_CHARS = "\u200b\u200c\u200d\u2060\ufeff"


def _notify_clean_arg(arg: str) -> str:
    """Strip zero-width characters (the ZWSP in the SimpleX menu button
    'Notify new groups', which makes the tap compose-only) and extra spaces."""
    for _ch in NOTIFY_ZWSP_CHARS:
        arg = arg.replace(_ch, "")
    return arg.strip()


def _notify_regex_terms_invalid(query: str):
    """If the query uses -regex, verify that EVERY term compiles as a regex
    (OR/AND/NOT split, like the evaluator). Returns the first invalid
    term, otherwise None."""
    safe_q, exact, use_regex, _s, _h, _filters = _parse_community_search_query(query)
    if not use_regex:
        return None
    terms = _boolean_terms((safe_q or exact) or "")
    if len(terms) > MAX_REGEX_TERMS:
        return "too many terms"
    for t in terms:
        try:
            compile_safe_regex(t, re.IGNORECASE)
        except UnsafeRegexError:
            return t
    return None


def _public_link_matches_filters(
    conn, group_id: int, filters: community.SearchFilters, row_type: str
) -> set[str]:
    """Return public join roles when the community has a matching public link.

    Notifications and role filters only evaluate authorized public links;
    private, revoked, unpublished and unauthorized contributor links never
    contribute a role or trigger a notification.
    """
    if conn is None:
        return set()
    try:
        links = managed_links.search_authorized_group_links(
            conn, group_id=int(group_id)
        )
    except Exception as exc:
        log.debug("public link filter lookup failed: %s", type(exc).__name__)
        return set()
    ctype_norm = community.normalize_community_type(row_type)
    roles: set[str] = set()
    for lnk in links:
        link_type = community.normalize_community_type(lnk.get("community_type"))
        if link_type != ctype_norm:
            continue
        role = community.normalize_join_role(
            lnk.get("join_role"), lnk.get("community_type")
        )
        if role != community.JOIN_ROLE_UNKNOWN:
            roles.add(role)
    return roles


def _notify_row_matches(query: str, row_new: dict, row_old, conn=None):
    """True if row_new matches the query (and old row did not on updates).

    A notification is only emitted when the community has at least one active,
    authorized public link whose type/role is consistent with the filters.
    """
    safe_q, exact, use_regex, _sort, _hd, filters = _parse_community_search_query(
        query
    )
    if filters.invalid:
        return False
    if not safe_q and not exact and not filters.types and not filters.roles:
        return False
    gid = row_new.get("group_id")
    row_type = community.normalize_community_type(row_new.get("community_type"))
    public_roles: set[str] = set()
    if gid is not None and conn is not None:
        try:
            public_roles = _public_link_matches_filters(
                conn, int(gid), filters, row_type
            )
        except (TypeError, ValueError):
            public_roles = set()
        if not public_roles:
            # No public authorized link consistent with the community type.
            return False
    elif conn is not None and gid is None:
        return False
    if filters.roles and not (public_roles & set(filters.roles)):
        return False
    if not community.row_matches_filters(
        row_new, filters, public_join_roles=public_roles
    ):
        return False
    if (safe_q or exact) and not _row_matches_search(
        row_new, safe_q, exact, use_regex
    ):
        return False
    if row_old is not None:
        old_type = community.normalize_community_type(
            row_old.get("community_type", row_type)
        )
        old_roles = (
            _public_link_matches_filters(conn, int(gid), filters, old_type)
            if conn is not None and gid is not None
            else set()
        )
        if filters.roles and not (old_roles & set(filters.roles)):
            old_ok = False
        else:
            old_ok = community.row_matches_filters(
                row_old, filters, public_join_roles=old_roles
            )
        if old_ok and (
            not (safe_q or exact)
            or _row_matches_search(row_old, safe_q, exact, use_regex)
        ):
            return False
    return True


def _notify_group_visible_conn(conn, group_id: int):
    """The group row if it is visible in searches (same filters as
    search_groups: canonical, not deleted, not hidden)."""
    return conn.execute(
        """SELECT g.* FROM groups g WHERE g.group_id=?
           AND g.status NOT IN ('deleted','deleted_by_creator')
           AND g.duplicate_of_group_id IS NULL
           AND COALESCE(g.hidden,0)=0""",
        (group_id,),
    ).fetchone()


def _notify_cluster_key(conn, group_id: int) -> int:
    """Stable identity of the group: MIN(id) of the cluster (the row with
    which it was first discovered). Same as the 'recent' sort by first
    discovery: survives re-parenting/dedup."""
    row = conn.execute(
        "SELECT MIN(c.id) AS m FROM groups c WHERE c.group_id=? OR c.duplicate_of_group_id=?",
        (group_id, group_id),
    ).fetchone()
    return (row["m"] if row and row["m"] is not None else 0) or 0


def _notify_format_entry(r: dict, lang: str = i18n.DEFAULT_LOCALE) -> str:
    # _format_result does not use self (verified): callable from module-level hooks.
    return CrawlerBot._format_result(None, r, lang)


def notify_group_event(group_id: int, is_new: bool, old_row=None):
    """EVENT-DRIVEN hook for /notify: newly discovered group (is_new=True)
    or updated profile (is_new=False, old_row = PRE-update profile).
    For every saved search whose new profile matches (and the old one did
    not, for updates), queue the notification in notify_outbox.
    Idempotent per user+group."""
    conn = None
    try:
        conn = _connect()
        row = _notify_group_visible_conn(conn, group_id)
        if not row:
            return
        new_d = dict(row)
        subs = conn.execute(
            "SELECT s.contact_id, s.query, COALESCE(c.language, '') AS language "
            "FROM notify_subscriptions s "
            "LEFT JOIN contacts c ON c.contact_id = s.contact_id "
            "WHERE COALESCE(c.ignored,0)=0 AND COALESCE(c.hidden,0)=0 "
            "AND COALESCE(c.closed_at,'')='' "
            "ORDER BY s.id LIMIT 5000"
        ).fetchall()
        if not subs:
            return
        cluster_key = _notify_cluster_key(conn, group_id)
        if not cluster_key:
            return
        # /notify is free for everyone like the rest of the bot; per-user
        # hourly caps prevent notification spam.
        for sub in subs:
            cid = sub["contact_id"]
            if not _notify_row_matches(
                sub["query"], new_d, None if is_new else old_row, conn
            ):
                continue
            recent = conn.execute(
                "SELECT COUNT(*) FROM notify_outbox WHERE contact_id=?"
                " AND datetime(created_at) >= datetime('now','-1 hour')",
                (cid,),
            ).fetchone()[0]
            if recent >= NOTIFY_MAX_PER_CONTACT_PER_HOUR:
                continue
            cur = conn.execute(
                "INSERT OR IGNORE INTO notify_sent (contact_id, cluster_key) VALUES (?, ?)",
                (cid, cluster_key),
            )
            if cur.rowcount != 1:
                continue
            _lang = i18n.normalize_locale(sub["language"])
            _hdr = i18n.t(
                _lang,
                "bot.notify_new_header" if is_new else "bot.notify_update_header",
                query=sub["query"],
            )
            conn.execute(
                "INSERT INTO notify_outbox (contact_id, text) VALUES (?, ?)",
                (cid, _hdr + "\n\n" + _notify_format_entry(new_d, _lang)),
            )
        conn.commit()
    except Exception as e:
        log.warning("notify_group_event failed for group #%s: %s", group_id, e)
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def _short_g_token(link: str):
    """Return ("/g#TOKEN" or "/c#TOKEN", has_query), else (None, False).

    has_query is informational only: bare /g#/c# token is valid; ?c=/?h=/?p=
    are optional protocol parameters.
    """
    if not _is_short_community_link(link):
        return None, False
    m = re.search(r"/([gc])#([A-Za-z0-9_-]{20,})(.*)$", link, flags=re.IGNORECASE)
    if not m:
        return None, False
    tok = f"/{m.group(1).lower()}#{m.group(2)[:43]}"
    rest = m.group(3) or ""
    has_q = rest.startswith(("?", "&"))
    return tok, has_q


def _remember_invite_link_for_group(conn, gid: int, link: str) -> None:
    if not link or not gid:
        return
    try:
        clean = canonicalize_link_for_storage(link)
    except Exception:
        clean = (link or "").strip()
    if not clean:
        return
    tok = None
    try:
        tok, _ = _short_g_token(clean)
    except Exception:
        tok = None
    if not tok and not _is_short_community_link(clean):
        return
    try:
        row = conn.execute(
            "SELECT COALESCE(duplicate_of_group_id, group_id) AS canon FROM groups WHERE group_id=?",
            (int(gid),),
        ).fetchone()
        if not row:
            return
        try:
            canon = int(row["canon"])
        except Exception:
            canon = int(row[0])
        glid = ""
        try:
            glid = _extract_group_link_id(clean) or ""
        except Exception:
            glid = ""
        conn.execute(
            "INSERT INTO group_alias_links (canonical_group_id, group_id, link, group_link_id) "
            "VALUES (?, ?, ?, ?) "
            "ON CONFLICT(link) DO UPDATE SET "
            "discovered_at=datetime('now'), "
            "group_id=COALESCE(group_alias_links.group_id, excluded.group_id)",
            (canon, int(gid), clean, glid or None),
        )
    except Exception:
        pass


def _dedupe_short_links_for_display(conn, links):
    """Display rules for group invite links shown to users.

    SimpleX short links /g#TOKEN are VALID with OR without optional query
    params (?c= keyhash, ?h= host, ?p= port). Protocol (Agent/Protocol.hs):
      /g#<b64url-key>[?<h=..&p=..&c=..>]

    Rules:
    - one entry per /g#TOKEN (bare and ?c= form are the SAME invite)
    - NEVER discard a bare /g# just because it lacks ?c= — bare is valid
    - prefer WORKING form: connected > alias-backed > other non-dead
    - among equals, keep the form we actually used successfully; only then
      a weak tie-break (not a validity rule)
    - skip permanently-dead statuses only

    links: list of (link, discovered_at)
    """
    meta = []
    other = []
    for lnk, disc in links:
        if not lnk:
            continue
        tok, has_q = _short_g_token(lnk)
        if not tok:
            other.append((lnk, disc or ""))
            continue
        row = conn.execute(
            "SELECT status, COALESCE(last_error,'') AS last_error FROM submitted_links WHERE link=? ORDER BY id DESC LIMIT 1",
            (lnk,),
        ).fetchone()
        status = (row["status"] if row else "") or ""
        err = (row["last_error"] if row else "") or ""
        if row and _is_permanently_dead_link(status, err):
            continue
        in_alias = (
            conn.execute(
                "SELECT 1 FROM group_alias_links WHERE link=? LIMIT 1", (lnk,)
            ).fetchone()
            is not None
        )
        is_conn = status == "connected"
        # Working first. Query params are OPTIONAL — never score them above status.
        score = 0
        if is_conn:
            score += 100
        if in_alias:
            score += 40
        if status in ("pending", "connecting", "requested", "processing", ""):
            score += 20
        if (
            status in ("failed", "error", "failed_server")
            and not in_alias
            and not is_conn
        ):
            continue  # soft-fail non-alias: hide from display, keep in DB
        # Weak tie-break only (NOT validity): +1 if has optional query
        if has_q:
            score += 1
        meta.append(
            {
                "tok": tok,
                "link": lnk,
                "disc": disc or "",
                "score": score,
                "is_conn": is_conn,
                "in_alias": in_alias,
                "status": status,
                "has_q": has_q,
            }
        )

    best = {}
    for m in meta:
        t = m["tok"]
        if t not in best:
            best[t] = m
            continue
        cur = best[t]
        # Working score wins first; newer discovery only breaks ties.
        if m["score"] > cur["score"] or (
            m["score"] == cur["score"] and (m["disc"] or "") > (cur["disc"] or "")
        ):
            best[t] = m

    out = []
    for t, m in best.items():
        family = [x for x in meta if x["tok"] == t]
        family_ok = any(x["is_conn"] or x["in_alias"] for x in family)
        if family_ok and not (m["is_conn"] or m["in_alias"]):
            ok = [x for x in family if x["is_conn"] or x["in_alias"]]
            ok.sort(key=lambda x: x["score"], reverse=True)
            m = ok[0]
        out.append((m["link"], m["disc"]))

    has_short = bool(out)
    for lnk, disc in other:
        if has_short and "simplex:/contact#" in lnk and not _is_short_community_link(lnk):
            continue
        out.append((lnk, disc))
    return out


def classify_connect_error(last_error: str) -> str:
    """Classify a /connect error string into a recovery category.

    Returns one of: permanent, blocked, broker_network, quota, channel,
    db_transaction, transient. Explicit access rejections are permanent
    (never retried automatically).
    """
    low = (last_error or "").lower()
    if (
        "channel links must be connected" in low
        or "channel" in low
        and "not supported" in low
    ):
        return "channel"
    if (
        "database is locked" in low
        or "cannot start a transaction" in low
        or "within a transaction" in low
        or "dbexception" in low
        or "errorstore" in low
    ):
        return "db_transaction"
    if "quota" in low:
        return "quota"
    if any(
        x in low
        for x in (
            "auth",
            "bad invitation",
            "invalidconnreq",
            "invalid connection request",
            "expired",
            "invalid or expired link",
            "grouplinknotfound",
            "not_accepted",
            "notaccepted",
            "rejected",
        )
    ):
        return "permanent"
    if "blocked" in low and "blockinfo" in low:
        return "blocked"
    if "broker" in low and (
        "sockserrorconnectionrefused" in low
        or "sockserrorhostunreachable" in low
        or "networkerror" in low
    ):
        return "broker_network"
    if "sockserror" in low or "connection refused" in low or "network" in low:
        return "broker_network"
    return "transient"


def _is_permanently_dead_link(status: str, last_error: str) -> bool:
    """Check if a submitted_link is permanently dead (confirmed dead link).

    Classification based on the SimpleX source code:
    - SMP AUTH: the SMP queue no longer exists (revoked/used one-time link) [PERMANENT]
    - BLOCKED + blockInfo: the server banned the link for content [PERMANENT]
    - EXPIRED: relay public key expired (NOT the connection request TTL) [PERMANENT]
    - invalidConnReq / invalid connection request: malformed link [PERMANENT]
    - CONN NOT_ACCEPTED: SMP request expired after 21 days (defMsgExpirationDays) [PERMANENT]
    - group_deleted_by_creator: the group was deleted (GSMemGroupDeleted) [PERMANENT]

    REMOVED (not link-connection errors):
    - knocker_rejected: a member status (GSMemRejected), not a link error
    - group_left_or_removed: a member status (GSMemLeft/Removed), not a link error

    NOT permanent (transient):
    - QUOTA: server queue exceeded (handled separately: do not retry but show)
    - connecting_timeout_21d: technically valid link, creator offline
    - group_is_banned (handled at the group level, not the link)
    - failed_server/failed_channel (transient)
    - BROKER NETWORK/HOST/TIMEOUT (temporary server outage)
    """
    if status != "failed":
        return False
    err = (last_error or "").lower()
    # SMP AUTH: bad signature OR non-existing SMP queue
    if "auth" in err and "database" not in err:
        return True
    # SMP BLOCKED + blockInfo: server-side ban (spam/content)
    if "blocked" in err and "blockinfo" in err:
        return True
    # SMP EXPIRED: relay public key expired
    if "expired" in err:
        return True
    # Chat invalidConnReq: malformed link
    if "invalidconnreq" in err:
        return True
    if "invalid connection request" in err:
        return True
    # Agent CONN NOT_ACCEPTED: SMP message expiration (21 days, defMsgExpirationDays)
    if "not_accepted" in err or "notaccepted" in err:
        return True
    # Bot label: group deleted by creator (GSMemGroupDeleted)
    if "group_deleted_by_creator" in err:
        return True
    # groupLinkNotFound: group no longer exists (deleted by admin)
    return "grouplinknotfound" in err


def _is_bot_no_retry_link(status: str, last_error: str) -> bool:
    """Check if a submitted_link should NOT be retried by bots, but should still
    be shown to users (visible in search/new results, copyable in WebUI).

    Difference from _is_permanently_dead_link:
    - Permanently dead: hidden from results + not retried
    - Bot no-retry: visible in results + not retried

    Cases:
    - QUOTA: server queue exceeded (SMP QUOTA). The server might drain
      but it is not guaranteed. The bots do not retry, to avoid spamming.
    - connecting_timeout_21d: SMP request expired after 21 days (defMsgExpirationDays).
      The link is technically valid, the creator might come back online.
    """
    if status != "failed":
        return False
    err = (last_error or "").lower()
    if "quota" in err:
        return True
    return "connecting_timeout_21d" in err


def _group_has_only_dead_links(group_id, group_link_id, conn) -> bool:
    """Check if a group has ONLY permanently-dead links (no good link available).

    Returns True if ALL links associated with the group (primary + aliases via
    submitted_links and group_alias_links) are permanent-failed.
    If there is at least one good link (connected, connecting, requested, pending, etc.)
    or a failed link with a NON-permanent error (e.g. connecting_timeout_21d),
    returns False (the group stays visible).

    Links are looked up in:
    - submitted_links WHERE group_id = ? OR (group_link_id != '' AND group_link_id = ?)
    - group_alias_links WHERE canonical_group_id = ? OR group_id = ?
      (with a submitted_links lookup per link)
    """
    if not group_id:
        return False
    glid = group_link_id or ""

    # Collect all links associated with the group
    links_to_check = []

    # 1. submitted_links by group_id or group_link_id
    rows = conn.execute(
        "SELECT link, status, last_error FROM submitted_links "
        "WHERE group_id=? OR (group_link_id!='' AND group_link_id=?)",
        (group_id, glid),
    ).fetchall()
    for r in rows:
        links_to_check.append((r["link"], r["status"], r["last_error"]))

    # 2. group_alias_links: find alias links and check their status in submitted_links
    alias_rows = conn.execute(
        "SELECT link FROM group_alias_links WHERE canonical_group_id=? OR group_id=?",
        (group_id, group_id),
    ).fetchall()
    for ar in alias_rows:
        al = ar["link"]
        if not al:
            continue
        # Look this link up in submitted_links
        sl = conn.execute(
            "SELECT status, last_error FROM submitted_links WHERE link=? LIMIT 1", (al,)
        ).fetchone()
        if sl:
            links_to_check.append((al, sl["status"], sl["last_error"]))
        else:
            # Alias link with no submitted_links record = never tried = potentially good
            return False

    # 3. the group's primary link (groups.link)
    g_row = conn.execute(
        "SELECT link FROM groups WHERE group_id=? LIMIT 1", (group_id,)
    ).fetchone()
    if g_row and g_row["link"]:
        gl = g_row["link"]
        # If this link is not in submitted_links and was never tried = potentially good
        sl = conn.execute(
            "SELECT status, last_error FROM submitted_links WHERE link=? LIMIT 1", (gl,)
        ).fetchone()
        if sl:
            links_to_check.append((gl, sl["status"], sl["last_error"]))
        else:
            return False

    if not links_to_check:
        # No known link for the group - cannot tell, keep it visible
        return False

    # Return True only if ALL links are permanent-failed
    return all(_is_permanently_dead_link(s, e) for _, s, e in links_to_check)


def search_groups(
    query: str,
    sort: str = "recent",
    limit: int | None = None,
    contact_id: int | None = None,
    filter_blacklist: bool = False,
    hide_dead: bool = False,
) -> tuple[list[dict], int]:
    """Search visible canonical groups and return (limited_results, total_matches).

    Applies visibility rules (non-deleted, canonical, not hidden), optional
    blacklist/hide-dead filters, the shared query parser, and a literal-search
    fallback when boolean operators yield no match. Results are capped at 50.
    """
    conn = _connect()
    safe_q, exact, use_regex, parsed_sort, hide_dead_parsed, filters = (
        _parse_community_search_query(query)
    )
    if filters.invalid:
        conn.close()
        return [], 0
    hide_dead = hide_dead or hide_dead_parsed
    sort = parsed_sort if parsed_sort != "recent" else (sort or "recent")
    order_by = _sort_clause(sort)
    # NOTE: -hidedead — SQL pre-filter for groups with at least 1 connected link.
    # Only when hide_dead=True, add an EXISTS subquery (faster than filtering in Python).
    hide_dead_clause = ""
    if hide_dead:
        hide_dead_clause = (
            "AND EXISTS (SELECT 1 FROM submitted_links s "
            "WHERE s.group_id=g.group_id AND s.status='connected')"
        )
    rows = conn.execute(
        f"""
        SELECT g.*, {_MSG42H_SUBQ} AS msg_42h
        FROM groups g
        WHERE g.status != 'deleted' AND g.status != 'deleted_by_creator'
          AND g.duplicate_of_group_id IS NULL
          AND COALESCE(g.hidden,0)=0
          {hide_dead_clause}
        ORDER BY {order_by}
        LIMIT ?
    """,
        (MAX_GROUP_SCAN_ROWS,),
    ).fetchall()
    conn.execute("UPDATE stats SET total_searches = total_searches + 1 WHERE id = 1")
    conn.commit()

    blacklist = get_user_blacklist_set(contact_id) if filter_blacklist else set()
    public_roles = _public_roles_by_group(conn) if filters.roles else {}
    matched = []
    for r in rows:
        d = dict(r)
        d["community_type"] = community.normalize_community_type(
            d.get("community_type")
        )
        name_low = (d.get("name") or "").strip().lower()
        if filter_blacklist and name_low in blacklist:
            continue
        roles = (
            public_roles.get(
                (int(d.get("group_id") or 0), d["community_type"]), set()
            )
            if filters.roles
            else None
        )
        if not community.row_matches_filters(d, filters, public_join_roles=roles):
            continue
        if _row_matches_search(d, safe_q, exact, use_regex):
            matched.append(d)

    # NOTE: when the query contains uppercase AND/OR/NOT the parser
    # treats them as boolean operators. When a group TITLE contains those words
    # (e.g. "SOMETHING • NOT an example group"), the boolean
    # evaluation excludes the group itself (searches for "SOMETHING *" BUT NOT
    # "an example group" -> the group containing both does not match).
    # Fallback: if the boolean search finds NOTHING, retry with the WHOLE query
    # as a literal substring (so "SOMETHING • NOT an example group" is found).
    if (
        not matched
        and not exact
        and not use_regex
        and (" AND " in safe_q or " OR " in safe_q or " NOT " in safe_q)
    ):
        q_norm = _normalize_search_text(safe_q)
        if q_norm:
            for r in rows:
                d = dict(r)
                d["community_type"] = community.normalize_community_type(
                    d.get("community_type")
                )
                name_low = (d.get("name") or "").strip().lower()
                if filter_blacklist and name_low in blacklist:
                    continue
                roles = (
                    public_roles.get(
                        (int(d.get("group_id") or 0), d["community_type"]), set()
                    )
                    if filters.roles
                    else None
                )
                if not community.row_matches_filters(
                    d, filters, public_join_roles=roles
                ):
                    continue
                hay = " ".join(
                    [
                        str(d.get("name") or ""),
                        str(d.get("full_name") or ""),
                        str(d.get("description") or ""),
                        str(d.get("short_descr") or ""),
                    ]
                )
                if q_norm in _normalize_search_text(hay):
                    matched.append(d)

    conn.close()
    lim = max(1, min(int(limit or SEARCH_RESULTS_MAX), 50))
    return matched[:lim], len(matched)


def _sort_clause(sort: str) -> str:
    if sort == "hot" or sort == "popular":
        return "msg_42h DESC, g.member_count DESC"
    if sort == "members":
        return "g.member_count DESC"
    if sort == "name":
        return "g.name COLLATE NOCASE ASC"
    # NOTE: "recent" sorts by FIRST DISCOVERY of the group, not by
    # the current canonical row's id. On rejoin the CLI assigns a new
    # group_id and upsert_group() inserts a NEW row (very high id) which
    # _promote_canonical makes canonical: with g.id DESC already-known groups
    # jumped back to the top. MIN(id) of the cluster = the row with which the
    # group was first discovered (duplicate rows point to the canonical via
    # duplicate_of_group_id). NEW groups stay on top; rejoined ones
    # return to their original discovery position. It does not depend on
    # name/description (which can change). Used by /new, /all, /next,
    # /search and any list with sort=recent.
    return "(SELECT MIN(c.id) FROM groups c WHERE c.group_id = g.group_id OR c.duplicate_of_group_id = g.group_id) DESC, g.id DESC"  # default: recent = first discovery


def get_user_blacklist_set(contact_id: int | None) -> set[str]:
    """Retrieve lowercase group names blacklisted by this contact."""
    if not contact_id:
        return set()
    try:
        conn = _connect()
        rows = conn.execute(
            "SELECT group_name_low FROM user_reports WHERE contact_id = ?",
            (int(contact_id),),
        ).fetchall()
        conn.close()
        return {r[0] for r in rows}
    except Exception:
        return set()


def get_all_groups(
    offset: int = 0,
    limit: int = 200,
    sort: str = "recent",
    contact_id: int | None = None,
    filter_blacklist: bool = False,
    hide_dead: bool = False,
    community_type: str | None = None,
) -> tuple[list[dict], int]:
    """Return a paginated slice of visible groups plus the total match count.

    Groups whose links are all permanently dead are hidden, regardless of the
    hide_dead flag (which only adds the connected-link SQL prefilter).
    """
    conn = _connect()
    order_by = _sort_clause(sort)
    blacklist = get_user_blacklist_set(contact_id) if filter_blacklist else set()
    # NOTE: -hidedead — SQL pre-filter for groups with at least 1 connected link.
    hide_dead_clause = ""
    if hide_dead:
        hide_dead_clause = (
            "AND EXISTS (SELECT 1 FROM submitted_links s "
            "WHERE s.group_id=g.group_id AND s.status='connected')"
        )

    rows = conn.execute(
        f"""
        SELECT g.*, {_MSG42H_SUBQ} AS msg_42h
        FROM groups g
        WHERE g.status != 'deleted' AND g.status != 'deleted_by_creator'
          AND g.duplicate_of_group_id IS NULL
          AND COALESCE(g.hidden,0)=0
          {hide_dead_clause}
        ORDER BY {order_by}
        LIMIT ?
    """,
        (MAX_GROUP_SCAN_ROWS,),
    ).fetchall()

    all_filtered = []
    wanted_type = (
        community.normalize_community_type(community_type) if community_type else ""
    )
    for r in rows:
        d = dict(r)
        d["community_type"] = community.normalize_community_type(
            d.get("community_type")
        )
        if wanted_type and d["community_type"] != wanted_type:
            continue
        name_low = (d.get("name") or "").strip().lower()
        if filter_blacklist and name_low in blacklist:
            continue
        if _group_has_only_dead_links(d.get("group_id"), d.get("group_link_id"), conn):
            continue
        all_filtered.append(d)

    total = len(all_filtered)
    conn.close()
    return all_filtered[offset : offset + limit], total


def get_recent_groups(
    limit: int = 50,
    sort: str = "recent",
    contact_id: int | None = None,
    filter_blacklist: bool = False,
    hide_dead: bool = False,
    community_type: str | None = None,
) -> list[dict]:
    """Return up to `limit` visible groups in the requested sort order."""
    conn = _connect()
    order_by = _sort_clause(sort)
    blacklist = get_user_blacklist_set(contact_id) if filter_blacklist else set()
    # NOTE: -hidedead — SQL pre-filter for groups with at least 1 connected link.
    hide_dead_clause = ""
    if hide_dead:
        hide_dead_clause = (
            "AND EXISTS (SELECT 1 FROM submitted_links s "
            "WHERE s.group_id=g.group_id AND s.status='connected')"
        )

    rows = conn.execute(
        f"""
        SELECT g.*, {_MSG42H_SUBQ} AS msg_42h
        FROM groups g
        WHERE g.status != 'deleted' AND g.status != 'deleted_by_creator'
          AND g.duplicate_of_group_id IS NULL
          AND COALESCE(g.hidden,0)=0
          {hide_dead_clause}
        ORDER BY {order_by}
        LIMIT ?
    """,
        (MAX_GROUP_SCAN_ROWS,),
    ).fetchall()

    all_filtered = []
    wanted_type = (
        community.normalize_community_type(community_type) if community_type else ""
    )
    for r in rows:
        d = dict(r)
        d["community_type"] = community.normalize_community_type(
            d.get("community_type")
        )
        if wanted_type and d["community_type"] != wanted_type:
            continue
        name_low = (d.get("name") or "").strip().lower()
        if filter_blacklist and name_low in blacklist:
            continue
        if _group_has_only_dead_links(d.get("group_id"), d.get("group_link_id"), conn):
            continue
        all_filtered.append(d)

    conn.execute("UPDATE stats SET total_searches = total_searches + 1 WHERE id = 1")
    conn.commit()
    conn.close()
    return all_filtered[:limit]


def _run_directory_import() -> int:
    """Import group links from SimpleX Directory listing.json into the database.

    Returns the number of new links added and stores a durable run record so the
    Web UI can show when the next 40h import is expected and how many links were
    found last time.
    """
    import json

    LISTING_URL = "https://directory.simplex.chat/data/listing.json"
    run_id = None
    try:
        conn_run = _connect()
        cur = conn_run.execute(
            "INSERT INTO directory_import_runs (status) VALUES ('running')"
        )
        run_id = cur.lastrowid
        conn_run.commit()
        conn_run.close()
    except Exception as e:
        log.warning("Could not create directory import run row: %s", e)

    entries_count = 0
    new_count = 0
    status = "ok"
    error = ""
    try:
        # Fail closed: all outbound HTTP goes through Tor's SOCKS5 proxy.
        # If Tor is unavailable the import fails instead of falling back to
        # a direct clearnet connection.
        body = http_get_via_socks(
            LISTING_URL, TOR_SOCKS_HOST, TOR_SOCKS_PORT, timeout=30
        )
        data = json.loads(body.decode("utf-8", errors="strict"))
        if not isinstance(data, dict):
            raise TypeError("unexpected directory listing format")
        entries = data.get("entries", [])
        if not isinstance(entries, list):
            entries = []
        entries = entries[:20000]
        entries_count = len(entries)
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            group_link = entry.get("groupLink", {})
            if not isinstance(group_link, dict):
                continue
            full_link = group_link.get("connFullLink", "")
            short_link = group_link.get("connShortLink", "")
            link = full_link or short_link
            if not link:
                continue
            try:
                if save_submitted_link(link, "directory_listing"):
                    new_count += 1
            except Exception as e:
                log.error(
                    "Error saving directory link sha256=%s: %s",
                    hashlib.sha256(link.encode()).hexdigest()[:10],
                    redact_sensitive_text(str(e), 200),
                )
    except Exception as e:
        status = "error"
        error = redact_sensitive_text(str(e), 1000)
        log.error(
            "Failed to import directory listing.json: %s",
            redact_sensitive_text(str(e), 300),
        )
    finally:
        try:
            conn_done = _connect()
            if run_id:
                conn_done.execute(
                    """
                    UPDATE directory_import_runs
                    SET finished_at=datetime('now'), status=?, entries_count=?, new_links=?, error=?
                    WHERE id=?
                    """,
                    (status, entries_count, new_count, error, run_id),
                )
            else:
                conn_done.execute(
                    """
                    INSERT INTO directory_import_runs (started_at, finished_at, status, entries_count, new_links, error)
                    VALUES (datetime('now'), datetime('now'), ?, ?, ?, ?)
                    """,
                    (status, entries_count, new_count, error),
                )
            conn_done.commit()
            conn_done.close()
        except Exception as e:
            log.warning("Could not persist directory import result: %s", e)
    return new_count


def prune_messages():
    """Keep the newest MAX_MESSAGES_KEEP group messages globally (minimum 1000).

    Project rule: webUI messages live in the crawlerbot database (not in the
    CLI database); the cap is global, not per-group. DM rows are excluded from
    this group cap but are deleted after DM_RETENTION_DAYS when that setting
    is > 0.

    Captcha / knocking exception: groups with has_directory_captcha=1 that are
    not yet joined/deleted/deleted_by_creator, OR status in
    pending_review/pending_approval, keep ALL messages until knocking ends
    (accepted, rejected/removed, or we leave). Then normal global cap applies.
    Also expires sent/failed outbox rows, notifications, activity history,
    OSINT rows and temporary export files according to their retention windows.
    """
    conn = _connect()
    keep = 1000
    try:
        keep = int(MAX_MESSAGES_KEEP)
    except Exception:
        keep = 1000
    keep = max(keep, 1000)
    try:
        _prune_messages_conn(conn, keep)
        conn.commit()
    finally:
        conn.close()
    _prune_export_files()


def _prune_messages_conn(conn: Any, keep: int) -> None:
    conn.execute(
        """
        DELETE FROM messages
        WHERE group_id IS NOT NULL
          AND group_id NOT IN (
            SELECT group_id FROM groups
            WHERE (has_directory_captcha=1 AND status NOT IN ('joined','deleted','deleted_by_creator'))
               OR status IN ('pending_review','pending_approval')
          )
          AND id NOT IN (
            SELECT id FROM (
              SELECT m.id,
                     ROW_NUMBER() OVER (ORDER BY m.id DESC) AS rn
              FROM messages m
              WHERE m.group_id IS NOT NULL
                AND m.group_id NOT IN (
                  SELECT group_id FROM groups
                  WHERE (has_directory_captcha=1 AND status NOT IN ('joined','deleted','deleted_by_creator'))
                     OR status IN ('pending_review','pending_approval')
                )
            ) AS ranked WHERE rn <= ?
          )
    """,
        (keep,),
    )
    # NOTE: the group cap above never touches DMs; DM_RETENTION_DAYS below
    # governs them (0 keeps them indefinitely).
    conn.execute(
        "DELETE FROM outbox WHERE status IN ('sent','failed') AND datetime(created_at) < datetime('now','-7 days')"
    )
    conn.execute(
        "DELETE FROM notify_outbox WHERE status IN ('sent','dead') AND datetime(created_at) < datetime('now','-7 days')"
    )
    conn.execute(
        "DELETE FROM notify_sent WHERE datetime(sent_at) < datetime('now','-90 days')"
    )
    conn.execute(
        "DELETE FROM group_activity WHERE datetime(ts) < datetime('now','-90 days')"
    )
    if DM_RETENTION_DAYS > 0:
        conn.execute(
            "DELETE FROM messages WHERE contact_id IS NOT NULL AND datetime(timestamp) < datetime('now', ?)",
            (f"-{int(DM_RETENTION_DAYS)} days",),
        )
    if OSINT_ENABLED and OSINT_RETENTION_DAYS > 0:
        try:
            conn.execute(
                "DELETE FROM member_presence WHERE datetime(last_seen) < datetime('now', ?)",
                (f"-{int(OSINT_RETENTION_DAYS)} days",),
            )
            conn.execute(
                "DELETE FROM member_name_history WHERE datetime(changed_at) < datetime('now', ?)",
                (f"-{int(OSINT_RETENTION_DAYS)} days",),
            )
        except sqlite3.Error:
            pass
        try:
            oc = _osint_connect()
            try:
                oc.execute(
                    "DELETE FROM osint_members WHERE datetime(last_seen) < datetime('now', ?)",
                    (f"-{int(OSINT_RETENTION_DAYS)} days",),
                )
                oc.commit()
            finally:
                oc.close()
        except Exception as e:
            log.warning("OSINT retention cleanup failed: %s", type(e).__name__)


def _prune_export_files() -> None:
    """Remove stale temporary export/source/avatar/media/captcha files."""
    now = time.time()
    try:
        export_dir = Path(EXPORT_DIR)
        if export_dir.is_dir():
            cutoff = now - max(1, EXPORT_MAX_AGE_HOURS) * 3600
            for pattern in (
                "groups-export-*.json",
                "crawlerbot-source-*.zip",
                "crawlerbot-source-cache.zip",
            ):
                for path in export_dir.glob(pattern):
                    try:
                        if (
                            path.is_file()
                            and not path.is_symlink()
                            and path.stat().st_mtime < cutoff
                        ):
                            path.unlink()
                    except OSError:
                        pass
            for root in (export_dir / "osint-send", Path(AVATAR_DIR) / "osint-send"):
                if root.is_dir():
                    for path in root.glob("pfp_*"):
                        try:
                            if (
                                path.is_file()
                                and not path.is_symlink()
                                and path.stat().st_mtime < cutoff
                            ):
                                path.unlink()
                        except OSError:
                            pass
        if MEDIA_RETENTION_DAYS > 0:
            media_cutoff = now - MEDIA_RETENTION_DAYS * 86400
            media_root = Path("/app/data/media-host")
            if media_root.is_dir():
                for path in media_root.iterdir():
                    try:
                        if (
                            path.is_file()
                            and not path.is_symlink()
                            and path.stat().st_mtime < media_cutoff
                        ):
                            path.unlink()
                    except OSError:
                        pass
        if OSINT_ENABLED and OSINT_RETENTION_DAYS > 0:
            osint_cutoff = now - OSINT_RETENTION_DAYS * 86400
            avatar_root = Path(AVATAR_DIR)
            if avatar_root.is_dir():
                for path in avatar_root.glob("member_*"):
                    try:
                        if (
                            path.is_file()
                            and not path.is_symlink()
                            and path.stat().st_mtime < osint_cutoff
                        ):
                            path.unlink()
                    except OSError:
                        pass
        if CAPTCHA_RETENTION_DAYS > 0:
            cap_cutoff = now - CAPTCHA_RETENTION_DAYS * 86400
            for cap_root in (
                Path("/app/data/captcha_captures"),
                Path(DB_PATH).parent / "captcha_captures",
            ):
                if cap_root.is_dir():
                    for path in cap_root.iterdir():
                        try:
                            if (
                                path.is_file()
                                and not path.is_symlink()
                                and path.stat().st_mtime < cap_cutoff
                            ):
                                path.unlink()
                        except OSError:
                            pass
    except Exception as e:
        log.warning("export cleanup failed: %s", e)


# ── Correlation counter ───────────────────────────────────────────
_corr_counter = 0


def next_corr_id() -> str:
    global _corr_counter
    _corr_counter += 1
    return f"bot{_corr_counter}"


# NOTE: Global lock for ALL CLI commands to prevent
# "cannot start a transaction within a transaction" zombie state.
# Project rule: max 1 in-flight command per WebSocket connection.
# Without this, /_groups + /_contacts + /_send + /_accept run concurrently
# and SQLite inside SimpleX CLI crashes with nested transaction errors.
_send_cmd_lock = asyncio.Lock()
_lock_owned_by_corr = None  # corrId that currently holds _send_cmd_lock


def _release_cli_lock(corr_id=None):
    """Release the in-flight CLI lock. Safe to call if not held."""
    global _lock_owned_by_corr
    if not _send_cmd_lock.locked():
        _lock_owned_by_corr = None
        return
    if corr_id is not None and _lock_owned_by_corr not in (None, corr_id):
        return
    try:
        _send_cmd_lock.release()
    except RuntimeError:
        pass
    _lock_owned_by_corr = None


async def send_cmd(ws, cmd: str, *, hold_until_wait: bool = True) -> str:
    """Send one CLI command. Holds the process-wide lock until _wait_response
    (or hold_until_wait=False for fire-and-forget). SimpleX CLI is one-command
    at a time; overlapping in-flight commands nest backing-store transactions
    in the CLI. A 90s lock wait timeout force-releases a stale owner so one
    stuck call cannot wedge the CLI forever.
    """
    global _lock_owned_by_corr
    cid = next_corr_id()
    if not cmd or not str(cmd).strip():
        raise ValueError("Refusing to send empty CLI command")
    cmd = str(cmd).strip()
    lock_wait = 90
    try:
        await asyncio.wait_for(_send_cmd_lock.acquire(), timeout=lock_wait)
    except TimeoutError:
        log.error(
            "send_cmd: CLI lock stuck %ss — force-releasing stale owner=%s cmd=%s",
            lock_wait,
            _lock_owned_by_corr,
            cmd.split(" ", 1)[0][:40],
        )
        _release_cli_lock()
        await _send_cmd_lock.acquire()
    _lock_owned_by_corr = cid
    try:
        if any(ord(ch) < 0x20 for ch in cmd):
            raise ValueError("Refusing to send CLI command with control chars")
        await asyncio.wait_for(
            ws.send(json.dumps({"corrId": cid, "cmd": cmd})), timeout=15.0
        )
    except Exception as e:
        log.error(
            "send_cmd failed cmd=%s: %s",
            cmd.split(" ", 1)[0][:40],
            redact_sensitive_text(str(e), 200),
        )
        _release_cli_lock(cid)
        raise
    if not hold_until_wait:
        _release_cli_lock(cid)
    return cid


def maintenance_mode_enabled() -> bool:
    """Runtime switch for user-facing maintenance notices.

    The flag is checked on every outgoing bot message, so it can be toggled
    without rebuilding. Use ./bot-data/maintenance_mode.enabled on the host.
    Truthy values: 1/true/on/yes/enabled, plus an empty flag file. Falsy or
    missing values disable it.
    """
    try:
        flag = Path(MAINTENANCE_MODE_FILE)
        if not flag.exists():
            return False
        value = flag.read_text(encoding="utf-8", errors="ignore").strip().lower()
        return value in ("", "1", "true", "on", "yes", "enabled")
    except Exception as e:
        log.warning("Could not read maintenance flag %s: %s", MAINTENANCE_MODE_FILE, e)
        return False


def dm_maintenance_mode_enabled() -> bool:
    """Runtime switch: when on, ALL user DMs get ONLY the maintenance message
    instead of normal bot responses. Use this when the bot is broken / under
    repair but you want to keep it online so user messages are acknowledged.

    Toggled from the WebUI by creating/removing ./bot-data/dm_maintenance_mode.enabled.
    Truthy values: ''/1/true/on/yes/enabled. Missing/falsy disables it.
    """
    try:
        flag = Path(DM_MAINTENANCE_MODE_FILE)
        if not flag.exists():
            return False
        value = flag.read_text(encoding="utf-8", errors="ignore").strip().lower()
        return value in ("", "1", "true", "on", "yes", "enabled")
    except Exception as e:
        log.warning(
            "Could not read DM maintenance flag %s: %s", DM_MAINTENANCE_MODE_FILE, e
        )
        return False


def get_dm_maintenance_message() -> str:
    """Return the custom maintenance message to send to all DM users.

    Reads from DM_MAINTENANCE_MESSAGE_FILE so the WebUI can update it without
    a bot restart. Falls back to DEFAULT_DM_MAINTENANCE_MESSAGE if the file
    is missing or empty.
    """
    try:
        msg_file = Path(DM_MAINTENANCE_MESSAGE_FILE)
        if msg_file.exists():
            text = msg_file.read_text(encoding="utf-8", errors="ignore").strip()
            if text:
                return sanitize(text, 2000)
    except Exception as e:
        log.warning(
            "Could not read DM maintenance message file %s: %s",
            DM_MAINTENANCE_MESSAGE_FILE,
            e,
        )
    return sanitize(DEFAULT_DM_MAINTENANCE_MESSAGE, 2000)


def is_simplex_system_notice(text: str) -> bool:
    """Ignore SimpleX client capability/system notices in DMs.

    New contacts often generate received chat items like "Voice messages:
    enabled" or "This conversation is protected...". Treating those as search
    queries creates useless bot replies and outbound backlog.
    """
    t = (text or "").strip().lower()
    if not t:
        return True
    exact_prefixes = (
        "this conversation is protected by quantum resistant",
        "disappearing messages:",
        "full deletion:",
        "message reactions:",
        "voice messages:",
        "audio/video calls:",
        "updated profile",
        "contact deleted",
        "incoming call:",
        "outgoing call:",
    )
    return any(t.startswith(p) for p in exact_prefixes)


def apply_maintenance_notice(text: str) -> str:
    """Prefix bot replies with a short English maintenance notice when enabled."""
    clean_text = sanitize(text)
    if not clean_text or not maintenance_mode_enabled():
        return clean_text
    # Do not prefix individual group/channel details or lists starting with 📌
    if clean_text.strip().startswith("📌"):
        return clean_text
    notice = sanitize(MAINTENANCE_NOTICE_TEXT, 900)
    # Avoid double-prefixing if a caller retries a pre-prefixed text.
    if clean_text.startswith(notice[:40]):
        return clean_text
    return sanitize(f"{notice}\n\n---\n\n{clean_text}")


def _utc_now_str() -> str:
    """UTC timestamp in the '%Y-%m-%d %H:%M:%S' format used by SQLite
    datetime('now') everywhere else in the DB (lexicographic comparison
    works)."""
    return datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S")


def _utc_after_str(seconds: float) -> str:
    """UTC timestamp ``seconds`` from now in SQLite-compatible format."""
    from datetime import timedelta

    return (datetime.now(UTC) + timedelta(seconds=max(0.0, seconds))).strftime(
        "%Y-%m-%d %H:%M:%S"
    )


def _join_backoff_seconds(attempts: int) -> float:
    """Exponential backoff with jitter for join queue retries."""
    base = max(1.0, float(JOIN_BACKOFF_BASE_SECONDS))
    cap = max(base, float(JOIN_BACKOFF_MAX_SECONDS))
    exp = base * (2 ** max(0, min(int(attempts or 1) - 1, 10)))
    backoff = min(cap, exp)
    # Full jitter weighted between 50% and 100% of the computed delay.
    return backoff * random.uniform(0.5, 1.0)


_send_message_lock = None
_send_message_last_at = 0.0

# NOTE: Per-user rate limit tracking
# In-memory dict: contact_id -> list of timestamps (message send times)
_user_msg_timestamps: dict[int, list[float]] = {}
# Track which users have been notified (send rate limit message only once per window)
_user_rate_limit_notified: set[int] = set()

# NOTE: DM Maintenance mode — last time we sent the maintenance
# message to each contact. We don't want to spam users with the maintenance
# message on every single message they send; one reply per ~10 min per user.
_dm_maintenance_last_sent: dict[int, float] = {}
_source_last_sent: dict[int, float] = {}


def _init_rate_limit_table(conn):
    """Create rate_limit_exempt column in contacts if not exists."""
    try:
        conn.execute(
            "ALTER TABLE contacts ADD COLUMN rate_limit_exempt INTEGER DEFAULT 0"
        )
    except Exception:
        pass  # already exists


def _is_rate_limit_exempt(contact_id: int) -> bool:
    """Check if user is exempt from rate limit (admin can set via WebUI)."""
    try:
        conn = _connect()
        try:
            row = conn.execute(
                "SELECT rate_limit_exempt FROM contacts WHERE contact_id=?",
                (contact_id,),
            ).fetchone()
        finally:
            conn.close()
        return bool(row and row["rate_limit_exempt"])
    except Exception:
        return False


def _check_rate_limit(
    contact_id: int, is_incognito: bool = False
) -> tuple[bool, int, float]:
    """Check if user can send more messages. Returns (allowed, remaining, reset_in_sec).

    Non-incognito users: RATE_LIMIT_MAX_MESSAGES (250) per window.
    Incognito users: RATE_LIMIT_INCOGNITO_MAX (150) per window (abuse prevention).
    """
    max_msgs = RATE_LIMIT_INCOGNITO_MAX if is_incognito else RATE_LIMIT_MAX_MESSAGES
    if _is_rate_limit_exempt(contact_id):
        return (True, max_msgs, 0.0)
    now = time.monotonic()
    cutoff = now - RATE_LIMIT_WINDOW_SEC
    timestamps = _user_msg_timestamps.get(contact_id, [])
    # Remove old timestamps
    timestamps = [t for t in timestamps if t > cutoff]
    _user_msg_timestamps[contact_id] = timestamps
    if len(timestamps) >= max_msgs:
        oldest = timestamps[0]
        reset_in = oldest + RATE_LIMIT_WINDOW_SEC - now
        return (False, 0, max(0.0, reset_in))
    _user_rate_limit_notified.discard(contact_id)
    remaining = max_msgs - len(timestamps)
    return (True, remaining, 0.0)


def _record_user_message(contact_id: int):
    """Record that a message was sent to this user (for rate limit tracking)."""
    now = time.monotonic()
    if len(_user_msg_timestamps) > 5000 and contact_id not in _user_msg_timestamps:
        cutoff_prune = now - RATE_LIMIT_WINDOW_SEC
        for k in list(_user_msg_timestamps.keys())[:1000]:
            vals = _user_msg_timestamps.get(k)
            if not vals or vals[-1] < cutoff_prune:
                _user_msg_timestamps.pop(k, None)
    if contact_id not in _user_msg_timestamps:
        _user_msg_timestamps[contact_id] = []
    _user_msg_timestamps[contact_id].append(now)
    # Trim old entries to prevent unbounded growth
    cutoff = now - RATE_LIMIT_WINDOW_SEC
    _user_msg_timestamps[contact_id] = [
        t for t in _user_msg_timestamps[contact_id] if t > cutoff
    ]


async def _throttle_outbound_send(chat_ref: str):
    """Serialize and rate-limit all outbound SimpleX /_send commands.

    SimpleX CLI v6.5.x is not reliable when the bot floods it with many sends:
    chat_agent.db grows, SMP QUOTA/AUTH retries explode, and incoming DMs stop
    being pulled. Keep receive reliability higher than reply throughput.
    """
    global _send_message_lock, _send_message_last_at
    if _send_message_lock is None:
        _send_message_lock = asyncio.Lock()
    async with _send_message_lock:
        now = time.monotonic()
        wait = SEND_MESSAGE_MIN_INTERVAL - (now - _send_message_last_at)
        if wait > 0:
            await asyncio.sleep(wait)
        _send_message_last_at = time.monotonic()


# ── NOTE: send confirmation from the client ──────────
# A message shows as "sent" in the webui ONLY after the real
# SimpleX client response (CRNewChatItems). No optimistic echo.
SEND_CONFIRM_TIMEOUT = 15
_BOT_REF = {}


def _extract_sent_chat_item_id(resp):
    """Extract the chatItemId from the client's confirmation response to /_send
    (CRNewChatItems: chatItems[] / chatItem), consistent with _process_chat_item."""
    if not isinstance(resp, dict):
        return None
    items = []
    if isinstance(resp.get("chatItems"), list):
        items.extend(resp["chatItems"])
    if isinstance(resp.get("chatItem"), dict):
        items.append(resp["chatItem"])
    for it in items:
        if not isinstance(it, dict):
            continue
        # JSONAnyChatItem: {chatInfo: {...}, chatItem: {chatDir, meta:{itemId}, content}}
        ci = it.get("chatItem") if isinstance(it.get("chatItem"), dict) else it
        if not isinstance(ci, dict):
            continue
        ciid = ci.get("chatItemId")
        if ciid is None and isinstance(ci.get("meta"), dict):
            ciid = ci["meta"].get("itemId")
        if (
            ciid is None
            and isinstance(it.get("chatItem"), dict)
            and isinstance(it["chatItem"].get("meta"), dict)
        ):
            ciid = it["chatItem"]["meta"].get("itemId")
        if ciid is not None:
            try:
                return int(ciid)
            except (TypeError, ValueError):
                return ciid
    return None


async def send_message(
    ws,
    chat_ref: str,
    text: str,
    prefix_maintenance: bool = True,
    bypass_rate_limit: bool = False,
):
    """Send text to a DM/group chat with maintenance prefix and safety limits.

    Applies the maintenance notice when requested, enforces in-memory per-user
    rate limits for @refs (returns None when blocked), serializes/throttles all
    sends globally, splits text into <=1800-char pieces, and archives a Bot
    message row only after client confirmation. Returns the last send result
    dict.
    """
    if prefix_maintenance:
        clean_text = apply_maintenance_notice(text)
    else:
        clean_text = sanitize(text)
    if not clean_text:
        log.warning("send_message called with empty text, skipping")
        return {"ok": False, "error": "empty text"}

    # Per-call result avoids cross-task races between concurrent DMs.
    last_result = {"ok": False, "error": None}

    # NOTE: Per-user rate limit — check BEFORE recording/sending.
    # See RATE_LIMITS_ENABLED at the top of the file.
    if RATE_LIMITS_ENABLED and not bypass_rate_limit and chat_ref.startswith("@"):
        try:
            cid = int(chat_ref[1:])
            allowed, _remaining, reset_in = _check_rate_limit(cid)
            if not allowed:
                log.warning(
                    "RATE LIMIT BLOCKED send_message to @%s (reset in %.0fs)",
                    cid,
                    reset_in,
                )
                return {"ok": False, "error": "rate limited"}
            _record_user_message(cid)
        except Exception as e:
            log.error("RATE LIMIT check error for %s: %s", chat_ref, e)

    async def _send_one(piece: str, label: str = "send_message"):
        composed = [{"msgContent": {"type": "text", "text": piece}}]
        cmd = f"/_send {chat_ref} json {json.dumps(composed, separators=(',', ':'))}"
        log.info("Queue %s to %s (%d chars)", label, chat_ref, len(piece))
        await _throttle_outbound_send(chat_ref)
        # NOTE: a message is "sent" ONLY when the
        # client responds (CRNewChatItems or another non-error). Before it was
        # fire-and-forget + immediate archive: the webui showed as sent
        # messages that were never confirmed (rows with NULL chat_item_id). Now: confirm ->
        # archive with the real chat_item_id; error/timeout -> NOT archived.
        cid = await send_cmd(ws, cmd)
        resp = None
        _inst = _BOT_REF.get("inst")
        if _inst is not None:
            try:
                resp = await _inst._wait_response(cid, timeout=SEND_CONFIRM_TIMEOUT)
            except Exception as _we:
                log.warning("%s: confirm-wait error for %s: %s", label, chat_ref, _we)
        else:
            # No instance (test/offline): release the CLI lock, delivery not confirmable.
            _release_cli_lock(cid)
        if resp is None or _is_error_response(resp):
            _err = (
                redact_sensitive_text(json.dumps(resp, default=str), 300)
                if isinstance(resp, dict)
                else "timeout: no client confirmation"
            )
            log.warning("%s NOT confirmed by client for %s: %s", label, chat_ref, _err)
            last_result["ok"] = False
            last_result["error"] = _err
            return
        last_result["ok"] = True
        last_result["error"] = None
        # Durable WebUI archive — ONLY after the real client confirmation.
        log_outgoing_bot_message_from_ref(
            chat_ref, piece, chat_item_id=_extract_sent_chat_item_id(resp)
        )

    # SimpleX Chat has a strict maximum character limit of ~2,000.
    # We chunk at 1,800 characters to keep a safe margin for formatting.
    if len(clean_text) <= 1800:
        await _send_one(clean_text)
        return dict(last_result)

    log.info(
        "Text length %d exceeds 1800 characters limit. Chunking outgoing message.",
        len(clean_text),
    )
    lines = clean_text.splitlines(keepends=True)
    chunk = []
    curr_len = 0
    for line in lines:
        if len(line) > 1800:
            if chunk:
                piece = "".join(chunk)
                await _send_one(piece, "chunk send_message")
                await asyncio.sleep(0.3)
                chunk = []
                curr_len = 0
            for i in range(0, len(line), 1800):
                piece = line[i : i + 1800]
                await _send_one(piece, "line-piece send_message")
                await asyncio.sleep(0.3)
        else:
            if curr_len + len(line) > 1800:
                piece = "".join(chunk)
                await _send_one(piece, "chunk send_message")
                await asyncio.sleep(0.3)
                chunk = [line]
                curr_len = len(line)
            else:
                chunk.append(line)
                curr_len += len(line)
    if chunk:
        piece = "".join(chunk)
        await _send_one(piece, "final chunk send_message")
    return dict(last_result)


# ── Bot ───────────────────────────────────────────────────────────
class CrawlerBot:
    """Role-scoped SimpleX bot orchestrating events, workers and durable state.

    A scraper instance indexes groups and processes group events/links; a
    frontend instance handles DMs, managed links and notifications. Each
    instance owns one WebSocket/CLI connection, keeps transient caches in
    memory, persists offsets/sorts/report lists in bot_state, and runs
    background workers started and restarted by main().
    """

    def __init__(self):
        _BOT_REF["inst"] = self  # send confirmations via _wait_response
        self.ws = None
        self.running = True
        self.user_id = None
        self.role = os.environ.get("BOT_ROLE", "scraper").lower()
        # _inflight_long_to_link: maps LONG simplex:/contact# link → SHORT /g# link we submitted.
        # Primary resolution mechanism for userJoinedGroup → submitted_links association.
        # Set when /connect responds with connLink.connFullLink (long link resolved by the CLI).
        # Popped when userJoinedGroup arrives with viaGroupLinkUri (long link).
        self._inflight_long_to_link = {}
        self.all_offsets = {}  # contact_id -> offset for /all command
        self.all_sorts = {}  # contact_id -> sort mode ("recent", "popular", "members")
        self.all_types = {}  # contact_id -> optional /all community type filter
        self.report_lists = {}  # contact_id -> list of group dicts for /reportlisting
        self.pending_responses = {}  # corrId -> asyncio.Future
        # Responses can arrive before _wait_response() registers the Future
        # because send_cmd() sends first and callers wait in the next await.
        # Cache such early corrId responses instead of misrouting them as events.
        self.orphan_responses = {}  # corrId -> resp dict
        self.indexing = False
        self.initialized = False
        self.init_event_queue = []
        # WebSocket reader must never run slow business logic directly.
        # It only enqueues events; event_processor_worker handles DB/search/send.
        # This prevents /all or /osint bursts from stopping DM ingestion.
        self.event_queue: asyncio.Queue = asyncio.Queue(maxsize=EVENT_QUEUE_MAXSIZE)
        self.event_queue_dropped = 0
        # CLI health tracking: count consecutive _wait_response timeouts.
        # If the CLI is unresponsive for too long the watchdog worker closes
        # the WebSocket so main() reconnects automatically — no manual restart needed.
        self._processed_msgs: set = set()  # dedup for processed DM commands
        self._cli_timeout_streak: int = 0
        self._cli_timeout_since: float = 0.0
        self._zombie_tx_streak: int = 0
        self._zombie_tx_since: float = 0.0
        self._profile_refresh_requested = False
        # Bounded per-contact DM processing so a slow multi-message reply for
        # one contact cannot block event processing for other contacts.
        self._dm_tasks: set[asyncio.Task] = set()
        self._aux_tasks: set[asyncio.Task] = set()
        self._dm_locks: dict[int, asyncio.Lock] = {}
        self._dm_sem = asyncio.Semaphore(DM_WORKER_CONCURRENCY)
        self._load_state()

    def _load_state(self):
        """Load persistent state from DB so nothing is lost on restart."""
        try:
            conn = _connect()
            # Create state table if not exists
            conn.execute(
                "CREATE TABLE IF NOT EXISTS bot_state (key TEXT PRIMARY KEY, value TEXT)"
            )
            conn.commit()
            # Load all_offsets
            row = conn.execute(
                "SELECT value FROM bot_state WHERE key='all_offsets'"
            ).fetchone()
            if row and row[0]:
                self.all_offsets = json.loads(row[0])
                # Convert string keys back to int
                self.all_offsets = {int(k): v for k, v in self.all_offsets.items()}
            # Load all_sorts
            row_sort = conn.execute(
                "SELECT value FROM bot_state WHERE key='all_sorts'"
            ).fetchone()
            if row_sort and row_sort[0]:
                self.all_sorts = json.loads(row_sort[0])
                self.all_sorts = {int(k): v for k, v in self.all_sorts.items()}
            row_types = conn.execute(
                "SELECT value FROM bot_state WHERE key='all_types'"
            ).fetchone()
            if row_types and row_types[0]:
                loaded_types = json.loads(row_types[0])
                self.all_types = {
                    int(k): v for k, v in loaded_types.items() if v
                }
            # Load report_lists
            row_reports = conn.execute(
                "SELECT value FROM bot_state WHERE key='report_lists'"
            ).fetchone()
            if row_reports and row_reports[0]:
                self.report_lists = json.loads(row_reports[0])
                self.report_lists = {int(k): v for k, v in self.report_lists.items()}
            conn.close()
        except Exception as e:
            log.warning("Could not load state: %s", e)

    def _save_state(self):
        """Save persistent state to DB."""
        try:
            conn = _connect()
            conn.execute(
                "CREATE TABLE IF NOT EXISTS bot_state (key TEXT PRIMARY KEY, value TEXT)"
            )
            conn.execute(
                "INSERT OR REPLACE INTO bot_state (key, value) VALUES ('all_offsets', ?)",
                (json.dumps(self.all_offsets),),
            )
            conn.execute(
                "INSERT OR REPLACE INTO bot_state (key, value) VALUES ('all_sorts', ?)",
                (json.dumps(self.all_sorts),),
            )
            conn.execute(
                "INSERT OR REPLACE INTO bot_state (key, value) VALUES ('all_types', ?)",
                (json.dumps(self.all_types),),
            )
            conn.execute(
                "INSERT OR REPLACE INTO bot_state (key, value) VALUES ('report_lists', ?)",
                (json.dumps(self.report_lists),),
            )
            conn.commit()
            conn.close()
        except Exception as e:
            log.warning("Could not save state: %s", e)

    async def initialize(self, ws):
        """Recover/create identity and address, then finish per-role setup.

        Identity and permanent address are recovered unchanged; a new user or
        address is created only when the CLI explicitly reports absence, never
        on timeout/error. Frontend registers bot commands (signature-gated),
        enables auto_accept and stores its address; both roles update profiles
        via signature-gated /_profile. Events buffered during startup are then
        drained into event_queue, and frontend DM catchup/replay tasks start.
        """
        self.ws = ws
        log.info("initialize(): start role=%s", self.role)

        # Get or create user. Only create an identity when the CLI explicitly
        # reports that no user profile exists; timeouts/database outages must
        # never create a new identity.
        explicit_no_user = False
        for _uid_attempt in range(5):
            cid = await send_cmd(ws, "/user")
            resp = await self._wait_response(cid)
            if resp and resp.get("type") == "activeUser":
                self.user_id = resp["user"]["userId"]
                log.info(
                    "initialize(): active user detected user_id=%s (attempt %d)",
                    self.user_id,
                    _uid_attempt + 1,
                )
                break
            if _is_explicit_no_user(resp):
                explicit_no_user = True
            log.warning(
                "initialize(): /user attempt %d/%d did not return activeUser (got %s), retrying in 3s...",
                _uid_attempt + 1,
                5,
                resp.get("type") if resp else "timeout",
            )
            await asyncio.sleep(3)
        if not self.user_id and explicit_no_user:
            create_payload = {
                "profile": {
                    "displayName": "crawlerbot",
                    "fullName": "",
                    "peerType": "bot",
                },
                "pastTimestamp": False,
            }
            cid = await send_cmd(
                ws,
                "/_create user " + json.dumps(create_payload, separators=(",", ":")),
            )
            resp = await self._wait_response(cid, timeout=30)
            if resp and resp.get("type") == "activeUser":
                self.user_id = resp["user"]["userId"]
                log.info(
                    "initialize(): first-run user created user_id=%s", self.user_id
                )

        if not self.user_id:
            log.error(
                "Cannot determine user ID; refusing to create a new identity without explicit no-user response"
            )
            raise RuntimeError("Cannot determine user ID")
        log.info("initialize(): proceeding with user_id=%s", self.user_id)

        # Get or create the permanent bot address. Existing addresses are
        # recovered unchanged; a new address is created only on first-run when
        # the CLI explicitly reports that no address exists. A timeout or DB
        # outage never regenerates the cryptographic identity/address.
        log.info("Checking for existing bot address...")
        resp = None
        explicit_no_address = False
        for _addr_attempt in range(3):
            cid = await send_cmd(ws, f"/_show_address {self.user_id}")
            resp = await self._wait_response(cid, timeout=30)
            if resp is None:
                log.warning("initialize(): address lookup timeout, retrying...")
                await asyncio.sleep(2)
                continue
            if _is_explicit_no_address(resp):
                explicit_no_address = True
            break
        if resp is None:
            raise RuntimeError("Cannot verify bot address; refusing to regenerate")
        link = ""
        link_short = ""
        link_id = ""
        if explicit_no_address:
            log.info("No address exists yet; creating first-run permanent address")
            cid = await send_cmd(ws, f"/_address {self.user_id}")
            addr_resp = await self._wait_response(cid, timeout=30)
            if not addr_resp or _is_error_response(addr_resp):
                raise RuntimeError("Failed to create first-run bot address")
            link, link_short = managed_links.parse_created_link_contact(addr_resp)
        elif _is_error_response(resp):
            # Real error (not "not found") — do not create or overwrite address.
            raise RuntimeError("Address lookup failed; refusing to regenerate address")
        else:
            log.info("Found existing address.")
            link, link_short = managed_links.parse_created_link_contact(resp)
            cl = resp.get("contactLink", {})
            if isinstance(cl, dict):
                link_id = str(cl.get("userContactLinkId") or "")

        if link or link_short:
            log.info(
                "initialize(): bot address ready role=%s short=%s",
                self.role,
                bool(link_short),
            )
            if self.role == "frontend":
                conn = _connect()
                try:
                    conn.execute(
                        "UPDATE stats SET bot_address = ?, bot_address_short = ? WHERE id = 1",
                        (link, link_short or ""),
                    )
                    managed_links.record_address(
                        conn, "frontend", link, link_short, link_id
                    )
                    conn.commit()
                finally:
                    conn.close()
                log.info("Bot address stored for frontend (short=%s)", bool(link_short))
            else:
                log.info("Scraper profile address ready (short=%s)", bool(link_short))

        # Auto-accept is on by default when using /_address; no extra command needed

        # Register bot commands in SimpleX menu (frontend only), but NOT on every
        # startup. /set bot commands emits x.info updates to every contact; doing it
        # on each restart creates ~1000 outbound deliveries and starves DM receive.
        if self.role == "frontend":
            try:
                bot_cmd_str = (
                    "/set bot commands "
                    "'Show help message':/help,"
                    f"'{DM_PAGE_SIZE} most recent groups':/new,"
                    "'Hot groups':/hot,"
                    f"'Browse groups ({DM_PAGE_SIZE} at a time)':/all,"
                    "'Fast list summary':/fastview,"
                    "'OSINT member search':/osint ,"
                    # /notify with a trailing ZWSP: T.words in the Haskell parser
                    # discards real spaces (empty params = send immediately);
                    # the ZWSP (Cf, not isSpace) survives as params -> the tap
                    # FILLS the input bar with "/notify " (invisible ZWSP) WITHOUT
                    # sending. The bot strips zero-width chars from the argument.
                    "'Notify new groups':/notify \u200b,"
                    "'Get bot contact link':/requestlink,"
                    "'Download bot source code':/source,"
                    "'Others':{"
                    "'Next page':/next,"
                    "'Show top 10 leaderboard':/rank,"
                    "'Opt-in to the leaderboard':/acceptrank,"
                    "'Opt-out of the leaderboard':/declinerank,"
                    "'Set a custom rank name':/setnamerank name,"
                    "'Search a group link':/searchlink ,"
                    "'Report group':/report"
                    "}"
                )
                cmd_sig = hashlib.sha256(bot_cmd_str.encode("utf-8")).hexdigest()
                conn = _connect()
                row = conn.execute(
                    "SELECT value FROM bot_state WHERE key='frontend_bot_commands_sig'"
                ).fetchone()
                old_sig = row[0] if row else ""
                if old_sig != cmd_sig:
                    cid = await send_cmd(self.ws, bot_cmd_str)
                    resp = await self._wait_response(cid, timeout=15.0)
                    if resp and _is_error_response(resp):
                        err = redact_sensitive_text(json.dumps(resp, default=str), 300)
                        log.error(
                            "Bot commands registration FAILED: chatCmdError: %s — sig NOT saved, will retry next startup",
                            err,
                        )
                    elif resp is None:
                        log.error(
                            "Bot commands registration FAILED: timeout waiting for response — sig NOT saved, will retry next startup"
                        )
                    else:
                        conn.execute(
                            "INSERT OR REPLACE INTO bot_state(key,value) VALUES('frontend_bot_commands_sig',?)",
                            (cmd_sig,),
                        )
                        log.info(
                            "Bot commands registered via /set bot commands (sig changed, response=%s)",
                            resp.get("type"),
                        )
                else:
                    log.info("Bot commands unchanged; skipping /set bot commands")
                conn.close()
            except Exception as e:
                log.warning("Could not register bot commands: %s", e)

            # Auto-accept contact requests (only on frontend). This does not fan out
            # to all contacts, so it is cheap enough to keep idempotent per startup.
            try:
                cid = await send_cmd(self.ws, "/auto_accept on")
                resp = await self._wait_response(cid, timeout=10)
                if resp and resp.get("type") in ("chatCmdError", "chatError"):
                    log.warning(
                        "Could not enable auto-accept: %s",
                        redact_sensitive_text(json.dumps(resp, default=str), 200),
                    )
                else:
                    log.info("Auto-accept enabled for contact requests (Frontend Role)")
            except Exception as e:
                log.warning("Could not enable auto-accept: %s", e)

        else:
            log.info("Scraper role: Skipping auto-accept and command registration")

        # Set profile details for BOTH roles (but different configurations)
        try:
            import base64

            if self.role == "scraper":
                profile_obj = {
                    "displayName": "crawlerbot",
                    "fullName": "",
                    "peerType": "bot",
                    "image": "",
                    "shortDescr": "",
                }
            else:
                bot_img_path = _find_bot_profile_image()
                b64_img = ""
                if bot_img_path:
                    _raw_img = await asyncio.to_thread(
                        _read_file_bytes, bot_img_path, 2_000_000
                    )
                    if _raw_img:
                        b64_img = base64.b64encode(_raw_img).decode()

                profile_obj = {
                    "displayName": "crawlerbot",
                    "fullName": "",
                    "peerType": "bot",
                    "image": f"data:image/jpg;base64,{b64_img}" if b64_img else "",
                }
                bio_link = link_short if link_short else link
                profile_obj["shortDescr"] = f"search engine for groups: {bio_link}"

                preferences = {
                    "commands": [
                        {
                            "type": "command",
                            "keyword": "help",
                            "label": "Show help message",
                        },
                        {
                            "type": "command",
                            "keyword": "new",
                            "label": "50 most recent groups",
                        },
                        {
                            "type": "command",
                            "keyword": "all",
                            "label": "Browse all groups (50 at a time)",
                        },
                        {
                            "type": "command",
                            "keyword": "fastview",
                            "label": "Fast list of all groups (names)",
                        },
                        {
                            "type": "command",
                            "keyword": "hot",
                            "label": "Show most active groups (48h)",
                        },
                        {
                            "type": "user",
                            "keyword": "searchlink",
                            "label": "Find group by link",
                        },
                        {
                            "type": "command",
                            "keyword": "next",
                            "label": "Next 50 groups",
                        },
                        {
                            "type": "command",
                            "keyword": "add",
                            "label": "Add a group link",
                        },
                        {
                            "type": "command",
                            "keyword": "requestlink",
                            "label": "Get bot contact link",
                        },
                        {
                            "type": "command",
                            "keyword": "source",
                            "label": "Download bot source code",
                        },
                        {
                            "type": "command",
                            "keyword": "acceptrank",
                            "label": "Opt-in to the leaderboard",
                        },
                        {
                            "type": "command",
                            "keyword": "declinerank",
                            "label": "Opt-out of the leaderboard",
                        },
                        {
                            "type": "command",
                            "keyword": "setnamerank",
                            "label": "Set a custom rank name",
                        },
                        {
                            "type": "command",
                            "keyword": "osint",
                            "label": "Search members across groups",
                        },
                        {
                            "type": "command",
                            "keyword": "rank",
                            "label": "Show top 10 leaderboard",
                        },
                    ]
                }
                profile_obj["preferences"] = preferences

            json_payload = json.dumps(profile_obj, separators=(",", ":"))
            profile_sig = hashlib.sha256(json_payload.encode("utf-8")).hexdigest()
            state_key = f"{self.role}_profile_payload_sig"
            conn = _connect()
            row = conn.execute(
                "SELECT value FROM bot_state WHERE key=?", (state_key,)
            ).fetchone()
            old_sig = row[0] if row else ""
            if old_sig != profile_sig:
                cid = await send_cmd(
                    self.ws,
                    f"/_profile {self.user_id} {json_payload}",
                )
                resp = await self._wait_response(cid, timeout=30)
                if resp is None or (
                    isinstance(resp, dict)
                    and resp.get("type") in ("chatCmdError", "chatError", "userError")
                ):
                    log.warning(
                        "Profile update FAILED for role=%s; signature not saved",
                        self.role,
                    )
                else:
                    conn.execute(
                        "INSERT OR REPLACE INTO bot_state(key,value) VALUES(?,?)",
                        (state_key, profile_sig),
                    )
                    conn.commit()
                    log.info(
                        "Profile details updated via /_profile (Role: %s, sig changed)",
                        self.role,
                    )
            else:
                log.info(
                    "Profile details unchanged; skipping /_profile (Role: %s)",
                    self.role,
                )
            conn.close()
        except Exception as e:
            log.warning("Could not set profile details: %s", e)

        log.info(
            f"Initialisation complete. Role: {self.role.upper()}. Listening for events..."
        )
        log.info("initialize(): complete role=%s", self.role)
        self.initialized = True
        if self.init_event_queue:
            log.info(
                "Queueing %d events accumulated during initialization",
                len(self.init_event_queue),
            )
            for pending_msg in self.init_event_queue:
                try:
                    self.event_queue.put_nowait(pending_msg)
                except asyncio.QueueFull:
                    self.event_queue_dropped += 1
                    log.critical(
                        "initialize(): EVENT QUEUE FULL while queueing init events dropped=%d",
                        self.event_queue_dropped,
                    )
            self.init_event_queue.clear()
        if self.role == "frontend":
            for coro in (self._catchup_missed_dms(), self._replay_unanswered_dms()):
                tk = asyncio.create_task(coro)
                self._aux_tasks.add(tk)
                tk.add_done_callback(self._aux_tasks.discard)

    async def _index_all_groups(self):
        """Refresh all known groups from /_groups and clean stale pending rows.

        Runs as a one-shot on scraper startup, periodically via index_worker,
        and on demand from managed actions/stale review; the `indexing` flag
        prevents concurrent sweeps. Upserts profiles in a thread, backfills the
        bot's incognito name/member id, sends review intros for pending groups,
        and marks pending_review/pending_approval rows missing from the CLI as
        left/removed.
        """
        if self.indexing:
            log.info("_index_all_groups: already running, skipping")
            return
        self.indexing = True
        try:
            cid = await send_cmd(self.ws, f"/_groups {self.user_id}")
            resp = await self._wait_response(cid, timeout=30)
            if not resp or resp.get("type") != "groupsList":
                return
            if not isinstance(resp.get("groups"), list):
                log.warning("_index_all_groups: malformed groupsList (no groups list)")
                return
            groups = resp.get("groups") or []
            seen_gids = set()
            for i, g in enumerate(groups, 1):
                if not isinstance(g, dict):
                    continue
                gi = g if "groupId" in g else g.get("groupInfo", g)
                if not isinstance(gi, dict):
                    continue
                try:
                    gid = int(gi.get("groupId"))
                except (TypeError, ValueError):
                    gid = 0
                profile = gi.get("groupProfile", {}) or {}
                if not isinstance(profile, dict):
                    profile = {}
                if gid:
                    seen_gids.add(gid)
                    _ctype_idx = _group_community_type_arg(gi)
                    member_count, _mc_known_idx = _group_member_count(
                        gi, _ctype_idx or community.normalize_community_type(profile.get("publicGroup", {}).get("groupType") if isinstance(profile.get("publicGroup"), dict) else "")
                    )
                    membership = gi.get("membership", {}) or {}
                    if not isinstance(membership, dict):
                        membership = {}
                    gkeys = gi.get("groupKeys", {}) or {}
                    if not isinstance(gkeys, dict):
                        gkeys = {}
                    public_group_id = (
                        gkeys.get("publicGroupId") or profile.get("publicGroupId") or ""
                    )
                    link = (
                        gi.get("viaGroupLinkUri")
                        or gi.get("groupLink")
                        or profile.get("groupLink", "")
                        or ""
                    )
                    # Run upsert_group in a thread to avoid blocking the
                    # asyncio event loop. This prevents the frontend bot from
                    # being starved of DB access while the scraper indexes.
                    _grp_img = (
                        save_group_avatar(gid, profile.get("image", ""))
                        if profile.get("image")
                        else ""
                    )
                    await asyncio.get_event_loop().run_in_executor(
                        None,
                        upsert_group,
                        gid,
                        profile.get("displayName", ""),
                        profile.get("fullName", ""),
                        profile.get("description", ""),
                        link,
                        member_count,
                        profile.get("shortDescr", ""),
                        membership.get("memberStatus", "")
                        or membership.get("status", ""),
                        public_group_id,
                        _grp_img,
                        membership.get("memberRole", ""),
                        _ctype_idx,
                        _mc_known_idx,
                    )
                    # Extract bot's incognito name from membership (backfill)
                    _mp_idx = membership.get("memberProfile") or {}
                    if not isinstance(_mp_idx, dict):
                        _mp_idx = {}
                    _bot_inc_idx = _mp_idx.get("displayName") or ""
                    if not _bot_inc_idx:
                        _bot_inc_idx = membership.get("localDisplayName") or ""
                    if _bot_inc_idx:
                        try:
                            _conn_bidx = _connect()
                            _conn_bidx.execute(
                                "UPDATE groups SET bot_display_name=? WHERE group_id=?",
                                (_bot_inc_idx, gid),
                            )
                            _conn_bidx.commit()
                            _conn_bidx.close()
                        except Exception:
                            pass
                    _ms = membership.get("memberStatus", "") or membership.get(
                        "status", ""
                    )
                    if _ms in ("pending_review", "pending_approval"):
                        _my_gm = membership.get("groupMemberId")
                        store_my_member_id(gid, _my_gm)
                        record_group_review_state(
                            gid, _ms, member_count, "_index_all_groups"
                        )
                        await self._send_review_intro(gid, _my_gm)
                # Yield frequently to avoid blocking the event loop and
                # starving the frontend bot's DB access. With thousands of
                # groups, yielding every 100 groups left the frontend blocked
                # for seconds at a time between yield points.
                if i % 5 == 0:
                    await asyncio.sleep(0.02)
            # --- Stale pending_review / pending_approval detection ---
            # Groups in pending_review/pending_approval that SimpleX no longer reports
            # have been kicked/rejected and should be marked as left.
            if seen_gids is not None:
                try:
                    stale_conn = _connect()
                    stale_rows = stale_conn.execute(
                        "SELECT group_id, status FROM groups "
                        "WHERE status IN ('pending_review', 'pending_approval')"
                    ).fetchall()
                    stale_count = 0
                    for sr in stale_rows:
                        try:
                            _sr_gid = int(sr["group_id"])
                        except (TypeError, ValueError):
                            continue
                        if _sr_gid not in seen_gids:
                            stale_conn.execute(
                                "UPDATE groups SET status='left', membership_status='removed', last_updated=datetime('now') "
                                "WHERE group_id=? AND status IN ('pending_review', 'pending_approval')",
                                (_sr_gid,),
                            )
                            record_group_review_state(
                                _sr_gid,
                                "pending_review",
                                0,
                                "stale_removed:_index_all_groups",
                            )
                            log.info(
                                "_index_all_groups: stale %s group #%s no longer in SimpleX, marked left",
                                sr["status"],
                                _sr_gid,
                            )
                            stale_count += 1
                    stale_conn.commit()
                    stale_conn.close()
                    if stale_count:
                        log.info(
                            "_index_all_groups: cleaned up %d stale pending groups",
                            stale_count,
                        )
                except Exception as se:
                    log.error("_index_all_groups: stale detection failed: %s", se)
            # --- End stale detection ---
            log.info("_index_all_groups: indexed %s groups", len(groups))
        finally:
            self.indexing = False

    async def _sync_all_contacts(self):
        """Sync contacts from SimpleX CLI. Also detects closed connections.

        NOTE: retroactive detection of closed connections.
        SimpleX emits 'contactDeletedByContact' event when a contact closes the
        connection, but if the bot was offline/reconnecting the event is lost.
        This function reads the canonical contactStatus from /_contacts and
        updates closed_at accordingly:
          - contactStatus == "deleted" or "deletedByUser"  -> set closed_at
          - contactStatus == "active"                      -> clear closed_at (reconnected)
        """
        cid = await send_cmd(self.ws, f"/_contacts {self.user_id}")
        resp = await self._wait_response(cid, timeout=30)
        if not resp or resp.get("type") != "contactsList":
            return
        if not isinstance(resp.get("contacts"), list):
            log.warning("_sync_all_contacts: malformed contactsList")
            return
        closed_now = 0
        reopened_now = 0
        already_closed = 0
        for c in resp.get("contacts", []):
            if not isinstance(c, dict):
                continue
            contact_id = c.get("contactId")
            profile = c.get("profile", c.get("localProfile", {})) or {}
            if not isinstance(profile, dict):
                profile = {}
            if not contact_id:
                continue
            name = profile.get("displayName", c.get("localDisplayName", "user"))
            full = profile.get("fullName", "")
            bio = profile.get("description") or profile.get("shortDescr", "")
            image_raw = profile.get("image", "")
            image_file = save_contact_avatar(contact_id, image_raw) if image_raw else ""
            # Never persist raw profile image data URIs in contacts.image.
            upsert_contact(contact_id, name, full, "", bio, image_file)
            # Check contactStatus — also check activeConn.connStatus as fallback.
            # NOTE: contactStatus is a string ("active"|"deleted"|"deletedByUser").
            # activeConn.connStatus can be either a string OR a dict {"type": "ready"|"deleted"|...}.
            cstatus_raw = c.get("contactStatus") or ""
            cstatus = cstatus_raw.lower() if isinstance(cstatus_raw, str) else ""
            active_conn = c.get("activeConn") or {}
            conn_status_raw = (
                active_conn.get("connStatus") if isinstance(active_conn, dict) else ""
            )
            if isinstance(conn_status_raw, dict):
                conn_status = (conn_status_raw.get("type") or "").lower()
            elif isinstance(conn_status_raw, str):
                conn_status = conn_status_raw.lower()
            else:
                conn_status = ""
            is_closed = (
                cstatus in ("deleted", "deletedbyuser") or conn_status == "deleted"
            )
            try:
                conn = _connect()
                try:
                    row = conn.execute(
                        "SELECT COALESCE(closed_at,'') AS closed_at FROM contacts WHERE contact_id=?",
                        (contact_id,),
                    ).fetchone()
                    if is_closed:
                        if not row or not row["closed_at"]:
                            conn.execute(
                                "UPDATE contacts SET closed_at=datetime('now') WHERE contact_id=?",
                                (contact_id,),
                            )
                            conn.commit()
                            closed_now += 1
                            log.info(
                                "Retroactive close: contact %s marked closed (contactStatus=%s)",
                                contact_id,
                                cstatus or conn_status,
                            )
                        else:
                            already_closed += 1
                    else:
                        if row and row["closed_at"]:
                            conn.execute(
                                "UPDATE contacts SET closed_at='' WHERE contact_id=?",
                                (contact_id,),
                            )
                            conn.commit()
                            reopened_now += 1
                            log.info(
                                "Contact %s reconnected — clearing closed_at",
                                contact_id,
                            )
                finally:
                    conn.close()
            except Exception as e:
                log.warning(
                    "Failed to update closed_at for contact %s: %s", contact_id, e
                )
        if closed_now or reopened_now:
            log.info(
                "_sync_all_contacts: closed_now=%d reopened_now=%d already_closed=%d",
                closed_now,
                reopened_now,
                already_closed,
            )

    async def contact_sync_worker(self):
        """Periodic background task: sync contacts every 5 minutes.
        This ensures retroactive detection of closed connections even if the
        'contactDeletedByContact' event was missed (bot was offline/reconnecting).
        """
        await asyncio.sleep(20)  # initial delay to let other workers settle
        while self.running:
            try:
                if self.ws is not None:
                    await self._sync_all_contacts()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.warning("contact_sync_worker error: %s", e)
            await asyncio.sleep(300)  # every 5 minutes

    async def _catchup_missed_dms(self):
        """On startup, replay DMs that arrived while the bot was down.

        SimpleX CLI does NOT replay events to a reconnected WebSocket — messages
        received during downtime are silently lost from the bot's perspective.
        This function reads the CLI's own SQLite DB (read-only, mounted at
        SIMPLEX_CLI_DB) and reprocesses received DMs from the last 10 minutes
        that are not already in crawler.db. Legacy log text still mentions a
        4h window, but the SQL filter is -10 minutes.
        """
        if db_layer.is_postgres():
            log.info(
                "_catchup_missed_dms: SQLite CLI DB is unavailable with PostgreSQL-backed SimpleX Chat; relying on events"
            )
            return
        SIMPLEX_CLI_DB = os.environ.get(
            "SIMPLEX_CLI_DB", "/app/simplex-data/chat_chat.db"
        )
        if not os.path.exists(SIMPLEX_CLI_DB):
            log.info(
                "_catchup_missed_dms: CLI DB not found at %s, skipping", SIMPLEX_CLI_DB
            )
            return
        try:
            # Check items from the last 10 minutes and filter by "not already in
            # crawler.db". This avoids relying on a global last_ts, which skipped
            # messages from less active contacts.
            try:
                _cli_uri = Path(SIMPLEX_CLI_DB).resolve().as_uri()
            except ValueError:
                log.warning("_catchup_missed_dms: invalid CLI DB path")
                return
            conn_cli = sqlite3.connect(f"{_cli_uri}?mode=ro", uri=True, timeout=10)
            try:
                conn_cli.row_factory = sqlite3.Row
                missed = conn_cli.execute(
                    """
                    SELECT ci.chat_item_id, ci.contact_id,
                           cp.display_name, ci.item_text, ci.item_ts
                    FROM chat_items ci
                    JOIN contacts c  ON ci.contact_id = c.contact_id
                    JOIN contact_profiles cp
                         ON c.contact_profile_id = cp.contact_profile_id
                    WHERE ci.item_sent  = 0
                      AND ci.contact_id IS NOT NULL
                      AND ci.item_deleted = 0
                      AND ci.item_ts > datetime('now', '-10 minutes')
                    ORDER BY ci.item_ts ASC
                    """,
                ).fetchall()
            finally:
                conn_cli.close()

            if not missed:
                log.info("_catchup_missed_dms: no missed DMs in 4h window")
                return

            log.info(
                "_catchup_missed_dms: replaying %d missed DMs since %s",
                len(missed),
                "10min window",
            )
            for row in missed:
                cid = row["contact_id"]
                sender = row["display_name"] or "unknown"
                text = sanitize(row["item_text"] or "")
                cli_iid = row["chat_item_id"]
                if not text or not cid:
                    continue
                # NOTE: skip SimpleX system messages
                # (This conversation is protected..., Disappearing messages:, etc.)
                # These are not user commands and must not be processed.
                if is_simplex_system_notice(text):
                    log.info(
                        "_catchup_missed_dms: skipping system notice from #%s", cid
                    )
                    continue
                # Skip if we already logged this CLI item
                conn_check = _connect()
                already = conn_check.execute(
                    "SELECT 1 FROM messages WHERE chat_item_id=? AND contact_id=?",
                    (cli_iid, cid),
                ).fetchone()
                conn_check.close()
                if already:
                    continue
                log.info("_catchup_missed_dms: replaying from #%s", cid)
                item_wrapper = {
                    "chatInfo": {
                        "type": "direct",
                        "contact": {
                            "contactId": cid,
                            "localDisplayName": sender,
                        },
                    },
                    "chatItem": {
                        "chatDir": {"type": "directRcv"},
                        "content": {
                            "type": "rcvMsgContent",
                            "msgContent": {"type": "text", "text": text},
                        },
                        "meta": {"itemId": cli_iid},
                    },
                }
                try:
                    await self._process_chat_item(item_wrapper)
                except Exception as e:
                    log.warning("_catchup_missed_dms: error on item %s: %s", cli_iid, e)
                await asyncio.sleep(0.5)

            log.info("_catchup_missed_dms: done")
        except Exception as e:
            log.warning("_catchup_missed_dms failed: %s", e)

    async def _replay_unanswered_dms(self):
        """Recover DMs that were logged but never answered.

        Failure mode seen with simplex-chat v6.5.x: the CLI can enter a SQLite
        transaction-zombie state. The bot may receive/log the incoming DM, then
        command processing or outgoing sends fail. On restart, _catchup_missed_dms
        skips that item because it is already in crawler.db, leaving the user with
        no reply forever. This recovery replays recent, non-mutating query DMs
        (/help, /requestlink, /osint; max 3 per reconnect) that have no Bot reply
        after them, without logging the user message again.
        """
        if self.role != "frontend":
            return
        # Let normal catchup and initialization settle first.
        await asyncio.sleep(8)
        try:
            conn = _connect()
            rows = conn.execute("""
                WITH user_msgs AS (
                    SELECT m.id, m.contact_id, m.sender, m.text, m.timestamp,
                           COALESCE(c.display_name, m.sender, 'user') AS display_name
                    FROM messages m
                    LEFT JOIN contacts c ON c.contact_id=m.contact_id
                    WHERE m.contact_id IS NOT NULL
                      AND m.sender != 'Bot'
                      AND COALESCE(m.text,'') != ''
                      AND m.timestamp > datetime('now','-4 hours')
                      AND COALESCE(m.text,'') NOT LIKE 'contact deleted%'
                      AND (
                        lower(COALESCE(m.text,'')) = '/help'
                        OR lower(COALESCE(m.text,'')) = '/requestlink'
                        OR lower(COALESCE(m.text,'')) LIKE '/osint %'
                      )
                )
                SELECT u.*
                FROM user_msgs u
                WHERE NOT EXISTS (
                    SELECT 1 FROM messages b
                    WHERE b.contact_id=u.contact_id
                      AND b.sender='Bot'
                      AND b.id > u.id
                      AND b.timestamp <= datetime(u.timestamp, '+30 minutes')
                )
                ORDER BY u.id ASC
                LIMIT 3
            """).fetchall()
            conn.close()
            if not rows:
                log.info("_replay_unanswered_dms: no unanswered recent DMs")
                return
            log.warning(
                "_replay_unanswered_dms: replaying %d unanswered recent DMs", len(rows)
            )
            for r in rows:
                text = sanitize(r["text"] or "")
                cid = r["contact_id"]
                if not text or not cid:
                    continue
                log.warning(
                    "_replay_unanswered_dms: contact=%s msg_id=%s", cid, r["id"]
                )
                item_wrapper = {
                    "chatInfo": {
                        "type": "direct",
                        "contact": {
                            "contactId": cid,
                            "localDisplayName": r["display_name"]
                            or r["sender"]
                            or "user",
                        },
                    },
                    "chatItem": {
                        "chatDir": {"type": "directRcv"},
                        "content": {
                            "type": "rcvMsgContent",
                            "msgContent": {"type": "text", "text": text},
                        },
                        "meta": {"itemId": f"replay_unanswered_{r['id']}"},
                    },
                }
                try:
                    await self._process_chat_item(item_wrapper, skip_log=True)
                except Exception as e:
                    log.warning(
                        "_replay_unanswered_dms: error replaying msg_id=%s: %s",
                        r["id"],
                        e,
                    )
                # Mark this message as answered so _replay_unanswered_dms
                # won't pick it up again on next reconnect.
                try:
                    rc = _connect()
                    # Insert with group_id=NULL since DMs have no group.
                    # Previously missing group_id caused inconsistent rows.
                    rc.execute(
                        "INSERT INTO messages (group_id, contact_id, sender, text, msg_type, deleted_from_cli) VALUES (NULL, ?, 'Bot', '[auto-replied]', 'text', 1)",
                        (cid,),
                    )
                    rc.commit()
                    rc.close()
                except Exception:
                    pass
                await asyncio.sleep(0.8)
            log.info("_replay_unanswered_dms: done")
        except Exception as e:
            log.warning("_replay_unanswered_dms failed: %s", e)

    async def _send_review_intro(self, group_id: int, my_member_id=None):
        """Send the knocking intro message directly via this bot's own WebSocket.

        Replaces the old queue_review_intro() which inserted a /_send #GID
        command into the shared `commands` table. The scraper and frontend bots
        share that table but each connects to a *different* SimpleX CLI, so the
        wrong bot would grab the command and get "not current member".

        By sending directly through self.ws (the WebSocket of whichever bot
        received the pending_review event) we always land on the right CLI —
        the one that actually has the group.

        For pending_review (knocking) groups the bot is NOT yet a full member,
        so a plain `#<gid>` send fails with "not current member". The message
        must go into the bot's own *member support chat* scope:

            #<groupId>(_support)

        The `:<groupMemberId>` variant is only for an admin targeting another
        member's support chat and is intentionally not used here. my_member_id
        is accepted for signature compatibility but ignored.
        """
        if not group_id:
            return
        if not REVIEW_INTRO_AUTO and int(group_id) != REVIEW_INTRO_TEST_GROUP_ID:
            return
        conn = _connect()
        try:
            row = conn.execute(
                "SELECT status, intro_sent_at FROM groups WHERE group_id=?",
                (group_id,),
            ).fetchone()
            if not row or row["status"] not in ("pending_review", "pending_approval"):
                return
            if row["intro_sent_at"]:
                return  # already sent by this or the other bot
            st = conn.execute(
                "SELECT bot_address_short, bot_address FROM stats WHERE id=1"
            ).fetchone()
            bot_link = (
                (st["bot_address_short"] or st["bot_address"] or "not available yet")
                if st
                else "not available yet"
            )
            text = REVIEW_INTRO_TEXT.replace("{bot_link}", bot_link)
            # Mark as sent BEFORE the actual send to prevent double-sends if
            # the event fires again while the WS call is in flight.
            conn.execute(
                "UPDATE groups SET intro_sent_at=datetime('now') WHERE group_id=?",
                (group_id,),
            )
            conn.commit()
        finally:
            conn.close()
        # Build the member-support scope chat ref.
        #
        # IMPORTANT (verified empirically against CLI v6.5.1.1):
        #   - The BOT sending into its OWN support chat (it is the pending
        #     member knocking) must use scope WITHOUT a member id:
        #         #<gid>(_support)          → GCSMemberSupport Nothing   ✓ works
        #   - Specifying the bot's own groupMemberId:
        #         #<gid>(_support:<gmId>)   → "not current member"       ✗ fails
        #     The `:<gmId>` form is only for an ADMIN targeting a specific
        #     knocker's support chat — not for the knocker itself.
        chat_ref = f"#{group_id}(_support)"
        sent_ok = False
        try:
            result = await send_message(self.ws, chat_ref, text)
            sent_ok = bool(isinstance(result, dict) and result.get("ok"))
            if sent_ok:
                log.info("Sent review intro to %s via %s", chat_ref, self.role)
            else:
                log.warning(
                    "_send_review_intro not confirmed for group #%s: %s",
                    group_id,
                    result,
                )
        except Exception as e:
            log.warning("_send_review_intro failed for group #%s: %s", group_id, e)
        if not sent_ok:
            # Roll back so the next event triggers a retry.
            try:
                conn2 = _connect()
                conn2.execute(
                    "UPDATE groups SET intro_sent_at=NULL WHERE group_id=? AND intro_sent_at IS NOT NULL",
                    (group_id,),
                )
                conn2.commit()
                conn2.close()
            except Exception:
                pass

    async def _wait_response(self, corr_id: str, timeout: float = 10.0):
        """Await the CLI response for a corrId sent by send_cmd().

        Consumes early responses cached by event_loop, otherwise registers a
        pending Future and releases the process-wide CLI lock once the response
        arrives. On timeout the lock stays held for a late reply (or send_cmd's
        lock timeout) and the CLI health counters used by cli_watchdog_worker
        are incremented.
        """
        # Fast path: response already arrived between send_cmd() and this call.
        early = self.orphan_responses.pop(corr_id, None)
        if early is not None:
            log.info(
                "_wait_response(): corr_id=%s type=%s (early)",
                corr_id,
                early.get("type") if isinstance(early, dict) else type(early).__name__,
            )
            _release_cli_lock(corr_id)
            return early
        loop = asyncio.get_running_loop()
        fut = loop.create_future()
        self.pending_responses[corr_id] = fut
        timed_out = False
        try:
            resp = await asyncio.wait_for(fut, timeout=timeout)
            log.info(
                "_wait_response(): corr_id=%s type=%s",
                corr_id,
                resp.get("type") if isinstance(resp, dict) else type(resp).__name__,
            )
            return resp
        except TimeoutError:
            timed_out = True
            # One last check in case event_loop put it in orphan_responses right
            # as wait_for timed out/cancelled the future.
            late = self.orphan_responses.pop(corr_id, None)
            if late is not None:
                log.info(
                    "_wait_response(): corr_id=%s type=%s (late-after-timeout)",
                    corr_id,
                    late.get("type") if isinstance(late, dict) else type(late).__name__,
                )
                # Successful late response — reset the timeout streak.
                self._cli_timeout_streak = 0
                self._zombie_tx_streak = 0
                _release_cli_lock(corr_id)
                return late
            log.warning(
                "_wait_response(): timeout corr_id=%s timeout=%.1fs", corr_id, timeout
            )
            # Track CLI unresponsiveness for the watchdog. Keep the CLI lock
            # held until a late response arrives or send_cmd's lock timeout
            # force-releases it, so we never overlap CLI transactions.
            if self._cli_timeout_streak == 0:
                self._cli_timeout_since = time.time()
            self._cli_timeout_streak += 1
            return None
        else:
            # Successful response — reset the timeout streak.
            self._cli_timeout_streak = 0
            self._zombie_tx_streak = 0
        finally:
            self.pending_responses.pop(corr_id, None)
            if not timed_out:
                _release_cli_lock(corr_id)

    def _mark_last_bot_message_with_file(self, chat_ref: str, file_path: str):
        """After sending an image/file, INSERT a dedicated message row with file_path
        so the WebUI can display it. The sndMsgContent event will also log the message
        (as text with msg_type=image), but that row has file_path=NULL — so we insert
        our own row here to ensure the image is visible in the WebUI.
        chat_ref is @contact_id or #group_id."""
        try:
            conn = _connect()
            now_iso = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S")
            if chat_ref.startswith("@"):
                cid = int(chat_ref[1:])
                conn.execute(
                    "INSERT INTO messages (group_id, contact_id, sender, text, msg_type, file_path, timestamp) VALUES (NULL, ?, 'Bot', '[IMAGE]', 'image', ?, ?)",
                    (cid, file_path, now_iso),
                )
            elif chat_ref.startswith("#"):
                gid = int(chat_ref[1:].split("(", 1)[0])
                conn.execute(
                    "INSERT INTO messages (group_id, contact_id, sender, text, msg_type, file_path, timestamp) VALUES (?, NULL, 'Bot', '[IMAGE]', 'image', ?, ?)",
                    (gid, file_path, now_iso),
                )
            conn.commit()
            conn.close()
            log.info(
                "Inserted image message row in DB: ref=%s file=%s",
                chat_ref,
                os.path.basename(file_path),
            )
        except Exception as e:
            log.warning("_mark_last_bot_message_with_file failed: %s", e)

    async def _send_image_to_chat(
        self,
        chat_ref: str,
        file_path: str,
        caption: str = "",
        contact_id: int | None = None,
    ):
        """Send an OSINT profile picture as a real SimpleX image message.

        IMPORTANT FIX:
        - Sending only msgContent.image (inline/base64) can render as a broken
          image on some clients and has nothing downloadable behind it.
        - Sending fileSource with the original cached avatar path can hit a
          SimpleX v6.x SQLite UNIQUE constraint if the same cached file was sent
          before to the same connection.

        Therefore we create a UNIQUE temporary copy of the avatar for every send
        and use that unique path as fileSource, while still embedding a small
        inline preview. This keeps the photo tappable/downloadable and avoids
        snd_files(file_id, connection_id) collisions.
        """
        try:
            import os as _os
            import shutil as _shutil
            import uuid as _uuid

            data_uri = make_simplex_image_preview(file_path)
            if not data_uri or len(data_uri) > 14 * 1024:
                log.warning(
                    "image send: no usable preview for %s (len=%d); trying generic file fallback",
                    file_path,
                    len(data_uri or ""),
                )
                return await self._send_file_to_chat(
                    chat_ref,
                    file_path,
                    caption=caption,
                    contact_id=contact_id,
                    fallback=False,
                )

            # Unique copy fixes SimpleX duplicate snd_files constraint and makes
            # the image really downloadable/openable on the receiving client.
            # The CLI container mounts ./bot-data/exports at /app/shared-exports
            # (EXPORT_DIR), while the WebUI reads ./bot-data at /app/data. Keep
            # one copy visible to the CLI and one display copy under AVATAR_DIR.
            src_ext = _os.path.splitext(file_path)[1].lower() or ".jpg"
            if src_ext not in (".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp"):
                src_ext = ".jpg"
            fname = f"pfp_{contact_id or 'x'}_{_uuid.uuid4().hex}{src_ext}"
            send_dir = _os.path.join(EXPORT_DIR, "osint-send")
            _os.makedirs(send_dir, exist_ok=True)
            send_path = _os.path.join(send_dir, fname)
            _shutil.copy2(file_path, send_path)
            _os.chmod(send_path, 0o600)
            display_path = send_path
            try:
                display_dir = _os.path.join(AVATAR_DIR, "osint-send")
                if _os.path.abspath(display_dir) != _os.path.abspath(send_dir):
                    _os.makedirs(display_dir, exist_ok=True)
                    candidate_display = _os.path.join(display_dir, fname)
                    _shutil.copy2(file_path, candidate_display)
                    _os.chmod(candidate_display, 0o600)
                    display_path = candidate_display
            except OSError:
                display_path = send_path

            msg_content = {"type": "image", "text": caption or "", "image": data_uri}
            composed = [
                {"fileSource": {"filePath": send_path}, "msgContent": msg_content}
            ]
            cmd = (
                f"/_send {chat_ref} json {json.dumps(composed, separators=(',', ':'))}"
            )
            log.info(
                "image send unique fileSource: ref=%s orig=%s send_file=%s preview_len=%d caption=%r",
                chat_ref,
                os.path.basename(file_path),
                os.path.basename(send_path),
                len(data_uri),
                (caption or "")[:60],
            )
            cid = await send_cmd(self.ws, cmd)
            resp = await self._wait_response(cid, timeout=30)
            if resp and not _is_error_response(resp):
                # NOTE: store the file_path in the DB for the webui.
                # After sending, update the most recent bot message for this contact/group
                # with the sent file's path, so the webui can display it.
                try:
                    self._mark_last_bot_message_with_file(chat_ref, display_path)
                except Exception as e:
                    log.warning("Failed to mark bot message with file_path: %s", e)
                return True, "api_image_unique_fileSource", resp
            if resp is None:
                # File/image sends can time out while still being queued by CLI.
                log.warning(
                    "image send unique fileSource: ref=%s timed out; assuming queued. path=%s",
                    chat_ref,
                    os.path.basename(send_path),
                )
                try:
                    self._mark_last_bot_message_with_file(chat_ref, display_path)
                except Exception as e:
                    log.warning("Failed to mark bot message with file_path: %s", e)
                return True, "api_image_unique_fileSource_timeout_assumed", None

            err = redact_sensitive_text(json.dumps(resp, default=str), 700)
            log.warning(
                "image send unique fileSource failed: ref=%s resp=%s; trying generic file fallback",
                chat_ref,
                err,
            )
            # Last fallback: send the same unique copy as a normal file. It may
            # not render inline, but at least it is downloadable instead of a
            # broken empty image.
            return await self._send_file_to_chat(
                chat_ref,
                send_path,
                caption=caption,
                contact_id=contact_id,
                fallback=False,
            )
        except Exception as e:
            log.warning(
                "image send: exception for %s: %s; trying generic file fallback",
                os.path.basename(file_path),
                type(e).__name__,
            )
            try:
                return await self._send_file_to_chat(
                    chat_ref,
                    file_path,
                    caption=caption,
                    contact_id=contact_id,
                    fallback=False,
                )
            except Exception:
                return False, "api_image_exception", None

    async def _send_file_to_chat(
        self,
        chat_ref: str,
        file_path: str,
        caption: str = "",
        contact_id: int | None = None,
        fallback: bool = True,
    ):
        """Send a local file through SimpleX using the bot API.

        Returns (ok, method, response). The file path must be visible to the simplex-chat CLI process.
        With fallback=False only one API send is attempted to avoid duplicate file offers.
        """
        msg_content = {"type": "file", "text": caption or ""}
        composed = [{"fileSource": {"filePath": file_path}, "msgContent": msg_content}]
        cmd = f"/_send {chat_ref} json {json.dumps(composed, separators=(',', ':'))}"
        method = "api_fileSource"
        log.info(
            "file send: method=%s ref=%s path=%s caption=%r",
            method,
            chat_ref,
            os.path.basename(file_path),
            (caption or "")[:60],
        )
        cid = await send_cmd(self.ws, cmd)
        # 30s (was 12): SimpleX v6.5 is slow to deliver the corrId for fileSource
        # under load (e.g. an /osint reply that sends a burst of PFPs). With 12s
        # every single PFP timed out and the bot wrongly assumed it was delivered.
        resp = await self._wait_response(cid, timeout=30)
        if resp and not _is_error_response(resp):
            return True, method, resp
        if resp is None:
            # SimpleX v6.5 can create the file chat item but never deliver the corrId
            # response before timeout. Do NOT retry/fallback here: that caused duplicate
            # file offers. Treat as queued once the command was accepted by the websocket.
            log.warning(
                "file send: method=%s ref=%s timed out (30s) waiting corrId; "
                "assuming queued to avoid duplicate sends. path=%s",
                method,
                chat_ref,
                file_path,
            )
            return True, method + "_timeout_assumed", None
        log.warning(
            "file send: method=%s ref=%s failed resp=%s",
            method,
            chat_ref,
            redact_sensitive_text(json.dumps(resp, default=str), 700),
        )
        if not fallback:
            return False, method, resp

        # Optional legacy fallback. It is disabled for /exportdatabase because some SimpleX versions
        # create duplicate chat items while still timing out the corrId response.
        display_name = None
        if contact_id:
            try:
                conn = _connect()
                try:
                    row = conn.execute(
                        "SELECT display_name FROM contacts WHERE contact_id=?",
                        (contact_id,),
                    ).fetchone()
                finally:
                    conn.close()
                if row and re.match(
                    r"^[A-Za-z0-9_. -]{1,80}$", row["display_name"] or ""
                ):
                    display_name = row["display_name"]
            except Exception:
                display_name = None
        if display_name:
            method = "cli_file_by_display_name"
            cmd = f"/f @{display_name} {file_path}"
            log.info(
                "/exportdatabase trying file send method=%s ref=%s path=%s",
                method,
                chat_ref,
                os.path.basename(file_path),
            )
            cid = await send_cmd(self.ws, cmd)
            resp = await self._wait_response(cid, timeout=45)
            if resp and not _is_error_response(resp):
                return True, method, resp
            log.warning(
                "/exportdatabase method=%s failed/timeout resp=%s",
                method,
                redact_sensitive_text(json.dumps(resp, default=str), 700)
                if resp
                else "timeout",
            )
        return False, method, resp

    def _schedule_direct_item(self, item: dict) -> bool:
        """Schedule a direct-message item outside the shared event loop.

        Per-contact locks preserve message ordering for one user while a
        bounded semaphore and task cap prevent one user's /all or /osint reply
        from blocking other users or exhausting memory.
        """
        info = (item or {}).get("chatInfo", {}) or {}
        if info.get("type") != "direct":
            return False
        contact = info.get("contact", {}) or {}
        cid_raw = contact.get("contactId")
        try:
            cid = int(cid_raw) if cid_raw is not None else None
        except (TypeError, ValueError):
            cid = None
        if len(self._dm_tasks) >= DM_MAX_PENDING_TASKS:
            log.warning(
                "DM task cap reached (%d); dropping direct event",
                DM_MAX_PENDING_TASKS,
            )
            return True
        task = asyncio.create_task(self._run_direct_item(item, cid))
        self._dm_tasks.add(task)
        task.add_done_callback(self._dm_tasks.discard)
        return True

    async def _run_direct_item(self, item: dict, contact_id: int | None) -> None:
        lock = None
        if contact_id is not None:
            lock = self._dm_locks.get(contact_id)
            if lock is None:
                lock = asyncio.Lock()
                self._dm_locks[contact_id] = lock
        try:
            if lock is not None:
                async with lock, self._dm_sem:
                    await self._process_chat_item(item)
            else:
                async with self._dm_sem:
                    await self._process_chat_item(item)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Direct message processing error")
        finally:
            if len(self._dm_locks) > 1000:
                for cid_key in list(self._dm_locks.keys()):
                    lk = self._dm_locks.get(cid_key)
                    if lk is not None and not lk.locked():
                        self._dm_locks.pop(cid_key, None)

    def _spawn_cli_task(self, cmd: str, timeout: float = 12.0) -> None:
        """Run a fire-and-forget CLI command while still enforcing the CLI lock.

        The task awaits the corrId response (or timeout) before releasing the
        process-wide CLI lock, so overlapping commands cannot nest CLI
        transactions. Tasks are tracked and cancelled on reconnect.
        """

        async def _run() -> None:
            try:
                cid = await send_cmd(self.ws, cmd)
                resp = await self._wait_response(cid, timeout=timeout)
                if resp is None:
                    log.debug(
                        "background CLI command timed out: %s",
                        cmd.split(" ", 1)[0][:40],
                    )
                elif isinstance(resp, dict) and resp.get("type") in (
                    "chatCmdError",
                    "chatError",
                ):
                    log.debug(
                        "background CLI command rejected: %s",
                        redact_sensitive_text(json.dumps(resp, default=str), 160),
                    )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.debug("background CLI command failed: %s", type(exc).__name__)

        task = asyncio.create_task(_run())
        self._aux_tasks.add(task)
        task.add_done_callback(self._aux_tasks.discard)

    async def cancel_aux_tasks(self) -> None:
        """Cancel bounded direct-message/CLI tasks before reconnect/shutdown."""
        tasks = list(self._dm_tasks) + list(self._aux_tasks)
        for t in tasks:
            if not t.done():
                t.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._dm_tasks.clear()
        self._aux_tasks.clear()
        self._dm_locks.clear()

    def _sync_group_community_type_from_response(
        self, resp: object, group_id: int
    ) -> str:
        """Persist verified community type from a CLI response's groupInfo."""
        gi = resp.get("groupInfo") if isinstance(resp, dict) else None
        ctype = _group_community_type_arg(gi if isinstance(gi, dict) else None)
        if not ctype or not group_id:
            return ""
        try:
            conn = _connect()
            try:
                row = conn.execute(
                    "SELECT COALESCE(community_type,'unknown') AS community_type FROM groups WHERE group_id=?",
                    (int(group_id),),
                ).fetchone()
                if not row:
                    return ctype
                old = community.normalize_community_type(row["community_type"])
                if old != ctype:
                    conn.execute(
                        "UPDATE groups SET community_type=?, is_channel=?, last_updated=datetime('now') WHERE group_id=?",
                        (
                            ctype,
                            1 if ctype == community.COMMUNITY_CHANNEL else 0,
                            int(group_id),
                        ),
                    )
                    managed_links.reconcile_group_community_type(
                        conn, int(group_id), old, ctype
                    )
                    conn.commit()
                    log.info(
                        "managed action reconciled group #%s community_type %s -> %s",
                        group_id,
                        old,
                        ctype,
                    )
                gi_mem = gi.get("membership") if isinstance(gi, dict) else None
                if isinstance(gi_mem, dict):
                    mr = community.normalize_effective_role(
                        gi_mem.get("memberRole", "")
                    )
                    if mr != "unknown":
                        conn.execute(
                            "UPDATE groups SET member_role=?, last_updated=datetime('now') WHERE group_id=?",
                            (mr, int(group_id)),
                        )
                        conn.commit()
            finally:
                conn.close()
        except Exception as exc:
            log.debug(
                "community type sync skipped for group #%s: %s",
                group_id,
                type(exc).__name__,
            )
        return ctype

    async def _execute_managed_action(self, action: dict) -> None:
        """Execute one claimed managed_link_actions row via official CLI ops.

        Records terminal status/result/error back onto the action row even when
        validation or CLI calls fail. Actions only act on explicitly authorised
        managed addresses/links; ambiguous or timed-out responses fail closed
        rather than rotating the address or assuming the desired state.
        """
        action_id = int(action["id"])
        action_name = str(action["action"])
        component = str(action["component"])
        group_id = action.get("group_id")
        result = ""
        status = "done"
        error = ""
        try:
            if component == "frontend":
                if action_name in (
                    "refresh_address",
                    "create_address",
                    "rotate_address",
                ):
                    if action_name == "rotate_address":
                        cid = await send_cmd(
                            self.ws, f"/_delete_address {self.user_id}"
                        )
                        del_resp = await self._wait_response(cid, timeout=30)
                        if del_resp is None:
                            raise RuntimeError(
                                "address delete timeout; refusing to create a new one"
                            )
                        if del_resp.get("type") in (
                            "chatCmdError",
                            "chatError",
                            "userError",
                        ) and not _is_explicit_no_address(del_resp):
                            raise RuntimeError(
                                "address delete failed; refusing to create a new one"
                            )
                        conn_r = _connect()
                        try:
                            managed_links.revoke_address(conn_r, component)
                            conn_r.commit()
                        finally:
                            conn_r.close()
                    cid = await send_cmd(self.ws, f"/_show_address {self.user_id}")
                    check_resp = await self._wait_response(cid, timeout=30)
                    if check_resp is None:
                        raise RuntimeError("address lookup timeout")
                    full, short = managed_links.parse_created_link_contact(check_resp)
                    if full or short:
                        if action_name == "create_address":
                            result = "address_already_exists"
                        elif action_name == "rotate_address":
                            raise RuntimeError(
                                "address still present after deletion; refusing to overwrite"
                            )
                        else:
                            result = "address_refreshed"
                    elif _is_explicit_no_address(check_resp) and action_name in (
                        "create_address",
                        "rotate_address",
                    ):
                        cid = await send_cmd(self.ws, f"/_address {self.user_id}")
                        create_resp = await self._wait_response(cid, timeout=30)
                        if not create_resp or _is_error_response(create_resp):
                            raise RuntimeError("address creation failed")
                        full, short = managed_links.parse_created_link_contact(
                            create_resp
                        )
                        if not full and not short:
                            raise RuntimeError("address creation returned no link")
                        result = "address_created"
                    elif (
                        action_name == "create_address"
                        and not _is_explicit_no_address(check_resp)
                    ):
                        raise RuntimeError("could not verify address state")
                    else:
                        result = "address_not_found"
                    if full or short:
                        conn_w = _connect()
                        try:
                            row_addr = managed_links.record_address(
                                conn_w, component, full, short
                            )
                            if row_addr:
                                conn_w.execute(
                                    "UPDATE stats SET bot_address=?, bot_address_short=? WHERE id=1",
                                    (full, short or ""),
                                )
                            if (
                                action_name in ("rotate_address", "create_address")
                                and result == "address_created"
                            ):
                                # keep only the active address in stats
                                conn_w.execute(
                                    "UPDATE stats SET bot_address=?, bot_address_short=? WHERE id=1",
                                    (full, short or ""),
                                )
                            conn_w.commit()
                        finally:
                            conn_w.close()
                elif action_name == "revoke_address":
                    cid = await send_cmd(self.ws, f"/_delete_address {self.user_id}")
                    del_resp = await self._wait_response(cid, timeout=30)
                    if del_resp is None:
                        raise RuntimeError(
                            "address revocation timeout; keeping recorded state"
                        )
                    if _is_error_response(del_resp) and not _is_explicit_no_address(
                        del_resp
                    ):
                        raise RuntimeError("address revocation failed")
                    conn_r = _connect()
                    try:
                        managed_links.revoke_address(conn_r, component)
                        conn_r.execute(
                            "UPDATE stats SET bot_address='', bot_address_short='' WHERE id=1"
                        )
                        conn_r.commit()
                    finally:
                        conn_r.close()
                    result = "address_revoked"
                else:
                    raise ValueError(f"unsupported frontend action: {action_name}")
            elif component == "scraper":
                if action_name == "refresh_group_permissions":
                    await self._index_all_groups()
                    result = "permissions_refreshed"
                elif action_name in (
                    "check_group_link",
                    "create_group_link",
                    "set_group_link_role",
                    "rotate_group_link",
                ):
                    gid = int(group_id) if group_id is not None else 0
                    if not gid:
                        raise ValueError("group_id required")
                    action_role_raw = str(action.get("join_role") or "").strip().lower()
                    action_contrib = bool(
                        int(action.get("contributor_publication_authorized") or 0)
                    )
                    cid = await send_cmd(self.ws, f"/_get link #{gid}")
                    get_resp = await self._wait_response(cid, timeout=30)
                    if get_resp is None:
                        raise RuntimeError("group link lookup timeout")
                    # A successful CRGroupLink carries authoritative groupInfo;
                    # reconcile the stored type before role/permission checks.
                    resp_ctype = self._sync_group_community_type_from_response(
                        get_resp, gid
                    )
                    parsed = managed_links.parse_group_link(get_resp)

                    ctype = resp_ctype
                    expected_role = ""
                    cli_role = ""
                    if action_name != "check_group_link":
                        conn_chk = _connect()
                        try:
                            stored_ctype = managed_links.get_group_community_type(
                                conn_chk, gid
                            )
                            ctype = stored_ctype
                            if not managed_links.has_group_admin_permission(
                                conn_chk, gid
                            ):
                                raise PermissionError(
                                    "bot is not a joined admin/owner of this community"
                                )
                            if (
                                action_name == "create_group_link"
                                and not managed_links.get_group_publication_authorization(
                                    conn_chk, component, gid
                                )
                            ):
                                raise PermissionError(
                                    "community publication is not authorized"
                                )
                            if ctype == community.COMMUNITY_UNKNOWN:
                                raise PermissionError(
                                    "community type is unknown; reconcile with SimpleX Chat first"
                                )
                            if action_name == "create_group_link" and not action_role_raw:
                                requested_role = community.default_join_role(ctype)
                            else:
                                requested_role = community.normalize_join_role(
                                    action_role_raw, ctype
                                )
                            if not community.join_role_allowed(ctype, requested_role):
                                raise ValueError(
                                    f"join role {requested_role or 'unknown'} not allowed for {ctype}"
                                )
                            expected_role = requested_role
                            cli_role = community.cli_role_for_join_role(
                                ctype, expected_role
                            ) or ""
                            if not cli_role:
                                raise ValueError("no official CLI role for join role")
                        finally:
                            conn_chk.close()

                    if action_name == "check_group_link":
                        if parsed:
                            conn_w = _connect()
                            try:
                                managed_links.record_group_link(
                                    conn_w,
                                    component,
                                    gid,
                                    parsed,
                                    community_type=resp_ctype or None,
                                )
                                conn_w.commit()
                            finally:
                                conn_w.close()
                            result = "group_link_present"
                        elif _is_explicit_no_group_link(get_resp):
                            conn_w = _connect()
                            try:
                                managed_links.mark_group_link_revoked(
                                    conn_w, component, gid, reason="reported_absent"
                                )
                                conn_w.commit()
                            finally:
                                conn_w.close()
                            result = "group_link_absent"
                        else:
                            raise RuntimeError("group link lookup failed")
                    elif action_name == "create_group_link":
                        if parsed:
                            actual = community.join_role_from_cli_role(
                                ctype, parsed.get("accept_member_role")
                            )
                            if actual != expected_role:
                                raise managed_links.GroupLinkRoleMismatchError(
                                    f"existing link role {actual} differs from requested {expected_role}; use the explicit role-change action"
                                )
                            conn_w = _connect()
                            try:
                                managed_links.record_group_link(
                                    conn_w,
                                    component,
                                    gid,
                                    parsed,
                                    community_type=ctype,
                                    expected_join_role=expected_role,
                                    contributor_publication_authorized=action_contrib,
                                )
                                conn_w.commit()
                            finally:
                                conn_w.close()
                            result = "group_link_present"
                        elif _is_explicit_no_group_link(get_resp):
                            cid = await send_cmd(
                                self.ws, f"/_create link #{gid} {cli_role}"
                            )
                            create_resp = await self._wait_response(cid, timeout=30)
                            if not create_resp or _is_error_response(create_resp):
                                raise RuntimeError("group link creation failed")
                            self._sync_group_community_type_from_response(
                                create_resp, gid
                            )
                            parsed = managed_links.parse_group_link(create_resp)
                            if not parsed:
                                raise RuntimeError(
                                    "group link creation returned no link"
                                )
                            actual = community.join_role_from_cli_role(
                                ctype, parsed.get("accept_member_role")
                            )
                            if actual != expected_role:
                                raise managed_links.GroupLinkRoleMismatchError(
                                    f"created link role {actual} does not match requested {expected_role}"
                                )
                            conn_w = _connect()
                            try:
                                managed_links.record_group_link(
                                    conn_w,
                                    component,
                                    gid,
                                    parsed,
                                    community_type=ctype,
                                    expected_join_role=expected_role,
                                    contributor_publication_authorized=action_contrib,
                                )
                                conn_w.commit()
                            finally:
                                conn_w.close()
                            result = "group_link_created"
                        else:
                            raise RuntimeError("group link lookup failed")
                    elif action_name == "set_group_link_role":
                        if not parsed:
                            if _is_explicit_no_group_link(get_resp):
                                raise RuntimeError(
                                    "no active group link to change role"
                                )
                            raise RuntimeError("group link lookup failed")
                        cid = await send_cmd(
                            self.ws, f"/_set link role #{gid} {cli_role}"
                        )
                        role_resp = await self._wait_response(cid, timeout=30)
                        if role_resp is None:
                            raise RuntimeError("group link role update timeout")
                        if _is_error_response(role_resp):
                            raise RuntimeError("group link role update failed")
                        parsed2 = managed_links.parse_group_link(role_resp)
                        if not parsed2:
                            cid = await send_cmd(self.ws, f"/_get link #{gid}")
                            verify_resp = await self._wait_response(cid, timeout=30)
                            if verify_resp is None:
                                raise RuntimeError(
                                    "group link role verification timeout"
                                )
                            parsed2 = managed_links.parse_group_link(verify_resp)
                        if not parsed2:
                            raise RuntimeError(
                                "group link role update returned no link"
                            )
                        actual = community.join_role_from_cli_role(
                            ctype, parsed2.get("accept_member_role")
                        )
                        if actual != expected_role:
                            raise managed_links.GroupLinkRoleMismatchError(
                                f"updated link role {actual} does not match requested {expected_role}"
                            )
                        conn_w = _connect()
                        try:
                            managed_links.set_group_link_role(
                                conn_w,
                                component,
                                gid,
                                parsed2,
                                expected_join_role=expected_role,
                                community_type=ctype,
                                contributor_publication_authorized=action_contrib,
                            )
                            conn_w.commit()
                        finally:
                            conn_w.close()
                        result = "group_link_role_updated"
                    elif action_name == "rotate_group_link":
                        if parsed:
                            cid = await send_cmd(
                                self.ws, f"/_delete link #{gid}"
                            )
                            del_resp = await self._wait_response(cid, timeout=30)
                            if del_resp is None:
                                raise RuntimeError(
                                    "group link deletion timeout; refusing to create a replacement"
                                )
                            if _is_error_response(del_resp) and not _is_explicit_no_group_link(
                                del_resp
                            ):
                                raise RuntimeError("group link deletion failed")
                            conn_w = _connect()
                            try:
                                managed_links.mark_group_link_revoked(
                                    conn_w,
                                    component,
                                    gid,
                                    reason="rotation_requested",
                                )
                                conn_w.commit()
                            finally:
                                conn_w.close()
                        cid = await send_cmd(
                            self.ws, f"/_create link #{gid} {cli_role}"
                        )
                        create_resp = await self._wait_response(cid, timeout=30)
                        if not create_resp or _is_error_response(create_resp):
                            raise RuntimeError(
                                "group link rotation failed while creating replacement"
                            )
                        self._sync_group_community_type_from_response(
                            create_resp, gid
                        )
                        parsed = managed_links.parse_group_link(create_resp)
                        if not parsed:
                            raise RuntimeError(
                                "group link rotation returned no link"
                            )
                        actual = community.join_role_from_cli_role(
                            ctype, parsed.get("accept_member_role")
                        )
                        if actual != expected_role:
                            raise managed_links.GroupLinkRoleMismatchError(
                                f"rotated link role {actual} does not match requested {expected_role}"
                            )
                        conn_w = _connect()
                        try:
                            managed_links.record_group_link(
                                conn_w,
                                component,
                                gid,
                                parsed,
                                community_type=ctype,
                                expected_join_role=expected_role,
                                contributor_publication_authorized=action_contrib,
                                allow_replace=True,
                            )
                            conn_w.commit()
                        finally:
                            conn_w.close()
                        result = "group_link_rotated"
                elif action_name == "revoke_group_link":
                    gid = int(group_id) if group_id is not None else 0
                    if not gid:
                        raise ValueError("group_id required")
                    cid = await send_cmd(self.ws, f"/_delete link #{gid}")
                    del_resp = await self._wait_response(cid, timeout=30)
                    if del_resp is None:
                        raise RuntimeError("group link revocation timeout")
                    if _is_error_response(del_resp) and not _is_explicit_no_group_link(
                        del_resp
                    ):
                        raise RuntimeError("group link revocation failed")
                    conn_w = _connect()
                    try:
                        managed_links.mark_group_link_revoked(
                            conn_w, component, gid, reason="operator_revoked"
                        )
                        conn_w.commit()
                    finally:
                        conn_w.close()
                    result = "group_link_revoked"
                else:
                    raise ValueError(f"unsupported scraper action: {action_name}")
            else:
                raise ValueError("invalid component")
        except Exception as exc:
            status = "error"
            error = redact_sensitive_text(str(exc), 300)
            log.warning(
                "managed_link_action id=%s action=%s failed: %s",
                action_id,
                action_name,
                error,
            )
        try:
            conn_done = _connect()
            try:
                conn_done.execute(
                    "UPDATE managed_link_actions SET status=?, result=?, last_error=?, completed_at=datetime('now') WHERE id=?",
                    (status, result, error, action_id),
                )
                conn_done.commit()
            finally:
                conn_done.close()
        except Exception as exc:
            log.warning(
                "managed_link_action update failed id=%s: %s",
                action_id,
                type(exc).__name__,
            )

    async def managed_link_worker(self):
        """Claim and execute pending managed-link actions for this role.

        Requeues stale 'processing' rows while under the attempt cap, marks
        exhausted ones as errors, claims pending rows atomically, and sleeps
        between polls. Each claimed action is executed through
        _execute_managed_action, which records its final outcome.
        """
        if not self.initialized:
            await asyncio.sleep(5)
        while self.running:
            try:
                conn = _connect()
                try:
                    try:
                        conn.execute(
                            "UPDATE managed_link_actions SET status='error', last_error='stale_action_max_attempts', completed_at=datetime('now') "
                            "WHERE status='processing' AND COALESCE(attempts,0) >= 3 "
                            "AND datetime(COALESCE(started_at, requested_at)) < datetime('now','-5 minutes')"
                        )
                        conn.execute(
                            "UPDATE managed_link_actions SET status='pending', started_at=NULL "
                            "WHERE status='processing' AND COALESCE(attempts,0) < 3 "
                            "AND datetime(COALESCE(started_at, requested_at)) < datetime('now','-5 minutes')"
                        )
                    except Exception:
                        pass
                    actions = managed_links.list_pending_actions(conn, self.role)
                    claimed = []
                    for action in actions:
                        cur = conn.execute(
                            "UPDATE managed_link_actions SET status='processing', started_at=datetime('now'), attempts=COALESCE(attempts,0)+1 "
                            "WHERE id=? AND status='pending'",
                            (action["id"],),
                        )
                        if cur.rowcount:
                            claimed.append(action)
                    conn.commit()
                finally:
                    conn.close()
                for action in claimed:
                    await self._execute_managed_action(action)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("managed_link_worker error: %s", exc)
            await asyncio.sleep(5)

    async def handle_event(self, msg: dict):
        """Dispatch one decoded CLI event according to bot role.

        Frontend processes DM-side events; scraper processes group-side events;
        role filters discard the other side early. Before initialize() completes,
        events are buffered in init_event_queue and drained afterward so startup
        does not lose them. Handlers update crawler.db, queue links/commands, and
        emit notifications; heavy frontend DM items are scheduled separately via
        _schedule_direct_item.
        """
        if not getattr(self, "initialized", False):
            self.init_event_queue.append(msg)
            return
        resp = msg.get("resp", {})
        if not isinstance(resp, dict):
            return
        etype = resp.get("type")
        if not etype:
            return

        # --- Role-based Event Filtering ---
        if self.role == "scraper":
            # Scraper ignores 1-to-1 interactions to save resources
            if etype in (
                "receivedContactRequest",
                "acceptingContactRequest",
                "contactConnecting",
                "contactConnected",
                "contactUpdated",
                "contactDeletedByContact",
                "userContactLinkUpdated",
            ):
                return
            if etype == "newChatItems":
                items = resp.get("chatItems", [])
                if not isinstance(items, list):
                    return
                has_group = any(
                    isinstance(item, dict)
                    and isinstance(item.get("chatInfo"), dict)
                    and item["chatInfo"].get("type") in ("group", "memberSupport")
                    for item in items
                )
                if not has_group:
                    return  # Ignore direct messages
            if etype in ("chatItemUpdated", "sent", "itemSent"):
                chat_info = resp.get("chatInfo", {})
                if not isinstance(chat_info, dict) or chat_info.get("type") != "group":
                    return  # Ignore direct messages

        if self.role == "frontend":
            # Frontend ignores heavy group events
            if etype in (
                "groupUpdated",
                "groupsList",
                "userJoinedGroup",
                "joinedGroupMember",
                "leftMemberUser",
                "deletedMemberUser",
                "groupDeleted",
                "receivedGroupInvitation",
                "memberAcceptedByOther",
                "memberBlockedForAll",
                "memberRole",
                "leftMember",
                "deletedMember",
                "groupMemberUpdated",
                "connectedToGroupMember",
            ):
                return
            # NOTE: the frontend must ignore group newChatItems.
            # The frontend handles only DMs (direct messages). Group messages
            # are handled by the scraper (role=scraper). Without this filter,
            # the frontend would process every group's messages, causing a huge
            # backlog and unanswered DMs.
            if etype == "newChatItems":
                items = resp.get("chatItems", [])
                if not isinstance(items, list):
                    return
                has_direct = any(
                    isinstance(item, dict)
                    and isinstance(item.get("chatInfo"), dict)
                    and item["chatInfo"].get("type") == "direct"
                    for item in items
                )
                if not has_direct:
                    return  # Ignore group-only chat items
            if etype in ("chatItemUpdated", "sent", "itemSent"):
                chat_info = resp.get("chatInfo", {})
                if not isinstance(chat_info, dict) or chat_info.get("type") != "direct":
                    return  # Ignore group chat item updates
        # ----------------------------------

        # Log all event types for debugging
        noisy_events = {
            "userProfileNoChange",
            "agentRcvQueuesDeleted",
            "agentConnsDeleted",
            "chatItemsStatusesUpdated",
            "chatItemStatusUpdated",
        }
        if etype and etype not in noisy_events:
            log.info("EVENT: %s", etype)

        raw_debug_events = {
            "newChatItems",
            "chatCmdError",
            "subscriptionStatus",
            "receivedGroupInvitation",
            "userJoinedGroup",
            "memberAcceptedByOther",
            "memberBlockedForAll",
            "chatError",
        }
        if etype in raw_debug_events:
            # Never log full payloads: they contain private DM text and invite
            # links. Log only the event type and (bounded) item count.
            _n_items = 0
            try:
                if etype == "newChatItems":
                    _n_items = len((resp or {}).get("chatItems", []) or [])
            except Exception:
                _n_items = 0
            log.info("EVENT payload: type=%s items=%d", etype, _n_items)

        # NOTE: zombie tracker for chatError with dBException.
        # The CLI becomes a zombie when SQLite hits "cannot start a transaction within a transaction".
        # The existing tracker only lived in link_worker (which often has an empty queue), so
        # the CLI stayed a zombie until someone restarted it manually.
        # Now we also monitor chatError in event_loop: after 5 consecutive dBException
        # we write the zombie flag for the automatic restart.
        if etype == "chatError":
            err_str = json.dumps(msg, default=str).lower()
            is_db_tx_error = any(
                x in err_str
                for x in [
                    "cannot start a transaction",
                    "within a transaction",
                    "dbexception",
                    "errorstore",
                    "database is locked",
                ]
            )
            if is_db_tx_error:
                if self._zombie_tx_streak == 0:
                    self._zombie_tx_since = time.time()
                self._zombie_tx_streak += 1
                log.warning(
                    "zombie_tx_streak=%d (chatError dBException)",
                    self._zombie_tx_streak,
                )
                if self._zombie_tx_streak >= 5:
                    if _write_zombie_flag(
                        f"zombie_tx_streak={self._zombie_tx_streak} ts={time.time()} source=chatError"
                    ):
                        log.error(
                            "Wrote zombie restart flag (streak=%d from chatError) - CLI entrypoint will restart simplex-chat",
                            self._zombie_tx_streak,
                        )
                    else:
                        log.warning(
                            "Failed to write zombie flag on ALL paths (streak=%d)",
                            self._zombie_tx_streak,
                        )
                    self._zombie_tx_streak = 0  # reset after writing the flag
            else:
                # chatError without dBException — reset the streak
                self._zombie_tx_streak = min(self._zombie_tx_streak, 0)

        if etype == "contactConnecting":
            pass  # nothing to do yet

        if etype in ("leftMemberUser", "deletedMemberUser", "groupDeleted"):
            ci = resp.get("chatInfo", {}) or resp.get("groupInfo", {}) or {}
            gi = ci.get("groupInfo", ci) if isinstance(ci, dict) else {}
            gid = gi.get("groupId") or resp.get("groupId")
            if gid:
                try:
                    conn = _connect()
                    # Per SimpleX docs: groupDeleted = "Group was deleted by the owner (not bot user)"
                    # deletedMemberUser = "Bot user was removed from the group"
                    # leftMemberUser = bot user left the group
                    # HOWEVER: groupDeleted can fire spuriously, or the group can be recreated.
                    # Safe approach: mark status but preserve membership_status.
                    # If membership_status stays 'connected', a later sync can restore the group.
                    if etype == "groupDeleted":
                        # Owner deleted the group. Mark THIS row and all related local profiles
                        # (same public_group_id / duplicates of each other) so the webUI filter
                        # "Deleted by creator" can show the group and not lose it.
                        row = conn.execute(
                            "SELECT link, public_group_id, name FROM groups WHERE group_id=?",
                            (gid,),
                        ).fetchone()
                        pub = (row["public_group_id"] if row else "") or ""
                        primary_link = (row["link"] if row else "") or ""
                        # Collect related local group_ids
                        related = {int(gid)}
                        if pub:
                            for r in conn.execute(
                                "SELECT group_id FROM groups WHERE public_group_id=? AND group_id IS NOT NULL",
                                (pub,),
                            ).fetchall():
                                related.add(int(r["group_id"]))
                        # Also follow duplicate_of edges one hop either way
                        for r in conn.execute(
                            "SELECT group_id, duplicate_of_group_id FROM groups WHERE group_id=? OR duplicate_of_group_id=?",
                            (gid, gid),
                        ).fetchall():
                            related.add(int(r["group_id"]))
                            if r["duplicate_of_group_id"] is not None:
                                related.add(int(r["duplicate_of_group_id"]))
                        related_list = sorted(related)
                        main_id = int(gid) if int(gid) in related else related_list[0]
                        others = [x for x in related_list if x != main_id]
                        conn.execute(
                            "UPDATE groups SET status='deleted_by_creator', membership_status='deleted', "
                            "duplicate_of_group_id=NULL, last_updated=datetime('now') WHERE group_id=?",
                            (main_id,),
                        )
                        if others:
                            ph_others = ",".join("?" * len(others))
                            conn.execute(
                                f"UPDATE groups SET status='deleted', membership_status='deleted', "
                                f"duplicate_of_group_id=?, last_updated=datetime('now') WHERE group_id IN ({ph_others})",
                                tuple([main_id] + others),
                            )
                        ph = ",".join("?" * len(related_list))
                        if primary_link:
                            conn.execute(
                                "UPDATE submitted_links SET status='failed', last_error='group_deleted_by_creator' "
                                "WHERE link=? AND status IN ('pending','processing','requested','connecting','connected')",
                                (primary_link,),
                            )
                        conn.execute(
                            f"UPDATE submitted_links SET status='failed', last_error='group_deleted_by_creator' "
                            f"WHERE group_id IN ({ph}) AND status IN ('pending','processing','requested','connecting','connected')",
                            tuple(related_list),
                        )
                        log.info(
                            "Marked #%s as deleted_by_creator (others %s soft-deleted) from groupDeleted",
                            main_id,
                            others,
                        )
                    else:
                        # leftMemberUser / deletedMemberUser - our membership was removed
                        new_status = "left"
                        new_ms = "removed" if etype == "deletedMemberUser" else "left"
                        conn.execute(
                            "UPDATE groups SET status=?, membership_status=?, last_updated=datetime('now') WHERE group_id=?",
                            (new_status, new_ms, gid),
                        )
                        # NOTE: do NOT mark the link as 'failed'.
                        # The link WORKED (the bot got in). Being removed
                        # afterwards is different from the link failing. The link stays 'connected'.
                        # Only the group changes status to left/removed.
                        log.info(
                            "Marked group #%s status=%s from event %s (link stays connected)",
                            gid,
                            new_status,
                            etype,
                        )
                    conn.commit()
                    conn.close()
                except Exception as e:
                    log.warning(
                        "Failed to mark left/deleted from event %s #%s: %s",
                        etype,
                        gid,
                        e,
                    )

        elif etype in ("leftMember", "deletedMember"):
            # Another member left or was deleted
            ci = resp.get("chatInfo", {}) or resp.get("groupInfo", {}) or {}
            gi = ci.get("groupInfo", ci) if isinstance(ci, dict) else {}
            gid = gi.get("groupId") or resp.get("groupId")
            if etype == "deletedMember":
                member = resp.get("deletedMember", {}) or {}
            else:
                member = resp.get("member", resp.get("groupMember", {})) or {}
            if not isinstance(member, dict):
                member = {}
            member_id = member.get("memberId") or member.get("groupMemberId")
            m_profile = member.get("memberProfile", member.get("profile", {}))
            m_name = m_profile.get("displayName", "")
            full = m_profile.get("fullName", "")
            bio = m_profile.get("description", "") or m_profile.get("shortDescr", "")
            if gid and member_id:
                try:
                    upsert_member_presence(gid, member_id, m_name, full, bio, "left")
                    log.info("Member left group #%s", gid)
                except Exception as e:
                    log.warning(
                        "Failed to upsert member leave for group #%s: %s",
                        gid,
                        type(e).__name__,
                    )
            # Update member/subscriber count
            if gid:
                try:
                    _update_group_member_count_from_gi(gi, gid)
                except Exception:
                    pass

        elif etype == "memberAcceptedByOther":
            gi = resp.get("groupInfo", {}) or {}
            gid = gi.get("groupId") if isinstance(gi, dict) else None
            if gid:
                membership = gi.get("membership", {}) or {}
                member = resp.get("member", {}) or {}
                ms = membership.get("memberStatus", "") or membership.get("status", "")
                same_member = False
                try:
                    same_member = str(member.get("memberId") or "") == str(
                        membership.get("memberId") or ""
                    ) and bool(member.get("memberId"))
                except AttributeError:
                    same_member = False
                if (
                    same_member
                    and ms
                    and ms not in ("pending_review", "pending_approval")
                ):
                    try:
                        conn = _connect()
                        conn.execute(
                            "UPDATE groups SET status='joined', membership_status=?, last_updated=datetime('now') WHERE group_id=?",
                            (ms, gid),
                        )
                        row = conn.execute(
                            "SELECT link FROM groups WHERE group_id=?", (gid,)
                        ).fetchone()
                        if row and row["link"]:
                            conn.execute(
                                "UPDATE submitted_links SET status='connected', last_error='' WHERE link=?",
                                (row["link"],),
                            )
                        conn.commit()
                        conn.close()
                        log.info(
                            "Updated group #%s status to joined/connected via memberAcceptedByOther",
                            gid,
                        )
                    except Exception as db_err:
                        log.error(
                            "Failed to update group status on memberAcceptedByOther: %s",
                            db_err,
                        )

        elif etype == "memberBlockedForAll":
            gi = resp.get("groupInfo", {}) or {}
            gid = gi.get("groupId") if isinstance(gi, dict) else None
            membership = (
                (gi.get("membership", {}) or {}) if isinstance(gi, dict) else {}
            )
            member = resp.get("member", {}) or {}
            blocked = resp.get("blocked") is True
            same_member = (
                blocked
                and isinstance(member, dict)
                and bool(member.get("memberId"))
                and str(member.get("memberId")) == str(membership.get("memberId"))
            )
            if gid and same_member:
                try:
                    conn = _connect()
                    try:
                        conn.execute(
                            "UPDATE groups SET status='left', membership_status='blocked', last_updated=datetime('now') WHERE group_id=?",
                            (gid,),
                        )
                        row = conn.execute(
                            "SELECT link FROM groups WHERE group_id=?", (gid,)
                        ).fetchone()
                        if row and row["link"]:
                            conn.execute(
                                "UPDATE submitted_links SET status='failed', last_error='BLOCKED blockInfo: member_blocked_for_all' WHERE link=?",
                                (row["link"],),
                            )
                        conn.commit()
                    finally:
                        conn.close()
                    log.info(
                        "Bot blocked from group #%s. Marked status as left/blocked.",
                        gid,
                    )
                except Exception as e:
                    log.error(
                        "Failed to handle memberBlockedForAll for group #%s: %s", gid, e
                    )

        elif etype == "memberRole":
            # NOTE: memberRole = the bot's ROLE CHANGE event.
            # GroupMemberRole values (source Haskell Types/Shared.hs:19-31):
            #   owner, admin, moderator, member, author, observer, relay
            # There is no "rejected" in GroupMemberRole — that is a GroupMemberStatus.
            # The event is emitted when an admin changes the bot's role in the group
            # (e.g. member -> moderator, member -> admin, admin -> moderator).
            # Without this handler, member_role in the DB stays stale and the webui
            # shows a stale role.
            gi = resp.get("groupInfo", {}) or {}
            gid = gi.get("groupId") if isinstance(gi, dict) else None
            member = resp.get("member", resp.get("groupMember", {})) or {}
            if not isinstance(member, dict):
                member = {}
            from_role = resp.get("fromRole", "")
            to_role = str(
                resp.get("toRole", "")
                or member.get("memberRole", "")
                or member.get("role", "")
            )
            valid_roles = {
                "owner",
                "admin",
                "moderator",
                "member",
                "author",
                "observer",
                "relay",
            }
            if gid and to_role in valid_roles:
                # Verify the target is the bot itself. Never update the bot's
                # stored role when membership identity is unknown: a role change
                # for another member must not grant crawlerbot admin permission.
                bot_member_id = ""
                try:
                    conn = _connect()
                    try:
                        bot_row = conn.execute(
                            "SELECT my_member_id FROM groups WHERE group_id=?", (gid,)
                        ).fetchone()
                    finally:
                        conn.close()
                    bot_member_id = str(
                        (bot_row["my_member_id"] if bot_row else "") or ""
                    )
                except Exception:
                    bot_member_id = ""
                event_gm_id = str(member.get("groupMemberId") or "")
                event_mem_id = str(member.get("memberId") or "")
                is_bot_target = bool(bot_member_id) and (
                    (event_gm_id and event_gm_id == bot_member_id)
                    or (event_mem_id and event_mem_id == bot_member_id)
                )
                if is_bot_target:
                    try:
                        conn = _connect()
                        try:
                            conn.execute(
                                "UPDATE groups SET member_role=?, last_updated=datetime('now') WHERE group_id=?",
                                (to_role, gid),
                            )
                            conn.commit()
                        finally:
                            conn.close()
                        _mr_ctype = _group_community_type_arg(gi)
                        if _mr_ctype:
                            try:
                                conn_t = _connect()
                                try:
                                    _old_t = conn_t.execute(
                                        "SELECT COALESCE(community_type,'unknown') AS community_type FROM groups WHERE group_id=?",
                                        (gid,),
                                    ).fetchone()
                                    _old_ctype = community.normalize_community_type(
                                        _old_t["community_type"] if _old_t else ""
                                    )
                                    if _old_ctype != _mr_ctype:
                                        conn_t.execute(
                                            "UPDATE groups SET community_type=?, is_channel=?, last_updated=datetime('now') WHERE group_id=?",
                                            (
                                                _mr_ctype,
                                                1 if _mr_ctype == community.COMMUNITY_CHANNEL else 0,
                                                gid,
                                            ),
                                        )
                                        managed_links.reconcile_group_community_type(
                                            conn_t, gid, _old_ctype, _mr_ctype
                                        )
                                        conn_t.commit()
                                finally:
                                    conn_t.close()
                            except Exception as _mr_err:
                                log.debug(
                                    "memberRole community type reconcile skipped: %s",
                                    type(_mr_err).__name__,
                                )
                        log.info(
                            "memberRole: group #%s bot role updated %s -> %s",
                            gid,
                            from_role,
                            to_role,
                        )
                    except Exception as e:
                        log.warning(
                            "Failed to update member_role for group #%s: %s", gid, e
                        )
                else:
                    log.debug(
                        "memberRole: ignoring event for non-bot member in group #%s",
                        gid,
                    )

        elif etype == "receivedContactRequest":
            req = resp.get("contactRequest", {})
            req_id = req.get("contactRequestId", req.get("contactReqId"))
            contact_name = req.get("localDisplayName", "")
            log.info(
                "Contact request received: id=%s name_len=%d",
                req_id,
                len(str(contact_name or "")),
            )
            if req_id:
                try:
                    req_id_int = int(req_id)
                except (TypeError, ValueError):
                    req_id_int = 0
                if req_id_int > 0:
                    cid = await send_cmd(self.ws, f"/_accept {req_id_int}")
                    accept_resp = await self._wait_response(cid, timeout=10)
                    log.info(
                        "Accept response type=%s",
                        accept_resp.get("type")
                        if isinstance(accept_resp, dict)
                        else (
                            "timeout"
                            if accept_resp is None
                            else type(accept_resp).__name__
                        ),
                    )

        elif etype == "contactConnected":
            contact = resp.get("contact", {}) or {}
            if not isinstance(contact, dict):
                contact = {}
            cid = contact.get("contactId")
            profile = contact.get("profile", contact.get("localProfile", {})) or {}
            if not isinstance(profile, dict):
                profile = {}
            name = profile.get("displayName", contact.get("localDisplayName", "user"))
            full = profile.get("fullName", "")
            bio = profile.get("description") or profile.get("shortDescr", "")
            image_raw = profile.get("image", "")
            image_file = (
                save_contact_avatar(cid, image_raw) if (image_raw and cid) else ""
            )
            if cid:
                upsert_contact(cid, name, full, "", bio, image_file)
                if get_scrape_contact(cid) or is_scrape_like_profile(name, full, bio):
                    register_scrape_contact(
                        cid, name, 10, "auto-detected crawler/directory contact"
                    )
                    log.info(
                        "Contact #%s registered as scrape-only; welcome suppressed",
                        cid,
                    )
                    return

                group_count = 0
                try:
                    conn_count = _connect()
                    group_count = conn_count.execute(
                        "SELECT COUNT(*) FROM groups WHERE status NOT IN ('deleted','deleted_by_creator') AND duplicate_of_group_id IS NULL AND COALESCE(hidden,0)=0"
                    ).fetchone()[0]
                    conn_count.close()
                except Exception as count_err:
                    log.error("Failed to query group count: %s", count_err)

                _welcome_lang = _user_locale(cid)
                await send_message(
                    self.ws,
                    f"@{cid}",
                    i18n.t(
                        _welcome_lang,
                        "bot.welcome",
                        name=name,
                        group_count=group_count,
                    ),
                )

        elif etype == "contactUpdated":
            contact = resp.get("toContact", {}) or {}
            if not isinstance(contact, dict):
                contact = {}
            cid = contact.get("contactId")
            profile = contact.get("profile", contact.get("localProfile", {})) or {}
            if not isinstance(profile, dict):
                profile = {}
            name = profile.get("displayName", contact.get("localDisplayName", "user"))
            full = profile.get("fullName", "")
            bio = profile.get("description") or profile.get("shortDescr", "")
            image_raw = profile.get("image", "")
            image_file = (
                save_contact_avatar(cid, image_raw) if (image_raw and cid) else ""
            )
            if cid:
                upsert_contact(cid, name, full, "", bio, image_file)

        elif etype == "contactDeletedByContact":
            # Remote contact deleted us (with notification)
            contact = resp.get("contact", {})
            cid = contact.get("contactId")
            log.info("Contact %s deleted us (contactDeletedByContact event)", cid)
            if cid:
                try:
                    conn = _connect()
                    try:
                        conn.execute(
                            "UPDATE contacts SET closed_at=datetime('now') WHERE contact_id=?",
                            (cid,),
                        )
                        conn.commit()
                    finally:
                        conn.close()
                    log.info("Marked contact %s as closed in DB", cid)
                except Exception as e:
                    log.warning("Failed to mark contact %s as closed: %s", cid, e)

        elif etype == "newChatItems":
            for item in resp.get("chatItems", []):
                if self.role == "frontend" and self._schedule_direct_item(item):
                    continue
                await self._process_chat_item(item)

        elif etype in ("chatItemUpdated", "sent", "itemSent"):
            # Handles edited messages, file downloads, or SENT confirmations
            if not (self.role == "frontend" and self._schedule_direct_item(resp)):
                await self._process_chat_item(resp)

        elif etype == "rcvFileAccepted":
            # File accepted for download, nothing to do yet
            pass

        elif etype == "rcvFileComplete":
            # File download finished - copy to media folder (bounded, manual I/O)
            try:
                file_info = resp.get("chatItem", resp)
                if not isinstance(file_info, dict):
                    file_info = {}
                ci = file_info.get("chatItem", file_info)
                if not isinstance(ci, dict):
                    ci = {}
                chat_info = file_info.get("chatInfo") or resp.get("chatInfo") or {}
                if not isinstance(chat_info, dict):
                    chat_info = {}
                content = ci.get("content", {}) or {}
                mc = content.get("msgContent", {}) if isinstance(content, dict) else {}
                if not isinstance(mc, dict):
                    mc = {}
                file_data = ci.get("file") or mc.get("file") or {}
                if not isinstance(file_data, dict):
                    file_data = {}
                file_source = file_data.get("fileSource") or {}
                if not isinstance(file_source, dict):
                    file_source = {}
                file_path = str(
                    file_data.get("filePath") or file_source.get("filePath") or ""
                )
                file_name = str(file_data.get("fileName") or "")

                if file_path:
                    sim_root = Path("/app/simplex-data").resolve()
                    base_name = os.path.basename(file_path)
                    candidate_paths = [
                        sim_root / "files" / base_name,
                        sim_root / base_name,
                    ]
                    # Also accept an explicit path already inside the mounted
                    # read-only SimpleX files root.
                    try:
                        explicit = Path(file_path)
                        if explicit.is_absolute():
                            candidate_paths.insert(0, explicit)
                    except (OSError, ValueError):
                        pass
                    src_path = None
                    for cand in candidate_paths:
                        try:
                            resolved = cand.resolve()
                            if not resolved.is_relative_to(sim_root):
                                continue
                            if resolved.is_file() and not resolved.is_symlink():
                                src_path = resolved
                                break
                        except OSError:
                            continue

                    if src_path is not None:
                        try:
                            if src_path.stat().st_size > MAX_INCOMING_FILE_BYTES:
                                log.warning("rcvFileComplete: rejecting oversized file")
                                return
                        except OSError:
                            return
                        basename = os.path.basename(str(file_name or base_name))
                        basename = re.sub(r"[^A-Za-z0-9._ -]", "_", basename).strip(
                            " ."
                        )[:120]
                        if not basename or basename in (".", ".."):
                            basename = (
                                "file_"
                                + hashlib.sha256(str(file_path).encode()).hexdigest()[
                                    :12
                                ]
                            )
                        host_dir = Path("/app/data/media-host")
                        host_dir.mkdir(parents=True, exist_ok=True)
                        dst_path = host_dir / basename
                        if dst_path.exists() or dst_path.is_symlink():
                            stem, dot, ext = basename.rpartition(".")
                            for _attempt in range(5):
                                suffix = hashlib.sha256(
                                    f"{file_path}:{os.urandom(4).hex()}".encode()
                                ).hexdigest()[:8]
                                candidate = host_dir / (
                                    f"{stem}-{suffix}{dot}{ext}"
                                    if dot
                                    else f"{basename}-{suffix}"
                                )
                                if (
                                    not candidate.exists()
                                    and not candidate.is_symlink()
                                ):
                                    dst_path = candidate
                                    break
                        created_dst = False
                        try:
                            with src_path.open("rb") as src_fh:
                                fd = os.open(
                                    dst_path,
                                    os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                                    0o600,
                                )
                                created_dst = True
                                try:
                                    with os.fdopen(fd, "wb") as dst_fh:
                                        fd = -1
                                        copied = 0
                                        while True:
                                            buf = src_fh.read(1024 * 1024)
                                            if not buf:
                                                break
                                            copied += len(buf)
                                            if copied > MAX_INCOMING_FILE_BYTES:
                                                raise ValueError(
                                                    "incoming file grew past limit"
                                                )
                                            dst_fh.write(buf)
                                finally:
                                    if fd != -1:
                                        try:
                                            os.close(fd)
                                        except OSError:
                                            pass
                        except Exception:
                            if created_dst:
                                try:
                                    os.unlink(dst_path)
                                except OSError:
                                    pass
                            raise
                        dst = str(dst_path)
                        log.info("Media saved to host Documents: %s", basename)

                        chat_item_id = ci.get(
                            "chatItemId",
                            ci.get("id", (ci.get("meta") or {}).get("itemId")),
                        )
                        ci_type = chat_info.get("type", "")
                        ci_contact_id = None
                        ci_group_id = None
                        if ci_type == "direct":
                            ci_contact_id = (chat_info.get("contact") or {}).get(
                                "contactId"
                            )
                        elif ci_type == "group":
                            ci_group_id = (chat_info.get("groupInfo") or {}).get(
                                "groupId"
                            )
                        if chat_item_id is not None and (
                            ci_contact_id is not None or ci_group_id is not None
                        ):
                            conn = _connect()
                            try:
                                if ci_contact_id is not None:
                                    conn.execute(
                                        "UPDATE messages SET file_path=?"
                                        " WHERE chat_item_id=? AND contact_id=?",
                                        (dst, str(chat_item_id), ci_contact_id),
                                    )
                                    row = conn.execute(
                                        "SELECT group_id, contact_id FROM messages "
                                        "WHERE chat_item_id=? AND contact_id=?",
                                        (str(chat_item_id), ci_contact_id),
                                    ).fetchone()
                                else:
                                    conn.execute(
                                        "UPDATE messages SET file_path=?"
                                        " WHERE chat_item_id=? AND group_id=?",
                                        (dst, str(chat_item_id), ci_group_id),
                                    )
                                    row = conn.execute(
                                        "SELECT group_id, contact_id FROM messages "
                                        "WHERE chat_item_id=? AND group_id=?",
                                        (str(chat_item_id), ci_group_id),
                                    ).fetchone()
                                conn.commit()
                            finally:
                                conn.close()

                            # Delete the internal SimpleX copy through the
                            # official API (pinned CLI: /_delete item ... internal).
                            if row:
                                ref = (
                                    f"#{int(row['group_id'])}"
                                    if row["group_id"]
                                    else f"@{int(row['contact_id'])}"
                                )
                                try:
                                    _del_cmd = build_delete_item_command(
                                        ref, chat_item_id
                                    )
                                    self._spawn_cli_task(_del_cmd, timeout=12)
                                except ValueError:
                                    log.warning(
                                        "rcvFileComplete: invalid delete command arguments"
                                    )
                                log.info(
                                    "Scheduled internal deletion of media chat item %s to save space",
                                    chat_item_id,
                                )
                    else:
                        log.warning(
                            "rcvFileComplete: file not found under SimpleX files root"
                        )
            except Exception as e:
                log.error("File save error: %s", type(e).__name__)

        elif etype == "rcvFileDescrReady":
            # Scraper: never auto-accept files (per instructions — no media downloads)
            if self.role == "scraper":
                log.info(
                    "rcvFileDescrReady: ignoring file transfer (auto-download disabled for scraper)"
                )
            else:
                # Frontend (DMs): auto-accept files from users so they can be downloaded
                try:
                    file_info = resp.get("chatItem", resp)
                    ci = file_info.get("chatItem", file_info)
                    content = ci.get("content", {})
                    mc = content.get("msgContent", {})
                    file_data = ci.get("file", mc.get("file", {}))
                    file_id = file_data.get("fileId")
                    file_size = file_data.get("fileSize") or file_data.get("size") or 0
                    try:
                        file_size = int(file_size)
                    except (TypeError, ValueError):
                        file_size = 0
                    if file_id and file_size > MAX_INCOMING_FILE_BYTES:
                        log.warning(
                            "rcvFileDescrReady: rejecting oversized incoming file (%d bytes)",
                            file_size,
                        )
                        return
                    if file_id:
                        log.info(
                            "rcvFileDescrReady: auto-accepting file transfer: fileId=%s size=%d",
                            file_id,
                            file_size,
                        )
                        await send_cmd(
                            self.ws, f"/freceive {file_id}", hold_until_wait=False
                        )
                    else:
                        log.warning("rcvFileDescrReady: no fileId found in payload")
                except Exception as e:
                    log.error("rcvFileDescrReady auto-accept error: %s", e)

        elif etype == "chatItemDeleted":
            # Message was deleted; we already processed it on arrival
            pass

        elif etype == "receivedGroupInvitation":
            if self.role == "scraper":
                gi = resp.get("groupInfo", {}) or {}
                if not isinstance(gi, dict):
                    gi = {}
                gid = gi.get("groupId")
                if gid:
                    try:
                        gid_int = int(gid)
                    except (TypeError, ValueError):
                        gid_int = 0
                    if not gid_int:
                        log.warning("Ignoring group invitation with invalid group id")
                        return
                    log.info("Joining group invitation: %s", gid_int)
                    # Pinned SimpleX CLI syntax: /_join #<groupId> (no incognito flag;
                    # the bot's membership profile is configured via /_profile).
                    cid = await send_cmd(self.ws, build_join_group_command(gid_int))
                    join_resp = await self._wait_response(cid, timeout=15)
                    if not join_resp or join_resp.get("type") in (
                        "chatCmdError",
                        "chatError",
                    ):
                        log.warning(
                            "/_join failed for group %s; not retrying with legacy syntax",
                            gid_int,
                        )
            else:
                log.info("Frontend role: Ignoring group invitation")

        elif etype == "userJoinedGroup":
            gi = resp.get("groupInfo", {}) or {}
            if not isinstance(gi, dict):
                gi = {}
            try:
                gid = int(gi.get("groupId"))
            except (TypeError, ValueError):
                gid = 0
            profile = gi.get("groupProfile", {}) or {}
            if not isinstance(profile, dict):
                profile = {}
            membership = gi.get("membership", {}) or {}
            if not isinstance(membership, dict):
                membership = {}
            if gid:
                _ctype_join = _group_community_type_arg(gi)
                member_count, _mc_known_join = _group_member_count(
                    gi,
                    _ctype_join
                    or community.normalize_community_type(
                        (profile.get("publicGroup") or {}).get("groupType")
                        if isinstance(profile.get("publicGroup"), dict)
                        else ""
                    ),
                )
                link = gi.get("viaGroupLinkUri") or ""

                # Check if group already exists
                conn = _connect()
                try:
                    exists = conn.execute(
                        "SELECT link FROM groups WHERE group_id=?", (gid,)
                    ).fetchone()
                finally:
                    conn.close()

                # Mapping join -> invite STRING (see _resolve_submitted_link_for_join).
                _existing_link = (
                    exists["link"] if exists and exists["link"] else ""
                ) or ""
                _resolved = ""
                _via = (link or "").strip()
                if _via and getattr(self, "_inflight_long_to_link", None):
                    _resolved = self._inflight_long_to_link.pop(_via, None) or ""
                    if not _resolved:
                        _resolved = (
                            self._inflight_long_to_link.pop(
                                _via.split("&data=")[0], None
                            )
                            or ""
                        )
                    if _resolved:
                        log.info(
                            "userJoinedGroup #%s: link from via long exact map", gid
                        )
                _via_link_raw = gi.get("viaGroupLinkUri") or ""
                _via_glid = (
                    _extract_group_link_id(_via_link_raw) if _via_link_raw else ""
                )
                if not _resolved and _via_glid:
                    _conn_lk = _connect()
                    try:
                        _short_row = _conn_lk.execute(
                            "SELECT link FROM submitted_links WHERE group_link_id=? AND (link LIKE '%/g#%' OR link LIKE '%/c#%') ORDER BY id DESC LIMIT 1",
                            (_via_glid,),
                        ).fetchone()
                    finally:
                        _conn_lk.close()
                    if _short_row and _short_row["link"]:
                        _resolved = _short_row["link"]
                        log.info(
                            "userJoinedGroup #%s: link resolved from group_link_id=%s",
                            gid,
                            _via_glid[:20],
                        )
                if not _resolved:
                    _resolved = _resolve_submitted_link_for_join(
                        via_link=link,
                        existing_group_link=_existing_link,
                    )
                if _resolved:
                    link = _resolved
                elif _is_long_contact_link(link) and (
                    _is_short_group_link(_existing_link) or not _existing_link
                ):
                    link = ""

                public_group_id = (
                    (
                        (gi.get("groupKeys", {}) or {}).get("publicGroupId")
                        or profile.get("publicGroupId")
                        or ""
                    )
                    if isinstance(gi.get("groupKeys", {}), dict)
                    else (profile.get("publicGroupId") or "")
                )
                _grp_img = (
                    save_group_avatar(gid, profile.get("image", ""))
                    if profile.get("image")
                    else ""
                )
                member_status = membership.get("memberStatus", "") or membership.get(
                    "status", ""
                )
                upsert_group(
                    gid,
                    profile.get("displayName", "?"),
                    profile.get("fullName", ""),
                    profile.get("description", ""),
                    link,
                    member_count,
                    profile.get("shortDescr", ""),
                    member_status,
                    public_group_id,
                    _grp_img,
                    membership.get("memberRole", ""),
                    _ctype_join,
                    _mc_known_join,
                )
                _mp = membership.get("memberProfile") or {}
                if not isinstance(_mp, dict):
                    _mp = {}
                _bot_inc_name = _mp.get("displayName") or ""
                if not _bot_inc_name:
                    _bot_inc_name = membership.get("localDisplayName") or ""
                if _bot_inc_name:
                    try:
                        _conn_bn = _connect()
                        try:
                            _conn_bn.execute(
                                "UPDATE groups SET bot_display_name=? WHERE group_id=?",
                                (_bot_inc_name, gid),
                            )
                            _conn_bn.commit()
                        finally:
                            _conn_bn.close()
                    except Exception as _e:
                        log.warning(
                            "Failed to save bot_display_name for group %s: %s", gid, _e
                        )
                if link:
                    mark_link_joined(link, gid, "connected")
                else:
                    if _via_glid:
                        _conn_recover = _connect()
                        try:
                            _short_row = _conn_recover.execute(
                                "SELECT link FROM submitted_links WHERE group_link_id=? AND (link LIKE '%/g#%' OR link LIKE '%/c#%') ORDER BY id DESC LIMIT 1",
                                (_via_glid,),
                            ).fetchone()
                        finally:
                            _conn_recover.close()
                        if _short_row and _short_row["link"]:
                            link = _short_row["link"]
                            log.info(
                                "userJoinedGroup: recovered short link for #%s via group_link_id sha256=%s",
                                gid,
                                hashlib.sha256(link.encode()).hexdigest()[:10],
                            )
                            mark_link_joined(link, gid, "connected")

                # Determine duplicate status from the DB regardless of whether
                # a short link could be resolved for this join event.
                conn_dedup = _connect()
                try:
                    dedup_row = conn_dedup.execute(
                        "SELECT duplicate_of_group_id, status FROM groups WHERE group_id=?",
                        (gid,),
                    ).fetchone()
                    is_duplicate = False
                    canonical_gid = gid
                    if dedup_row and dedup_row["duplicate_of_group_id"]:
                        try:
                            _canon_id = int(dedup_row["duplicate_of_group_id"])
                        except (TypeError, ValueError):
                            _canon_id = 0
                        _canon_row = (
                            conn_dedup.execute(
                                "SELECT status FROM groups WHERE group_id=?",
                                (_canon_id,),
                            ).fetchone()
                            if _canon_id
                            else None
                        )
                        if _canon_row and _canon_row["status"] in (
                            "left",
                            "leaving",
                            "deleted",
                            "deleted_by_creator",
                        ):
                            log.info(
                                "userJoinedGroup: #%s was duplicate of inactive #%s (%s) - promoting #%s as new canonical",
                                gid,
                                _canon_id,
                                _canon_row["status"],
                                gid,
                            )
                            _promote_canonical(conn_dedup, gid, _canon_id)
                            conn_dedup.execute(
                                "UPDATE group_alias_links SET canonical_group_id=? WHERE canonical_group_id=?",
                                (gid, _canon_id),
                            )
                        elif _canon_row:
                            is_duplicate = True
                            canonical_gid = _canon_id
                    conn_dedup.commit()
                finally:
                    conn_dedup.close()

                # Cancel sibling submitted links for the same invite so the
                # worker stops issuing /connect for duplicates.
                _siblings_glid = _extract_group_link_id(link) or _via_glid or ""
                if _siblings_glid:
                    try:
                        conn_cancel = _connect()
                        try:
                            cancelled = conn_cancel.execute(
                                "UPDATE submitted_links SET status='connected', "
                                "last_error='cancelled_by_sibling_success' "
                                "WHERE group_link_id=? AND status IN ('pending','processing','requested','connecting','paused_sibling_in_flight')",
                                (_siblings_glid,),
                            ).rowcount
                            conn_cancel.commit()
                        finally:
                            conn_cancel.close()
                        if cancelled:
                            log.info(
                                "Cancelled %d sibling link(s) for glid=%s after successful join of group #%s",
                                cancelled,
                                _siblings_glid,
                                gid,
                            )
                    except Exception as _cancel_err:
                        log.warning(
                            "Failed to cancel sibling links for gid=%s: %s",
                            gid,
                            _cancel_err,
                        )

                if is_duplicate:
                    log.info(
                        "Group #%s is duplicate of #%s - auto-leave; attach submitted link to canonical",
                        gid,
                        canonical_gid,
                    )
                    if link:
                        try:
                            mark_link_joined(link, int(canonical_gid), "connected")
                        except Exception as _ml:
                            log.warning("mark_link_joined on canonical failed: %s", _ml)
                    conn_lv = _connect()
                    try:
                        conn_lv.execute(
                            "INSERT INTO commands (command, status) SELECT ?, 'pending' "
                            "WHERE NOT EXISTS (SELECT 1 FROM commands WHERE command=? "
                            "AND status IN ('pending','in_progress'))",
                            (f"/_leave #{gid}", f"/_leave #{gid}"),
                        )
                        conn_lv.execute(
                            "UPDATE groups SET status='leaving', last_updated=datetime('now') WHERE group_id=? AND duplicate_of_group_id IS NOT NULL",
                            (gid,),
                        )
                        if link:
                            conn_lv.execute(
                                "INSERT INTO group_alias_links (canonical_group_id, group_id, link) VALUES (?,?,?) "
                                "ON CONFLICT(link) DO UPDATE SET canonical_group_id=excluded.canonical_group_id, group_id=excluded.group_id",
                                (int(canonical_gid), int(canonical_gid), link),
                            )
                            glid_link = _extract_group_link_id(link)
                            if glid_link:
                                conn_lv.execute(
                                    "UPDATE submitted_links SET status='connected', group_id=? "
                                    "WHERE link=? OR group_link_id=?",
                                    (
                                        int(canonical_gid),
                                        link,
                                        glid_link,
                                    ),
                                )
                            else:
                                conn_lv.execute(
                                    "UPDATE submitted_links SET status='connected', group_id=? WHERE link=?",
                                    (int(canonical_gid), link),
                                )
                        conn_lv.commit()
                    finally:
                        conn_lv.close()
                    log.info(
                        "userJoinedGroup: #%s is duplicate, /_leave queued; link kept on #%s",
                        gid,
                        canonical_gid,
                    )

                # Safety: if this group was intentionally deleted, immediately re-leave it.
                conn2 = _connect()
                try:
                    status_row = conn2.execute(
                        "SELECT status FROM groups WHERE group_id=?", (gid,)
                    ).fetchone()
                finally:
                    conn2.close()
                if (
                    status_row
                    and status_row["status"] in ("deleted", "leaving")
                    and not is_duplicate
                ):
                    log.warning(
                        "Auto-leaving deleted group #%s (%s)",
                        gid,
                        profile.get("displayName", "?"),
                    )
                    conn3 = _connect()
                    try:
                        conn3.execute(
                            "INSERT INTO commands (command, status) SELECT ?, 'pending' "
                            "WHERE NOT EXISTS (SELECT 1 FROM commands WHERE command=? "
                            "AND status IN ('pending','in_progress'))",
                            (f"/_leave #{gid}", f"/_leave #{gid}"),
                        )
                        conn3.commit()
                    finally:
                        conn3.close()
                else:
                    ms_join = member_status
                    if ms_join in ("pending_review", "pending_approval"):
                        record_group_review_state(
                            gid, ms_join, member_count, "userJoinedGroup"
                        )
                        _my_gm = membership.get("groupMemberId")
                        store_my_member_id(gid, _my_gm)
                        await self._send_review_intro(gid, _my_gm)
                    profile_text = f"{profile.get('description', '')} {profile.get('shortDescr', '')}"
                    for l in extract_simplex_links(profile_text):
                        save_submitted_link(l, f"desc_scan:{gid}")
                        try:
                            _c_alias = _connect()
                            try:
                                _remember_invite_link_for_group(_c_alias, int(gid), l)
                                _c_alias.commit()
                            finally:
                                _c_alias.close()
                        except Exception:
                            pass

            log.info("Joined group event processed (#%s)", gid if gid else "?")

        elif etype == "groupUpdated":
            gi = resp.get("toGroup", {}) or {}
            if not isinstance(gi, dict):
                gi = {}
            try:
                gid = int(gi.get("groupId"))
            except (TypeError, ValueError):
                gid = 0
            profile = gi.get("groupProfile", {}) or {}
            if not isinstance(profile, dict):
                profile = {}
            # Also extract bot_display_name from groupUpdated membership if present
            _membership_upd = gi.get("membership", {}) or {}
            if not isinstance(_membership_upd, dict):
                _membership_upd = {}
            _mp_upd = _membership_upd.get("memberProfile") or {}
            if not isinstance(_mp_upd, dict):
                _mp_upd = {}
            _bot_inc_upd = _mp_upd.get("displayName") or ""
            if not _bot_inc_upd:
                _bot_inc_upd = _membership_upd.get("localDisplayName") or ""
            if _bot_inc_upd and gid:
                try:
                    _conn_bnu = _connect()
                    _conn_bnu.execute(
                        "UPDATE groups SET bot_display_name=? WHERE group_id=?",
                        (_bot_inc_upd, gid),
                    )
                    _conn_bnu.commit()
                    _conn_bnu.close()
                except Exception:
                    pass
            if gid:
                _ctype_upd = _group_community_type_arg(gi)
                member_count, _mc_known_upd = _group_member_count(
                    gi,
                    _ctype_upd
                    or community.normalize_community_type(
                        (profile.get("publicGroup") or {}).get("groupType")
                        if isinstance(profile.get("publicGroup"), dict)
                        else ""
                    ),
                )
                link = gi.get("viaGroupLinkUri") or ""
                membership = _membership_upd
                _gkeys_upd = gi.get("groupKeys", {}) or {}
                _gkeys_pgid = (
                    _gkeys_upd.get("publicGroupId", "")
                    if isinstance(_gkeys_upd, dict)
                    else ""
                )
                public_group_id = (
                    (_gkeys_pgid if isinstance(_gkeys_pgid, str) else "")
                    or profile.get("publicGroupId")
                    or ""
                )
                _grp_img = (
                    save_group_avatar(gid, profile.get("image", ""))
                    if profile.get("image")
                    else ""
                )
                await asyncio.to_thread(
                    upsert_group,
                    gid,
                    profile.get("displayName", ""),
                    profile.get("fullName", ""),
                    profile.get("description", ""),
                    link,
                    member_count,
                    profile.get("shortDescr", ""),
                    membership.get("memberStatus", "") or membership.get("status", ""),
                    public_group_id,
                    _grp_img,
                    membership.get("memberRole", ""),
                    _ctype_upd,
                    _mc_known_upd,
                )
                if link:
                    mark_link_joined(link, gid, "connected")
                if (
                    membership.get("memberStatus", "") or membership.get("status", "")
                ) in ("pending_review", "pending_approval"):
                    record_group_review_state(
                        gid,
                        membership.get("memberStatus", "")
                        or membership.get("status", ""),
                        member_count,
                        "groupUpdated",
                    )
                    _my_gm = membership.get("groupMemberId")
                    store_my_member_id(gid, _my_gm)
                    await self._send_review_intro(gid, _my_gm)
                # Scan updated description & shortDescr for more links
                profile_text = (
                    f"{profile.get('description', '')} {profile.get('shortDescr', '')}"
                )
                for l in extract_simplex_links(profile_text):
                    save_submitted_link(l, f"desc_update_scan:{gid}")

        elif etype == "groupsList":
            # Process bulk group refresh from refresh_worker
            _gl_groups = resp.get("groups", [])
            if not isinstance(_gl_groups, list):
                _gl_groups = []
            for g in _gl_groups:
                if not isinstance(g, dict):
                    continue
                gi = g if "groupId" in g else g.get("groupInfo", g)
                if not isinstance(gi, dict):
                    continue
                try:
                    gid = int(gi.get("groupId"))
                except (TypeError, ValueError):
                    gid = 0
                profile = gi.get("groupProfile", {}) or {}
                if not isinstance(profile, dict):
                    profile = {}
                if gid:
                    # Update group metadata and member count
                    _ctype_gl = _group_community_type_arg(gi)
                    member_count, _mc_known_gl = _group_member_count(
                        gi,
                        _ctype_gl
                        or community.normalize_community_type(
                            (profile.get("publicGroup") or {}).get("groupType")
                            if isinstance(profile.get("publicGroup"), dict)
                            else ""
                        ),
                    )
                    membership = gi.get("membership", {}) or {}
                    if not isinstance(membership, dict):
                        membership = {}
                    _gkeys_gl = gi.get("groupKeys", {}) or {}
                    public_group_id = (
                        (
                            _gkeys_gl.get("publicGroupId", "")
                            if isinstance(_gkeys_gl, dict)
                            else ""
                        )
                        or profile.get("publicGroupId")
                        or ""
                    )
                    membership_status = membership.get(
                        "memberStatus", ""
                    ) or membership.get("status", "")
                    _grp_img = (
                        save_group_avatar(gid, profile.get("image", ""))
                        if profile.get("image")
                        else ""
                    )
                    await asyncio.to_thread(
                        upsert_group,
                        gid,
                        profile.get("displayName", ""),
                        profile.get("fullName", ""),
                        profile.get("description", ""),
                        gi.get("viaGroupLinkUri") or "",
                        member_count,
                        profile.get("shortDescr", ""),
                        membership_status,
                        public_group_id,
                        _grp_img,
                        membership.get("memberRole", ""),
                        _ctype_gl,
                        _mc_known_gl,
                    )
                    if gi.get("viaGroupLinkUri"):
                        mark_link_joined(gi.get("viaGroupLinkUri"), gid, "connected")
                    # Extract bot's incognito name from membership (backfill for existing groups)
                    _mp_gl = membership.get("memberProfile") or {}
                    _bot_inc_gl = _mp_gl.get("displayName") or ""
                    if not _bot_inc_gl:
                        _bot_inc_gl = membership.get("localDisplayName") or ""
                    if _bot_inc_gl:
                        try:
                            _conn_bgl = _connect()
                            _conn_bgl.execute(
                                "UPDATE groups SET bot_display_name=? WHERE group_id=?",
                                (_bot_inc_gl, gid),
                            )
                            _conn_bgl.commit()
                            _conn_bgl.close()
                        except Exception:
                            pass
                    if membership_status in ("pending_review", "pending_approval"):
                        record_group_review_state(
                            gid, membership_status, member_count, "groupsList"
                        )
                        _my_gm = membership.get("groupMemberId")
                        store_my_member_id(gid, _my_gm)
                        await self._send_review_intro(gid, _my_gm)
                    elif membership_status == "rejected":
                        try:
                            conn2 = _connect()
                            conn2.execute(
                                "UPDATE groups SET status='left', membership_status='rejected', last_updated=datetime('now') WHERE group_id=?",
                                (gid,),
                            )
                            _lr = conn2.execute(
                                "SELECT link FROM groups WHERE group_id=?", (gid,)
                            ).fetchone()
                            if _lr and _lr["link"]:
                                conn2.execute(
                                    "UPDATE submitted_links SET status='failed', last_error='knocker_rejected' WHERE link=? AND status IN ('pending','processing','requested','connecting','connected')",
                                    (_lr["link"],),
                                )
                            conn2.commit()
                            conn2.close()
                            log.info("Knocker rejected for group #%s (groupsList)", gid)
                        except Exception as e:
                            log.warning(
                                "Failed to update rejected group #%s: %s", gid, e
                            )
                    # Keep review/approval groups visible as pending, but do not auto-leave or mark them duplicate here.

        elif etype == "messageError":
            err = resp.get("errorMessage", "")
            if err:
                log.warning(
                    "CLI messageError: %s", redact_sensitive_text(str(err), 300)
                )

        elif etype == "joinedGroupMember":
            gi = resp.get("groupInfo", {}) or {}
            if not isinstance(gi, dict):
                gi = {}
            gid = gi.get("groupId")
            if gid:
                try:
                    _update_group_member_count_from_gi(gi, gid)
                except Exception:
                    pass
                update_group_stats(gid, "join")
            # Scan the new member's bio for links
            member = resp.get("member", {}) or {}
            if not isinstance(member, dict):
                member = {}
            m_profile = member.get("memberProfile", member.get("profile", {})) or {}
            if not isinstance(m_profile, dict):
                m_profile = {}
            bio = m_profile.get("description", "") or m_profile.get("shortDescr", "")
            m_name = m_profile.get("displayName", "")
            full = m_profile.get("fullName", "")
            member_id = member.get("memberId") or member.get("groupMemberId")
            member_status = member.get("memberStatus") or member.get("status") or ""
            image_raw = m_profile.get("image", "") or ""
            image_file, image_hash = (
                save_member_avatar(member_id, image_raw)
                if (image_raw and member_id)
                else ("", "")
            )
            upsert_member_presence(
                gid, member_id, m_name, full, bio, member_status, image_file, image_hash
            )
            # NOTE: also update the roster DB when a member
            # changes profile, so the member search finds the updated name.
            try:
                if not OSINT_ENABLED:
                    raise RuntimeError("osint disabled")
                _base_dn = _base_member_name(m_name)
                _cn_gn = _connect()
                try:
                    gname_row2 = (
                        _cn_gn.execute(
                            "SELECT name FROM groups WHERE group_id=? ORDER BY id DESC LIMIT 1",
                            (gid,),
                        ).fetchone()
                        if gid
                        else None
                    )
                finally:
                    _cn_gn.close()
                _gname = gname_row2["name"] if gname_row2 and gname_row2["name"] else ""
                oc = _osint_connect()
                try:
                    oc.execute(
                        """
                        INSERT INTO osint_members (member_id, group_id, display_group_id, group_name, group_status,
                            display_name, name_base, full_name, bio, image_file, image_hash,
                            last_seen, last_status, source)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, datetime("now"), ?, "live_update")
                        ON CONFLICT(member_id, group_id) DO UPDATE SET
                            display_name=excluded.display_name,
                            name_base=excluded.name_base,
                            full_name=CASE WHEN excluded.full_name!='' THEN excluded.full_name ELSE osint_members.full_name END,
                            bio=CASE WHEN excluded.bio!='' THEN excluded.bio ELSE osint_members.bio END,
                            last_seen=excluded.last_seen,
                            last_status=excluded.last_status
                    """,
                        (
                            str(member_id),
                            gid,
                            gid,
                            _gname,
                            "",
                            sanitize(m_name),
                            _base_dn,
                            sanitize(full),
                            sanitize(bio),
                            image_file,
                            image_hash,
                            member_status,
                        ),
                    )
                    oc.commit()
                finally:
                    oc.close()
            except Exception as _osint_err:
                log.debug("osint_roster live_update failed: %s", _osint_err)
            profile_text = f"{m_name} {full} {bio}"
            for link in extract_simplex_links(profile_text):
                if save_submitted_link(link, f"member_bio:{gid}"):
                    log.info(
                        "Found link in member bio: sha256=%s",
                        hashlib.sha256(link.encode()).hexdigest()[:10],
                    )

        elif etype == "chatItemReaction":
            if self.role == "frontend":
                try:
                    if resp.get("added", False):
                        rd = resp.get("reaction", {})
                        ci = rd.get("chatInfo", {})
                        cr = rd.get("chatReaction", {})
                        mr = cr.get("reaction", {})
                        if mr.get("type") == "emoji":
                            emoji = mr.get("emoji", "")
                            tu = chr(0x1F44D)
                            td = chr(0x1F44E)
                            if emoji in (tu, td) and ci.get("type") == "direct":
                                cid = ci.get("contact", {}).get("contactId")
                                if cid:
                                    riid = cr.get("chatItem", {}).get(
                                        "chatItemId"
                                    ) or cr.get("chatItem", {}).get("id")
                                    mt = None
                                    chat_item_data = cr.get("chatItem", {})
                                    meta = chat_item_data.get("meta", {})
                                    mt = meta.get("itemText", "")
                                    if not mt:
                                        conn_r = _connect()
                                        try:
                                            if riid:
                                                bm = conn_r.execute(
                                                    "SELECT text FROM messages WHERE contact_id=? AND sender='Bot' AND chat_item_id=? ORDER BY id DESC LIMIT 1",
                                                    (cid, str(riid)),
                                                ).fetchone()
                                                if bm:
                                                    mt = bm["text"]
                                            if not mt:
                                                bm = conn_r.execute(
                                                    "SELECT text FROM messages WHERE contact_id=? AND sender='Bot' ORDER BY id DESC LIMIT 1",
                                                    (cid,),
                                                ).fetchone()
                                                if bm:
                                                    mt = bm["text"]
                                        finally:
                                            conn_r.close()
                                    if mt:
                                        import re as _re_r

                                        gm = _re_r.search(r"\|#(\d+)\|", mt)
                                        if gm:
                                            gid_r = int(gm.group(1))
                                            vote_r = (
                                                "like" if emoji == tu else "dislike"
                                            )
                                            conn_r = _connect()
                                            try:
                                                with db_layer.transaction(conn_r):
                                                    conn_r.execute(
                                                        "INSERT INTO group_votes (group_id, contact_id, vote, chat_item_id) VALUES (?, ?, ?, ?) ON CONFLICT(group_id, contact_id) DO UPDATE SET vote=excluded.vote, chat_item_id=excluded.chat_item_id, timestamp=datetime('now')",
                                                        (
                                                            gid_r,
                                                            cid,
                                                            vote_r,
                                                            str(riid) if riid else None,
                                                        ),
                                                    )
                                                lc = conn_r.execute(
                                                    "SELECT COUNT(*) FROM group_votes WHERE group_id=? AND vote='like'",
                                                    (gid_r,),
                                                ).fetchone()[0]
                                                dc = conn_r.execute(
                                                    "SELECT COUNT(*) FROM group_votes WHERE group_id=? AND vote='dislike'",
                                                    (gid_r,),
                                                ).fetchone()[0]
                                                gr = conn_r.execute(
                                                    "SELECT name FROM groups WHERE group_id=?",
                                                    (gid_r,),
                                                ).fetchone()
                                            finally:
                                                conn_r.close()
                                            gn = gr["name"] if gr else f"#{gid_r}"
                                            _rl = _user_locale(cid)
                                            await send_message(
                                                self.ws,
                                                f"@{cid}",
                                                i18n.t(
                                                    _rl,
                                                    "bot.reaction_liked"
                                                    if vote_r == "like"
                                                    else "bot.reaction_disliked",
                                                    group=gn,
                                                    likes=lc,
                                                    dislikes=dc,
                                                ),
                                            )
                                            log.info(
                                                "Reaction: contact=%s %s group_id=%d name=%s likes=%d dislikes=%d",
                                                cid,
                                                vote_r,
                                                gid_r,
                                                gn,
                                                lc,
                                                dc,
                                            )
                except Exception as e:
                    log.warning("chatItemReaction handler error: %s", e)

        elif etype in ("groupMemberUpdated", "connectedToGroupMember"):
            # Member profile loaded/updated - scan for links
            member = resp.get(
                "toMember", resp.get("member", resp.get("groupMember", {}))
            )
            m_profile = member.get("memberProfile", member.get("profile", {}))
            bio = m_profile.get("description", "") or m_profile.get("shortDescr", "")
            m_name = m_profile.get("displayName", "")
            full = m_profile.get("fullName", "")
            profile_text = f"{m_name} {full} {bio}"
            gi = resp.get("groupInfo", {})
            gid = gi.get("groupId") or resp.get("groupId")
            member_id = member.get("memberId") or member.get("groupMemberId")
            member_status = member.get("memberStatus") or member.get("status") or ""
            image_raw = m_profile.get("image", "") or ""
            image_file, image_hash = (
                save_member_avatar(member_id, image_raw)
                if (image_raw and member_id)
                else ("", "")
            )
            upsert_member_presence(
                gid, member_id, m_name, full, bio, member_status, image_file, image_hash
            )
            # Update member/subscriber count from groupSummary when present
            if gid:
                try:
                    _update_group_member_count_from_gi(gi, gid)
                except Exception:
                    pass
            for link in extract_simplex_links(profile_text):
                if save_submitted_link(link, f"member_update:{gid}"):
                    log.info(
                        "Found link in member bio (%s): sha256=%s",
                        etype,
                        hashlib.sha256(link.encode()).hexdigest()[:10],
                    )

    async def _process_chat_item(self, item_wrapper: dict, skip_log: bool = False):
        """Process one chat item, updating state and dispatching user actions.

        Enforces direct/group role boundaries, refreshes group profiles, detects
        captcha images, dedups by scoped local item id, logs messages (unless
        skip_log is set by recovery replays), extracts links from text/bios, and
        for direct messages runs maintenance, rate limiting, command dispatch,
        and search or link submission.
        """
        if not isinstance(item_wrapper, dict):
            return
        chat_info = item_wrapper.get("chatInfo", {}) or {}
        if not isinstance(chat_info, dict):
            chat_info = {}
        chat_type = chat_info.get("type", "")

        # Scraper role must only process group items (never direct messages)
        if self.role == "scraper" and chat_type == "direct":
            return
        # Frontend role must only process direct messages (never group messages)
        if self.role == "frontend" and chat_type == "group":
            return

        # NOTE: update the groupProfile from newChatItems.
        # SimpleX delivers group changes (name, shortDescr, description)
        # BOTH via groupUpdated events AND via newChatItems (in the field
        # chatInfo.groupInfo.groupProfile). If we do not update here, changes
        # to shortDescr are lost when they arrive only via newChatItems.
        if chat_type in ("group", "memberSupport"):
            _gi = chat_info.get("groupInfo", {}) or {}
            if not isinstance(_gi, dict):
                _gi = {}
            try:
                _gid = int(_gi.get("groupId"))
            except (TypeError, ValueError):
                _gid = 0
            _profile = _gi.get("groupProfile", {}) or {}
            if not isinstance(_profile, dict):
                _profile = {}
            if (
                _gid
                and _profile
                and (
                    _profile.get("displayName")
                    or _profile.get("shortDescr")
                    or _profile.get("description")
                )
            ):
                _conn_upd = None
                try:
                    _conn_upd = _connect()
                    # Update only if the data differs from what is in the DB
                    _existing = _conn_upd.execute(
                        "SELECT name, short_descr, description, full_name FROM groups WHERE group_id=?",
                        (_gid,),
                    ).fetchone()
                    if _existing:
                        _new_name = _profile.get("displayName", "") or _existing["name"]
                        _new_full = _profile.get("fullName", "") or (
                            _existing["full_name"] or ""
                        )
                        _new_short = _profile.get("shortDescr", "") or ""
                        _new_desc = _profile.get("description", "") or ""
                        if (
                            _new_name != _existing["name"]
                            or _new_full != (_existing["full_name"] or "")
                            or _new_short != (_existing["short_descr"] or "")
                            or _new_desc != (_existing["description"] or "")
                        ):
                            _conn_upd.execute(
                                "UPDATE groups SET name=?, full_name=?, short_descr=?, description=?, last_updated=datetime('now') WHERE group_id=?",
                                (_new_name, _new_full, _new_short, _new_desc, _gid),
                            )
                            _conn_upd.commit()
                            log.info(
                                "Group #%s profile updated from newChatItems: name=%s short=%s",
                                _gid,
                                _new_name,
                                _new_short[:30],
                            )
                            # Recompute the profile hash using the same fields
                            # as upsert_group, then check for duplicates.
                            _new_profile_key = _profile_dedup_key(
                                _new_name, _new_full, _new_desc, _new_short
                            )
                            _new_pgid = (
                                f"profile:{_new_profile_key}"
                                if _new_profile_key
                                else ""
                            )
                            if _new_pgid:
                                _conn_upd.execute(
                                    "UPDATE groups SET public_group_id=? WHERE group_id=?",
                                    (_new_pgid, _gid),
                                )
                                _conn_upd.commit()
                                _dedup_canon = _check_dedup_after_update(
                                    _conn_upd, _gid, _new_pgid
                                )
                                if _dedup_canon:
                                    _conn_upd.commit()
                                    log.info(
                                        "Dedup post-update from newChatItems: #%s matched #%s",
                                        _gid,
                                        _dedup_canon,
                                    )
                            try:
                                notify_group_event(
                                    _gid,
                                    is_new=False,
                                    old_row={
                                        "name": _existing["name"] or "",
                                        "full_name": _existing["full_name"] or "",
                                        "description": _existing["description"] or "",
                                        "short_descr": _existing["short_descr"] or "",
                                    },
                                )
                            except Exception as _e_notify:
                                log.debug(
                                    "notify_group_event (profile update) failed: %s",
                                    _e_notify,
                                )
                except Exception as _e:
                    log.debug("Group profile update from newChatItems failed: %s", _e)
                finally:
                    if _conn_upd is not None:
                        try:
                            _conn_upd.close()
                        except Exception:
                            pass

        chat_item = item_wrapper.get("chatItem", {}) or {}
        if not isinstance(chat_item, dict):
            chat_item = {}
        content = chat_item.get("content", {}) or {}
        if not isinstance(content, dict):
            content = {}

        # SMART CAPTCHA DETECTION (restored):
        # 1. Extract group_id EARLY from chat_info (needed for captcha capture)
        # 2. If text contains Directory bot pattern -> mark has_directory_captcha=1
        # 3. If image AND group has has_directory_captcha=1 -> capture and save filepath
        # 4. Pass filepath to log_message so WebUI shows the image instead of [IMAGE]
        _captcha_filepath = None
        try:
            _early_gi = chat_info.get("groupInfo", {}) or {}
            _early_gid = _early_gi.get("groupId")
            _mc = content.get("msgContent", {})
            if not _mc:
                _rmc = content.get("rcvMsgContent", {})
                _mc = _rmc.get("msgContent", {})
            _mc_type = _mc.get("type", "")
            _mc_text = _mc.get("text", "") or ""
            _has_image = "image" in _mc and _mc.get("image")

            # Step 2: mark has_directory_captcha=1 when Directory bot text is detected
            if _early_gid and _mc_text:
                _low_text = _mc_text.lower()
                if "captcha is generated by simplex directory service" in _low_text:
                    _conn_cap = _connect()
                    _conn_cap.execute(
                        "UPDATE groups SET has_directory_captcha=1 WHERE group_id=?",
                        (_early_gid,),
                    )
                    _conn_cap.commit()
                    _conn_cap.close()
                    log.info(
                        "CAPTCHA_MARKED group=%s has_directory_captcha=1", _early_gid
                    )

            # Step 3: capture image ONLY if group has has_directory_captcha=1
            if _has_image and _early_gid:
                _conn_cap = _connect()
                _cap_row = _conn_cap.execute(
                    "SELECT has_directory_captcha FROM groups WHERE group_id=?",
                    (_early_gid,),
                ).fetchone()
                _has_cap = _cap_row and _cap_row["has_directory_captcha"] == 1
                _conn_cap.close()

                if _has_cap:
                    _img_data = _mc.get("image", "")
                    if _img_data.startswith("data:image"):
                        import base64 as _b64
                        import os as _os
                        import uuid as _uuid

                        _header, _, _b64_data = _img_data.partition(",")
                        if _b64_data and len(_b64_data) <= 4_000_000:
                            try:
                                _img_bytes = _b64.b64decode(_b64_data, validate=False)
                            except Exception:
                                _img_bytes = b""
                            if not _img_bytes or len(_img_bytes) > 2_000_000:
                                _img_bytes = b""
                        else:
                            _img_bytes = b""
                        if _img_bytes:
                            _captcha_dir = "/app/data/captcha_captures"
                            await asyncio.to_thread(
                                _os.makedirs, _captcha_dir, exist_ok=True
                            )
                            _fname = f"captcha_g{int(_early_gid)}_{_uuid.uuid4().hex[:8]}.png"
                            _fpath = _os.path.join(_captcha_dir, _fname)
                            await asyncio.to_thread(
                                _write_file_bytes, _fpath, _img_bytes
                            )
                            _captcha_filepath = _fpath
                            log.info(
                                "CAPTCHA_SAVED group=%s file=%s size=%d",
                                _early_gid,
                                _fpath,
                                len(_img_bytes),
                            )
                            try:
                                _conn_cap2 = _connect()
                                _conn_cap2.execute(
                                    "INSERT INTO captcha_pending (group_id, image_path) VALUES (?, ?)",
                                    (_early_gid, _fpath),
                                )
                                _conn_cap2.commit()
                                _conn_cap2.close()
                            except Exception as _cap_e:
                                log.warning("CAPTCHA_DB store failed: %s", _cap_e)
        except Exception as _e:
            log.warning("CAPTCHA detection error: %s", _e)

        # Detect if it's our own message
        cdir = chat_item.get("chatDir", "")
        cdir_type = cdir.get("type", "") if isinstance(cdir, dict) else str(cdir)
        is_sent = cdir_type in (
            "sent",
            "directSnd",
            "groupSnd",
            "localSnd",
        ) or cdir_type.endswith("Snd")

        chat_type = chat_info.get("type", "")
        contact_id = None
        group_id = None
        sender = "unknown"

        if chat_type == "memberSupport":
            group = chat_info.get("groupInfo", {}) or {}
            if not isinstance(group, dict):
                group = {}
            try:
                group_id = int(group.get("groupId"))
            except (TypeError, ValueError):
                group_id = None
            sender = "admin"
        elif chat_type == "group":
            group = chat_info.get("groupInfo", {}) or {}
            if not isinstance(group, dict):
                group = {}
            try:
                group_id = int(group.get("groupId"))
            except (TypeError, ValueError):
                group_id = None
            member = chat_item.get("chatDir", {})
            if isinstance(member, dict):
                mp = member.get("groupMember", {}) or {}
                if not isinstance(mp, dict):
                    mp = {}
                sender = str(
                    mp.get("localDisplayName", mp.get("displayName", "member"))
                    or "member"
                )
                upsert_member_presence(
                    group_id,
                    mp.get("memberId") or mp.get("groupMemberId"),
                    sender,
                    mp.get("fullName", ""),
                    mp.get("shortDescr", "") or mp.get("description", ""),
                    mp.get("memberStatus", "") or mp.get("status", ""),
                )
                # Read bio/full name to find group links
                profile_text = f"{sender} {mp.get('fullName', '')} {mp.get('shortDescr', '')} {mp.get('description', '')}"
                bio_links = extract_simplex_links(profile_text)
                for link in bio_links:
                    if save_submitted_link(link, f"bio_scan:{group_id}"):
                        log.info(
                            "Found link in member bio: sha256=%s",
                            hashlib.sha256(link.encode()).hexdigest()[:10],
                        )
        elif chat_type == "direct":
            contact = chat_info.get("contact", {}) or {}
            if not isinstance(contact, dict):
                contact = {}
            try:
                contact_id = int(contact.get("contactId"))
            except (TypeError, ValueError):
                contact_id = None
            sender = str(contact.get("localDisplayName", "?") or "?")

        if not group_id and not contact_id:
            return

        if "msgContent" not in content:
            return

        # Detect our own sent messages (sndMsgContent). They are archived for
        # the WebUI via display_sender="Bot" below, but never command-processed
        # or scanned for links.
        m_type_top = content.get("type", "")
        is_sent_content = m_type_top == "sndMsgContent"

        msg_content = content["msgContent"]
        m_type = msg_content.get("type", "")
        text = sanitize(msg_content.get("text", ""))

        chat_item_id = (
            chat_item.get("chatItemId")
            or chat_item.get("id")
            or chat_item.get("meta", {}).get("itemId")
        )

        # Determine display sender for sent messages
        display_sender = sender
        if is_sent or is_sent_content:
            display_sender = "Bot"  # Our bot's own messages

        # NOTE (Bug B): system notices (Audio/video calls: enabled,
        # Disappearing messages: allowed, Voice messages: enabled, Full deletion: off,
        # This conversation is protected by quantum resistant..., etc.) must be
        # skipped BEFORE log_message. PREVIOUS BUG: they were saved into messages
        # table. Combined with Bug A (chat_item_id collision), they ended up under
        # the WRONG contact_id in the WebUI (e.g. one contact's notices appeared in
        # another contact's thread). Now: skip them entirely.
        # Still extract group links from system notices (rare but possible).
        if (
            (not is_sent and not is_sent_content)
            and text
            and is_simplex_system_notice(text)
        ):
            log.info("Skipping SimpleX system notice (not logging): %s", chat_type)
            if group_id:
                links = extract_simplex_links(text)
                for link in links:
                    if save_submitted_link(link, f"group:{group_id}"):
                        log.info(
                            "New link from group #%s (in system notice): sha256=%s",
                            group_id,
                            hashlib.sha256(link.encode()).hexdigest()[:10],
                        )
            return

        # NOTE: a RECEIVED message from a group proves that
        # we are full members (pending ones receive nothing from the
        # group). Immediate flip pending_review/pending_approval -> joined.
        if group_id and not is_sent and not is_sent_content:
            try:
                _cflip = _connect()
                _cur_flip = _cflip.execute(
                    "UPDATE groups SET status='joined',"
                    " membership_status=CASE WHEN COALESCE(membership_status,'') IN ('','pending_review','pending_approval') THEN 'accepted' ELSE membership_status END,"
                    " last_updated=datetime('now')"
                    " WHERE group_id=? AND status IN ('pending_review','pending_approval')",
                    (group_id,),
                )
                if _cur_flip.rowcount:
                    log.info(
                        "Group #%s: message received while pending -> member confirmed (joined)",
                        group_id,
                    )
                    try:
                        record_group_review_state(
                            group_id,
                            "accepted",
                            0,
                            "received_message:_process_chat_item",
                        )
                    except Exception:
                        pass
                _cflip.commit()
                _cflip.close()
            except Exception as _fl_e:
                log.warning("pending->joined flip failed #%s: %s", group_id, _fl_e)
        # Log message. For recovery replays of messages already stored in crawler.db,
        # skip logging to avoid duplicate user rows while still running the command logic.
        if not skip_log:
            log_message(
                group_id,
                contact_id,
                display_sender,
                text or f"[{m_type.upper()}]",
                m_type,
                _captcha_filepath,
                False,
                chat_item_id,
            )

        # Prevent infinite loops by not processing our own messages for links
        if is_sent or is_sent_content:
            return

        # Dedup: skip command processing for messages we've already fully handled.
        # NOTE: use chat_item_id (unique per message) as dedup key.
        # PREVIOUS BUG: used (contact_id, text[:80]) which caused /help sent twice
        # by the same user to be skipped as "duplicate" — user got no reply.
        # A user sending /help twice is LEGITIMATE and MUST get a reply twice.
        # Fallback to (contact_id, text, timestamp) only if chat_item_id is None.
        # NOTE (Bug A): chat_item_id is LOCAL PER-CONTACT, so it must be
        # combined with contact_id (or group_id) to form a globally unique dedup key.
        # Otherwise messages from different contacts with the same local chat_item_id
        # would dedup each other (one gets processed, the other silently dropped).
        if chat_item_id is not None:
            _dedup_key = ("ci", contact_id, group_id, str(chat_item_id))
        else:
            _dedup_key = ("ct", contact_id, (text or "")[:80])
        if _dedup_key in self._processed_msgs:
            return
        self._processed_msgs.add(_dedup_key)
        # Keep the set bounded
        if len(self._processed_msgs) > 5000:
            # Remove oldest entries (first ~2000)
            for k in list(self._processed_msgs)[:2000]:
                self._processed_msgs.discard(k)

        # Auto-pagination for scraping external crawlers (DMs only, never groups).
        # Only enabled for registered scrape contacts / bot-like contacts, and commands
        # are sent without maintenance/user-facing prefixes.
        if chat_type == "direct" and text and contact_id and "Next page:" in text:
            sender_lower_pre = (sender or "").lower()
            if get_scrape_contact(contact_id) or is_scrape_like_profile(
                sender_lower_pre
            ):
                next_cmd = compute_next_scrape_command(contact_id, text, 10)
                auto_ref = f"@{contact_id}"
                log.info(
                    "External crawler pagination: sending %s to %s", next_cmd, auto_ref
                )
                asyncio.create_task(
                    send_message(self.ws, auto_ref, next_cmd, prefix_maintenance=False)
                )
                return  # Don't process pagination messages as search keywords

        # Auto-pagination for SimpleX Directory bot (DMs only, never groups)
        if chat_type == "direct" and text and "Send /next for" in text:
            auto_ref = f"@{contact_id}"
            log.info(
                "Directory bot pagination triggered: sending /next to %s", auto_ref
            )
            asyncio.create_task(
                send_message(self.ws, auto_ref, "/next", prefix_maintenance=False)
            )
            # Don't return, we still want to extract links from this message

        # Extract links from group messages
        if group_id and text:
            links = extract_simplex_links(text)
            for link in links:
                if save_submitted_link(link, f"group:{group_id}"):
                    log.info(
                        "New link from group #%s: sha256=%s",
                        group_id,
                        hashlib.sha256(link.encode()).hexdigest()[:10],
                    )
                    # Queued via submitted_links; link_worker will process it

        # Handle direct messages (search / submit link)
        if chat_type == "direct" and text and contact_id:
            # Respect operator decisions: ignored contacts are not answered.
            try:
                _ic = _connect()
                try:
                    _ir = _ic.execute(
                        "SELECT COALESCE(ignored,0) AS ignored FROM contacts WHERE contact_id=?",
                        (contact_id,),
                    ).fetchone()
                finally:
                    _ic.close()
                if _ir and _ir["ignored"]:
                    log.info("Ignoring DM from ignored contact @%s", contact_id)
                    return
            except Exception:
                pass
            chat_ref = f"@{contact_id}"
            user_lang = _user_locale(contact_id)
            if is_simplex_system_notice(text):
                log.info("Ignoring SimpleX system notice from @%s", contact_id)
                return
            links = extract_simplex_links(text)

            sender_lower = sender.lower()
            scrape_cfg = get_scrape_contact(contact_id)
            is_bot = is_scrape_like_profile(sender_lower)

            if scrape_cfg or contact_id in SCRAPE_ONLY_CONTACT_IDS or is_bot:
                if is_bot and not scrape_cfg:
                    register_scrape_contact(
                        contact_id, sender, 10, "auto-detected from incoming sender"
                    )
                if links:
                    for link in links:
                        if save_submitted_link(link, f"scrape_contact:{contact_id}"):
                            log.info(
                                "Scraped link from external crawler #%s: sha256=%s",
                                contact_id,
                                hashlib.sha256(link.encode()).hexdigest()[:10],
                            )
                if "Next page:" in text:
                    next_cmd = compute_next_scrape_command(contact_id, text, 10)
                    log.info(
                        "External crawler pagination: sending %s to @%s",
                        next_cmd,
                        contact_id,
                    )
                    await send_message(
                        self.ws, chat_ref, next_cmd, prefix_maintenance=False
                    )
                return  # Never reply to scrape-only contacts and other bots

            # ─────────────────────────────────────────────────────────────
            # NOTE: DM Maintenance Mode (silent).
            # When enabled via WebUI, ALL user DMs get ONLY the maintenance
            # message instead of normal bot responses. Use this when the bot
            # is broken / under repair but we want to keep it online so user
            # messages are acknowledged. Scrape-only contacts and bots still
            # get their normal handling (above) — this only affects real users.
            # Rate-limited: one maintenance reply per user per 10 minutes, so
            # if a user sends 5 messages in a row they don't get 5 copies.
            # ─────────────────────────────────────────────────────────────
            if dm_maintenance_mode_enabled():
                try:
                    _now_mt = time.time()
                    if (
                        len(_dm_maintenance_last_sent) > 5000
                        and contact_id not in _dm_maintenance_last_sent
                    ):
                        for _k in list(_dm_maintenance_last_sent.keys())[:1000]:
                            if _now_mt - _dm_maintenance_last_sent.get(_k, 0.0) > 3600:
                                _dm_maintenance_last_sent.pop(_k, None)
                    _last_mt = _dm_maintenance_last_sent.get(contact_id, 0.0)
                    if _now_mt - _last_mt > 600:  # 10 min cooldown per user
                        _mt_msg = get_dm_maintenance_message()
                        await send_message(
                            self.ws,
                            chat_ref,
                            _mt_msg,
                            prefix_maintenance=False,
                            bypass_rate_limit=True,
                        )
                        _dm_maintenance_last_sent[contact_id] = _now_mt
                        log.info(
                            "DM maintenance mode: sent maintenance message to @%s",
                            contact_id,
                        )
                except Exception as _mt_e:
                    log.warning(
                        "DM maintenance mode reply failed for @%s: %s",
                        contact_id,
                        _mt_e,
                    )
                # Always return — do NOT process the command in maintenance mode.
                # The user has been told the bot is under repair; processing the
                # command anyway would defeat the purpose.
                return
            # ─────────────────────────────────────────────────────────────

            # FREE FOR EVERYONE: there is no subscription gating at all.
            # Keyword search, /new, /all, /hot, /osint, /notify and every
            # other command (including /exportdatabase) are free for anyone,
            # bounded only by the generic per-user rate limits.
            # ─────────────────────────────────────────────────────────────

            # NOTE: process commands FIRST, then naked links.
            # FIRST the /xxx commands (including /searchlink, /add, /help, etc.)
            # THEN bare links (no command) are treated as /add.
            # Before, the catch-all `if links:` captured `/searchlink <link>` as /add.
            if text.startswith("/"):
                parts = text.strip().split()
                cmd_name = parts[0].lower() if parts else ""
                arg = " ".join(parts[1:]) if len(parts) > 1 else ""
                # NOTE: reset all_offsets on new command (non /next)
                if cmd_name not in ("/next", "/all"):
                    self.all_offsets[contact_id] = 0

                # NOTE: Per-user rate limit — 250 msg / 5 min (150 for incognito),
                # defined by the RATE_LIMIT_* constants above.
                # Check BEFORE processing heavy commands. If rate limited, send message ONCE and stop.
                # See RATE_LIMITS_ENABLED at the top of the file.
                if RATE_LIMITS_ENABLED and cmd_name in RATE_LIMITED_COMMANDS:
                    # Detect incognito: check contacts table for image_file
                    _is_inc_rl = False
                    try:
                        _conn_rl = _connect()
                        _row_rl = _conn_rl.execute(
                            "SELECT COALESCE(image_file,'') as img, display_name FROM contacts WHERE contact_id=?",
                            (contact_id,),
                        ).fetchone()
                        _conn_rl.close()
                        if _row_rl:
                            _name_rl = _row_rl["display_name"] or ""
                            _has_img_rl = bool(_row_rl["img"])
                            _is_inc_rl = (
                                bool(re.match(r"^[A-Z][a-z]+[A-Z][a-z]+$", _name_rl))
                                and not _has_img_rl
                            )
                    except Exception:
                        pass
                    _rl_max = (
                        RATE_LIMIT_INCOGNITO_MAX
                        if _is_inc_rl
                        else RATE_LIMIT_MAX_MESSAGES
                    )
                    allowed, remaining, reset_in = _check_rate_limit(
                        contact_id, is_incognito=_is_inc_rl
                    )
                    if not allowed:
                        if contact_id not in _user_rate_limit_notified:
                            _user_rate_limit_notified.add(contact_id)
                            reset_str = (
                                f"{int(reset_in)}s"
                                if reset_in < 60
                                else f"{int(reset_in / 60)}m {int(reset_in % 60)}s"
                            )
                            log.info(
                                "Rate limit hit for contact %s (incognito=%s) on /%s — sending notification",
                                contact_id,
                                _is_inc_rl,
                                cmd_name,
                            )
                            if _is_inc_rl:
                                _rl_text = i18n.t(
                                    user_lang,
                                    "bot.rate_limited_incognito",
                                    max=_rl_max,
                                    window=int(RATE_LIMIT_WINDOW_SEC / 60),
                                    reset=reset_str,
                                )
                            else:
                                _rl_text = i18n.t(
                                    user_lang,
                                    "bot.rate_limited",
                                    reset=reset_str,
                                )
                            await send_message(
                                self.ws,
                                chat_ref,
                                _rl_text,
                                bypass_rate_limit=True,
                            )
                        else:
                            log.info(
                                "Rate limit still active for contact %s — silent block",
                                contact_id,
                            )
                        return

                if cmd_name == "/language":
                    available = ", ".join(i18n.available_locales())
                    if not arg.strip():
                        await send_message(
                            self.ws,
                            chat_ref,
                            i18n.t(
                                user_lang,
                                "bot.language_current",
                                locale=user_lang,
                                available=available,
                            ),
                        )
                        return
                    requested = arg.strip()
                    if requested.lower() not in {
                        x.lower() for x in i18n.available_locales()
                    } and requested.lower().replace("_", "-") not in {
                        "en",
                        "es",
                        "ru",
                        "zh",
                        "zh-cn",
                        "zh-hans",
                    }:
                        await send_message(
                            self.ws,
                            chat_ref,
                            i18n.t(user_lang, "bot.language_usage"),
                        )
                        return
                    conn_l = _connect()
                    try:
                        new_locale = i18n.set_user_locale(conn_l, contact_id, requested)
                    finally:
                        conn_l.close()
                    user_lang = new_locale
                    await send_message(
                        self.ws,
                        chat_ref,
                        i18n.t(user_lang, "bot.language_set", locale=new_locale),
                    )
                    return
                if cmd_name == "/add":
                    if not links:
                        await send_message(
                            self.ws,
                            chat_ref,
                            i18n.t(user_lang, "bot.invalid_add"),
                        )
                        return
                    for link in links:
                        is_new = save_submitted_link(link, f"contact:{contact_id}")
                        conn = _connect()
                        contrib_count = conn.execute(
                            "SELECT COUNT(*) FROM submitted_links WHERE submitted_by = ? AND status NOT IN ('failed','failed_server','failed_quota','failed_channel','channel_ignored','error')",
                            (f"contact:{contact_id}",),
                        ).fetchone()[0]
                        rank_row = conn.execute(
                            "SELECT accept_rank FROM contacts WHERE contact_id = ?",
                            (contact_id,),
                        ).fetchone()
                        conn.close()
                        has_rank = rank_row and rank_row["accept_rank"] == 1
                        if is_new:
                            msg = i18n.t(user_lang, "bot.link_added")
                        else:
                            msg = i18n.t(user_lang, "bot.link_known")
                        msg += "\n\n" + i18n.t(
                            user_lang, "bot.contributions", count=contrib_count
                        )
                        if not has_rank:
                            msg += i18n.t(user_lang, "bot.leaderboard_optin_tip")
                        await send_message(self.ws, chat_ref, msg)
                    return
                if cmd_name in ("/groups", "/channels"):
                    ctype_filter = (
                        community.COMMUNITY_GROUP
                        if cmd_name == "/groups"
                        else community.COMMUNITY_CHANNEL
                    )
                    _q = arg.strip()
                    _query = (
                        f"{_q} type:{ctype_filter}" if _q else f"type:{ctype_filter}"
                    )
                    results, total = search_groups(
                        _query,
                        limit=min(DM_PAGE_SIZE, SEARCH_RESULTS_MAX),
                        contact_id=contact_id,
                    )
                    if results:
                        header_key = (
                            "bot.groups_header"
                            if ctype_filter == community.COMMUNITY_GROUP
                            else "bot.channels_header"
                        )
                        await send_message(
                            self.ws,
                            chat_ref,
                            i18n.t(
                                user_lang,
                                header_key,
                                count=total,
                                query=_q[:100],
                                shown=len(results),
                            ),
                        )
                        for r in results:
                            await send_message(
                                self.ws,
                                chat_ref,
                                self._format_result(r, user_lang),
                            )
                            await asyncio.sleep(0.15)
                        if total > len(results):
                            await send_message(
                                self.ws,
                                chat_ref,
                                i18n.t(user_lang, "bot.search_more"),
                            )
                    else:
                        await send_message(
                            self.ws,
                            chat_ref,
                            i18n.t(
                                user_lang,
                                "bot.search_none",
                                query=_q[:100] or ctype_filter,
                            ),
                        )
                    return
                if cmd_name == "/help":
                    conn = _connect()
                    group_count = conn.execute(
                        "SELECT COUNT(*) FROM groups WHERE status!='deleted' AND status!='deleted_by_creator' AND duplicate_of_group_id IS NULL AND COALESCE(hidden,0)=0"
                    ).fetchone()[0]
                    conn.close()
                    await send_message(
                        self.ws,
                        chat_ref,
                        i18n.t(user_lang, "bot.help", group_count=group_count),
                    )
                elif cmd_name == "/requestlink":
                    conn = _connect()
                    row = conn.execute(
                        "SELECT bot_address, bot_address_short FROM stats WHERE id=1"
                    ).fetchone()
                    conn.close()
                    # NOTE: give only the short link (the long one is useless)
                    addr_short = (
                        row["bot_address_short"]
                        if row and row["bot_address_short"]
                        else None
                    )
                    addr = row["bot_address"] if row and row["bot_address"] else None
                    link = addr_short or addr
                    if link:
                        msg = i18n.t(user_lang, "bot.requestlink", link=link)
                        await send_message(self.ws, chat_ref, msg)
                    else:
                        await send_message(
                            self.ws,
                            chat_ref,
                            i18n.t(user_lang, "bot.requestlink_missing"),
                        )
                elif cmd_name == "/source":
                    # Direct-message only: this block already enforces direct chat
                    # and non-zero contact_id, so group chats never receive files.
                    now_src = time.time()
                    if (
                        len(_source_last_sent) > 5000
                        and int(contact_id) not in _source_last_sent
                    ):
                        for _k in list(_source_last_sent.keys())[:1000]:
                            if now_src - _source_last_sent.get(_k, 0.0) > max(
                                SOURCE_COOLDOWN_SECONDS, 3600
                            ):
                                _source_last_sent.pop(_k, None)
                    if SOURCE_COOLDOWN_SECONDS > 0:
                        last_src = _source_last_sent.get(int(contact_id), 0.0)
                        elapsed = now_src - last_src
                        if last_src and elapsed < SOURCE_COOLDOWN_SECONDS:
                            wait_min = max(
                                1, int((SOURCE_COOLDOWN_SECONDS - elapsed + 59) // 60)
                            )
                            await send_message(
                                self.ws,
                                chat_ref,
                                i18n.t(
                                    user_lang,
                                    "bot.source_rate_limited",
                                    wait=f"{wait_min}m",
                                ),
                            )
                            return
                    await send_message(
                        self.ws,
                        chat_ref,
                        i18n.t(user_lang, "bot.source_sending"),
                    )
                    try:
                        archive_path = await asyncio.to_thread(
                            build_source_archive_file
                        )
                        ok, method, file_resp = await self._send_file_to_chat(
                            chat_ref,
                            archive_path,
                            "",
                            contact_id=contact_id,
                            fallback=False,
                        )
                        if ok:
                            _source_last_sent[int(contact_id)] = time.time()
                        else:
                            log.warning(
                                "/source file send failed contact=%s method=%s resp=%s",
                                contact_id,
                                method,
                                json.dumps(file_resp, default=str)[:500]
                                if file_resp
                                else "none",
                            )
                            await send_message(
                                self.ws,
                                chat_ref,
                                i18n.t(user_lang, "bot.source_failed"),
                            )
                    except Exception as exc:
                        log.warning(
                            "/source failed contact=%s: %s",
                            contact_id,
                            redact_sensitive_text(str(exc), 300),
                        )
                        await send_message(
                            self.ws,
                            chat_ref,
                            i18n.t(user_lang, "bot.source_failed"),
                        )
                elif cmd_name == "/exportdatabase":
                    # Free for everyone. Only the
                    # generic per-contact rate limit applies (one export per
                    # EXPORT_RATE_LIMIT_DAYS, see header constants); it exists
                    # to keep outbound CLI traffic bounded, not to charge.
                    # mark_export_sent() below still records the last export.
                    if RATE_LIMITS_ENABLED:
                        allowed, remaining = export_rate_limit_status(contact_id)
                        if not allowed:
                            days = remaining // 86400
                            hours = (remaining % 86400) // 3600
                            await send_message(
                                self.ws,
                                chat_ref,
                                i18n.t(
                                    user_lang,
                                    "bot.export_rate_limited",
                                    days=EXPORT_RATE_LIMIT_DAYS,
                                    wait=f"{days}d {hours}h",
                                ),
                            )
                            return
                    try:
                        export_path = build_public_export_file(contact_id)
                        ok, method, file_resp = await self._send_file_to_chat(
                            chat_ref,
                            export_path,
                            "",
                            contact_id=contact_id,
                            fallback=False,
                        )
                        if ok:
                            mark_export_sent(contact_id)
                        else:
                            log.warning(
                                "/exportdatabase file send failed contact=%s method=%s resp=%s",
                                contact_id,
                                method,
                                json.dumps(file_resp, default=str)[:800]
                                if file_resp
                                else "none",
                            )
                            await send_message(
                                self.ws,
                                chat_ref,
                                i18n.t(user_lang, "bot.export_failed"),
                            )
                    except Exception:
                        log.exception("/exportdatabase failed")
                        await send_message(
                            self.ws,
                            chat_ref,
                            i18n.t(user_lang, "bot.export_failed"),
                        )
                elif cmd_name == "/notify":
                    # /notify: free for everyone like the rest
                    # of the bot. The ZWSP from the SimpleX menu button is stripped by _notify_clean_arg.
                    clean_arg = _notify_clean_arg(arg)
                    low = clean_arg.lower()
                    if not clean_arg:
                        await send_message(
                            self.ws, chat_ref, i18n.t(user_lang, "bot.notify_syntax")
                        )
                        return
                    if low == "list":
                        conn = _connect()
                        try:
                            rows = conn.execute(
                                "SELECT id, query FROM notify_subscriptions WHERE contact_id=? ORDER BY id",
                                (contact_id,),
                            ).fetchall()
                        finally:
                            conn.close()
                        if not rows:
                            await send_message(
                                self.ws,
                                chat_ref,
                                i18n.t(user_lang, "bot.notify_list_empty"),
                            )
                        else:
                            _lines = [i18n.t(user_lang, "bot.notify_list_header"), ""]
                            for _i, _r in enumerate(rows, 1):
                                _lines.append(f"{_i}. {_r['query']}")
                            _lines.append("")
                            _lines.append(i18n.t(user_lang, "bot.notify_list_footer"))
                            await send_message(self.ws, chat_ref, "\n".join(_lines))
                        return
                    if low == "off" or low.startswith("off "):
                        off_arg = clean_arg[3:].strip().lower()
                        if off_arg == "all":
                            conn = _connect()
                            try:
                                conn.execute(
                                    "DELETE FROM notify_subscriptions WHERE contact_id=?",
                                    (contact_id,),
                                )
                                conn.execute(
                                    "DELETE FROM notify_sent WHERE contact_id=?",
                                    (contact_id,),
                                )
                                conn.execute(
                                    "DELETE FROM notify_outbox WHERE contact_id=?",
                                    (contact_id,),
                                )
                                conn.commit()
                            finally:
                                conn.close()
                            await send_message(
                                self.ws,
                                chat_ref,
                                i18n.t(user_lang, "bot.notify_removed_all"),
                            )
                            return
                        if off_arg.isdigit() and int(off_arg) > 0:
                            n = int(off_arg)
                            conn = _connect()
                            try:
                                row = conn.execute(
                                    "SELECT id, query FROM notify_subscriptions WHERE contact_id=? ORDER BY id LIMIT 1 OFFSET ?",
                                    (contact_id, n - 1),
                                ).fetchone()
                                if row:
                                    conn.execute(
                                        "DELETE FROM notify_subscriptions WHERE id=?",
                                        (row["id"],),
                                    )
                                    conn.commit()
                                else:
                                    row = None
                            finally:
                                conn.close()
                            if row:
                                await send_message(
                                    self.ws,
                                    chat_ref,
                                    i18n.t(
                                        user_lang,
                                        "bot.notify_removed",
                                        query=row["query"],
                                    ),
                                )
                            else:
                                await send_message(
                                    self.ws,
                                    chat_ref,
                                    i18n.t(
                                        user_lang,
                                        "bot.notify_removed_missing",
                                        n=n,
                                    ),
                                )
                            return
                        await send_message(
                            self.ws,
                            chat_ref,
                            i18n.t(user_lang, "bot.notify_off_usage"),
                        )
                        return
                    # new subscription
                    query = sanitize(clean_arg, 200)
                    safe_q, exact, use_regex, _srt, _hd, _nfilters = (
                        _parse_community_search_query(query)
                    )
                    if _nfilters.invalid or not (
                        safe_q or exact or _nfilters.types or _nfilters.roles
                    ):
                        await send_message(
                            self.ws, chat_ref, i18n.t(user_lang, "bot.notify_syntax")
                        )
                        return
                    if use_regex:
                        bad = _notify_regex_terms_invalid(query)
                        if bad:
                            await send_message(
                                self.ws,
                                chat_ref,
                                i18n.t(
                                    user_lang,
                                    "bot.notify_regex_invalid",
                                    error=bad,
                                ),
                            )
                            return
                    if len(query) > MAX_QUERY_LEN:
                        await send_message(
                            self.ws, chat_ref, i18n.t(user_lang, "bot.notify_too_long")
                        )
                        return
                    conn = _connect()
                    try:
                        existing_subs = conn.execute(
                            "SELECT COUNT(*) FROM notify_subscriptions WHERE contact_id=?",
                            (contact_id,),
                        ).fetchone()[0]
                        already = conn.execute(
                            "SELECT 1 FROM notify_subscriptions WHERE contact_id=? AND query=?",
                            (contact_id, query),
                        ).fetchone()
                        if not already and existing_subs >= NOTIFY_MAX_SUBSCRIPTIONS:
                            await send_message(
                                self.ws,
                                chat_ref,
                                i18n.t(
                                    user_lang,
                                    "bot.notify_max_saved",
                                    max=NOTIFY_MAX_SUBSCRIPTIONS,
                                ),
                            )
                            return
                        cur = conn.execute(
                            "INSERT OR IGNORE INTO notify_subscriptions (contact_id, query) VALUES (?, ?)",
                            (contact_id, query),
                        )
                        conn.commit()
                        if cur.rowcount == 1:
                            await send_message(
                                self.ws,
                                chat_ref,
                                i18n.t(user_lang, "bot.notify_saved", query=query)
                                + i18n.t(user_lang, "bot.notify_saved_followup"),
                            )
                        else:
                            await send_message(
                                self.ws,
                                chat_ref,
                                i18n.t(
                                    user_lang,
                                    "bot.notify_already_saved",
                                    query=query,
                                ),
                            )
                    finally:
                        conn.close()
                    return
                elif cmd_name == "/all":
                    if not HEAVY_DM_COMMANDS_ENABLED:
                        await send_message(
                            self.ws,
                            chat_ref,
                            i18n.t(user_lang, "bot.all_disabled"),
                        )
                        return

                    # Detect -filterresults
                    filter_b = False
                    clean_arg = arg
                    if "-filterresults" in arg:
                        filter_b = True
                        clean_arg = arg.replace("-filterresults", "").strip()
                    elif "-filterresults" in parts[1:]:
                        filter_b = True
                        clean_arg = "".join(
                            [x for x in parts[1:] if x != "-filterresults"]
                        ).strip()

                    # Parse optional sort and community-type arguments.
                    _all_parts = clean_arg.split() if clean_arg else []
                    _new_sort = None
                    _new_type = None
                    _bad_arg = False
                    for _ap in _all_parts:
                        if _ap in ("-members", "-name"):
                            _new_sort = _ap.replace("-", "")
                        elif _ap in ("groups", "group"):
                            _new_type = community.COMMUNITY_GROUP
                        elif _ap in ("channels", "channel"):
                            _new_type = community.COMMUNITY_CHANNEL
                        else:
                            _bad_arg = True
                            break
                    if _bad_arg:
                        await send_message(
                            self.ws,
                            chat_ref,
                            i18n.t(user_lang, "bot.invalid_sort_argument"),
                        )
                        return
                    if _new_sort:
                        sort_pref = _new_sort
                        self.all_sorts[contact_id] = sort_pref
                    else:
                        sort_pref = self.all_sorts.get(contact_id, "recent")
                    if _new_type:
                        self.all_types[contact_id] = _new_type
                    _all_type = self.all_types.get(contact_id)
                    self._save_state()

                    self.all_offsets[contact_id] = 0
                    results, total = get_all_groups(
                        0,
                        DM_PAGE_SIZE,
                        sort=sort_pref,
                        contact_id=contact_id,
                        filter_blacklist=filter_b,
                        community_type=_all_type,
                    )
                    if results:
                        self.all_offsets[contact_id] = len(results)
                        self._save_state()
                        filter_tag = (
                            i18n.t(user_lang, "bot.filtered_tag") if filter_b else ""
                        )
                        import math

                        total_pages = (
                            math.ceil(total / DM_PAGE_SIZE) if DM_PAGE_SIZE > 0 else 1
                        )
                        await send_message(
                            self.ws,
                            chat_ref,
                            i18n.t(
                                user_lang,
                                "bot.browse_header",
                                start=1,
                                end=len(results),
                                total=total,
                                filter_tag=filter_tag,
                                sort=sort_pref,
                                page=1,
                                pages=total_pages,
                            ),
                        )
                        for r in results:
                            await send_message(
                                self.ws,
                                chat_ref,
                                self._format_result(r, user_lang),
                            )
                            await asyncio.sleep(0.15)
                        remaining = total - len(results)
                        if remaining > 0:
                            await send_message(
                                self.ws,
                                chat_ref,
                                i18n.t(
                                    user_lang,
                                    "bot.browse_next_prompt",
                                    remaining=remaining,
                                ),
                            )
                        else:
                            await send_message(
                                self.ws,
                                chat_ref,
                                i18n.t(user_lang, "bot.browse_all_done", total=total),
                            )
                    else:
                        await send_message(
                            self.ws, chat_ref, i18n.t(user_lang, "bot.no_groups")
                        )
                elif cmd_name == "/next":
                    if not HEAVY_DM_COMMANDS_ENABLED:
                        await send_message(
                            self.ws,
                            chat_ref,
                            i18n.t(user_lang, "bot.next_disabled"),
                        )
                        return
                    offset = self.all_offsets.get(contact_id, 0)
                    sort_pref = self.all_sorts.get(contact_id, "recent")
                    _all_type = self.all_types.get(contact_id)

                    # Detect -filterresults
                    filter_b = False
                    if "-filterresults" in text.lower():
                        filter_b = True

                    if offset == 0:
                        await send_message(
                            self.ws,
                            chat_ref,
                            i18n.t(user_lang, "bot.browse_start_required"),
                        )
                    else:
                        results, total = get_all_groups(
                            offset,
                            DM_PAGE_SIZE,
                            sort=sort_pref,
                            contact_id=contact_id,
                            filter_blacklist=filter_b,
                            community_type=_all_type,
                        )
                        if results:
                            self.all_offsets[contact_id] = offset + len(results)
                            self._save_state()
                            filter_tag = (
                                i18n.t(user_lang, "bot.filtered_tag")
                                if filter_b
                                else ""
                            )
                            import math

                            total_pages = (
                                math.ceil(total / DM_PAGE_SIZE)
                                if DM_PAGE_SIZE > 0
                                else 1
                            )
                            current_page = (
                                (offset // DM_PAGE_SIZE) + 1 if DM_PAGE_SIZE > 0 else 1
                            )
                            await send_message(
                                self.ws,
                                chat_ref,
                                i18n.t(
                                    user_lang,
                                    "bot.browse_header",
                                    start=offset + 1,
                                    end=offset + len(results),
                                    total=total,
                                    filter_tag=filter_tag,
                                    sort=sort_pref,
                                    page=current_page,
                                    pages=total_pages,
                                ),
                            )
                            for r in results:
                                await send_message(
                                    self.ws,
                                    chat_ref,
                                    self._format_result(r, user_lang),
                                )
                                await asyncio.sleep(0.15)
                            remaining = total - (offset + len(results))
                            if remaining > 0:
                                await send_message(
                                    self.ws,
                                    chat_ref,
                                    i18n.t(
                                        user_lang,
                                        "bot.browse_next_prompt",
                                        remaining=remaining,
                                    ),
                                )
                            else:
                                await send_message(
                                    self.ws,
                                    chat_ref,
                                    i18n.t(user_lang, "bot.browse_end", total=total),
                                )
                        else:
                            await send_message(
                                self.ws,
                                chat_ref,
                                i18n.t(user_lang, "bot.browse_no_more"),
                            )
                elif cmd_name == "/fastview":
                    # Detect -filterresults
                    filter_b = False
                    if "-filterresults" in text.lower():
                        filter_b = True

                    conn = _connect()
                    # NOTE: show ALL groups (including pending) in /new, /all, search.
                    # The user sees the same groups a normal search would return.
                    # The status_note [pending_approval] / [left] / etc. is removed (see below).
                    _fast_parts = {
                        x.strip().lower() for x in (arg or "").split() if x.strip()
                    }
                    _fast_type = None
                    if "groups" in _fast_parts or "group" in _fast_parts:
                        _fast_type = community.COMMUNITY_GROUP
                    elif "channels" in _fast_parts or "channel" in _fast_parts:
                        _fast_type = community.COMMUNITY_CHANNEL
                    rows = conn.execute(
                        "SELECT g.group_id, g.name, g.status, g.group_link_id, COALESCE(g.community_type,'unknown') AS community_type, COALESCE(g.hidden,0) AS hidden, (SELECT COUNT(*) FROM group_votes WHERE group_id=g.group_id AND vote='like') AS likes, (SELECT COUNT(*) FROM group_votes WHERE group_id=g.group_id AND vote='dislike') AS dislikes FROM groups g WHERE g.status NOT IN ('deleted','deleted_by_creator') AND g.duplicate_of_group_id IS NULL AND COALESCE(g.hidden,0)=0 ORDER BY g.name ASC"
                    ).fetchall()
                    conn.close()

                    blacklist = (
                        get_user_blacklist_set(contact_id) if filter_b else set()
                    )
                    filtered_rows = []
                    for r in rows:
                        name = r["name"] or f"User #{r['group_id']}"
                        if filter_b and name.strip().lower() in blacklist:
                            continue
                        if _fast_type and community.normalize_community_type(
                            r["community_type"]
                        ) != _fast_type:
                            continue
                        filtered_rows.append(r)

                    if filtered_rows:
                        lines = []
                        for idx, r in enumerate(filtered_rows, 1):
                            name = r["name"] or f"User #{r['group_id']}"
                            # NOTE: do not show status_note in the group name
                            # (users want just the name, without [pending_approval] / [left] / etc.)
                            status_note = ""
                            _lc = r["likes"] or 0
                            _dc = r["dislikes"] or 0
                            vote_str = (
                                f" {chr(0x1F44D)}{_lc} {chr(0x1F44E)}{_dc}"
                                if (_lc or _dc)
                                else ""
                            )
                            # NOTE: colored names based on like/dislike ratio
                            # !2 ...! = green (more likes), !1 ...! = red (more dislikes), plain = neutral
                            if _lc > _dc:
                                colored_name = f"!2 {name}!"
                            elif _dc > _lc:
                                colored_name = f"!1 {name}!"
                            else:
                                colored_name = name
                            lines.append(
                                f"{idx}. {colored_name}{vote_str}{status_note}"
                            )
                        lines.append(i18n.t(user_lang, "bot.fastview_tip"))

                        msg_chunk = []
                        curr_len = 0
                        chunks_sent = 0

                        filter_tag = (
                            i18n.t(user_lang, "bot.filtered_tag") if filter_b else ""
                        )
                        header = i18n.t(
                            user_lang,
                            "bot.fastview_header",
                            count=len(filtered_rows),
                            filter_tag=filter_tag,
                        )
                        msg_chunk.append(header)
                        curr_len += len(header)

                        for line in lines:
                            line_str = line + "\n"
                            if curr_len + len(line_str) > 1800:
                                await send_message(
                                    self.ws, chat_ref, "".join(msg_chunk)
                                )
                                chunks_sent += 1
                                await asyncio.sleep(0.3)
                                msg_chunk = [line_str]
                                curr_len = len(line_str)
                            else:
                                msg_chunk.append(line_str)
                                curr_len += len(line_str)

                        if msg_chunk:
                            await send_message(self.ws, chat_ref, "".join(msg_chunk))
                            chunks_sent += 1
                    else:
                        await send_message(
                            self.ws, chat_ref, i18n.t(user_lang, "bot.no_groups")
                        )
                elif cmd_name == "/reportlisting":
                    conn = _connect()
                    # Select non-deleted canonical groups
                    rows = conn.execute(
                        "SELECT name, status FROM groups WHERE status!='deleted' AND status!='deleted_by_creator' AND duplicate_of_group_id IS NULL ORDER BY name ASC LIMIT 1000"
                    ).fetchall()
                    conn.close()
                    if rows:
                        if (
                            len(self.report_lists) >= 500
                            and contact_id not in self.report_lists
                        ):
                            self.report_lists.pop(next(iter(self.report_lists)), None)
                        self.report_lists[contact_id] = [dict(r) for r in rows]
                        self._save_state()

                        lines = []
                        for idx, r in enumerate(rows, 1):
                            lines.append(f"{idx}. {r['name']}")
                        lines.append(i18n.t(user_lang, "bot.reportlisting_tip"))

                        msg_chunk = []
                        curr_len = 0
                        chunks_sent = 0

                        header = i18n.t(user_lang, "bot.reportlisting_header")
                        msg_chunk.append(header)
                        curr_len += len(header)

                        for line in lines:
                            line_str = line + "\n"
                            if curr_len + len(line_str) > 1800:
                                await send_message(
                                    self.ws, chat_ref, "".join(msg_chunk)
                                )
                                chunks_sent += 1
                                await asyncio.sleep(0.3)
                                msg_chunk = [line_str]
                                curr_len = len(line_str)
                            else:
                                msg_chunk.append(line_str)
                                curr_len += len(line_str)

                        if msg_chunk:
                            await send_message(self.ws, chat_ref, "".join(msg_chunk))
                            chunks_sent += 1
                    else:
                        await send_message(
                            self.ws, chat_ref, i18n.t(user_lang, "bot.no_groups")
                        )
                elif cmd_name == "/report":
                    rep_list = self.report_lists.get(contact_id, [])
                    if not rep_list:
                        await send_message(
                            self.ws,
                            chat_ref,
                            i18n.t(user_lang, "bot.report_use_reportlisting"),
                        )
                        return

                    nums = []
                    for p in parts[1:]:
                        if p.isdigit():
                            nums.append(int(p))

                    if not nums:
                        await send_message(
                            self.ws,
                            chat_ref,
                            i18n.t(user_lang, "bot.report_usage"),
                        )
                        return

                    reported_names = []
                    conn = _connect()
                    try:
                        with db_layer.transaction(conn):
                            for n in nums:
                                if 1 <= n <= len(rep_list):
                                    g = rep_list[n - 1]
                                    gname = g["name"]
                                    gname_low = gname.strip().lower()
                                    # Insert report silently (will hide results for this user under -filterresults)
                                    conn.execute(
                                        """
                                        INSERT INTO user_reports (contact_id, group_name_low)
                                        VALUES (?, ?)
                                        ON CONFLICT DO NOTHING
                                    """,
                                        (contact_id, gname_low),
                                    )
                                    reported_names.append(gname)
                    finally:
                        conn.close()

                    if reported_names:
                        names_str = ", ".join([f'"{name}"' for name in reported_names])
                        await send_message(
                            self.ws,
                            chat_ref,
                            i18n.t(
                                user_lang,
                                "bot.report_thanks",
                                names=names_str,
                            ),
                        )
                    else:
                        await send_message(
                            self.ws,
                            chat_ref,
                            i18n.t(user_lang, "bot.report_invalid"),
                        )
                elif cmd_name == "/hot":
                    # /hot = same as /all but sorted by most active groups (42h query window)
                    if not HEAVY_DM_COMMANDS_ENABLED:
                        await send_message(
                            self.ws,
                            chat_ref,
                            i18n.t(user_lang, "bot.hot_disabled"),
                        )
                        return

                    # Detect -filterresults and optional groups/channels scope
                    filter_b = False
                    if "-filterresults" in text.lower():
                        filter_b = True
                    _hot_args = {
                        x.strip().lower() for x in (arg or "").split() if x.strip()
                    }
                    _hot_ctype = None
                    if "groups" in _hot_args or "group" in _hot_args:
                        _hot_ctype = community.COMMUNITY_GROUP
                    elif "channels" in _hot_args or "channel" in _hot_args:
                        _hot_ctype = community.COMMUNITY_CHANNEL

                    # /hot always uses "hot" sort (most active in last 42h)
                    sort_pref = "hot"
                    self.all_sorts[contact_id] = sort_pref
                    if _hot_ctype:
                        self.all_types[contact_id] = _hot_ctype
                    else:
                        self.all_types.pop(contact_id, None)
                    self.all_offsets[contact_id] = 0
                    self._save_state()

                    results, total = get_all_groups(
                        0,
                        DM_PAGE_SIZE,
                        sort=sort_pref,
                        contact_id=contact_id,
                        filter_blacklist=filter_b,
                        community_type=_hot_ctype,
                    )
                    if results:
                        self.all_offsets[contact_id] = len(results)
                        self._save_state()
                        filter_tag = (
                            i18n.t(user_lang, "bot.filtered_tag") if filter_b else ""
                        )
                        import math

                        total_pages = (
                            math.ceil(total / DM_PAGE_SIZE) if DM_PAGE_SIZE > 0 else 1
                        )
                        await send_message(
                            self.ws,
                            chat_ref,
                            i18n.t(
                                user_lang,
                                "bot.hot_header",
                                end=len(results),
                                total=total,
                                filter_tag=filter_tag,
                                pages=total_pages,
                            ),
                        )
                        for r in results:
                            await send_message(
                                self.ws,
                                chat_ref,
                                self._format_result(r, user_lang),
                            )
                            await asyncio.sleep(0.15)
                        remaining = total - len(results)
                        if remaining > 0:
                            await send_message(
                                self.ws,
                                chat_ref,
                                i18n.t(
                                    user_lang,
                                    "bot.browse_next_prompt",
                                    remaining=remaining,
                                ),
                            )
                        else:
                            await send_message(
                                self.ws,
                                chat_ref,
                                i18n.t(user_lang, "bot.browse_all_done", total=total),
                            )
                    else:
                        await send_message(
                            self.ws,
                            chat_ref,
                            i18n.t(user_lang, "bot.hot_none"),
                        )

                elif cmd_name == "/searchlink":
                    # Search for a group by link, or add new link
                    link_arg = arg.strip()
                    if not link_arg:
                        await send_message(
                            self.ws,
                            chat_ref,
                            i18n.t(user_lang, "bot.searchlink_usage"),
                        )
                        return
                    # Extract the actual link from the message
                    search_links = extract_simplex_links(link_arg)
                    if not search_links:
                        await send_message(
                            self.ws,
                            chat_ref,
                            i18n.t(user_lang, "bot.no_valid_link"),
                        )
                        return
                    link = search_links[0]
                    clean_link = canonicalize_link_for_storage(link)
                    conn = _connect()
                    # NOTE: search ONLY by EXACT link, never by group_link_id.
                    # group_link_id is not unique and can cause wrong results.
                    # Search in submitted_links, group_alias_links, groups.link.
                    found_group_id = None
                    for tbl_link_col, tbl_gid_col, tbl_name in [
                        ("link", "group_id", "submitted_links"),
                        ("link", "canonical_group_id", "group_alias_links"),
                        ("link", "group_id", "groups"),
                    ]:
                        row = conn.execute(
                            f"SELECT {tbl_gid_col} as gid FROM {tbl_name} WHERE {tbl_link_col}=? AND {tbl_gid_col} IS NOT NULL LIMIT 1",
                            (clean_link,),
                        ).fetchone()
                        if row and row["gid"]:
                            found_group_id = row["gid"]
                            break
                    if not found_group_id:
                        row = conn.execute(
                            "SELECT group_id AS gid FROM managed_links "
                            "WHERE link_type='group' AND group_id IS NOT NULL "
                            "AND (full_link=? OR short_link=?) LIMIT 1",
                            (clean_link, clean_link),
                        ).fetchone()
                        if row and row["gid"]:
                            found_group_id = row["gid"]

                    if found_group_id:
                        # Resolve canonical (follow duplicate_of_group_id)
                        _sel_group = (
                            "SELECT group_id, name, full_name, status, member_count, "
                            "COALESCE(member_count_known,0) AS member_count_known, "
                            "COALESCE(community_type,'unknown') AS community_type, "
                            "duplicate_of_group_id FROM groups WHERE group_id=?"
                        )
                        canon_row = conn.execute(
                            _sel_group, (found_group_id,)
                        ).fetchone()
                        if canon_row and canon_row["duplicate_of_group_id"]:
                            canon_id = canon_row["duplicate_of_group_id"]
                            canon_row = conn.execute(
                                _sel_group, (canon_id,)
                            ).fetchone()
                        if canon_row:
                            gid = canon_row["group_id"]
                            gname = canon_row["name"] or "Unknown"
                            gstatus = canon_row["status"] or "unknown"
                            gcount = canon_row["member_count"] or 0
                            _gctype = community.normalize_community_type(
                                canon_row["community_type"]
                            )
                            status_emoji = (
                                "✅"
                                if gstatus == "joined"
                                else "⏳"
                                if "pending" in gstatus
                                else "🚪"
                                if gstatus in ("left", "leaving")
                                else "❓"
                            )
                            await send_message(
                                self.ws,
                                chat_ref,
                                i18n.t(
                                    user_lang,
                                    "bot.searchlink_group",
                                    emoji=status_emoji,
                                    name=gname,
                                ),
                            )
                            await send_message(
                                self.ws,
                                chat_ref,
                                i18n.t(
                                    user_lang,
                                    "bot.searchlink_status",
                                    status=gstatus,
                                    count=gcount,
                                ),
                            )
                            # Only operator-authorized public links are shown.
                            # Discovered/private/revoked and unauthorized channel
                            # contributor links are never disclosed here.
                            try:
                                public_links = managed_links.public_links_for_group(
                                    conn, int(gid), community_type=_gctype
                                )
                            except Exception as exc:
                                log.debug(
                                    "searchlink public links failed: %s",
                                    type(exc).__name__,
                                )
                                public_links = []
                            seen_public: set[str] = set()
                            shown_links: list[tuple[str, str]] = []
                            for pl in public_links:
                                lnk = (
                                    pl.get("short_link") or pl.get("full_link") or ""
                                ).strip()
                                if not lnk or lnk in seen_public:
                                    continue
                                seen_public.add(lnk)
                                role = community.normalize_join_role(
                                    pl.get("join_role"),
                                    pl.get("community_type") or _gctype,
                                )
                                role_label = i18n.t(
                                    user_lang, f"bot.join_role_{role}"
                                )
                                shown_links.append((lnk, role_label))
                                if len(shown_links) >= 15:
                                    break
                            if shown_links:
                                await send_message(
                                    self.ws,
                                    chat_ref,
                                    i18n.t(
                                        user_lang,
                                        "bot.searchlink_known_links",
                                        count=len(shown_links),
                                    ),
                                )
                                for lnk, role_label in shown_links:
                                    await send_message(
                                        self.ws,
                                        chat_ref,
                                        lnk
                                        + "\n"
                                        + i18n.t(
                                            user_lang,
                                            "bot.fmt_join_as",
                                            role=role_label,
                                        ),
                                    )
                            else:
                                await send_message(
                                    self.ws,
                                    chat_ref,
                                    i18n.t(user_lang, "bot.searchlink_no_alt"),
                                )
                        else:
                            await send_message(
                                self.ws,
                                chat_ref,
                                i18n.t(user_lang, "bot.searchlink_missing_group"),
                            )
                    else:
                        # Not found - absorb the link and try to join
                        is_new = save_submitted_link(link, f"searchlink:{contact_id}")
                        if is_new:
                            await send_message(
                                self.ws,
                                chat_ref,
                                i18n.t(user_lang, "bot.searchlink_saved"),
                            )
                        else:
                            await send_message(
                                self.ws,
                                chat_ref,
                                i18n.t(user_lang, "bot.searchlink_known_pending"),
                            )
                    conn.close()

                elif cmd_name == "/new":
                    if not HEAVY_DM_COMMANDS_ENABLED:
                        await send_message(
                            self.ws,
                            chat_ref,
                            i18n.t(user_lang, "bot.new_disabled"),
                        )
                        return

                    # Detect -filterresults
                    filter_b = False
                    clean_arg = arg
                    if "-filterresults" in arg:
                        filter_b = True
                        clean_arg = arg.replace("-filterresults", "").strip()
                    elif "-filterresults" in parts[1:]:
                        filter_b = True
                        clean_arg = "".join(
                            [x for x in parts[1:] if x != "-filterresults"]
                        ).strip()

                    _new_ctype = None
                    if clean_arg:
                        _ca = clean_arg.strip().lower()
                        if _ca in ("groups", "group"):
                            _new_ctype = community.COMMUNITY_GROUP
                        elif _ca in ("channels", "channel"):
                            _new_ctype = community.COMMUNITY_CHANNEL
                        else:
                            await send_message(
                                self.ws,
                                chat_ref,
                                i18n.t(user_lang, "bot.new_no_filters"),
                            )
                            return

                    sort_pref = "recent"
                    results = get_recent_groups(
                        DM_PAGE_SIZE,
                        sort=sort_pref,
                        contact_id=contact_id,
                        filter_blacklist=filter_b,
                        community_type=_new_ctype,
                    )
                    if results:
                        filter_tag = (
                            i18n.t(user_lang, "bot.filtered_tag") if filter_b else ""
                        )
                        await send_message(
                            self.ws,
                            chat_ref,
                            i18n.t(
                                user_lang,
                                "bot.new_header",
                                count=len(results),
                                filter_tag=filter_tag,
                            ),
                        )
                        for r in results:
                            await send_message(
                                self.ws,
                                chat_ref,
                                self._format_result(r, user_lang),
                            )
                            await asyncio.sleep(0.15)
                    else:
                        await send_message(
                            self.ws, chat_ref, i18n.t(user_lang, "bot.no_groups")
                        )
                elif cmd_name == "/acceptrank":
                    conn = _connect()
                    conn.execute(
                        "UPDATE contacts SET accept_rank = 1 WHERE contact_id = ?",
                        (contact_id,),
                    )
                    conn.commit()
                    row = conn.execute(
                        "SELECT rank_name, display_name FROM contacts WHERE contact_id = ?",
                        (contact_id,),
                    ).fetchone()
                    conn.close()
                    display_name = (
                        row["rank_name"]
                        if row and row["rank_name"]
                        else (row["display_name"] if row else "user")
                    )
                    await send_message(
                        self.ws,
                        chat_ref,
                        i18n.t(user_lang, "bot.acceptrank", name=display_name),
                    )
                elif cmd_name in ("/declinerank", "/refuserank", "/rejectrank"):
                    conn = _connect()
                    conn.execute(
                        "UPDATE contacts SET accept_rank = 0, rank_name = NULL WHERE contact_id = ?",
                        (contact_id,),
                    )
                    conn.commit()
                    conn.close()
                    await send_message(
                        self.ws,
                        chat_ref,
                        i18n.t(user_lang, "bot.declinerank"),
                    )
                elif text.startswith("/setnamerank"):
                    name_arg = text[len("/setnamerank") :].strip()
                    name_arg = "".join(
                        ch for ch in name_arg if ord(ch) >= 0x20 and ord(ch) != 0x7F
                    )
                    if not name_arg:
                        await send_message(
                            self.ws,
                            chat_ref,
                            i18n.t(user_lang, "bot.setnamerank_usage"),
                        )
                    elif len(name_arg) > 50:
                        await send_message(
                            self.ws,
                            chat_ref,
                            i18n.t(user_lang, "bot.nametoolong"),
                        )
                    else:
                        conn = _connect()
                        conn.execute(
                            "UPDATE contacts SET rank_name = ?, accept_rank = 1 WHERE contact_id = ?",
                            (name_arg, contact_id),
                        )
                        conn.commit()
                        conn.close()
                        await send_message(
                            self.ws,
                            chat_ref,
                            i18n.t(user_lang, "bot.setnamerank_updated", name=name_arg),
                        )
                elif cmd_name == "/rank":
                    conn = _connect()
                    # NOTE: filter by accept_rank=1 — only opted-in contacts
                    # appear on the leaderboard. Unauthorized channel
                    # contributor links are excluded from rankings.
                    candidate_rows = conn.execute(
                        """
                        SELECT c.contact_id,
                               COALESCE(NULLIF(c.rank_name, ''), c.display_name) AS name,
                               s.link AS link,
                               s.group_id AS group_id
                        FROM contacts c
                        JOIN submitted_links s
                          ON s.submitted_by IN (
                              'contact:' || c.contact_id,
                              'scrape_contact:' || c.contact_id
                          )
                        WHERE c.accept_rank = 1
                          AND COALESCE(NULLIF(c.rank_name, ''), c.display_name, '') != ''
                          AND s.status NOT IN (
                              'failed','failed_server','failed_quota',
                              'failed_channel','channel_ignored','error'
                          )
                        ORDER BY c.contact_id, s.id
                        """
                    ).fetchall()
                    counts: dict[str, int] = {}
                    restricted_cache: dict[tuple[str, int], bool] = {}
                    try:
                        for cr in candidate_rows:
                            name = (cr["name"] or "").strip()
                            if not name:
                                continue
                            lnk = cr["link"] or ""
                            gid_raw = cr["group_id"]
                            try:
                                gid = int(gid_raw) if gid_raw else 0
                            except (TypeError, ValueError):
                                gid = 0
                            cache_key = (lnk, gid)
                            if cache_key not in restricted_cache:
                                restricted_cache[cache_key] = (
                                    _is_restricted_contributor_link(conn, lnk, gid)
                                )
                            if restricted_cache[cache_key]:
                                continue
                            counts[name] = counts.get(name, 0) + 1
                    finally:
                        conn.close()
                    ranked = sorted(
                        counts.items(), key=lambda kv: (-kv[1], kv[0])
                    )[:10]
                    if ranked:
                        out = [i18n.t(user_lang, "bot.rank_header")]
                        for idx, (name, count) in enumerate(ranked, 1):
                            out.append(
                                i18n.t(
                                    user_lang,
                                    "bot.rank_entry",
                                    index=idx,
                                    name=name or f"User {idx}",
                                    count=count,
                                )
                            )
                        await send_message(self.ws, chat_ref, "\n".join(out))
                    else:
                        await send_message(
                            self.ws,
                            chat_ref,
                            i18n.t(user_lang, "bot.rank_empty"),
                        )
                elif cmd_name == "/osint":
                    if not OSINT_ENABLED:
                        await send_message(
                            self.ws,
                            chat_ref,
                            i18n.t(user_lang, "bot.osint_disabled"),
                        )
                        return
                    osint_query = text[len("/osint") :].strip()
                    if len(osint_query) > 100 or any(
                        ord(ch) < 0x20 for ch in osint_query
                    ):
                        await send_message(
                            self.ws,
                            chat_ref,
                            i18n.t(user_lang, "bot.osint_invalid_name"),
                        )
                        return
                    conn = _connect()
                    # Member search is free for everyone.

                    if not osint_query:
                        conn.close()
                        await send_message(
                            self.ws,
                            chat_ref,
                            i18n.t(user_lang, "bot.osint_help"),
                        )
                    else:
                        # Access always allowed (free member search).
                        # EXACT match on the base name (strip SimpleX _N disambiguation suffix),
                        # then group by profile fingerprint = (base_name, bio, image_hash).
                        # This mirrors the WebUI /api/members behaviour so the bot reply
                        # is consistent with what users see in the web dashboard.
                        term = osint_query.strip()
                        like_pat = f"%{escape_sql_like(term)}%"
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
                            WHERE COALESCE(mp.display_name,'') LIKE ? ESCAPE '\\'
                              AND COALESCE(cg.status, g.status, '') NOT IN ('deleted','deleted_by_creator')
                              AND COALESCE(cg.hidden, g.hidden, 0)=0
                              AND COALESCE(cg.banned, g.banned, 0)=0
                            ORDER BY datetime(mp.last_seen) DESC, mp.id DESC
                            LIMIT 5000
                        """,
                            (like_pat,),
                        ).fetchall()
                        cand_rows = [dict(r) for r in main_rows]

                        roster_count = 0
                        try:
                            oc = _osint_connect()
                            try:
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
                                    WHERE name_base = ? OR COALESCE(display_name,'') = ?
                                    ORDER BY datetime(last_seen) DESC, member_id DESC
                                    LIMIT 5000
                                """,
                                    (term, term),
                                ).fetchall()
                            finally:
                                oc.close()
                            roster_count = len(roster_rows)
                            cand_rows.extend(dict(r) for r in roster_rows)
                        except Exception as e:
                            log.warning(
                                "/osint roster DB query failed: %s", type(e).__name__
                            )

                        # Exclude rows from hidden/banned/deleted groups even
                        # if member rows predate the group being hidden.
                        try:
                            _blocked_gids = {
                                int(r["group_id"])
                                for r in conn.execute(
                                    "SELECT group_id FROM groups WHERE COALESCE(hidden,0)=1 "
                                    "OR COALESCE(banned,0)=1 OR status IN ('deleted','deleted_by_creator')"
                                ).fetchall()
                            }
                            if _blocked_gids:
                                cand_rows = [
                                    r
                                    for r in cand_rows
                                    if int(
                                        r.get("display_group_id")
                                        or r.get("raw_group_id")
                                        or 0
                                    )
                                    not in _blocked_gids
                                    and str(r.get("group_status") or "")
                                    not in ("deleted", "deleted_by_creator")
                                ]
                        except Exception:
                            pass

                        def _strip_suffix(n: str) -> str:
                            return re.sub(r"_\d+$", "", (n or "").strip())

                        exact_rows = [
                            r
                            for r in cand_rows
                            if _strip_suffix(r["display_name"]) == term
                        ]
                        log.info(
                            "/osint candidates contact=%s main=%d roster=%d exact=%d",
                            contact_id,
                            len(main_rows),
                            roster_count,
                            len(exact_rows),
                        )

                        # Group by profile fingerprint = (base_name, bio, content_hash).
                        # `image_file` is unique per member_id (SHA1 of member_id),
                        # so it cannot be used to identify "same picture across
                        # different groups". We need the SHA-256 of the file
                        # *bytes*. When the DB column image_hash is empty
                        # (true for ~98% of pre-fix rows) we compute it on the
                        # fly from disk and cache it for the rest of this
                        # process's lifetime.
                        import hashlib as _hashlib

                        _osint_hash_cache: dict = {}

                        def _content_hash(fname: str) -> str:
                            if not fname:
                                return ""
                            c = _osint_hash_cache.get(fname)
                            if c is not None:
                                return c
                            try:
                                safe = _safe_avatar_path(fname)
                                if safe is None or safe.stat().st_size > 2_000_000:
                                    h = ""
                                else:
                                    with safe.open("rb") as fh:
                                        h = _hashlib.sha256(
                                            fh.read(2_000_000)
                                        ).hexdigest()[:32]
                            except Exception:
                                h = ""
                            if len(_osint_hash_cache) > 1024:
                                _osint_hash_cache.clear()
                            _osint_hash_cache[fname] = h
                            return h

                        from collections import Counter, defaultdict

                        profile_buckets: dict = defaultdict(list)
                        for r in exact_rows:
                            bn = _strip_suffix(r["display_name"]).lower()
                            bio = (r["bio"] or "").strip()
                            img_hash = (r["image_hash"] or "").strip()
                            img_file = (r["image_file"] or "").strip()
                            if not img_hash and img_file:
                                img_hash = _content_hash(img_file)
                            # Marker "no_pfp" when the user has no picture at
                            # all — absence of a PFP is itself a discriminator
                            # (per project rule: PFP present vs absent =
                            # different profiles).
                            key = (
                                bn,
                                bio,
                                img_hash or ("no_pfp" if not img_file else img_file),
                            )
                            profile_buckets[key].append(r)

                        profiles_list = []
                        for (bn, bio, _img_key), members in profile_buckets.items():
                            name_counter: Counter = Counter()
                            actual_image_file = ""
                            for m in members:
                                name_counter[_strip_suffix(m["display_name"])] += 1
                                if not actual_image_file:
                                    _if = (m["image_file"] or "").strip()
                                    if _if and _if.startswith("member_"):
                                        actual_image_file = _if
                            primary_name = (
                                name_counter.most_common(1)[0][0]
                                if name_counter
                                else osint_query
                            )
                            gmap: dict = {}
                            for m in members:
                                gid = m["display_group_id"] or m["raw_group_id"]
                                gname = m["group_name"] or ""
                                # Deduplicate by group NAME (case-insensitive), not by gid.
                                # This prevents the same group appearing multiple times
                                # when the bot joined it with different links (duplicates).
                                gname_key = gname.lower().strip()
                                cur = gmap.get(gname_key)
                                if not cur or str(m["last_seen"] or "") > str(
                                    cur["last_seen"] or ""
                                ):
                                    gmap[gname_key] = {
                                        "group_name": gname,
                                        "last_seen": m["last_seen"] or "",
                                    }
                            groups_sorted = sorted(
                                gmap.values(),
                                key=lambda x: x["last_seen"] or "",
                                reverse=True,
                            )
                            profiles_list.append(
                                {
                                    "primary_name": primary_name,
                                    "bio": bio,
                                    "image_file": actual_image_file,
                                    "groups": groups_sorted,
                                    "group_count": len(groups_sorted),
                                }
                            )

                        profiles_list.sort(
                            key=lambda p: (-p["group_count"], p["primary_name"].lower())
                        )
                        total_profiles = len(profiles_list)

                        if total_profiles == 0:
                            conn.close()
                            await send_message(
                                self.ws,
                                chat_ref,
                                i18n.t(
                                    user_lang,
                                    "bot.osint_no_profile",
                                    query=osint_query,
                                ),
                            )
                        else:
                            conn.close()

                            # Header contains the localized "Found N profile(s)"
                            # text so the web-ui /api/recent_commands parser can
                            # still extract n_results for English replies.
                            header = i18n.t(
                                user_lang,
                                "bot.osint_results_header",
                                query=osint_query,
                                count=total_profiles,
                            )
                            await send_message(self.ws, chat_ref, header)

                            for idx, p in enumerate(profiles_list, 1):
                                bio_line = (
                                    i18n.t(user_lang, "bot.osint_bio", bio=p["bio"])
                                    if p["bio"]
                                    else i18n.t(user_lang, "bot.osint_bio_none")
                                )
                                pfp_line = (
                                    i18n.t(user_lang, "bot.osint_pfp_yes")
                                    if p["image_file"]
                                    else i18n.t(user_lang, "bot.osint_pfp_none")
                                )
                                gcount = p["group_count"]
                                glines = []
                                # NOTE: show ALL groups, not just 30.
                                # The 1800-char splitting handles long messages.
                                for gi, gr in enumerate(p["groups"], 1):
                                    glines.append(f"  {gi}. {gr['group_name']}")
                                more = ""
                                # Send the PFP FIRST when available — the SimpleX CLI
                                # queue gets saturated by burst send_message calls and
                                # silent /_send file timeouts followed. Putting the
                                # file before the descriptive text makes the picture
                                # actually arrive in the chat.
                                if p["image_file"]:
                                    _pfp_safe = _safe_avatar_path(p["image_file"])
                                    if _pfp_safe is not None:
                                        pfp_path = str(_pfp_safe)
                                        try:
                                            # Send as an IMAGE message, not as a generic file.
                                            # Even if some SimpleX clients render the embedded preview
                                            # badly, keeping msgContent.type="image" makes the PFP a
                                            # photo-style message with fileSource attached, not a plain
                                            # downloadable-file bubble.
                                            ok, m, _ = await self._send_image_to_chat(
                                                chat_ref,
                                                pfp_path,
                                                caption=i18n.t(
                                                    user_lang,
                                                    "bot.osint_pfp_caption",
                                                    name=p["primary_name"],
                                                    idx=idx,
                                                    total=total_profiles,
                                                ),
                                                contact_id=contact_id,
                                            )
                                            log.info(
                                                "/osint pfp sent profile_idx=%d ok=%s method=%s",
                                                idx,
                                                ok,
                                                m,
                                            )
                                        except Exception as e:
                                            log.warning(
                                                "/osint pfp send failed profile_idx=%d: %s",
                                                idx,
                                                type(e).__name__,
                                            )
                                        # Brief breathing room for the file event to flush
                                        # before we burst more text.
                                        await asyncio.sleep(0.5)
                                block = (
                                    i18n.t(
                                        user_lang,
                                        "bot.osint_profile_block",
                                        idx=idx,
                                        total=total_profiles,
                                        name=p["primary_name"],
                                        bio_line=bio_line,
                                        pfp_line=pfp_line,
                                        count=gcount,
                                        groups="\n".join(glines),
                                    )
                                    + more
                                )
                                if len(block) > 1800:
                                    chunks = [
                                        block[i : i + 1800]
                                        for i in range(0, len(block), 1800)
                                    ]
                                    for ch in chunks:
                                        await send_message(self.ws, chat_ref, ch)
                                        await asyncio.sleep(0.15)
                                else:
                                    await send_message(self.ws, chat_ref, block)
                                await asyncio.sleep(0.35)

                elif not text.startswith("/add"):
                    await send_message(
                        self.ws,
                        chat_ref,
                        i18n.t(user_lang, "bot.unknown_command"),
                    )
            # NOTE: recognize personal contact links (/a#) and reply clearly.
            # extract_simplex_links skips /a# links (address links) because they are not group links.
            # If the user sends only an /a# link in a DM, give a clear message instead of
            # treating it as a search query (which confusingly says "No groups found").
            elif (
                not links
                and text
                and re.search(
                    r"(https?://[^/\s]+/a#[A-Za-z0-9_-]+|simplex:/a#[A-Za-z0-9_-]+)",
                    text,
                    flags=re.IGNORECASE,
                )
            ):
                await send_message(
                    self.ws,
                    chat_ref,
                    i18n.t(user_lang, "bot.personal_contact_not_group"),
                    bypass_rate_limit=True,
                )
            elif links:
                # NOTE: capture bare links (without /add) from DMs.
                # Every link is saved and the bot tries to join it.
                # The user does not need to use /add explicitly.
                for link in links:
                    is_new = save_submitted_link(link, f"contact:{contact_id}")
                    conn = _connect()
                    contrib_count = conn.execute(
                        "SELECT COUNT(*) FROM submitted_links WHERE submitted_by = ? AND status NOT IN ('failed','failed_server','failed_quota','failed_channel','channel_ignored','error')",
                        (f"contact:{contact_id}",),
                    ).fetchone()[0]
                    conn.close()
                    if is_new:
                        msg = i18n.t(user_lang, "bot.link_added")
                    else:
                        msg = i18n.t(user_lang, "bot.link_known")
                    msg += "\n\n" + i18n.t(
                        user_lang, "bot.contributions", count=contrib_count
                    )
                    await send_message(self.ws, chat_ref, msg)
            else:
                # Extract -filterresults flag if present
                filter_b = False
                text_clean = text
                if re.search(r"(^|\s)-+filterresults(\s|$)", text, flags=re.IGNORECASE):
                    filter_b = True
                    text_clean = re.sub(
                        r"(^|\s)-+filterresults(\s|$)",
                        " ",
                        text,
                        flags=re.IGNORECASE,
                    ).strip()
                # NOTE: -hidedead flag — hide groups with no working link
                hide_dead_b = False
                if re.search(
                    r"(^|\s)-+hidedead(\s|$)", text_clean, flags=re.IGNORECASE
                ):
                    hide_dead_b = True
                    text_clean = re.sub(
                        r"(^|\s)-+hidedead(\s|$)",
                        " ",
                        text_clean,
                        flags=re.IGNORECASE,
                    ).strip()

                # Prevent looping on our own responses or system errors
                bot_prefixes = (
                    "🔍",
                    "Found ",
                    "🕷️",
                    "✅",
                    "❌",
                    "ℹ️",
                    "Unknown command",
                    "I'm the SimpleX Crawler Bot",
                    "!1",
                    "📋",
                    "📄",
                    "🆕",
                    "🔗",
                    "📌",
                    "Showing",
                    "No groups",
                    "No more",
                    "Use /",
                    "End of list",
                    "Bot contact",
                    "Hello, I'm your friendly",
                    "Report listing",
                )
                if any(text.startswith(p) for p in bot_prefixes):
                    return

                # NOTE: reset all_offsets on keyword search
                self.all_offsets[contact_id] = 0
                results, total = search_groups(
                    text_clean,
                    limit=DM_PAGE_SIZE,
                    contact_id=contact_id,
                    filter_blacklist=filter_b,
                    hide_dead=hide_dead_b,
                )
                if results:
                    await send_message(
                        self.ws,
                        chat_ref,
                        i18n.t(
                            user_lang,
                            "bot.search_found",
                            total=total,
                            query=text_clean,
                            shown=len(results),
                        ),
                    )
                    for r in results:
                        await send_message(
                            self.ws, chat_ref, self._format_result(r, user_lang)
                        )
                        await asyncio.sleep(0.15)
                    if total > len(results):
                        await send_message(
                            self.ws,
                            chat_ref,
                            i18n.t(user_lang, "bot.search_more"),
                        )
                else:
                    await send_message(
                        self.ws,
                        chat_ref,
                        i18n.t(
                            user_lang,
                            "bot.search_none",
                            query=text_clean[:100],
                        ),
                    )

    def _format_result(self, r: dict, lang: str = i18n.DEFAULT_LOCALE) -> str:
        name = r.get("name", "?")
        desc = r.get("description", "")
        short_desc = r.get("short_descr", "")
        discovered = r.get("discovered_at", i18n.t(lang, "bot.fmt_recently"))
        if discovered and " " in discovered:
            discovered = discovered.split(" ")[0]
        ctype = community.normalize_community_type(r.get("community_type"))
        if ctype == community.COMMUNITY_CHANNEL:
            entry = i18n.t(lang, "bot.fmt_channel_header", name=name)
        elif ctype == community.COMMUNITY_GROUP:
            entry = i18n.t(lang, "bot.fmt_group_header", name=name)
        else:
            entry = i18n.t(lang, "bot.fmt_community_header", name=name)
        if r.get("full_name"):
            entry += f" ({r['full_name']})"
        if short_desc:
            entry += f"\n{short_desc}"
        if desc and desc != short_desc:
            entry += f"\n{desc}"
        if desc or short_desc:
            entry += "\n"

        entry += "\n" + i18n.t(
            lang,
            "bot.fmt_added",
            date=discovered,
            gid=r.get("group_id") or r.get("id", 0),
        )
        _m42 = r.get("msg_42h", 0) or 0
        if _m42 >= 100:
            _m42_markup = f"!2 {_m42}!"
        elif _m42 >= 10:
            _m42_markup = f"!3 {_m42}!"
        elif _m42 >= 1:
            _m42_markup = f"!4 {_m42}!"
        else:
            _m42_markup = "!1 0!"
        entry += "\n" + i18n.t(lang, "bot.fmt_messages", count=_m42_markup)
        count_known = bool(r.get("member_count_known")) or int(
            r.get("member_count", 0) or 0
        ) > 0
        if r.get("status") in ("pending_review", "pending_approval") or not count_known:
            label = (
                "bot.fmt_subscribers_na"
                if ctype == community.COMMUNITY_CHANNEL
                else "bot.fmt_members_na"
            )
            entry += "\n" + i18n.t(
                lang, label, status=r.get("status") or "unknown"
            )
        else:
            _mc = r.get("member_count", 0) or 0
            if _mc >= 100:
                _mc_markup = f"!2 {_mc}!"
            elif _mc >= 10:
                _mc_markup = f"!3 {_mc}!"
            elif _mc >= 1:
                _mc_markup = f"!4 {_mc}!"
            else:
                _mc_markup = "!1 0!"
            label = (
                "bot.fmt_subscribers"
                if ctype == community.COMMUNITY_CHANNEL
                else "bot.fmt_members"
            )
            entry += "\n" + i18n.t(lang, label, count=_mc_markup)

        conn = _connect()
        public_links: list[dict] = []
        gid = r.get("group_id")
        if gid:
            try:
                public_links = managed_links.public_links_for_group(
                    conn, int(gid), community_type=ctype
                )
            except Exception as exc:
                log.debug("public links lookup failed: %s", type(exc).__name__)
        conn.close()
        seen_links: set[str] = set()
        link_lines: list[str] = []
        for pl in public_links:
            lnk = (pl.get("short_link") or pl.get("full_link") or "").strip()
            if not lnk or lnk in seen_links:
                continue
            seen_links.add(lnk)
            role = community.normalize_join_role(
                pl.get("join_role"), pl.get("community_type") or ctype
            )
            role_label = i18n.t(lang, f"bot.join_role_{role}")
            link_lines.append(
                f"- {lnk} " + i18n.t(lang, "bot.fmt_join_as", role=role_label)
            )
            if len(link_lines) >= 10:
                break
        if link_lines:
            entry += "\n\n🔗 " + i18n.t(lang, "bot.fmt_links_header")
            entry += "\n" + "\n".join(link_lines)

        _gid = r.get("group_id", 0)
        if _gid:
            _conn_v = _connect()
            _lc = _conn_v.execute(
                "SELECT COUNT(*) FROM group_votes WHERE group_id=? AND vote='like'",
                (_gid,),
            ).fetchone()[0]
            _dc = _conn_v.execute(
                "SELECT COUNT(*) FROM group_votes WHERE group_id=? AND vote='dislike'",
                (_gid,),
            ).fetchone()[0]
            _conn_v.close()
            if _lc > 0 or _dc > 0:
                entry += f"\n{chr(0x1F44D)} {_lc}  {chr(0x1F44E)} {_dc}"
        return entry

    # ── Workers ────────────────────────────────────────────────────
    async def ping_worker(self):
        """Update last_ping timestamp in stats every 10 seconds.

        If crawler.db is locked persistently, the bot can appear alive while all
        DB-backed replies fail. After repeated lock failures, exit the process so
        the container restart policy releases any stuck SQLite connection.
        """
        consecutive_lock_errors = 0
        while self.running:
            try:
                conn = _connect()
                conn.execute("UPDATE stats SET last_ping=datetime('now') WHERE id=1")
                conn.commit()
                conn.close()
                consecutive_lock_errors = 0
                log.info("ping_worker heartbeat written")
            except Exception as e:
                msg = str(e).lower()
                if "database is locked" in msg or "database table is locked" in msg:
                    consecutive_lock_errors += 1
                    log.error(
                        "Ping worker DB_LOCK error #%d: %s", consecutive_lock_errors, e
                    )
                    if consecutive_lock_errors >= 6:
                        log.critical(
                            "Ping worker: crawler.db locked for ~60s; exiting so container restarts and releases locks"
                        )
                        os._exit(75)
                else:
                    consecutive_lock_errors = 0
                    log.error("Ping worker error: %s", e)
            await asyncio.sleep(10)

    async def event_loop(self):
        """Main event loop. Exits only on websocket close/error.
        SimpleX can be legitimately quiet for long periods; heartbeat_worker keeps the CLI connection alive,
        so a recv timeout must not force reconnect loops.
        """
        while self.running:
            try:
                raw = await asyncio.wait_for(self.ws.recv(), timeout=180)
            except TimeoutError:
                log.info("event_loop: no message from CLI in 180s; continuing")
                continue
            except websockets.exceptions.ConnectionClosed:
                log.warning("WebSocket connection closed by CLI")
                return
            except Exception as e:
                log.error("WebSocket recv error: %s", e)
                return
            try:
                msg = json.loads(raw)
                if not isinstance(msg, dict):
                    log.warning("Non-object JSON message from CLI")
                    continue
                corr_id = msg.get("corrId")
                if corr_id:
                    if not isinstance(corr_id, str):
                        corr_id = str(corr_id)
                    resp = msg.get("resp", {})
                    fut = self.pending_responses.get(corr_id)
                    if fut is not None:
                        if not fut.done():
                            fut.set_result(resp)
                        else:
                            log.debug(
                                "event_loop: duplicate late corrId=%s ignored", corr_id
                            )
                            if _lock_owned_by_corr == corr_id:
                                _release_cli_lock(corr_id)
                    else:
                        # Early command response: caller has sent the command but
                        # has not yet entered _wait_response(). Do not treat it as
                        # an async event; cache it for _wait_response().
                        self.orphan_responses[corr_id] = resp
                        if len(self.orphan_responses) > 200:
                            # Keep bounded; drop oldest-ish insertion order.
                            for k in list(self.orphan_responses.keys())[:50]:
                                self.orphan_responses.pop(k, None)
                        if _lock_owned_by_corr == corr_id:
                            # A caller timed out waiting for this response; free
                            # the command lock now that the CLI replied.
                            _release_cli_lock(corr_id)
                        log.debug(
                            "event_loop: cached early corrId response corr_id=%s type=%s",
                            corr_id,
                            resp.get("type")
                            if isinstance(resp, dict)
                            else type(resp).__name__,
                        )
                else:
                    # Do NOT await handle_event here. It can perform DB writes,
                    # searches and many /_send commands. Awaiting it blocks the
                    # sole WS reader and makes new DMs appear to "not arrive".
                    try:
                        self.event_queue.put_nowait(msg)
                    except asyncio.QueueFull:
                        self.event_queue_dropped += 1
                        et = (msg.get("resp") or {}).get("type", "?")
                        log.critical(
                            "event_loop: EVENT QUEUE FULL dropped=%d latest_type=%s",
                            self.event_queue_dropped,
                            et,
                        )
            except json.JSONDecodeError:
                log.warning("Non-JSON message from CLI")
            except Exception as e:
                log.error("Event loop error: %s", e)

    async def event_processor_worker(self):
        """Process queued CLI events outside the WebSocket recv loop.

        The recv loop only parses JSON and resolves corrIds / enqueues events.
        This worker does all slow work (DB, search, sending replies). If it is
        busy with a large /all or /osint response, new incoming events are still
        read from the CLI and queued instead of being lost/starved.
        """
        last_log = 0.0
        while self.running:
            try:
                msg = await self.event_queue.get()
                try:
                    await self.handle_event(msg)
                except Exception:
                    log.exception("event_processor_worker: handle_event error")
                finally:
                    self.event_queue.task_done()
                now = time.time()
                qsize = self.event_queue.qsize()
                if qsize and (now - last_log) > 30:
                    last_log = now
                    log.warning(
                        "event_processor_worker backlog role=%s qsize=%d dropped=%d",
                        self.role,
                        qsize,
                        self.event_queue_dropped,
                    )
            except asyncio.CancelledError:
                return
            except Exception as e:
                log.error("event_processor_worker fatal-ish error: %s", e)
                await asyncio.sleep(1)

    async def heartbeat_worker(self):
        """Every 60s keep the CLI WebSocket alive.

        Previously this sent `/_show_address 1`, but that command reads the
        profile from the CLI's SQLite DB. On a frontend whose chat_chat.db has
        grown large, that command can intermittently fail with
        "cannot start a transaction within a transaction" and adds load to
        the DB. A native WebSocket ping keeps the TCP/WS connection alive
        without touching the DB at all.
        """
        while self.running:
            await asyncio.sleep(60)
            try:
                pong_waiter = await self.ws.ping()
                await asyncio.wait_for(pong_waiter, timeout=20)
            except websockets.exceptions.ConnectionClosed:
                return
            except TimeoutError:
                log.warning("heartbeat_worker: ws ping timed out")
            except Exception as e:
                log.error("heartbeat_worker error: %s", e)

    # ── Outbox worker (sends queued messages) ─────────────────────
    async def outbox_worker(self):
        """Deliver pending role-matched outbox broadcasts every 2s.

        Scraper sends '#' targets; frontend sends '@' targets. A message is
        marked 'sent' only after client confirmation, otherwise 'failed' with
        last_error. Broadcast rows move pending -> running -> done via state
        queries.
        """
        while self.running:
            conn = None
            try:
                conn = _connect()
                # NOTE: track broadcast state (pending -> running -> done)
                # and start the next queued broadcast when the current one finishes.
                try:
                    # Mark oldest pending broadcast as running (if no running broadcast)
                    conn.execute("""
                        UPDATE broadcasts SET status='running', started_at=COALESCE(started_at, datetime('now'))
                        WHERE id = (
                            SELECT id FROM broadcasts WHERE status='pending'
                            AND NOT EXISTS (SELECT 1 FROM broadcasts WHERE status='running')
                            ORDER BY id ASC LIMIT 1
                        )
                    """)
                except Exception:
                    pass  # broadcasts table may not exist yet
                # Filter by role to prevent cross-account processing conflicts:
                # - scraper role processes groups (#)
                # - frontend role processes contacts (@)
                # Broadcast rows only run while their broadcast is 'running';
                # queued broadcasts wait until the running one finishes.
                prefix = "#%" if self.role == "scraper" else "@%"
                rows = conn.execute(
                    "SELECT id, target_ref, text, broadcast_id FROM outbox "
                    "WHERE status='pending' AND target_ref LIKE ? "
                    "AND (broadcast_id IS NULL OR broadcast_id IN "
                    "(SELECT id FROM broadcasts WHERE status='running')) "
                    "ORDER BY id LIMIT 5",
                    (prefix,),
                ).fetchall()
                for row in rows:
                    oid, target_ref, text = row["id"], row["target_ref"], row["text"]
                    try:
                        # NOTE: 'sent' ONLY if the client
                        # confirmed the send; otherwise 'failed' + visible reason.
                        _res = await send_message(
                            self.ws,
                            target_ref,
                            text,
                            prefix_maintenance=False,
                            bypass_rate_limit=True,
                        )
                        if isinstance(_res, dict) and _res.get("ok"):
                            conn.execute(
                                "UPDATE outbox SET status='sent', last_error='' WHERE id=?",
                                (oid,),
                            )
                        else:
                            _oerr = (
                                str(_res.get("error"))
                                if isinstance(_res, dict)
                                else None
                            ) or "no client confirmation"
                            log.warning(
                                "Outbox #%s NOT confirmed by client (%s): %s",
                                oid,
                                target_ref,
                                _oerr[:200],
                            )
                            conn.execute(
                                "UPDATE outbox SET status='failed', last_error=? WHERE id=?",
                                (
                                    _oerr[:300],
                                    oid,
                                ),
                            )
                    except Exception as e:
                        log.error("Outbox send error: %s", type(e).__name__)
                        conn.execute(
                            "UPDATE outbox SET status='failed', last_error=? WHERE id=?",
                            (
                                redact_sensitive_text(str(e), 300),
                                oid,
                            ),
                        )
                # NOTE: mark broadcast as done when all its outbox items are processed
                try:
                    conn.execute("""
                        UPDATE broadcasts SET status='done', finished_at=datetime('now')
                        WHERE status='running'
                          AND NOT EXISTS (
                            SELECT 1 FROM outbox
                            WHERE broadcast_id = broadcasts.id
                              AND status = 'pending'
                          )
                    """)
                    # Also mark broadcasts with no outbox items (edge case) as done
                    conn.execute("""
                        UPDATE broadcasts SET status='done', finished_at=datetime('now')
                        WHERE status='running'
                          AND total = 0
                    """)
                except Exception:
                    pass
                conn.commit()
            except Exception as e:
                log.error("Outbox worker error: %s", e)
            finally:
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass
            await asyncio.sleep(2)

    async def notify_delivery_worker(self):
        """Deliver /notify notifications (notify_outbox, written by the process
        that sees the event: usually the scraper).

        Matching is EVENT-DRIVEN (it happens at the exact moment of
        discovery/update); this worker delivers the queue every 2s, the same
        pace as the existing broadcast outbox. Failures are retried; after
        100 failed delivery attempts a row is marked 'dead' to avoid retrying
        forever on an unreachable contact.
        """
        while self.running:
            try:
                conn = _connect()
                try:
                    rows = conn.execute(
                        "SELECT id, contact_id, text FROM notify_outbox WHERE status='pending' ORDER BY id LIMIT 5"
                    ).fetchall()
                finally:
                    conn.close()
                for row in rows:
                    try:
                        conn_chk = _connect()
                        try:
                            c_row = conn_chk.execute(
                                "SELECT COALESCE(ignored,0) AS ignored, "
                                "COALESCE(hidden,0) AS hidden, "
                                "COALESCE(closed_at,'') AS closed_at "
                                "FROM contacts WHERE contact_id=?",
                                (row["contact_id"],),
                            ).fetchone()
                        finally:
                            conn_chk.close()
                        if c_row and (
                            c_row["ignored"] or c_row["hidden"] or c_row["closed_at"]
                        ):
                            conn_dead = _connect()
                            try:
                                conn_dead.execute(
                                    "UPDATE notify_outbox SET status='dead' WHERE id=?",
                                    (row["id"],),
                                )
                                conn_dead.commit()
                            finally:
                                conn_dead.close()
                            continue
                        res = await send_message(
                            self.ws,
                            f"@{row['contact_id']}",
                            row["text"],
                            prefix_maintenance=False,
                            bypass_rate_limit=True,
                        )
                        if not (isinstance(res, dict) and res.get("ok")):
                            raise RuntimeError("notify send not confirmed")
                        conn = _connect()
                        conn.execute(
                            "UPDATE notify_outbox SET status='sent' WHERE id=?",
                            (row["id"],),
                        )
                        conn.commit()
                        conn.close()
                    except Exception as e:
                        log.error(
                            "Notify delivery error id=%s: %s",
                            row["id"],
                            redact_sensitive_text(str(e), 200),
                        )
                        try:
                            conn = _connect()
                            conn.execute(
                                "UPDATE notify_outbox SET attempts=attempts+1, "
                                "status=CASE WHEN attempts+1>=100 THEN 'dead' ELSE 'pending' END WHERE id=?",
                                (row["id"],),
                            )
                            conn.commit()
                            conn.close()
                        except Exception:
                            pass
                        await asyncio.sleep(1)
            except Exception as e:
                log.error("Notify delivery worker error: %s", e)
            await asyncio.sleep(2)

    async def captcha_answer_worker(self):
        """Poll for captcha answer flag files. When /app/data/captcha_answers/captcha_answer_{gid} exists,
        send the answer text to the group's memberSupport chat."""
        import glob as _glob

        flag_dir = os.getenv(
            "CAPTCHA_ANSWER_FLAG_DIR",
            os.path.join(
                os.path.dirname(DB_PATH) if DB_PATH else "/app/data", "captcha_answers"
            ),
        )
        while self.running:
            try:
                flags = _glob.glob(os.path.join(flag_dir, "captcha_answer_*"))
                for flag_path in flags:
                    try:
                        try:
                            if os.path.getsize(flag_path) > 8192:
                                raise ValueError("captcha answer flag too large")
                        except OSError:
                            continue
                        data = await asyncio.to_thread(_read_json_file, flag_path)
                        group_id = (
                            data.get("group_id") if isinstance(data, dict) else None
                        )
                        answer = (
                            data.get("answer", "") if isinstance(data, dict) else ""
                        )
                        if not isinstance(answer, str) or not isinstance(
                            group_id, (int, str)
                        ):
                            raise TypeError("invalid captcha answer payload")
                        answer = answer.strip()[:1000]
                        try:
                            group_id = int(group_id)
                        except (TypeError, ValueError):
                            group_id = 0
                        if group_id and answer:
                            # Own member-support scope of the pending member: the
                            # pinned CLI expects #<gid>(_support) without a member id.
                            chat_ref = f"#{group_id}(_support)"
                            log.info("Sending captcha answer to %s", chat_ref)
                            res = await send_message(
                                self.ws,
                                chat_ref,
                                answer,
                                bypass_rate_limit=True,
                                prefix_maintenance=False,
                            )
                            if not (isinstance(res, dict) and res.get("ok")):
                                log.warning(
                                    "Captcha answer not confirmed for group #%s",
                                    group_id,
                                )
                        os.remove(flag_path)
                    except Exception as e:
                        log.error("Captcha answer flag error: %s", e)
                        try:
                            os.remove(flag_path)
                        except OSError:
                            pass
            except Exception as e:
                log.error("captcha_answer_worker error: %s", e)
            await asyncio.sleep(3)

    # ── Delete worker: purges old messages from SimpleX via API ───
    async def prune_worker(self):
        """Periodically prune old stored messages from app DB while preserving recent analytics window."""
        while self.running:
            try:
                prune_messages()
            except Exception as e:
                log.error("Prune worker error: %s", e)
            await asyncio.sleep(MSG_PRUNE_INTERVAL)

    async def delete_worker(self):
        """Periodically delete processed messages from the SimpleX CLI.

        The CLI is transport-only; crawler.db is the durable archive used by the
        WebUI. Important reliability details:
        - Do NOT keep a crawler.db connection open while awaiting CLI responses.
        - Do NOT mark deleted_from_cli=1 until the CLI confirms (or returns a
          harmless not-found/empty error). The previous implementation marked
          success immediately after send_cmd(), so failed deletes left CLI items
          behind forever and recreated outbound backlog.
        - Run for BOTH scraper and frontend.
        """
        while self.running:
            await asyncio.sleep(20)
            rows = []
            try:
                conn = _connect()
                try:
                    rows = conn.execute(
                        """
                        SELECT id, chat_item_id, group_id, contact_id
                        FROM messages
                        WHERE chat_item_id IS NOT NULL
                          AND deleted_from_cli = 0
                          AND COALESCE(sender,'') != 'Bot'
                        ORDER BY id ASC
                        LIMIT ?
                    """,
                        (DELETE_BATCH,),
                    ).fetchall()
                finally:
                    conn.close()
            except Exception as e:
                log.error("Delete worker DB fetch error: %s", type(e).__name__)
                continue

            if not rows:
                continue

            ok_ids = []
            failed = 0
            for row in rows:
                mid = row["id"]
                item_id = row["chat_item_id"]
                ref = ""
                if row["group_id"]:
                    try:
                        ref = f"#{int(row['group_id'])}"
                    except (TypeError, ValueError):
                        ref = ""
                elif row["contact_id"]:
                    try:
                        ref = f"@{int(row['contact_id'])}"
                    except (TypeError, ValueError):
                        ref = ""
                else:
                    ok_ids.append(mid)
                    continue
                item_id_s = str(item_id)
                try:
                    _del_cmd = build_delete_item_command(ref, item_id_s)
                except ValueError:
                    ok_ids.append(mid)
                    continue
                try:
                    corr = await send_cmd(self.ws, _del_cmd)
                    resp = await self._wait_response(corr, timeout=12)
                    if resp is None:
                        # Timeout is not success. Try again later; do not lie to crawler.db.
                        failed += 1
                        log.debug(
                            "delete_worker: timeout deleting %s %s", ref, item_id_s
                        )
                    elif _is_error_response(resp):
                        low = json.dumps(resp, default=str).lower()
                        if (
                            "not found" in low
                            or "notfound" in low
                            or "empty" in low
                            or "no chat item" in low
                        ):
                            ok_ids.append(mid)
                        else:
                            failed += 1
                            log.debug(
                                "delete_worker: CLI error deleting %s %s: %s",
                                ref,
                                item_id_s,
                                redact_sensitive_text(low, 300),
                            )
                    else:
                        ok_ids.append(mid)
                except Exception as e:
                    failed += 1
                    log.debug(
                        "delete_worker: exception deleting %s %s: %s",
                        ref,
                        item_id_s,
                        type(e).__name__,
                    )
                # Do not flood the CLI with delete commands; it shares the same pipeline as receives/sends.
                await asyncio.sleep(0.05)

            if ok_ids:
                try:
                    conn = _connect()
                    try:
                        placeholders = ",".join("?" for _ in ok_ids)
                        conn.execute(
                            f"UPDATE messages SET deleted_from_cli=1 WHERE id IN ({placeholders})",
                            ok_ids,
                        )
                        conn.commit()
                    finally:
                        conn.close()
                    log.info(
                        "delete_worker: confirmed deleted %d CLI item(s), failed=%d",
                        len(ok_ids),
                        failed,
                    )
                except Exception as e:
                    log.error("Delete worker DB update error: %s", e)
            elif failed:
                log.info("delete_worker: no confirmed deletes, failed=%d", failed)

    async def reconcile_leaving_from_cli(self):
        """Refresh SimpleX groups and mark rows left when CLI confirms memberStatus left/removed.
        This runs after batches of /_leave commands; it prevents the UI from being stuck on 'leaving'.
        """
        try:
            groups_cmd = f"/_groups {self.user_id}" if self.user_id else "/_groups"
            cid = await send_cmd(self.ws, groups_cmd)
            resp = await self._wait_response(cid, timeout=20)
            if not resp or resp.get("type") != "groupsList":
                return 0
            groups = resp.get("groups", [])
            if not isinstance(groups, list):
                groups = []
            changed = 0
            for gi in groups:
                if not isinstance(gi, dict):
                    continue
                try:
                    gid = int(gi.get("groupId"))
                except (TypeError, ValueError):
                    continue
                membership = gi.get("membership", {}) or {}
                if not isinstance(membership, dict):
                    membership = {}
                ms = (
                    membership.get("memberStatus", "")
                    or membership.get("status", "")
                    or ""
                )
                if ms in ("left", "removed", "deleted"):
                    conn = _connect()
                    try:
                        cur = conn.execute(
                            "UPDATE groups SET status='left', membership_status=?, last_updated=datetime('now') WHERE group_id=? AND status='leaving'",
                            (ms, gid),
                        )
                        changed += cur.rowcount
                        conn.commit()
                    finally:
                        conn.close()
            if changed:
                log.info("reconcile_leaving_from_cli: marked left=%s", changed)
            return changed
        except Exception as e:
            log.warning("reconcile_leaving_from_cli failed: %s", e)
            return 0

    async def reconcile_leaving_from_simplex_db(self):
        """Confirm 'leaving' rows against CLI truth, via API on PostgreSQL.

        SQLite mode delegates to reconcile_leaving_from_simplex_db_sync
        (read-only CLI DB inspection); PostgreSQL has no CLI SQLite DB and uses
        the official /_groups API through reconcile_leaving_from_cli instead.
        """
        # PostgreSQL-backed SimpleX Chat has no local SQLite DB to inspect;
        # use the official /_groups API to reconcile membership state.
        if db_layer.is_postgres():
            return await self.reconcile_leaving_from_cli()
        try:
            changed = await asyncio.to_thread(reconcile_leaving_from_simplex_db_sync)
            if changed:
                log.info("reconcile_leaving_from_simplex_db: marked left=%s", changed)
            return changed
        except Exception as e:
            log.warning("reconcile_leaving_from_simplex_db failed: %s", e)
            return 0

    async def command_worker(self):
        """Worker that executes raw CLI commands from the DB without holding DB locks while awaiting.
        Uses in_progress claims, attempt counters and stale recovery.
        """
        processed_since_reconcile = 0
        while self.running:
            try:
                if self.indexing:
                    await asyncio.sleep(2)
                    continue
                conn = _connect()
                # Recover stale commands from killed/reconnected workers.
                conn.execute("""
                    UPDATE commands SET status='pending'
                    WHERE status='in_progress'
                      AND datetime(COALESCE(processing_started_at, created_at)) < datetime('now','-2 minutes')
                """)
                # Retire leave commands for groups already known left/deleted.
                # NOTE: retire applies ONLY to CONFIRMED left rows
                # by the client (membership left/removed/deleted/rejected) or rows
                # deleted/deleted_by_creator. Before, it also retired /_leave of rows
                # optimistically marked 'left' (the webui did that!):
                # the command was discarded WITHOUT ever being sent to the client
                # and the bot stayed in the group (the queued command had attempts=0,
                # 'already_left_or_deleted'). 'leaving' is never retired.
                conn.execute("""
                    UPDATE commands
                    SET status='executed', last_error='already_left_or_deleted'
                    WHERE status IN ('pending','in_progress')
                      AND command LIKE '/_leave #%'
                      AND CAST(REPLACE(command, '/_leave #', '') AS INTEGER) IN (
                          SELECT group_id FROM groups
                          WHERE status IN ('deleted','deleted_by_creator')
                             OR (status='left' AND COALESCE(membership_status,'') IN ('left','removed','deleted','rejected'))
                      )
                """)
                row = conn.execute("""
                    SELECT id, command, COALESCE(attempts,0) AS attempts
                    FROM commands
                    WHERE status='pending'
                    ORDER BY CASE WHEN command LIKE '/_leave #%' THEN 1 ELSE 0 END, id LIMIT 1
                """).fetchone()
                if row:
                    conn.execute(
                        """
                        UPDATE commands
                        SET status='in_progress', processing_started_at=datetime('now'), attempts=COALESCE(attempts,0)+1
                        WHERE id=? AND status='pending'
                    """,
                        (row["id"],),
                    )
                    conn.commit()
                conn.close()
                if not row:
                    if processed_since_reconcile:
                        await self.reconcile_leaving_from_simplex_db()
                        processed_since_reconcile = 0
                    await asyncio.sleep(2)
                    continue

                cmd_id, command, attempts = (
                    row["id"],
                    row["command"],
                    row["attempts"] or 0,
                )
                is_leave_cmd = str(command).strip().startswith("/_leave")
                try:
                    log.info(
                        "Executing background command id=%s kind=%s",
                        cmd_id,
                        str(command).split(" ", 1)[0],
                    )
                    cid = await send_cmd(self.ws, command)
                    new_status = "executed"
                    last_error = "sent_no_wait" if is_leave_cmd else ""
                    if not is_leave_cmd:
                        resp = await self._wait_response(cid, timeout=8)
                        if resp and _is_error_response(resp):
                            last_error = redact_sensitive_text(
                                json.dumps(resp, default=str), 300
                            )
                            log.warning(
                                "Background command failed id=%s resp=%s",
                                cmd_id,
                                redact_sensitive_text(last_error, 200),
                            )
                            new_status = "failed"
                    # For /_leave, do not wait on corrId. Some SimpleX versions apply the leave but do not
                    # reply quickly; waiting/flooding was stalling the CLI and live feed.
                    conn2 = _connect()
                    conn2.execute(
                        "UPDATE commands SET status=?, last_error=? WHERE id=?",
                        (new_status, last_error, cmd_id),
                    )
                    conn2.commit()
                    conn2.close()
                    processed_since_reconcile += 1
                    # NOTE: after EVERY executed /_leave, re-read
                    # the client's truth (chat_chat.db) immediately and align the row:
                    # leaving -> left (actually left) or leaving -> joined/
                    # pending (the client did NOT leave: the webui must show it).
                    if is_leave_cmd:
                        await asyncio.sleep(1.0)
                        await self.reconcile_leaving_from_simplex_db()
                        processed_since_reconcile = 0
                    if processed_since_reconcile >= (10 if is_leave_cmd else 25):
                        await self.reconcile_leaving_from_simplex_db()
                        processed_since_reconcile = 0
                except Exception as e:
                    log.error(
                        "Command execution error id=%s: %s",
                        cmd_id,
                        redact_sensitive_text(str(e), 200),
                    )
                    try:
                        conn2 = _connect()
                        # Retry websocket-level failures a few times; stop after a
                        # bounded number of attempts to avoid infinite loops.
                        if str(command).strip().startswith("/_leave") and attempts >= 3:
                            conn2.execute(
                                "UPDATE commands SET status='executed', last_error=? WHERE id=?",
                                (redact_sensitive_text(str(e), 300), cmd_id),
                            )
                        elif attempts >= 5:
                            conn2.execute(
                                "UPDATE commands SET status='failed', last_error=? WHERE id=?",
                                (redact_sensitive_text(str(e), 300), cmd_id),
                            )
                        else:
                            conn2.execute(
                                "UPDATE commands SET status='pending', last_error=? WHERE id=?",
                                (redact_sensitive_text(str(e), 300), cmd_id),
                            )
                        conn2.commit()
                        conn2.close()
                    except Exception as db_err:
                        log.error(
                            "Command worker failed to persist retry id=%s: %s",
                            cmd_id,
                            db_err,
                        )
                    await asyncio.sleep(3)
            except Exception as e:
                log.error("Command worker error: %s", e)
                await asyncio.sleep(2)
            await asyncio.sleep(
                LEAVE_COMMAND_INTERVAL_SECONDS
                if "is_leave_cmd" in locals() and is_leave_cmd
                else 0.2
            )

    async def index_worker(self):
        """Refresh groups periodically (5 min) or immediately when requested.

        A force-rejoin on an active link sets ``_profile_refresh_requested`` so
        the refresh happens within ~5s instead of waiting for the full period.
        """
        while self.running:
            waited = 0
            while self.running and waited < 300:
                if self._profile_refresh_requested:
                    break
                await asyncio.sleep(5)
                waited += 5
            if not self.running:
                break
            self._profile_refresh_requested = False
            try:
                await self._index_all_groups()
            except Exception as e:
                log.error("index_worker error: %s", e)

    async def stale_review_worker(self):
        """Every 5 min, check for groups stuck pending >2h and force a re-index."""
        while self.running:
            await asyncio.sleep(
                300
            )  # 5 min - prevent duplicate_of cycles from lingering
            try:
                conn = _connect()
                try:
                    # Find groups in pending_review for over 2 hours
                    stale = conn.execute(
                        "SELECT g.group_id, g.status, g.last_updated "
                        "FROM groups g "
                        "WHERE g.status IN ('pending_review', 'pending_approval') "
                        "AND datetime(g.last_updated) < datetime('now', '-2 hours')"
                    ).fetchall()
                    if stale:
                        for sr in stale:
                            log.info(
                                "stale_review_worker: group #%s has been in %s since %s, triggering re-index",
                                sr["group_id"],
                                sr["status"],
                                sr["last_updated"],
                            )
                        # Force a full re-index which will run the existing stale detection
                        await self._index_all_groups()
                    else:
                        log.debug("stale_review_worker: no stale pending groups found")
                finally:
                    conn.close()
            except Exception as e:
                log.error("stale_review_worker error: %s", e)

    async def _mark_osint_group_index(
        self,
        gid: int,
        group_name: str = "",
        count: int = 0,
        status: str = "ok",
        last_error: str = "",
    ):
        try:
            oc = _osint_connect()
            try:
                oc.execute(
                    """
                    INSERT INTO osint_index_state (group_id, group_name, last_indexed_at, members_count, status, last_error)
                    VALUES (?, ?, datetime('now'), ?, ?, ?)
                    ON CONFLICT(group_id) DO UPDATE SET
                        group_name=excluded.group_name,
                        last_indexed_at=excluded.last_indexed_at,
                        members_count=excluded.members_count,
                        status=excluded.status,
                        last_error=excluded.last_error
                """,
                    (
                        gid,
                        group_name or "",
                        int(count or 0),
                        status,
                        (last_error or "")[:500],
                    ),
                )
                oc.commit()
            finally:
                oc.close()
        except Exception as e:
            log.warning("_mark_osint_group_index #%s failed: %s", gid, e)

    def _get_group_meta_for_osint(self, gid: int) -> dict:
        """Small read-only lookup from crawler.db for group display metadata."""
        try:
            conn = _connect()
            try:
                row = conn.execute(
                    """
                    SELECT g.group_id AS raw_group_id,
                           COALESCE(cg.group_id, g.group_id) AS display_group_id,
                           COALESCE(NULLIF(cg.name,''), NULLIF(g.name,''), 'Group #' || g.group_id) AS group_name,
                           COALESCE(cg.status, g.status, 'unknown') AS group_status
                    FROM groups g
                    LEFT JOIN groups cg ON cg.group_id = COALESCE(g.duplicate_of_group_id, g.group_id)
                    WHERE g.group_id=?
                """,
                    (gid,),
                ).fetchone()
            finally:
                conn.close()
            if row:
                return dict(row)
        except Exception as e:
            log.warning("_get_group_meta_for_osint #%s failed: %s", gid, e)
        return {
            "raw_group_id": gid,
            "display_group_id": gid,
            "group_name": f"Group #{gid}",
            "group_status": "unknown",
        }

    async def _index_group_members(self, gid: int) -> int:
        """Index the FULL member roster of one group into the OSINT roster tables.

        Important: this intentionally does NOT write to the live message/group
        tables. The first implementation wrote every roster member into
        member_presence and could lock crawler.db long enough to stop DM replies.
        The dedicated roster tables (a separate SQLite DB in default SQLite
        mode, separate tables in optional PostgreSQL) isolate heavy backfills
        from live traffic.
        """
        meta = self._get_group_meta_for_osint(gid)
        group_name = meta.get("group_name", "") or f"Group #{gid}"
        t0 = time.time()
        try:
            cid = await send_cmd(self.ws, f"/_members #{gid}")
            resp = await self._wait_response(cid, timeout=90)
        except Exception as e:
            err = f"cmd error: {e}"
            log.warning("_index_group_members #%s (%s): %s", gid, group_name, err)
            await self._mark_osint_group_index(gid, group_name, 0, "error", err)
            return 0
        if not isinstance(resp, dict) or resp.get("type") != "groupMembers":
            err = (resp.get("message") if isinstance(resp, dict) else "") or (
                resp.get("type") if isinstance(resp, dict) else "no response"
            )
            log.info(
                "_index_group_members #%s (%s): no roster resp=%s",
                gid,
                group_name,
                str(err)[:200],
            )
            await self._mark_osint_group_index(gid, group_name, 0, "skip", str(err))
            return 0

        resp_group = resp.get("group", {}) or {}
        if not isinstance(resp_group, dict):
            resp_group = {}
        members = resp_group.get("members", []) or []
        if not isinstance(members, list):
            members = []
        now = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S")
        rows = []
        for i, mm in enumerate(members, 1):
            try:
                if not isinstance(mm, dict):
                    continue
                prof = mm.get("memberProfile", {}) or {}
                if not isinstance(prof, dict):
                    prof = {}
                m_name = prof.get("displayName", "") or ""
                if not m_name:
                    continue
                member_id = mm.get("memberId") or mm.get("groupMemberId")
                if not member_id:
                    member_id = (
                        "noid:"
                        + hashlib.sha1(
                            f"{gid}:{m_name}:{prof.get('profileId', '')}".encode()
                        ).hexdigest()[:24]
                    )
                full = prof.get("fullName", "") or ""
                bio = prof.get("description", "") or prof.get("shortDescr", "") or ""
                status = mm.get("memberStatus", "") or ""
                image_raw = prof.get("image", "") or ""
                image_file, image_hash = (
                    save_member_avatar(member_id, image_raw)
                    if (image_raw and member_id)
                    else ("", "")
                )
                rows.append(
                    (
                        str(member_id),
                        int(gid),
                        int(meta.get("display_group_id") or gid),
                        group_name,
                        meta.get("group_status", "") or "unknown",
                        sanitize(m_name),
                        _base_member_name(m_name),
                        sanitize(full),
                        sanitize(bio, 2000),
                        image_file,
                        image_hash,
                        now,
                        status,
                        "roster",
                    )
                )
            except Exception as e:
                log.debug(
                    "_index_group_members #%s: member error %s", gid, type(e).__name__
                )
            if i % 500 == 0:
                await asyncio.sleep(0)

        if not rows:
            await self._mark_osint_group_index(gid, group_name, 0, "ok", "empty roster")
            return 0
        try:
            oc = _osint_connect()
            try:
                oc.executemany(
                    """
                    INSERT INTO osint_members (
                        member_id, group_id, display_group_id, group_name, group_status,
                        display_name, name_base, full_name, bio, image_file, image_hash,
                        last_seen, last_status, source
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(member_id, group_id) DO UPDATE SET
                        display_group_id=excluded.display_group_id,
                        group_name=excluded.group_name,
                        group_status=excluded.group_status,
                        display_name=excluded.display_name,
                        name_base=excluded.name_base,
                        full_name=CASE WHEN excluded.full_name!='' THEN excluded.full_name ELSE osint_members.full_name END,
                        bio=CASE WHEN excluded.bio!='' THEN excluded.bio ELSE osint_members.bio END,
                        image_file=CASE WHEN excluded.image_file!='' THEN excluded.image_file ELSE osint_members.image_file END,
                        image_hash=CASE WHEN excluded.image_hash!='' THEN excluded.image_hash ELSE osint_members.image_hash END,
                        last_seen=excluded.last_seen,
                        last_status=excluded.last_status,
                        source=excluded.source
                """,
                    rows,
                )
                oc.execute(
                    """
                    INSERT INTO osint_index_state (group_id, group_name, last_indexed_at, members_count, status, last_error)
                    VALUES (?, ?, datetime('now'), ?, 'ok', '')
                    ON CONFLICT(group_id) DO UPDATE SET
                        group_name=excluded.group_name,
                        last_indexed_at=excluded.last_indexed_at,
                        members_count=excluded.members_count,
                        status='ok',
                        last_error=''
                """,
                    (gid, group_name, len(rows)),
                )
                oc.commit()
            finally:
                oc.close()
        except Exception as e:
            err = f"osint db write error: {e}"
            log.error("_index_group_members #%s (%s): %s", gid, group_name, err)
            await self._mark_osint_group_index(gid, group_name, 0, "error", err)
            return 0
        log.info(
            "_index_group_members #%s (%s): upserted %d roster members in %.1fs",
            gid,
            group_name,
            len(rows),
            time.time() - t0,
        )
        return len(rows)

    async def member_index_worker(self):
        """Continuously backfill full group rosters into osint_roster.db in small batches.

        Safe by design:
        - writes only the OSINT roster tables (dedicated osint_roster.db on SQLite),
          never live group/message tables
        - processes at most MEMBER_INDEX_GROUPS_PER_PASS groups per batch
        - sleeps between groups and batches
        - skips groups indexed within MEMBER_INDEX_REINDEX_AFTER seconds
        """
        if not MEMBER_INDEX_ENABLED:
            log.info("member_index_worker: disabled by MEMBER_INDEX_ENABLED=0")
            return
        await asyncio.sleep(180)  # let startup/catchup settle first
        while self.running:
            try:
                # State from OSINT DB: when each group was last indexed.
                try:
                    oc = _osint_connect()
                    state_rows = oc.execute(
                        "SELECT group_id, last_indexed_at FROM osint_index_state"
                    ).fetchall()
                    oc.close()
                    state = {
                        int(r["group_id"]): (r["last_indexed_at"] or "")
                        for r in state_rows
                    }
                except Exception as e:
                    log.warning("member_index_worker: cannot read osint state: %s", e)
                    state = {}

                conn = _connect()
                rows = conn.execute("""
                    SELECT group_id, name, member_count, last_updated
                    FROM groups
                    WHERE status='joined' AND duplicate_of_group_id IS NULL
                      AND COALESCE(hidden,0)=0 AND COALESCE(banned,0)=0
                    ORDER BY member_count DESC, datetime(last_updated) DESC
                """).fetchall()
                conn.close()

                now_ts = int(time.time())
                due = []
                for r in rows:
                    gid = int(r["group_id"])
                    last = state.get(gid, "")
                    age = None
                    if last:
                        try:
                            age = now_ts - int(
                                datetime.strptime(last, "%Y-%m-%d %H:%M:%S")
                                .replace(tzinfo=UTC)
                                .timestamp()
                            )
                        except Exception:
                            age = None
                    if age is None or age >= MEMBER_INDEX_REINDEX_AFTER:
                        due.append(gid)
                batch = due[:MEMBER_INDEX_GROUPS_PER_PASS]
                if batch:
                    log.info(
                        "member_index_worker: indexing %d/%d due groups (batch size=%d)",
                        len(batch),
                        len(due),
                        MEMBER_INDEX_GROUPS_PER_PASS,
                    )
                    total = 0
                    for gid in batch:
                        if not self.running:
                            break
                        total += await self._index_group_members(gid)
                        await asyncio.sleep(MEMBER_INDEX_GROUP_SLEEP_SECONDS)
                    log.info(
                        "member_index_worker: batch done, upserted %d member rows",
                        total,
                    )
                else:
                    log.info(
                        "member_index_worker: no due groups; next check in %ss",
                        MEMBER_INDEX_BATCH_INTERVAL,
                    )
            except Exception as e:
                log.error("member_index_worker error: %s", e)
            slept = 0
            while self.running and slept < MEMBER_INDEX_BATCH_INTERVAL:
                step = min(30, MEMBER_INDEX_BATCH_INTERVAL - slept)
                await asyncio.sleep(step)
                slept += step

    async def directory_import_worker(self):
        """Periodically import links from directory.simplex.chat every 40 hours."""
        await asyncio.sleep(30)
        interval_seconds = 40 * 60 * 60
        while self.running:
            try:
                # If the bot restarted recently, do not import again unless the last
                # completed run is older than 40h. This keeps the effective cadence true.
                conn = _connect()
                row = conn.execute("""
                    SELECT finished_at FROM directory_import_runs
                    WHERE status='ok' AND finished_at IS NOT NULL
                    ORDER BY id DESC LIMIT 1
                """).fetchone()
                wait_seconds = 0
                if row and row["finished_at"]:
                    age = conn.execute(
                        "SELECT strftime('%s','now') - strftime('%s', ?)",
                        (row["finished_at"],),
                    ).fetchone()[0]
                    if age is not None and age < interval_seconds:
                        wait_seconds = interval_seconds - int(age)
                conn.close()
                if wait_seconds > 0:
                    log.info(
                        "directory_import_worker: next import in %.1f hours",
                        wait_seconds / 3600,
                    )
                    while self.running and wait_seconds > 0:
                        step = min(60, wait_seconds)
                        await asyncio.sleep(step)
                        wait_seconds -= step
                    if not self.running:
                        break

                log.info(
                    "directory_import_worker: starting import from directory.simplex.chat..."
                )
                loop = asyncio.get_event_loop()
                new_links = await loop.run_in_executor(None, _run_directory_import)
                log.info(
                    "directory_import_worker: imported %d new links from directory",
                    new_links,
                )
            except Exception as e:
                log.error("directory_import_worker error: %s", e)
                await asyncio.sleep(300)

    def _do_watchdog_reconnect(self, reason: str):
        """Reset counters and close WebSocket to force reconnect."""
        log.info("watchdog_reconnect: reason=%s", reason)
        self._cli_timeout_streak = 0
        self._zombie_tx_streak = 0
        self._cli_timeout_since = 0.0
        self._zombie_tx_since = 0.0
        try:
            if self.ws is not None:
                import asyncio

                asyncio.get_event_loop().create_task(self.ws.close())
        except Exception as e:
            log.warning("_do_watchdog_reconnect: error closing ws: %s", e)

    async def cli_watchdog_worker(self):
        """Monitor CLI responsiveness and force a WebSocket reconnect when stuck.

        The SimpleX CLI can get stuck in a SQLite transaction state where every
        command returns 'cannot start a transaction within a transaction' or simply
        times out. Manual `podman restart` was the old workaround. This worker
        detects the stuck state automatically and closes the WebSocket so that
        main() reconnects. The CLI entrypoint's own restart loop will clean any
        stale journal files and restart simplex-chat if needed.
        """
        # Thresholds: force reconnect after this many consecutive timeouts AND
        # after being stuck for at least this many seconds.
        STREAK_THRESHOLD = 4  # consecutive _wait_response timeouts
        DURATION_THRESHOLD = 90.0  # 90s of sustained unresponsiveness
        CHECK_INTERVAL = 15  # check every 15 seconds

        while self.running:
            await asyncio.sleep(CHECK_INTERVAL)
            # Check 1: timeout streak (CLI completely unresponsive)
            streak = self._cli_timeout_streak
            if streak >= STREAK_THRESHOLD:
                elapsed = time.time() - self._cli_timeout_since
                if elapsed >= DURATION_THRESHOLD:
                    log.error(
                        "cli_watchdog_worker: CLI unresponsive for %.0fs (streak=%d timeouts) — "
                        "closing WebSocket to force reconnect and CLI self-heal.",
                        elapsed,
                        streak,
                    )
                    self._do_watchdog_reconnect("timeout_streak")
                    return
            # Check 2: zombie transaction streak (CLI responds but every command fails)
            zstreak = self._zombie_tx_streak
            if zstreak >= 3:
                zelapsed = time.time() - self._zombie_tx_since
                if zelapsed >= 45.0:
                    log.error(
                        "cli_watchdog_worker: zombie transaction streak=%d for %.0fs — "
                        "closing WebSocket to force CLI restart.",
                        zstreak,
                        zelapsed,
                    )
                    # Write restart flag for entrypoint to pick up (per-port)
                    _write_zombie_flag(
                        f"watchdog_zombie_streak={zstreak} ts={time.time()}"
                    )
                    self._do_watchdog_reconnect("zombie_tx_streak")
                    return

    async def link_worker(self):
        """Process pending group links with limited parallelism.
        /connect returning without chatCmdError only means request/invitation sent; real state is set by group events.
        Fetches up to 5 links per cycle, processes with Semaphore(1) around /connect.
        Semaphore(1): only one in-flight /connect so userJoinedGroup can recover the
        exact SHORT link we submitted (SimpleX only echoes LONG viaGroupLinkUri).
        """
        _link_sem = asyncio.Semaphore(1)  # 1 in-flight: correct short-link association
        while self.running:
            rows = []
            conn = None
            try:
                conn = _connect()
                # Recover stale rows from killed/reconnected workers.
                conn.execute("""
                    UPDATE submitted_links
                    SET status='pending', processing_started_at=NULL,
                        last_error='processing_stale_retry',
                        next_attempt_at=datetime('now','+1 minute')
                    WHERE status='processing'
                      AND datetime(COALESCE(processing_started_at, submitted_at)) < datetime('now','-5 minutes')
                """)
                # NOTE: reset 'paused_sibling_in_flight' links back to 'pending'
                # when their in-flight sibling has resolved (no longer in processing/requested/connecting).
                # This unblocks the deferred links so the link_worker can retry them.
                unpaused = conn.execute("""
                    UPDATE submitted_links
                    SET status='pending', processing_started_at=NULL, last_error='sibling_resolved_or_5min', next_attempt_at=NULL
                    WHERE status='paused_sibling_in_flight'
                      AND group_link_id IS NOT NULL
                      AND group_link_id != ''
                      AND NOT EXISTS (
                          SELECT 1 FROM submitted_links s2
                          WHERE s2.group_link_id = submitted_links.group_link_id
                            AND s2.id != submitted_links.id
                            AND s2.status IN ('processing', 'requested', 'connecting')
                            AND datetime(COALESCE(s2.processing_started_at, s2.submitted_at)) > datetime('now','-5 minutes')
                      )
                      AND NOT EXISTS (
                          SELECT 1 FROM groups g
                          WHERE (g.group_link_id = submitted_links.group_link_id
                                 OR g.id IN (SELECT canonical_group_id FROM group_alias_links
                                             WHERE group_link_id = submitted_links.group_link_id))
                            AND g.status IN ('joined', 'pending_review', 'pending_approval')
                            AND COALESCE(g.membership_status, '') IN
                                ('connected', 'accepted', 'introduced', 'announced', 'pending_review', 'pending_approval', '')
                      )
                """).rowcount
                if unpaused:
                    log.info(
                        "link_worker: unpaused %d sibling_in_flight links (sibling resolved or >5min)",
                        unpaused,
                    )

                # NOTE: REMOVED the >5min connecting reset.
                # Links in 'connecting' are never dead before 21 days (see the source notes):
                # whoever created the link can come back online at any moment.
                # Only after 21 days is a connecting link marked failed
                # with last_error='connecting_timeout_21d' (already in link_worker).
                # Recovery of paused_sibling_in_flight is handled by the unpausing
                # step above (unpauses when the sibling resolved OR in-flight >5min).
                conn.execute("""
                    UPDATE submitted_links
                    SET status='failed', last_error='auth_or_invalid_link'
                    WHERE status IN ('pending','processing','requested','error')
                      AND (
                        lower(COALESCE(last_error,'')) LIKE '%auth%'
                        OR lower(COALESCE(last_error,'')) LIKE '%bad invitation%'
                        OR lower(COALESCE(last_error,'')) LIKE '%invalidconnreq%'
                        OR lower(COALESCE(last_error,'')) LIKE '%invalid connection request%'
                      )
                """)
                conn.execute(
                    """
                    UPDATE submitted_links
                    SET status='connecting', last_error=CASE WHEN COALESCE(last_error,'')='' THEN 'sentInvitation_pending' ELSE last_error END
                    WHERE status='requested'
                      AND datetime(COALESCE(processing_started_at, submitted_at)) < datetime('now', '-' || ? || ' minutes')
                """,
                    (REQUESTED_STALE_MINUTES,),
                )
                # Reset 'error'/'failed' links with TRANSIENT CLI/DB errors back to pending
                # These are never the link's fault - the CLI had a temporary SQLite issue
                # Reset ALL non-permanent errors back to pending.
                # NOTE: WHITELIST logic instead of BLACKLIST.
                # Before: it reset everything except permanent failures (dangerous -
                # unknown errors were retried infinitely).
                # Now: reset ONLY the known transient ones (DB errors + network errors).
                # Everything else stays failed. To retry manually, the operator
                # uses the 'Retry Server Errors' button in queue.html.
                #
                # KNOWN TRANSIENT ERRORS (automatically retried):
                # - database is locked / cannot start a transaction (DB under pressure)
                # - dBException / errorStore (generic DB error)
                # - BROKER NETWORK / SocksErrorConnectionRefused (Tor/network down)
                # - SMP QUOTA (server rate limiting, automatic backoff)
                # - timeout (temporary network issue, NOT connecting_timeout_21d which is permanent)
                #
                # EVERYTHING ELSE stays failed (including unknown errors).
                transient_reset = conn.execute(
                    """
                    UPDATE submitted_links
                    SET status='pending', processing_started_at=NULL,
                        next_attempt_at=datetime('now','+10 minutes')
                    WHERE status IN ('error', 'failed')
                      AND COALESCE(attempts,0) < ?
                      AND (
                        lower(COALESCE(last_error,'')) LIKE '%database is locked%'
                        OR lower(COALESCE(last_error,'')) LIKE '%cannot start a transaction%'
                        OR lower(COALESCE(last_error,'')) LIKE '%dbexception%'
                        OR lower(COALESCE(last_error,'')) LIKE '%errorstore%'
                        OR lower(COALESCE(last_error,'')) LIKE '%broker network%'
                        OR lower(COALESCE(last_error,'')) LIKE '%sockserror%'
                        OR lower(COALESCE(last_error,'')) LIKE '%connection refused%'
                        OR (lower(COALESCE(last_error,'')) LIKE '%timeout%'
                            AND lower(COALESCE(last_error,'')) NOT LIKE '%connecting_timeout%'
                            AND lower(COALESCE(last_error,'')) NOT LIKE '%timeout_permanent%'
                            AND lower(COALESCE(last_error,'')) NOT LIKE '%requested_timeout_max_attempts%')
                        OR lower(COALESCE(last_error,'')) LIKE '%network%'
                        OR lower(COALESCE(last_error,'')) LIKE '%processing_stale_retry%'
                      )
                """,
                    (JOIN_MAX_ATTEMPTS,),
                ).rowcount
                if transient_reset:
                    log.info(
                        "link_worker: reset %d links with transient errors back to pending (non-permanent only)",
                        transient_reset,
                    )

                exhausted_pending = conn.execute(
                    """
                    UPDATE submitted_links
                    SET status='error', last_error=CASE WHEN COALESCE(last_error,'')='' THEN 'max_attempts_reached' ELSE last_error END,
                        processing_started_at=NULL
                    WHERE status='pending'
                      AND COALESCE(attempts, 0) >= ?
                """,
                    (JOIN_MAX_ATTEMPTS,),
                ).rowcount
                if exhausted_pending:
                    log.info(
                        "link_worker: marked %s pending links as error due to max attempts",
                        exhausted_pending,
                    )
                # Do not auto-fail 'connecting': it means SimpleX accepted/sent an invitation
                # but no full group event was seen yet. Keep it visible in the UI as N/A.
                # However, fail connecting links whose group is now left/removed/deleted
                # (the bot was kicked/rejected but submitted_links wasn't updated).
                stale_connecting = conn.execute("""
                    UPDATE submitted_links
                    SET status='failed', last_error='group_left_or_removed'
                    WHERE status='connecting'
                      AND group_id IS NOT NULL
                      AND group_id IN (SELECT group_id FROM groups WHERE membership_status IN ('left','removed','deleted'))
                """).rowcount
                if stale_connecting:
                    log.info(
                        "link_worker: marked %s connecting links as failed (group left/removed)",
                        stale_connecting,
                    )

                # NOTE: SimpleX helloTimeout = 2 days (NOT 21).
                # After 2 days the HELLO is not accepted -> ERR CONN NOT_ACCEPTED.
                # The link is still technically valid (creator might come back online)
                # so it's marked as 'connecting_timeout_21d' (bot no-retry, but visible to users).
                ancient_connecting = conn.execute("""
                    UPDATE submitted_links
                    SET status='failed', last_error='connecting_timeout_21d'
                    WHERE status='connecting'
                      AND datetime(submitted_at) < datetime('now', '-21 days')
                """).rowcount
                # Fail connecting/requested links that return AUTH when retried
                auth_connecting = conn.execute("""
                    UPDATE submitted_links
                    SET status='failed', last_error='auth_from_connecting_retry'
                    WHERE status IN ('connecting', 'requested')
                      AND lower(COALESCE(last_error,'')) LIKE '%auth%'
                """).rowcount
                if auth_connecting:
                    log.info(
                        "link_worker: marked %d connecting/requested links as failed (AUTH)",
                        auth_connecting,
                    )
                if ancient_connecting:
                    log.info(
                        "link_worker: marked %s ancient connecting links as failed (>21d, SMP message expiration)",
                        ancient_connecting,
                    )

                # NOTE: retry connecting links stuck >30 min with no userJoinedGroup.
                # The link_worker only processes 'pending' links. 'connecting' links with
                # last_error='sentInvitation_pending' stuck for >30 min were never
                # retried → they stayed in connecting forever (or up to 21 days).
                # Bring them back to 'pending' to retry (max 3 attempts, then they stay connecting).
                stuck_connecting = conn.execute("""
                    UPDATE submitted_links
                    SET status='pending', processing_started_at=NULL,
                        last_error='connecting_stuck_retry',
                        next_attempt_at=datetime('now','+5 minutes')
                    WHERE status='connecting'
                      AND COALESCE(attempts, 0) < 3
                      AND datetime(COALESCE(processing_started_at, submitted_at)) < datetime('now','-30 minutes')
                """).rowcount
                if stuck_connecting:
                    log.info(
                        "link_worker: reset %d stuck connecting links to pending (>30min, attempts<3)",
                        stuck_connecting,
                    )
                # Timeout 'requested' links stuck >45 min with no userJoinedGroup event.
                # Mark those with >= 3 attempts as permanently failed so they don't block the queue infinitely.
                permanently_failed = conn.execute("""
                    UPDATE submitted_links
                    SET status='failed', last_error='requested_timeout_max_attempts'
                    WHERE status='requested'
                      AND COALESCE(attempts, 0) >= 3
                      AND datetime(COALESCE(processing_started_at, submitted_at)) < datetime('now','-45 minutes')
                """).rowcount
                if permanently_failed:
                    log.info(
                        "link_worker: marked %s requested links as permanently failed due to timeout",
                        permanently_failed,
                    )

                # Reset those with < 3 attempts back to 'pending' to retry.
                timed_out = conn.execute("""
                    UPDATE submitted_links
                    SET status='pending', processing_started_at=NULL,
                        last_error='requested_timeout',
                        next_attempt_at=datetime('now','+5 minutes')
                    WHERE status='requested'
                      AND COALESCE(attempts, 0) < 3
                      AND datetime(COALESCE(processing_started_at, submitted_at)) < datetime('now','-45 minutes')
                """).rowcount
                if timed_out:
                    log.info(
                        "link_worker: timed out %s stale 'requested' links back to pending",
                        timed_out,
                    )
                # Do not join while actual leave/delete commands are queued.
                pending_leave_cmds = conn.execute("""
                    SELECT COUNT(*) FROM commands
                    WHERE status='pending' AND (command LIKE '/_leave #%'
                                             OR command LIKE '/_delete chat #%'
                                             OR command LIKE '/delete chat #%')
                """).fetchone()[0]
                if pending_leave_cmds:
                    conn.commit()
                    rows = []
                else:
                    rows = conn.execute(
                        """
                        SELECT id, link, submitted_by, COALESCE(attempts,0) AS attempts, group_link_id
                        FROM submitted_links
                        WHERE status='pending' AND COALESCE(attempts, 0) < ?
                          AND (next_attempt_at IS NULL OR datetime(next_attempt_at) <= datetime('now'))
                        ORDER BY
                            -- Priority tier: manual test first, then rejoin left, then fresh new links, then everything else
                            CASE
                                WHEN submitted_by LIKE 'manual_test%' THEN 0
                                WHEN last_error = 'rejoin_left_group' THEN 1
                                WHEN submitted_by LIKE 'rejoin_visible_unique_left%' THEN 2
                                WHEN submitted_by LIKE 'auto_rejoin_left%' THEN 3
                                ELSE 4
                            END,
                            -- Within each tier: oldest + lowest-attempt links first, so old links cannot starve forever
                            COALESCE(attempts,0) ASC,
                            id ASC
                        LIMIT 5
                        """,
                        (JOIN_MAX_ATTEMPTS,),
                    ).fetchall()
                    conn.commit()
            except Exception as e:
                log.error("link_worker DB error: %s", e)
                rows = []
            finally:
                if conn:
                    try:
                        conn.close()
                    except Exception:
                        pass
                    conn = None

            if not rows and not self.running:
                break
            if not rows:
                await asyncio.sleep(3)
                continue

            for row in rows:
                link_id, raw_link = row["id"], row["link"]
                try:
                    link = canonicalize_link_for_storage(raw_link)
                    _src_kind = str(row["submitted_by"] or "").split(":", 1)[0]
                    log.info(
                        "Processing pending link id=%s src=%s sha256=%s",
                        link_id,
                        _src_kind,
                        hashlib.sha256((raw_link or "").encode()).hexdigest()[:10],
                    )
                    conn_claim = _connect()
                    claimed = conn_claim.execute(
                        """
                            UPDATE submitted_links
                            SET status='processing', processing_started_at=datetime('now'),
                                last_attempt_at=datetime('now'), next_attempt_at=NULL,
                                attempts=COALESCE(attempts,0)+1, last_error=''
                            WHERE id=? AND status='pending'
                            """,
                        (link_id,),
                    ).rowcount
                    conn_claim.commit()
                    conn_claim.close()
                    if not claimed:
                        continue

                    if not _validate_group_link(link):
                        conn_bad = _connect()
                        conn_bad.execute(
                            "UPDATE submitted_links SET status='failed', last_error='invalid_link_format' WHERE id=?",
                            (link_id,),
                        )
                        conn_bad.commit()
                        conn_bad.close()
                        log.warning(
                            "link_worker: rejected invalid group link id=%s", link_id
                        )
                        continue

                    # Safe Rejoin Check: If already joined and active in the DB, skip join and mark connected.
                    # This prevents the bot from making duplicate WebSocket connections or re-joining groups it is already in.
                    glid = _extract_group_link_id(link) or row["group_link_id"] or ""
                    # Banned group check: if this link matches a banned group, skip and mark failed.
                    # The user banned the group - we must NOT rejoin, just record and move on.
                    conn_ban = _connect()
                    banned_match = conn_ban.execute(
                        """
                            SELECT group_id FROM groups
                            WHERE COALESCE(banned,0)=1
                              AND (
                                (group_link_id = ? AND group_link_id != '')
                                OR (link = ? AND link != '')
                                OR group_id IN (
                                    SELECT group_id FROM group_alias_links
                                    WHERE (group_link_id = ? AND group_link_id != '') OR (link = ? AND link != '')
                                )
                              )
                            LIMIT 1
                            """,
                        (glid, link, glid, link),
                    ).fetchone()
                    conn_ban.close()
                    if banned_match:
                        log.info(
                            "Link (id=%s) matches banned group_id=%s - skipping join, marking failed.",
                            link_id,
                            banned_match["group_id"],
                        )
                        conn_bf = _connect()
                        conn_bf.execute(
                            "UPDATE submitted_links SET status='failed', last_error='group_is_banned' WHERE id=?",
                            (link_id,),
                        )
                        conn_bf.commit()
                        conn_bf.close()
                        continue

                    # NOTE (removed): an earlier bot_removed_by_admin block was wrong.
                    # "membership_status=removed" only means
                    # the bot was removed in the past, NOT that the link is broken.
                    # A link can work perfectly even if the bot was removed before
                    # (the admin may have changed their mind, regenerated the link, etc.).
                    # The block prevented the bot from retrying valid links, blocking many links
                    # that should have been processed instead.
                    # This block was removed entirely. The link must be processed
                    # normally: if /connect fails with AUTH/BLOCKED, that is a real
                    # SMP error handled by the permanent-error patterns.

                    is_active = False
                    active_group_id = None

                    conn_check = _connect()
                    existing = conn_check.execute(
                        """
                            SELECT status, COALESCE(membership_status,'') AS ms, group_id
                            FROM groups
                            WHERE (
                                (group_link_id = ? AND group_link_id != '')
                                OR (link = ? AND link != '')
                                OR group_id IN (
                                    SELECT group_id FROM group_alias_links 
                                    WHERE (group_link_id = ? AND group_link_id != '') OR (link = ? AND link != '')
                                )
                            )
                            AND status IN ('joined', 'pending_review', 'pending_approval')
                            AND ms IN ('connected', 'accepted', 'introduced', 'announced', 'pending_review', 'pending_approval', '')
                            LIMIT 1
                            """,
                        (glid, link, glid, link),
                    ).fetchone()
                    conn_check.close()
                    if existing:
                        is_active = True
                        active_group_id = existing["group_id"]

                    if is_active:
                        log.info(
                            "Link (id=%s glid_sha256=%s) is already joined and active, skipping rejoin.",
                            link_id,
                            hashlib.sha256(glid.encode()).hexdigest()[:10],
                        )
                        conn_update = _connect()
                        conn_update.execute(
                            "UPDATE submitted_links SET status='connected', group_id=?, group_link_id=COALESCE(group_link_id, ?), last_error='already_active' WHERE id=?",
                            (active_group_id, glid, link_id),
                        )
                        conn_update.commit()
                        conn_update.close()
                        # NOTE: force-rejoin on a group link while we are INSIDE:
                        # "already_active" is correct (no second join), but a
                        # force-rejoin means the operator wants to RE-READ the
                        # state (e.g. the title changed). Set the
                        # flag: periodic_group_refresh_worker starts IMMEDIATELY instead
                        # of waiting up to 5 minutes.
                        if (row["submitted_by"] or "") == "manual_rejoin":
                            self._profile_refresh_requested = True
                            log.info(
                                "Force-rejoin on active link (id=%s, gid=%s): profile refresh requested",
                                link_id,
                                active_group_id,
                            )
                        continue

                    # NOTE: pause ONLY if the in-flight sibling is <5min old.
                    # If the sibling has been connecting for >5min, do NOT pause (allow parallel).
                    # Connecting links <21d are never dead (the link creator can come back online).
                    if glid:
                        conn_sib = _connect()
                        sibling_recent = conn_sib.execute(
                            """
                                SELECT id FROM submitted_links
                                WHERE group_link_id = ?
                                  AND id != ?
                                  AND status IN ('processing', 'requested', 'connecting')
                                  AND datetime(COALESCE(processing_started_at, submitted_at)) > datetime('now','-5 minutes')
                                LIMIT 1
                                """,
                            (glid, link_id),
                        ).fetchone()
                        conn_sib.close()
                        if sibling_recent:
                            log.info(
                                "Link (id=%s glid_sha256=%s) has RECENT (<5min) in-flight sibling (id=%s) — deferring.",
                                link_id,
                                hashlib.sha256(glid.encode()).hexdigest()[:10],
                                sibling_recent["id"],
                            )
                            # Mark this link as 'paused_sibling_in_flight' so it doesn't get picked
                            # up again until the in-flight sibling resolves (success or failure).
                            conn_pause = _connect()
                            conn_pause.execute(
                                "UPDATE submitted_links SET status='paused_sibling_in_flight', "
                                "group_link_id=COALESCE(group_link_id, ?), last_error='waiting_for_sibling' "
                                "WHERE id=?",
                                (glid, link_id),
                            )
                            conn_pause.commit()
                            conn_pause.close()
                            continue
                        # If the sibling exists but has been connecting for >5min: do NOT pause.
                        # Proceed with a parallel /connect (the sibling-cancel step
                        # in userJoinedGroup cancels the others on first success).

                    async with _link_sem:
                        # Group and channel links both use the official
                        # incognito /connect flow; channels join via relays.
                        cid = await send_cmd(self.ws, f"/connect incognito {link}")
                    resp = await self._wait_response(cid, timeout=20)
                    log.info(
                        "/connect response link_id=%s type=%s",
                        link_id,
                        resp.get("type")
                        if isinstance(resp, dict)
                        else type(resp).__name__,
                    )

                    conn2 = _connect()
                    if resp and _is_error_response(resp):
                        err = redact_sensitive_text(json.dumps(resp, default=str), 500)
                        log.warning("/connect failed for link %s: %s", link_id, err)
                        # Rule: retry any link whose error is NOT caused by the
                        # link being expired/broken.
                        # PERMANENT errors = link itself is broken/expired/banned. Everything else is transient.
                        # Based on the SimpleX technical source study:
                        #   - SMP AUTH: link revoked, one-time used, dead → permanent
                        #   - BLOCKED with reason content: server banned the link → permanent
                        #   - bad invitation / invalidConnReq / invalid connection request: malformed → permanent
                        #   - expired / invalid or expired link: dead → permanent
                        # QUOTA is NOT here: it's a server-side rate limit (transient, retry later)
                        error_kind = classify_connect_error(err)
                        if error_kind in ("permanent", "blocked"):
                            new_status = "failed"
                            conn2.execute(
                                "UPDATE submitted_links SET status=?, last_error=? WHERE id=?",
                                (new_status, err, link_id),
                            )
                            log.info(
                                "Link marked %s (permanent link error): id=%s",
                                new_status,
                                link_id,
                            )
                            conn2.commit()
                            conn2.close()
                        elif error_kind == "broker_network":
                            conn2.execute(
                                "UPDATE submitted_links SET status='failed_server', last_error=? WHERE id=?",
                                (err[:300], link_id),
                            )
                            log.info(
                                "Link marked failed_server (broker offline): id=%s",
                                link_id,
                            )
                            conn2.commit()
                            conn2.close()
                        elif error_kind == "quota":
                            conn2.execute(
                                "UPDATE submitted_links SET status='failed_quota', last_error=? WHERE id=?",
                                (err[:300], link_id),
                            )
                            log.info(
                                "Link marked failed_quota (server quota, profile likely dead): id=%s",
                                link_id,
                            )
                            conn2.commit()
                            conn2.close()

                        else:
                            # Transient error - reset to pending for retry
                            is_db_tx_error = error_kind == "db_transaction"
                            _attempts_now = int(row["attempts"] or 0) + 1
                            _retry = _attempts_now < JOIN_MAX_ATTEMPTS
                            _next_at = (
                                _utc_after_str(_join_backoff_seconds(_attempts_now))
                                if _retry
                                else None
                            )
                            conn2.execute(
                                """
                                    UPDATE submitted_links
                                    SET status=?, last_error=?, processing_started_at=NULL,
                                        next_attempt_at=?
                                    WHERE id=?
                                    """,
                                (
                                    "pending" if _retry else "error",
                                    err[:300],
                                    _next_at,
                                    link_id,
                                ),
                            )
                            log.info(
                                "Link transient error id=%s retry=%s next=%s",
                                link_id,
                                _retry,
                                _next_at,
                            )
                            conn2.commit()
                            conn2.close()
                            # Only track zombie streak for actual DB transaction errors
                            if is_db_tx_error:
                                await asyncio.sleep(30)
                                if self._zombie_tx_streak == 0:
                                    self._zombie_tx_since = time.time()
                                self._zombie_tx_streak += 1
                                log.warning(
                                    "zombie_tx_streak=%d (link_id=%s)",
                                    self._zombie_tx_streak,
                                    link_id,
                                )
                                if self._zombie_tx_streak >= 5:
                                    if _write_zombie_flag(
                                        f"zombie_tx_streak={self._zombie_tx_streak} ts={time.time()}"
                                    ):
                                        log.error(
                                            "Wrote zombie restart flag (streak=%d) - CLI entrypoint will restart simplex-chat",
                                            self._zombie_tx_streak,
                                        )
                                    else:
                                        log.warning(
                                            "Failed to write zombie flag on ALL paths (streak=%d)",
                                            self._zombie_tx_streak,
                                        )
                            else:
                                # Shorter backoff for non-DB transient errors (SMP, network, etc.)
                                await asyncio.sleep(10)
                            continue
                    else:
                        # Not a chatCmdError. Handle connectionPlan "known" (already in CLI)
                        # vs fresh sentInvitation (wait for userJoinedGroup).
                        rtype = resp.get("type") if isinstance(resp, dict) else ""
                        conn_info = (
                            resp.get("connection") if isinstance(resp, dict) else {}
                        )
                        if not isinstance(conn_info, dict):
                            conn_info = {}
                        resp_glid = conn_info.get("groupLinkId") or glid or ""

                        # Also extract groupLinkId from connFullLink in connectionPlan if present
                        if not resp_glid and isinstance(resp, dict):
                            _cl_obj = resp.get("connLink") or {}
                            _cl = (
                                _cl_obj.get("connFullLink") or ""
                                if isinstance(_cl_obj, dict)
                                else ""
                            )
                            if _cl:
                                resp_glid = _extract_group_link_id(_cl) or resp_glid
                        if resp_glid:
                            try:
                                _cm = _connect()
                                _cm.execute(
                                    "UPDATE submitted_links SET group_link_id=COALESCE(NULLIF(group_link_id,''), ?) WHERE id=?",
                                    (resp_glid, link_id),
                                )
                                _cm.commit()
                                _cm.close()
                            except Exception:
                                pass

                        # NOTE: connectionPlan with groupLinkPlan.type=known
                        # means CLI already has this group — do NOT sit in connecting forever.
                        known_gid = None
                        known_name = ""
                        known_mstatus = ""
                        known_gi = None
                        plan_failure = ""
                        if isinstance(resp, dict) and rtype == "connectionPlan":
                            _plan = resp.get("connectionPlan") or {}
                            if not isinstance(_plan, dict):
                                _plan = {}
                            _plan_type = str(_plan.get("type") or "")
                            if _plan_type == "groupLink":
                                _glp = _plan.get("groupLinkPlan") or {}
                                if not isinstance(_glp, dict):
                                    _glp = {}
                                _glp_type = str(_glp.get("type") or "")
                                if _glp_type == "known":
                                    _gi = _glp.get("groupInfo") or {}
                                    if isinstance(_gi, dict):
                                        known_gi = _gi
                                        known_gid = _gi.get("groupId")
                                        _gp = _gi.get("groupProfile") or {}
                                        if not isinstance(_gp, dict):
                                            _gp = {}
                                        known_name = (
                                            _gp.get("displayName")
                                            or _gi.get("localDisplayName")
                                            or ""
                                        )
                                        _mem = _gi.get("membership") or {}
                                        if not isinstance(_mem, dict):
                                            _mem = {}
                                        known_mstatus = (
                                            _mem.get("memberStatus")
                                            or _mem.get("status")
                                            or ""
                                        )
                                else:
                                    plan_failure = (
                                        f"connect_plan:{_glp_type or 'unknown'}"
                                    )
                            elif _plan_type == "error":
                                plan_failure = "connect_plan:error"
                            else:
                                plan_failure = f"connect_plan:{_plan_type or 'unknown'}"
                        if plan_failure:
                            conn2.execute(
                                "UPDATE submitted_links SET status='failed', last_error=? WHERE id=?",
                                (plan_failure[:300], link_id),
                            )
                            log.warning(
                                "Link connect plan refused id=%s reason=%s",
                                link_id,
                                plan_failure,
                            )
                            conn2.commit()
                            conn2.close()
                        elif known_gid:
                            _st = (
                                "pending_review"
                                if "pending" in (known_mstatus or "").lower()
                                else "joined"
                            )
                            if known_mstatus in ("left", "removed", "deleted"):
                                _st = "left"
                            try:
                                _kctype = _group_community_type_arg(known_gi)
                                _kmc, _kmc_known = _group_member_count(
                                    known_gi,
                                    _kctype
                                    or community.normalize_community_type(
                                        (known_gi or {}).get("groupProfile", {}).get("publicGroup", {}).get("groupType")
                                        if isinstance((known_gi or {}).get("groupProfile"), dict)
                                        else ""
                                    ),
                                )
                                upsert_group(
                                    int(known_gid),
                                    known_name or "?",
                                    "",
                                    "",
                                    link,  # the link we submitted (short or long)
                                    _kmc,
                                    "",
                                    known_mstatus or _st,
                                    "",
                                    "",
                                    (((known_gi or {}).get("membership") or {}).get("memberRole", "")
                                     if isinstance((known_gi or {}).get("membership"), dict)
                                     else ""),
                                    _kctype,
                                    _kmc_known,
                                )
                            except Exception as _ue:
                                log.warning("known plan upsert_group failed: %s", _ue)
                            conn2.execute(
                                "UPDATE submitted_links SET status='connected', group_id=?, group_link_id=COALESCE(group_link_id, ?), last_error='connectionPlan_known' WHERE id=?",
                                (int(known_gid), resp_glid or "", link_id),
                            )
                            log.info(
                                "Link known in CLI: id=%s -> group #%s (%s) status=%s",
                                link_id,
                                known_gid,
                                known_name,
                                _st,
                            )
                            conn2.commit()
                            conn2.close()
                        else:
                            if resp_glid:
                                conn2.execute(
                                    "UPDATE submitted_links SET status='requested', group_link_id=?, last_error=? WHERE id=?",
                                    (resp_glid, str(rtype or "")[:300], link_id),
                                )
                            else:
                                conn2.execute(
                                    "UPDATE submitted_links SET status='requested', last_error=? WHERE id=?",
                                    (str(rtype or "")[:300], link_id),
                                )
                            try:
                                if isinstance(resp, dict):
                                    _full = (
                                        (resp.get("connLink") or {}).get("connFullLink")
                                        or ""
                                    ) or ""
                                    if _full:
                                        while len(self._inflight_long_to_link) >= 800:
                                            try:
                                                self._inflight_long_to_link.pop(
                                                    next(
                                                        iter(
                                                            self._inflight_long_to_link
                                                        )
                                                    )
                                                )
                                            except (StopIteration, KeyError):
                                                break
                                        self._inflight_long_to_link[_full] = link
                                        self._inflight_long_to_link[
                                            _full.split("&data=")[0]
                                        ] = link
                                    log.info(
                                        "inflight map id=%s full=%s",
                                        link_id,
                                        bool(_full),
                                    )
                            except Exception as _im:
                                log.warning("inflight map: %s", _im)
                            log.info("Link requested: id=%s", link_id)
                            conn2.commit()
                            conn2.close()
                except Exception as e:
                    log.error(
                        "Link connect error (id=%s): %s",
                        link_id,
                        redact_sensitive_text(str(e), 300),
                    )
                    try:
                        conn3 = _connect()
                        _attempts_now = int(row["attempts"] or 0) + 1
                        _retry = _attempts_now < JOIN_MAX_ATTEMPTS
                        new_status = "pending" if _retry else "error"
                        _next_at = (
                            _utc_after_str(_join_backoff_seconds(_attempts_now))
                            if _retry
                            else None
                        )
                        conn3.execute(
                            "UPDATE submitted_links SET status=?, last_error=?, processing_started_at=NULL, next_attempt_at=? WHERE id=?",
                            (
                                new_status,
                                redact_sensitive_text(str(e), 500),
                                _next_at,
                                link_id,
                            ),
                        )
                        conn3.commit()
                        conn3.close()
                    except Exception as db_err:
                        log.error(
                            "Failed to persist link error status: %s",
                            redact_sensitive_text(str(db_err), 200),
                        )
            await asyncio.sleep(5)

    async def periodic_catchup_worker(self):
        """Periodically catch up missed DMs by reading CLI DB directly.
        Runs every 60 seconds. Only for frontend role.
        This handles the case where CLI doesn't push newChatItems via WebSocket.
        """
        if self.role != "frontend":
            return
        while self.running:
            await asyncio.sleep(60)
            try:
                await self._catchup_missed_dms()
            except Exception as e:
                log.warning("periodic_catchup_worker error: %s", e)

    async def periodic_group_catchup_worker(self):
        """Periodically catch up missed GROUP messages via /_get chat API.

        NOTE: uses /_get chat #<gid> after=<lastItemId> count=N
        instead of reading the SQLite DB directly. More robust and uses the official API.

        The WebSocket server does NOT replay on reconnection (Server.hs:133).
        This worker recovers the messages missed during CLI downtime/zombies.
        """
        if self.role != "scraper":
            return
        # Wait for the WS to be connected
        await asyncio.sleep(30)
        while self.running:
            try:
                if not self.ws:
                    await asyncio.sleep(10)
                    continue
                # Take joined groups (max 20 per cycle to avoid flooding)
                conn = _connect()
                groups_to_catchup = conn.execute("""
                    SELECT group_id, name, last_chat_item_id FROM groups
                    WHERE status = 'joined' AND duplicate_of_group_id IS NULL
                    ORDER BY last_updated DESC LIMIT 20
                """).fetchall()
                conn.close()

                if not groups_to_catchup:
                    await asyncio.sleep(120)
                    continue

                total_recovered = 0
                for g in groups_to_catchup:
                    gid = g["group_id"]
                    last_id = g["last_chat_item_id"] or 0
                    try:
                        # /_get chat #<gid> after=<lastId> count=20
                        if last_id > 0:
                            cmd = f"/_get chat #{gid} after={last_id} count=20"
                        else:
                            # First time: use count= (CPLast) to take the last 20
                            cmd = f"/_get chat #{gid} count=20"
                        cid = await send_cmd(self.ws, cmd)
                        resp = await self._wait_response(cid, timeout=15)
                        if not resp or resp.get("type") != "apiChat":
                            continue
                        chat = resp.get("chat", {})
                        chat_items = chat.get("chatItems", [])
                        if not chat_items:
                            continue
                        new_items = []
                        max_item_id = last_id
                        for ci in chat_items:
                            # NOTE: the real structure is ci directly, NOT ci.chatItem
                            # ci = {"chatDir": {...}, "meta": {"itemId":...,"itemText":...}, "content": {...}}
                            meta = ci.get("meta", {})
                            item_id = (
                                meta.get("itemId")
                                or ci.get("chatItemId")
                                or ci.get("id")
                            )
                            if not item_id:
                                continue
                            try:
                                item_id_int = int(item_id)
                            except (ValueError, TypeError):
                                continue
                            if item_id_int <= last_id:
                                continue
                            # Extract content
                            content = ci.get("content", {})
                            content_type = content.get("type", "")
                            # Skip sndMsgContent (our own sent messages)
                            if content_type == "sndMsgContent":
                                continue
                            # Skip group events (memberConnected, memberLeft, etc.) — not text messages
                            if content_type in (
                                "rcvGroupEvent",
                                "sndGroupEvent",
                                "groupMemberEvent",
                            ):
                                # Still update last_item_id to avoid re-fetching
                                max_item_id = max(max_item_id, item_id_int)
                                continue
                            # Extract msgContent
                            msg_content = content.get("msgContent")
                            if not msg_content:
                                rcv = content.get("rcvMsgContent")
                                if rcv:
                                    msg_content = rcv.get("msgContent", {})
                                else:
                                    msg_content = {}
                            m_type = msg_content.get("type", "text")
                            # Text: prefer meta.itemText, fallback to msgContent.text
                            text = sanitize(
                                meta.get("itemText") or msg_content.get("text", "")
                            )
                            if not text and m_type in ("image", "file", "video"):
                                text = f"[{m_type.upper()}]"
                            if not text:
                                # Event/non-message, only update last_item_id
                                max_item_id = max(max_item_id, item_id_int)
                                continue
                            # Extract sender
                            chat_dir = ci.get("chatDir", {})
                            if isinstance(chat_dir, dict):
                                gm = chat_dir.get("groupMember", {})
                                if isinstance(gm, dict):
                                    sender = gm.get(
                                        "localDisplayName",
                                        gm.get("displayName", "member"),
                                    )
                                else:
                                    sender = "member"
                            else:
                                sender = "member"
                            if sender == "Bot":
                                continue
                            new_items.append(
                                {
                                    "item_id": item_id_int,
                                    "text": text[:5000],
                                    "sender": sender,
                                    "m_type": m_type,
                                }
                            )
                            max_item_id = max(max_item_id, item_id_int)

                        if new_items:
                            conn = _connect()
                            for ni in new_items:
                                # Dedup via chat_item_id
                                exists = conn.execute(
                                    "SELECT 1 FROM messages WHERE chat_item_id=? AND group_id=?",
                                    (str(ni["item_id"]), gid),
                                ).fetchone()
                                if not exists:
                                    conn.execute(
                                        "INSERT OR IGNORE INTO messages (group_id, sender, text, msg_type, chat_item_id) VALUES (?, ?, ?, ?, ?)",
                                        (
                                            gid,
                                            ni["sender"],
                                            ni["text"],
                                            ni["m_type"],
                                            str(ni["item_id"]),
                                        ),
                                    )
                                    total_recovered += 1
                            # Update last_chat_item_id
                            conn.execute(
                                "UPDATE groups SET last_chat_item_id=? WHERE group_id=?",
                                (max_item_id, gid),
                            )
                            conn.commit()
                            conn.close()
                            # Extract links from the recovered messages
                            for ni in new_items:
                                for link in extract_simplex_links(ni["text"]):
                                    if save_submitted_link(
                                        link, f"catchup_group:{gid}"
                                    ):
                                        log.info(
                                            "Catchup link from group #%s: sha256=%s",
                                            gid,
                                            hashlib.sha256(link.encode()).hexdigest()[
                                                :10
                                            ],
                                        )
                        # Pause between groups to avoid flooding the CLI
                        await asyncio.sleep(2.0)
                    except Exception as e:
                        log.debug(
                            "periodic_group_catchup_worker: error on group #%s: %s",
                            gid,
                            e,
                        )
                        await asyncio.sleep(1)

                if total_recovered > 0:
                    log.info(
                        "periodic_group_catchup: recovered %d missed group messages",
                        total_recovered,
                    )
            except Exception as e:
                log.warning("periodic_group_catchup_worker error: %s", e)
            await asyncio.sleep(120)


# ── Main ──────────────────────────────────────────────────────────


def run_backfill_dedup():
    """Recompute duplicate_of_group_id for all existing groups.
    Uses profile_key (sha256 of name|fullname|description|shortdescr) to identify
    duplicate groups. For each cluster, marks everyone but the canonical as a duplicate.
    Canonical = highest status priority (joined > pending > left > deleted).

    NOTE: NEVER mark joined groups as duplicates of other joined groups.
    If two groups are both joined, the userJoinedGroup handler's auto-leave will
    take care of it when the bot joins the duplicate. Only mark as a duplicate
    when the canonical has a higher status priority than the duplicate.
    Rows already link-unified to a live canonical outside the profile cluster
    are left untouched. Always recompute (not only when NULL) to break cycles.
    """
    import hashlib as _hashlib
    import re as _re

    def _norm_v(v, m=2000):
        if not v:
            return ""
        return _re.sub(r"\s+", " ", str(v).strip().lower())[:m]

    def _pk(name, full, desc, short):
        n = _norm_v(name, 300)
        f = _norm_v(full, 300)
        d = _norm_v(desc, 4000)
        s = _norm_v(short, 1000)
        if not n:
            return ""
        return _hashlib.sha256(
            f"{n}|{f}|{d}|{s}".encode("utf-8", errors="ignore")
        ).hexdigest()

    _STATUS_PRIO = {
        "joined": 0,
        "pending_review": 1,
        "pending_approval": 2,
        "leaving": 3,
        "left": 4,
        "deleted_by_creator": 5,
        "deleted": 6,
    }
    try:
        conn = _connect()
        rows = conn.execute("""
            SELECT group_id, name, full_name, description, short_descr, status, duplicate_of_group_id
            FROM groups WHERE status NOT IN ('deleted')
        """).fetchall()
        clusters = {}
        for r in rows:
            pk = _pk(r["name"], r["full_name"], r["description"], r["short_descr"])
            if pk:
                clusters.setdefault(pk, []).append(dict(r))
        dups = {k: v for k, v in clusters.items() if len(v) > 1}
        total_marked = 0
        total_unmarked = 0
        for pk, glist in dups.items():
            glist.sort(key=lambda g: (_STATUS_PRIO.get(g["status"], 8), g["group_id"]))
            # NOTE: skip rows already merged BY LINK into
            # an ALIVE canonical outside this pgid cluster ("same link =
            # same group", decision made by repair_dedup_invariants).
            # Before, the loop cleared/re-pointed those marks on every cycle and
            # the repair only fixed them at the end of the pass (slow): a window of
            # minutes with the group shown TWICE in webui/search. Now the pgid cluster
            # does not touch link-unified rows at all.
            _cluster_ids = {g["group_id"] for g in glist}

            def _link_unified(g, _cluster_ids=_cluster_ids):
                d = g["duplicate_of_group_id"]
                if not d or d in _cluster_ids:
                    return False
                t = conn.execute(
                    "SELECT status, duplicate_of_group_id FROM groups WHERE group_id=?",
                    (d,),
                ).fetchone()
                # an ALIVE target (not deleted) that is itself canonical (flat mark)
                return (
                    bool(t)
                    and t[0] not in ("deleted", "deleted_by_creator")
                    and t[1] is None
                )

            _unified = [g["group_id"] for g in glist if _link_unified(g)]
            if _unified:
                glist = [g for g in glist if g["group_id"] not in _unified]
                if not glist:
                    continue
            canonical = glist[0]
            for g in glist[1:]:
                # FIX: do NOT mark a joined group as a duplicate of another joined one.
                # If both are joined, do NOTHING (auto-leave takes care of it).
                if g["status"] == "joined" and canonical["status"] == "joined":
                    # If g is already marked as a duplicate, remove the mark (break the cycle)
                    if g["duplicate_of_group_id"] is not None:
                        conn.execute(
                            "UPDATE groups SET duplicate_of_group_id=NULL WHERE group_id=?",
                            (g["group_id"],),
                        )
                        total_unmarked += 1
                    continue
                # Mark as duplicate only if it is not already, or if it points to the wrong group
                new_dup = canonical["group_id"]
                if g["duplicate_of_group_id"] != new_dup:
                    conn.execute(
                        "UPDATE groups SET duplicate_of_group_id=? WHERE group_id=?",
                        (new_dup, g["group_id"]),
                    )
                    total_marked += 1
            # Ensure canonical is never a duplicate (breaks A<->B cycles)
            conn.execute(
                "UPDATE groups SET duplicate_of_group_id=NULL WHERE group_id=?",
                (canonical["group_id"],),
            )
            conn.execute(
                "UPDATE groups SET duplicate_of_group_id=? WHERE duplicate_of_group_id=? AND group_id!=?",
                (canonical["group_id"], canonical["group_id"], canonical["group_id"]),
            )
        conn.execute(
            "UPDATE groups SET duplicate_of_group_id=NULL WHERE group_id=duplicate_of_group_id"
        )
        inv = repair_dedup_invariants(conn)
        conn.commit()
        conn.close()
        if total_marked > 0 or total_unmarked > 0 or inv > 0:
            log.info(
                "run_backfill_dedup: marked %d, unmarked %d, invariant_fixes %d",
                total_marked,
                total_unmarked,
                inv,
            )
        return total_marked + inv
    except Exception as e:
        log.warning("run_backfill_dedup error: %s", e)
        return 0


async def periodic_repair_worker():
    """NOTE: pure repair every 90s.

    The repair is a union-by-link + invariants pass (idempotent, does not
    change statuses, ~1-2s): it heals within a minute any breakage of the
    dedup marks (refresh sweeps, upserts, events) instead of waiting for the
    full backfill cycle (5+ min). The right canonical always wins:
    a joined row beats everything else.
    """
    while True:
        await asyncio.sleep(90)
        try:
            conn = _connect()
            try:
                n = repair_dedup_invariants(conn)
                conn.commit()
                if n > 0:
                    log.info("periodic_repair: %d invariants fixed", n)
            finally:
                conn.close()
        except Exception as e:
            log.warning("periodic_repair error: %s", e)


async def periodic_backfill_worker():
    """Run run_backfill_dedup every 5 minutes to keep dedup up to date."""
    while True:
        await asyncio.sleep(300)  # 5 min - prevent duplicate_of cycles from lingering
        try:
            run_backfill_dedup()
        except Exception as e:
            log.warning("periodic_backfill_worker error: %s", e)


async def main():
    """Process entry point: validate config, initialize, run and reconnect.

    Initializes the schema/migrations with lock retry, starts the bot, installs
    signal handlers, then supervises the task set for the current WebSocket:
    dead workers are restarted from factories, connection loss or event_loop
    termination cancels and reconnects with exponential backoff plus jitter,
    and one-shot tasks are not restarted.
    """
    log.info("main(): start")
    try:
        sec_cfg = load_security_config()
    except ConfigError as cfg_err:
        log.critical("Invalid configuration: %s", cfg_err)
        raise SystemExit(2)
    if sec_cfg.role != (os.environ.get("BOT_ROLE", "scraper").strip().lower()):
        log.critical("Configuration role mismatch")
        raise SystemExit(2)
    # Retry init_db() because executescript() doesn't respect busy_timeout.
    # When scraper and frontend start simultaneously, one holds a write lock
    # and the other's executescript() fails immediately with "database is locked".
    for _init_attempt in range(12):
        try:
            init_db()
            break
        except sqlite3.OperationalError as _init_err:
            if "locked" in str(_init_err) and _init_attempt < 11:
                log.warning(
                    "init_db: database locked, retry %d/12 in 5s...", _init_attempt + 1
                )
                await asyncio.sleep(5)
            else:
                raise
    log.info("main(): init_db done")
    backfill_duplicate_links_migration()
    try:
        if OSINT_ENABLED:
            init_osint_db()
            log.info("main(): init_osint_db done")
        else:
            log.info(
                "main(): OSINT member indexing disabled by default (OSINT_ENABLED=0)"
            )
    except Exception:
        log.exception("main(): init_osint_db failed")
    try:
        reindex_count = reindex_dm_links()
        log.info("main(): reindex_dm_links done added=%s", reindex_count)
    except Exception:
        log.exception("main(): reindex_dm_links failed")
    bot = CrawlerBot()
    log.info("main(): bot created role=%s", bot.role)

    def shutdown(sig, frame):
        log.info("shutdown(): signal=%s role=%s", sig, bot.role)
        bot.running = False

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)

    reconnect_delay = max(1.0, float(RECONNECT_DELAY))
    while bot.running:
        try:
            log.info("main(): connecting to %s role=%s", WS_URL, bot.role)
            async with websockets.connect(
                WS_URL,
                ping_interval=None,
                max_size=25 * 1024 * 1024,
                open_timeout=20,
                close_timeout=10,
            ) as ws:
                log.info("main(): websocket connected role=%s", bot.role)
                reconnect_delay = max(1.0, float(RECONNECT_DELAY))
                # NOTE: no clear-on-connect here — clearing the flag shortly
                # after writing it races the entrypoint's 10s polling loop
                # (the flag would be deleted before the entrypoint sees it).
                # The entrypoint removes the flag when it acts.
                bot._zombie_tx_streak = 0
                bot.ws = ws
                event_task = asyncio.create_task(bot.event_loop())

                try:
                    await bot.initialize(ws)
                except Exception:
                    log.exception("main(): initialize failed role=%s", bot.role)
                    event_task.cancel()
                    try:
                        await event_task
                    except Exception:
                        pass
                    raise
                # Worker factories so any background worker that dies can be
                # restarted automatically (the old code removed dead workers and
                # left them dead, e.g. delete_worker -> DB backlog grew forever).
                worker_factories = {
                    "event_processor_worker": bot.event_processor_worker,
                    "outbox_worker": bot.outbox_worker,
                    "cli_watchdog_worker": bot.cli_watchdog_worker,
                    "heartbeat_worker": bot.heartbeat_worker,
                    "ping_worker": bot.ping_worker,
                    "contact_sync_worker": bot.contact_sync_worker,
                    # CLI is only transport: both scraper and frontend purge
                    # processed local SimpleX chat items through the official
                    # WebSocket API (`/_delete item ... internal`) after copying
                    # them to crawler.db. No direct SQLite modification is used.
                    "delete_worker": bot.delete_worker,
                }
                if bot.role == "frontend":
                    worker_factories.update(
                        {
                            "notify_delivery_worker": bot.notify_delivery_worker,
                            "managed_link_worker": bot.managed_link_worker,
                            "periodic_catchup_worker": bot.periodic_catchup_worker,
                        }
                    )

                if bot.role == "scraper":
                    worker_factories.update(
                        {
                            "link_worker": bot.link_worker,
                            "prune_worker": bot.prune_worker,
                            "index_worker": bot.index_worker,
                            "stale_review_worker": bot.stale_review_worker,
                            "member_index_worker": bot.member_index_worker,
                            "command_worker": bot.command_worker,
                            "directory_import_worker": bot.directory_import_worker,
                            "periodic_group_catchup_worker": bot.periodic_group_catchup_worker,
                            "managed_link_worker": bot.managed_link_worker,
                            "captcha_answer_worker": bot.captcha_answer_worker,
                            "periodic_backfill_worker": lambda: (
                                periodic_backfill_worker()
                            ),
                            "periodic_repair_worker": lambda: periodic_repair_worker(),
                        }
                    )

                tasks = [event_task]
                task_name = {event_task: "event_loop"}
                for nm, factory in worker_factories.items():
                    tk = asyncio.create_task(factory())
                    tasks.append(tk)
                    task_name[tk] = nm

                if bot.role == "scraper":
                    # one-shot full index; not restarted if it finishes
                    oneshot = asyncio.create_task(bot._index_all_groups())
                    tasks.append(oneshot)
                    task_name[oneshot] = "_index_all_groups(oneshot)"

                log.info(
                    "main(): worker tasks started role=%s count=%s",
                    bot.role,
                    len(tasks),
                )

                try:
                    while bot.running:
                        done, _pending = await asyncio.wait(
                            tasks, timeout=30, return_when=asyncio.FIRST_COMPLETED
                        )
                        for t in done:
                            nm = task_name.get(t, "unknown")
                            if t.cancelled():
                                log.warning(
                                    "main(): task %s cancelled role=%s", nm, bot.role
                                )
                                if t in tasks:
                                    tasks.remove(t)
                                task_name.pop(t, None)
                                continue
                            exc = t.exception()
                            if exc:
                                log.error(
                                    "main(): worker %s exited with error role=%s",
                                    nm,
                                    bot.role,
                                    exc_info=(type(exc), exc, exc.__traceback__),
                                )
                            # Only the websocket event loop ending should force a reconnect.
                            if t is event_task:
                                log.warning(
                                    "main(): event_loop ended, reconnecting role=%s",
                                    bot.role,
                                )
                                raise RuntimeError("event_loop ended")
                            # Remove the dead task, then RESTART it if it has a factory.
                            if t in tasks:
                                tasks.remove(t)
                            task_name.pop(t, None)
                            if nm in worker_factories:
                                log.warning(
                                    "main(): worker %s ended -> restarting it role=%s",
                                    nm,
                                    bot.role,
                                )
                                # Yield briefly so a repeatedly failing worker
                                # cannot spin the supervisor at CPU speed.
                                await asyncio.sleep(1.0)
                                new_tk = asyncio.create_task(worker_factories[nm]())
                                tasks.append(new_tk)
                                task_name[new_tk] = nm
                            else:
                                log.info(
                                    "main(): one-shot task %s finished role=%s",
                                    nm,
                                    bot.role,
                                )
                        if event_task.done():
                            raise RuntimeError("event_loop ended")
                finally:
                    # Critical: cancel workers tied to the old websocket before reconnecting.
                    # Otherwise old link/command workers keep using a closed ws and process the same DB rows twice.
                    for t in tasks:
                        if not t.done():
                            t.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)
                    await bot.cancel_aux_tasks()
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Connection error role=%s", bot.role)
            if not bot.running:
                break
            # Exponential backoff with jitter prevents reconnect storms when
            # the CLI or Tor is temporarily unavailable.
            jittered = reconnect_delay * random.uniform(0.75, 1.25)
            log.warning("main(): reconnecting in %.1fs", jittered)
            await asyncio.sleep(jittered)
            reconnect_delay = min(120.0, reconnect_delay * 2.0)
    log.info("main(): shutdown complete role=%s", bot.role)


if __name__ == "__main__":
    asyncio.run(main())
