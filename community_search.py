"""Pure community search parsing and boolean matching."""

from __future__ import annotations

import re
import unicodedata

import community_model as community
from security_utils import (
    MAX_QUERY_LEN,
    MAX_REGEX_TERMS,
    safe_regex_search,
)


def _sanitize_query(text: str) -> str:
    return (text or "").replace("\x00", "")[:MAX_QUERY_LEN]


def parse_search_query(query: str):
    safe_q = _sanitize_query(query).strip()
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
        exact = _sanitize_query(safe_q[1:-1].strip())
        safe_q = ""
    elif not _has_bool:
        m = re.search(r'"([^"]+)"', safe_q)
        if m:
            exact = _sanitize_query(m.group(1).strip())
            safe_q = re.sub(r'"[^"]+"', " ", safe_q).strip()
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
            return eval_boolean_search(raw_q, hay_norm, hay_raw=hay, use_regex=True)
        return safe_regex_search(exact or raw_q or ".*", hay, re.IGNORECASE)
    if exact:
        return normalize_search_text(exact) in hay_norm
    if not raw_q:
        return True
    # Support uppercase AND/OR/NOT and parenthesized groups with precedence
    # NOT > AND > OR. Grouping lets queries like
    # "(monero OR bitcoin) AND type:channel" work after filter extraction.
    raw_q_norm = normalize_search_text(raw_q)
    if has_and or has_or or has_not or has_parens:
        return eval_boolean_search(raw_q, hay_norm)
    # Simple substring match (existing behavior)
    return raw_q_norm in hay_norm


def boolean_tokenize(query: str) -> list[tuple[str, str]]:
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
    terms = boolean_terms(query)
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
            return term_matches(value, hay_norm, hay_raw, use_regex)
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
        return safe_regex_search(
            term, hay_raw if hay_raw is not None else hay_norm, re.IGNORECASE
        )
    return normalize_search_text(term) in hay_norm
