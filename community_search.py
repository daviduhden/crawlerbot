"""Pure community search parsing and boolean matching."""

from __future__ import annotations

import re
import unicodedata

import community_model as community
from security_utils import (
    MAX_QUERY_LEN,
    MAX_REGEX_TERMS,
    UnsafeRegexError,
    compile_safe_regex,
    safe_regex_search,
)


def _sanitize_query(text: str) -> str:
    return (text or "").replace("\x00", "")[:MAX_QUERY_LEN]


def _remove_flag_outside_quotes(query: str, pattern: str) -> tuple[str, bool]:
    """Remove a standalone flag outside quoted phrases and collapse its spacing."""
    matched = False
    combined = re.compile(r'"[^"]*"|' + pattern, flags=re.IGNORECASE)

    def replace(match: re.Match[str]) -> str:
        nonlocal matched
        text = match.group(0)
        if text.startswith('"'):
            return text
        matched = True
        return " "

    return combined.sub(replace, query).strip(), matched


def _has_boolean_operators(query: str) -> bool:
    return any(
        kind in ("AND", "OR", "NOT", "(", ")")
        for kind, _value in boolean_tokenize(query)
    )


def _has_explicit_operators(query: str) -> bool:
    return bool(re.search(r"(^|\s)(?:AND|OR|NOT)(?=\s|$)", query))


def parse_search_query(query: str, *, support_flags: bool = True):
    safe_q = _sanitize_query(query).strip()
    sort = "recent"
    if support_flags:
        for flag, sname in (
            ("-members", "members"),
            ("-popular", "popular"),
            ("-name", "name"),
        ):
            updated, matched = _remove_flag_outside_quotes(
                safe_q, r"(^|\s+)" + re.escape(flag) + r"(?=\s|$)\s*"
            )
            if matched:
                sort = sname
                safe_q = updated.strip()
    use_regex = False
    updated, matched = _remove_flag_outside_quotes(safe_q, r"(^|\s+)-+regex(?=\s|$)\s*")
    if matched:
        use_regex = True
        safe_q = updated.strip()
    # NOTE: -hidedead flag — hide groups with no working link
    # (no submitted_links with status='connected').
    hide_dead = False
    if support_flags:
        updated, matched = _remove_flag_outside_quotes(
            safe_q, r"(^|\s+)-+hidedead(?=\s|$)\s*"
        )
        if matched:
            hide_dead = True
            safe_q = updated.strip()
    # A single fully quoted query keeps the legacy exact-phrase fast path.
    # Any other query retains quotes so the boolean tokenizer treats each
    # quoted phrase as its own atomic term combined with adjacent terms.
    exact = None
    if (
        len(safe_q) >= 2
        and safe_q.startswith('"')
        and safe_q.endswith('"')
        and safe_q.count('"') == 2
        and not _has_boolean_operators(safe_q)
    ):
        exact = _sanitize_query(safe_q[1:-1].strip())
        safe_q = ""
    return safe_q, exact, use_regex, sort, hide_dead


def parse_community_search_query(query: str):
    """Parse search flags/phrases plus community type:/role: filters."""
    filters = community.extract_search_filters(_sanitize_query(query))
    safe_q, exact, use_regex, sort, hide_dead = parse_search_query(filters.clean_query)
    return safe_q, exact, use_regex, sort, hide_dead, filters


def normalize_search_text(text: str) -> str:
    """Normalize Unicode text for search matching.
    Uses NFKD to convert Mathematical Alphanumeric Symbols (𝕸𝖆𝖌𝖎𝖈) and other
    fancy Unicode to their ASCII equivalents (Magic), then lowercases.
    Without it, searching 'magic' would not match '𝕸𝖆𝖌𝖎𝖈'.
    """
    return unicodedata.normalize("NFKD", text).lower()


def row_matches_search(r, raw_q: str, exact: str | None, use_regex: bool) -> bool:
    hay = " ".join(
        [
            str(r.get("name") or ""),
            str(r.get("full_name") or ""),
            str(r.get("description") or ""),
            str(r.get("short_descr") or ""),
        ]
    )
    # NOTE: use NFKD normalization so Unicode fancy text matches ASCII search
    hay_norm = normalize_search_text(hay)
    has_boolean = _has_boolean_operators(raw_q) or '"' in raw_q
    if use_regex:
        # Regex parentheses belong to the pattern unless explicit whitespace-
        # delimited boolean operators or quotes are present; normalize both
        # haystack and pattern with NFKD (preserving escapes/case).
        if _has_explicit_operators(raw_q) or '"' in raw_q:
            return eval_boolean_search(
                raw_q, hay_norm, hay_raw=hay_norm, use_regex=True
            )
        pattern = unicodedata.normalize("NFKD", exact or raw_q or ".*")
        return safe_regex_search(pattern, hay_norm, re.IGNORECASE)
    if exact:
        return normalize_search_text(exact) in hay_norm
    if not raw_q:
        return True
    # Support AND/OR/NOT and parenthesized groups with precedence NOT > AND >
    # OR. Grouping lets queries like "(monero OR bitcoin) AND type:channel"
    # work after filter extraction.
    raw_q_norm = normalize_search_text(raw_q)
    if has_boolean:
        return eval_boolean_search(raw_q, hay_norm)
    # Simple substring match (existing behavior)
    return raw_q_norm in hay_norm


def boolean_tokenize(query: str) -> list[tuple[str, str]]:
    """Tokenize a search query into parentheses, operators and terms.

    Operators are exact uppercase AND/OR/NOT; quoted phrases stay one term;
    adjacent non-operator words form one substring term (legacy behavior).
    """
    raw_tokens: list[tuple[str, str, bool]] = []
    i = 0
    n = len(query or "")
    while i < n:
        ch = query[i]
        if ch.isspace():
            i += 1
            continue
        if ch in "()":
            raw_tokens.append((ch, "", False))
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
            raw_tokens.append(("TERM", term, True))
            continue
        j = i
        while j < n and not query[j].isspace() and query[j] not in '()"':
            j += 1
        word = query[i:j]
        i = j
        if word in ("AND", "OR", "NOT"):
            raw_tokens.append((word, "", False))
        else:
            raw_tokens.append(("TERM", word, False))
    merged: list[tuple[str, str]] = []
    merged_quoted: list[bool] = []
    for kind, value, was_quoted in raw_tokens:
        if kind == "TERM":
            if (
                value
                and merged
                and merged[-1][0] == "TERM"
                and not was_quoted
                and not merged_quoted[-1]
            ):
                merged[-1] = ("TERM", (merged[-1][1] + " " + value).strip())
                merged_quoted[-1] = False
            elif value:
                merged.append(("TERM", value))
                merged_quoted.append(was_quoted)
        else:
            merged.append((kind, value))
            merged_quoted.append(False)
    return merged


def boolean_terms(query: str) -> list[str]:
    """Return the normalized term list used by the boolean evaluator."""
    return [
        value for kind, value in boolean_tokenize(query) if kind == "TERM" and value
    ]


def eval_boolean_search(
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
    tokens = boolean_tokenize(query)
    if not tokens or len(tokens) > 256:
        return False
    if use_regex:
        terms = [value for kind, value in tokens if kind == "TERM"]
        if len(terms) > MAX_REGEX_TERMS:
            return False
        # A rejected expression must invalidate the entire query. Treating
        # it as a nonmatching term would let NOT turn it into a match.
        try:
            for term in terms:
                compile_safe_regex(
                    unicodedata.normalize("NFKD", term.strip()), re.IGNORECASE
                )
        except UnsafeRegexError:
            return False
    pos = 0
    depth = 0
    failed = False

    def parse_primary() -> bool:
        nonlocal pos, depth, failed
        if pos >= len(tokens):
            failed = True
            return False
        kind, value = tokens[pos]
        if kind == "(":
            if depth >= 32:
                pos = len(tokens)
                failed = True
                return False
            depth += 1
            pos += 1
            result = parse_or()
            if pos < len(tokens) and tokens[pos][0] == ")":
                pos += 1
            else:
                result = False
                failed = True
            depth -= 1
            return result
        if kind == "TERM":
            pos += 1
            return term_matches(value, hay_norm, hay_raw, use_regex)
        failed = True
        return False

    def parse_not() -> bool:
        nonlocal pos, failed
        if pos < len(tokens) and tokens[pos][0] == "NOT":
            pos += 1
            if pos >= len(tokens) or tokens[pos][0] in ("AND", "OR", ")"):
                failed = True
                return False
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
    return bool(result and not failed and pos == len(tokens))


def term_matches(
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
        pattern = unicodedata.normalize("NFKD", term)
        return safe_regex_search(
            pattern,
            hay_raw if hay_raw is not None else hay_norm,
            re.IGNORECASE,
        )
    return normalize_search_text(term) in hay_norm
