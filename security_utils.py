"""Shared security helpers for crawlerbot.

Pure-Python helpers with no external dependencies. Used by both the bot and
the web dashboard to enforce conservative input limits and safe regular
expressions (guarding against ReDoS and accidental resource exhaustion).
"""

from __future__ import annotations

import functools
import hmac
import re
from typing import Any

# Conservative limits applied to all untrusted user input.
MAX_QUERY_LEN = 200
MAX_REGEX_LEN = 128
MAX_REGEX_TERMS = 16
MAX_REGEX_QUANTIFIERS = 8

# Patterns that are never accepted from user input. Lookarounds, conditionals
# and backreferences make it too easy to build pathological regexes, and no
# legitimate group-search expression needs them.
_FORBIDDEN_GROUP_PREFIXES = (
    "(?=",
    "(?!",
    "(?<=",
    "(?<!",
    "(?>",
    "(?(",
    "(?P=",
)
_QUANTIFIER_CHARS = "*+?{"


class UnsafeRegexError(ValueError):
    """Raised when a user-supplied regular expression is rejected."""


def _analyze_regex(pattern: str) -> None:
    """Reject expressions with constructs that can cause catastrophic
    backtracking or excessive complexity. This is a conservative static
    guard, not a proof of linear-time execution; it is combined with input
    length limits and bounded result scans at the call sites.

    Enforced rules: non-empty, <= MAX_REGEX_LEN, no backreferences or named
    backreferences, no lookarounds/atomic/conditional groups, balanced
    parentheses, terminated character classes, no quantified group that
    contains a quantifier or alternation, and at most MAX_REGEX_QUANTIFIERS
    quantified atoms/bounded repeats. Invalid bounded-repeat syntax is left as
    a literal brace. The scanner skips character classes and escaped bytes.
    """
    if not pattern:
        raise UnsafeRegexError("empty regex")
    if len(pattern) > MAX_REGEX_LEN:
        raise UnsafeRegexError(f"regex too long (max {MAX_REGEX_LEN})")

    stack: list[dict[str, bool]] = []
    quantifiers = 0
    i = 0
    n = len(pattern)
    while i < n:
        ch = pattern[i]
        if ch == "\\":
            if i + 1 >= n:
                raise UnsafeRegexError("trailing backslash")
            nxt = pattern[i + 1]
            if nxt.isdigit() or nxt in ("g", "k"):
                raise UnsafeRegexError("backreferences are not allowed")
            i += 2
            continue
        if ch == "[":
            # Character class: skip until unescaped closing bracket.
            i += 1
            if i < n and pattern[i] in ("^", "]"):
                i += 1
            while i < n and pattern[i] != "]":
                if pattern[i] == "\\":
                    i += 1
                i += 1
            if i >= n:
                raise UnsafeRegexError("unterminated character class")
            i += 1
            continue
        if ch == "(":
            for prefix in _FORBIDDEN_GROUP_PREFIXES:
                if pattern.startswith(prefix, i):
                    raise UnsafeRegexError("lookarounds/conditionals are not allowed")
            stack.append({"quantifier": False, "alternation": False})
            i += 1
            continue
        if ch == ")":
            if not stack:
                raise UnsafeRegexError("unbalanced parentheses")
            group = stack.pop()
            j = i + 1
            repeated = j < n and pattern[j] in ("*", "+", "{")
            # Quantifying a group that already contains a quantifier or an
            # alternation is the classic catastrophic-backtracking shape.
            if repeated and (group["quantifier"] or group["alternation"]):
                raise UnsafeRegexError("nested quantifier on repeating group")
            # Propagate complexity flags to the enclosing group so nested
            # quantification is still detected at the outer level.
            if (group["quantifier"] or (group["alternation"] and repeated)) and stack:
                stack[-1]["quantifier"] = True
            if group["alternation"] and stack:
                stack[-1]["alternation"] = True
            i += 1
            continue
        if ch == "|":
            if stack:
                stack[-1]["alternation"] = True
            i += 1
            continue
        if ch in _QUANTIFIER_CHARS:
            # Escaped quantifier was skipped above; treat '?' following another
            # quantifier as a lazy modifier, not a new quantifier.
            if ch == "?" and i > 0 and pattern[i - 1] in ("*", "+", "?"):
                i += 1
                continue
            if ch == "{":
                # Validate bounded repeat syntax {m}, {m,}, {m,n}.
                m = re.match(r"\{\d{1,3}(?:,\d{0,3})?\}", pattern[i:])
                if not m:
                    # Literal brace in Python regex is allowed; skip.
                    i += 1
                    continue
                i += len(m.group(0))
                quantifiers += 1
                if quantifiers > MAX_REGEX_QUANTIFIERS:
                    raise UnsafeRegexError("too many quantifiers")
                if stack:
                    stack[-1]["quantifier"] = True
                continue
            quantifiers += 1
            if quantifiers > MAX_REGEX_QUANTIFIERS:
                raise UnsafeRegexError("too many quantifiers")
            if stack:
                stack[-1]["quantifier"] = True
            i += 1
            continue
        i += 1
    if stack:
        raise UnsafeRegexError("unbalanced parentheses")


@functools.lru_cache(maxsize=256)
def compile_safe_regex(pattern: str, flags: int = re.IGNORECASE) -> re.Pattern[str]:
    """Compile a user-supplied regex after static safety checks.

    Compilation is cached (bounded to 256 pattern/flag pairs). Raises
    UnsafeRegexError (a ValueError) when the pattern is invalid or rejected by
    policy; ``re.error`` is wrapped in UnsafeRegexError.
    """
    _analyze_regex(pattern)
    try:
        return re.compile(pattern, flags)
    except re.error as exc:
        raise UnsafeRegexError(str(exc)) from exc


def safe_regex_search(pattern: str, text: str, flags: int = re.IGNORECASE) -> bool:
    """Return True if pattern matches text; False for invalid/unsafe regex.

    Non-string text is converted to string (None becomes ""). The caller is
    responsible for bounding text length and the number of scanned rows.
    """
    try:
        rx = compile_safe_regex(pattern, flags)
    except UnsafeRegexError:
        return False
    if not isinstance(text, str):
        text = "" if text is None else str(text)
    return rx.search(text) is not None


def split_boolean_terms(query: str) -> list[str]:
    """Split a boolean search query into terms the same way the bot does.

    Used to validate regex terms before saving a /notify subscription. Only
    the exact uppercase separators `` OR ``, `` AND `` and `` NOT `` are
    recognized; surrounding whitespace and double quotes are stripped from each
    non-empty resulting term.
    """
    terms: list[str] = []
    for or_part in (query or "").split(" OR "):
        for and_part in or_part.split(" AND "):
            for not_part in and_part.split(" NOT "):
                t = not_part.strip().strip('"').strip()
                if t:
                    terms.append(t)
    return terms


def safe_compare(provided: str, expected: str) -> bool:
    """Constant-time string comparison (for passwords/tokens).

    Compares UTF-8 bytes with hmac.compare_digest; None is normalized to an
    empty string and encoding/type errors return False instead of raising.
    """
    try:
        return hmac.compare_digest(
            (provided or "").encode("utf-8"), (expected or "").encode("utf-8")
        )
    except (UnicodeError, AttributeError, TypeError):
        return False


def escape_sql_like(value: str, escape: str = "\\") -> str:
    """Escape LIKE wildcards for use with ESCAPE '\\'.

    Escapes the escape character first, then ``%`` and ``_``. Callers must use
    a matching ESCAPE clause/character in the SQL pattern.
    """
    return (
        (value or "")
        .replace(escape, escape + escape)
        .replace("%", escape + "%")
        .replace("_", escape + "_")
    )


def escape_glob(value: str) -> str:
    """Escape SQLite GLOB metacharacters by wrapping them in brackets.

    Handles ``*``, ``?`` and ``[``; other characters pass through unchanged.
    """
    out = []
    for ch in value or "":
        if ch in "*?[":
            out.append("[" + ch + "]")
        else:
            out.append(ch)
    return "".join(out)


def clamp(value: Any, low: int, high: int, default: int) -> int:
    """Convert to int and clamp into [low, high], returning default on error.

    Conversion failures (TypeError/ValueError) return ``default``; successful
    conversions are clamped on both ends.
    """
    try:
        ivalue = int(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, ivalue))
