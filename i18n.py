"""Centralized localization for crawlerbot (bot messages and web dashboard).

Catalogs live in locales/<locale>.json. English (en-US) is the source and
fallback language. No external translation service is used. At runtime a
missing or unreadable non-default catalog falls back to en-US silently;
``validate_catalogs()`` is the strict check used by tests/CI for missing keys,
extra keys, non-string values and placeholder mismatches.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections import Counter
from pathlib import Path
from typing import Any

DEFAULT_LOCALE = "en-US"
SUPPORTED_LOCALES = ("en-US", "es-ES", "ru-RU", "zh-Hans")
LOCALES_DIR = Path(__file__).with_name("locales")
_CACHE: dict[str, dict[str, str]] = {}
# Matches simple named placeholders such as ``{name}`` (not format specs).
_PLACEHOLDER_RE = re.compile(r"\{([a-zA-Z_][a-zA-Z0-9_]*)\}")


class LocalizationError(ValueError):
    pass


def resolve_locale(locale: str | None) -> str | None:
    """Return the matching supported locale, or None when unknown/empty."""
    if not locale:
        return None
    raw = str(locale).strip().replace("_", "-")
    for supported in SUPPORTED_LOCALES:
        if raw.lower() == supported.lower():
            return supported
    mapping = {
        "en": "en-US",
        "es": "es-ES",
        "ru": "ru-RU",
        "zh": "zh-Hans",
        "zh-cn": "zh-Hans",
        "zh-hans": "zh-Hans",
    }
    return mapping.get(raw.lower())


def normalize_locale(locale: str | None) -> str:
    """Map a user-supplied locale tag to a supported catalog name.

    Matching is case-insensitive and accepts underscores as separators, plus
    common language-only aliases. Unknown or empty values fall back to en-US.
    """
    return resolve_locale(locale) or DEFAULT_LOCALE


def _load(locale: str) -> dict[str, str]:
    """Load and cache a locale catalog.

    Any load/parse/object error for a non-default locale falls back to the
    en-US catalog without caching that fallback, so a transient mount/read
    failure can recover on the next call. Failure to load the default catalog
    raises LocalizationError.
    """
    if locale in _CACHE:
        return _CACHE[locale]
    path = LOCALES_DIR / f"{locale}.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise LocalizationError(f"catalog {path} is not a JSON object")
        catalog = {str(k): str(v) for k, v in data.items()}
    except (OSError, ValueError) as exc:
        if locale != DEFAULT_LOCALE:
            return _load(DEFAULT_LOCALE)
        raise LocalizationError(f"cannot load default locale: {exc}") from exc
    _CACHE[locale] = catalog
    return catalog


def validate_catalogs() -> list[str]:
    """Return validation errors for locale catalogs (used by tests/CI).

    Every supported locale must exist, parse as a JSON object with string
    values, and have exactly the same key set and placeholder multiplicities
    as en-US. Both default and translated templates are also checked for
    malformed literal braces without executing interpolation.
    """
    errors: list[str] = []
    try:
        base = _load(DEFAULT_LOCALE)
    except LocalizationError as exc:
        return [str(exc)]
    base_keys = set(base)
    for locale in SUPPORTED_LOCALES:
        path = LOCALES_DIR / f"{locale}.json"
        if not path.is_file():
            errors.append(f"missing catalog: {path}")
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            errors.append(f"{locale}: invalid JSON: {exc}")
            continue
        if not isinstance(data, dict):
            errors.append(f"{locale}: catalog must be an object")
            continue
        missing = sorted(base_keys - set(data))
        extra = sorted(set(data) - base_keys)
        if missing:
            errors.append(f"{locale}: missing keys: {', '.join(missing[:20])}")
        if extra:
            errors.append(f"{locale}: unexpected keys: {', '.join(extra[:20])}")
        for key, value in data.items():
            if not isinstance(value, str):
                errors.append(f"{locale}:{key}: value must be a string")
                continue
            base_value = base.get(key, "")
            base_ph = Counter(_PLACEHOLDER_RE.findall(base_value))
            loc_ph = Counter(_PLACEHOLDER_RE.findall(value))
            if base_ph != loc_ph:
                errors.append(
                    f"{locale}:{key}: placeholders differ from {DEFAULT_LOCALE}"
                )
            # Validate format strings without executing interpolation; literal
            # braces not escaped as {{...}} would raise at runtime.
            for template in (base_value, value):
                try:
                    template.format_map({name: "" for name in base_ph})
                except (KeyError, ValueError, IndexError) as exc:
                    errors.append(
                        f"{locale}:{key}: invalid format placeholders ({type(exc).__name__})"
                    )
                    break
    return errors


def validate_or_raise() -> None:
    """Fail startup when locale catalogs are structurally invalid."""
    errors = validate_catalogs()
    if errors:
        raise LocalizationError("; ".join(errors[:5]))


def available_locales() -> tuple[str, ...]:
    return SUPPORTED_LOCALES


def t(
    locale: str | None, key: str, /, default: str | None = None, **kwargs: Any
) -> str:
    """Translate key with fallback to en-US and optional safe interpolation.

    Lookup order is the normalized locale catalog, the en-US catalog, the
    ``default`` argument, then the key itself (empty catalog values are treated
    as missing). When ``count`` is in kwargs and a ``key_one``/``key_other``
    variant exists in either catalog, the variant is selected using
    ``int(count) == 1``. Interpolation only receives kwargs whose names appear
    as placeholders in the chosen template; unknown kwargs are ignored and
    missing placeholders or malformed format strings cause the unformatted
    template to be returned rather than raising. ``locale`` and ``key`` are
    positional-only so catalog placeholders may use parameter names such as
    ``{locale}`` without colliding with the locale argument.
    """
    loc = normalize_locale(locale)
    try:
        catalog = _load(loc)
    except LocalizationError:
        catalog = {}
    try:
        base = _load(DEFAULT_LOCALE)
    except LocalizationError:
        base = {}
    # Simple plural support: key_one / key_other when count is provided.
    lookup_key = key
    if "count" in kwargs:
        count = kwargs.get("count")
        try:
            is_one = False if count is None else int(count) == 1
        except (TypeError, ValueError):
            is_one = False
        suffix = "_one" if is_one else "_other"
        if key + suffix in catalog or key + suffix in base:
            lookup_key = key + suffix
    template = catalog.get(lookup_key) or base.get(lookup_key) or default or key
    if not kwargs:
        return template
    try:
        allowed = set(_PLACEHOLDER_RE.findall(template))
        safe_kwargs = {k: v for k, v in kwargs.items() if k in allowed}
        return template.format_map(safe_kwargs)
    except (KeyError, ValueError, IndexError):
        return template


def get_user_locale(conn: Any, contact_id: int) -> str:
    """Return a contact's stored locale, defaulting to en-US on any failure."""
    try:
        row = conn.execute(
            "SELECT language FROM contacts WHERE contact_id=?", (int(contact_id),)
        ).fetchone()
        if row and row["language"]:
            return normalize_locale(row["language"])
    except (sqlite3.Error, AttributeError, KeyError, TypeError, ValueError):
        pass
    return DEFAULT_LOCALE


def set_user_locale(conn: Any, contact_id: int, locale: str) -> str:
    """Persist a contact's normalized locale and return the normalized value.

    Updates an existing contact row; if no row matched (first contact event),
    inserts a minimal row via upsert. A database/interface error also falls
    back to the upsert path for compatibility with early schema states.
    """
    normalized = normalize_locale(locale)
    cid = int(contact_id)
    upsert_sql = (
        "INSERT INTO contacts (contact_id, language) VALUES (?, ?) "
        "ON CONFLICT(contact_id) DO UPDATE SET language=excluded.language"
    )
    try:
        cur = conn.execute(
            "UPDATE contacts SET language=? WHERE contact_id=?",
            (normalized, cid),
        )
        if not getattr(cur, "rowcount", 0):
            conn.execute(upsert_sql, (cid, normalized))
        conn.commit()
    except (sqlite3.Error, AttributeError, KeyError, TypeError, ValueError):
        try:
            conn.rollback()
        except (sqlite3.Error, AttributeError):
            pass
        conn.execute(upsert_sql, (cid, normalized))
        conn.commit()
    return normalized
