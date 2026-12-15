#!/usr/bin/env python3
"""
SimpleX link parser based on the Haskell source code (simplexmq).

Replicates the behaviour of:
- Markdown.hs:313-336 (wordMD) — splits on spaces, strips trailing punctuation
- Agent/Protocol.hs:1682-1712 (short link strP) — parser short link /g#
- Agent/Protocol.hs:1178-1200 (connReqUriP) — parser full link
- Parsers.hs:65-66 (parseAll) — endOfInput mandatory

Key rules from the Haskell code:
1. Input is split on whitespace (Haskell takes characters up to a space)
2. Trailing punctuation stripped by this implementation is .,;:?'"<>;
   /, ), _ and ! are NOT stripped
3. The token must start with http://, https://, or simplex:/ (or be an
   allowlisted scheme-less host/<type># form)
4. strDecode tries the short link first here, then the full link, with
   mandatory endOfInput
5. Short link /g#: <authority>/<type>#<b64url-key>[?<h=..&p=..&c=..>]
   - authority: "simplex:" or "https://<host>"
   - type: single char i|a|c|g|r (case-insensitive)
   - key: base64url (A-Za-z0-9-_)
   - optional params: h=hosts, p=port, c=keyhash
   - After the last valid parameter, trailing prose is truncated during
     recovery rather than accepted as part of the link
6. Full link: simplex:/contact#/?v=..&smp=..&data=.. or simplex:/invitation#/?v=..&smp=..&e2e=..&data=..
7. base64url: charset A-Za-z0-9-_, padding = optional, length mod 4 != 1

Input is untrusted: lengths, token counts, link counts and query sizes are
bounded by the MAX_* constants, control characters are rejected, and
extraction only returns group links.
This parser REPLACES the SIMPLEX_LINK_RE regex and clean_link.
"""

import re
import string
import urllib.parse

# Punctuation that gets stripped at the end (from Markdown.hs isPunctuation')
# NOTE: / ) _ ! are NOT stripped
_STRIP_TRAILING = ".,;:?'\"<>"

# Valid base64url characters
_B64URL_CHARS = set(string.ascii_letters + string.digits + "-_")

# Valid link types (case-insensitive)
_LINK_TYPES = set("iacgrIACGR")

# Valid query parameters for short /g# links
_SHORT_PARAMS = {"h", "p", "c"}

# Valid query parameters for full links
_FULL_PARAMS = {"v", "smp", "e2e", "data", "dh", "srv", "q", "k"}

# Valid schemes
_SCHEMES = ("http://", "https://", "simplex:/", "simplex:")

# Hard limits for untrusted input (DoS protection): per-link, per-query,
# whole-message, and returned-link-count caps plus control/whitespace rejection.
MAX_LINK_LEN = 4096
MAX_QUERY_LEN = 2048
MAX_INPUT_LEN = 65536
MAX_LINKS_PER_MESSAGE = 50
_CONTROL_OR_SPACE = re.compile(r"[\x00-\x20\x7f]")
_QUERY_VALUE_RE = re.compile(r"^[A-Za-z0-9%._~+={}:,\-]+$")
_HOST_RE = re.compile(r"^[A-Za-z0-9.\-]+$|^\[[0-9A-Fa-f:.]+\]$")


def _is_b64url(s):
    """Check whether a string is valid base64url.

    Strips optional trailing '=' padding, then requires non-empty base64url
    characters and a length not equal to 1 mod 4. It does not verify canonical
    padding or that the value decodes to valid payload bytes.
    """
    if not s:
        return False
    # Strip padding
    s_no_pad = s.rstrip("=")
    if not s_no_pad:
        return False
    # Check the charset
    if not all(c in _B64URL_CHARS for c in s_no_pad):
        return False
    # Check the length (mod 4 != 1 after padding)
    return len(s_no_pad) % 4 != 1


def _parse_query_params(query_string, short_link=True):
    """Parse a query string with mandatory endOfInput.
    Replicates queryStringP from simplexmq.
    Returns a dict of parameters, or None if invalid.
    For short links: only h, p, c. For full links: v, smp, e2e, data, dh, srv, q, k.

    An empty query yields {}. Non-empty queries are bounded to MAX_QUERY_LEN
    and 16 ``key=value`` parts, reject control/whitespace and empty keys or
    values, and validate values per key (digits for port, base64url for c,
    host-ish characters for h). Unknown keys or malformed parts make the whole
    query invalid (None), which callers treat as a signal to attempt prose
    recovery.
    """
    if not query_string:
        return {}
    if len(query_string) > MAX_QUERY_LEN or _CONTROL_OR_SPACE.search(query_string):
        return None
    valid_params = _SHORT_PARAMS if short_link else _FULL_PARAMS
    params = {}
    parts = query_string.split("&")
    if len(parts) > 16:
        return None
    for part in parts:
        if not part:
            continue
        if "=" not in part:
            return None  # parameter without a value = invalid or prose
        key, _, value = part.partition("=")
        if not key or not value:
            return None
        if key not in valid_params:
            return None  # unrecognized parameter = prose
        if len(value) > 2048 or not _QUERY_VALUE_RE.match(value):
            return None
        # Check that the value has valid characters
        # p= digits, h= base64url+host chars, c= base64url
        if key == "p" and (not value.isdigit() or len(value) > 5):
            return None
        if key in ("c",) and not all(c in _B64URL_CHARS for c in value.rstrip("=")):
            return None
        if key == "h" and not all(c in _B64URL_CHARS or c in ".,:-" for c in value):
            return None
        if key == "data" and len(value) > 4096:
            return None
        params[key] = value
    return params if params else None


def _parse_short_link(token):
    """Parser for short /g# links — replicates Agent/Protocol.hs:1682-1712.
    Returns the cleaned link, or None if invalid.

    Accepts simplex:, simplex:/, http(s):// or an allowlisted scheme-less
    domain form, requires /<type>#<key>, and validates the base64url key.
    Glued prose after a key or query value is truncated during recovery so the
    link can still be recovered; the caller filters for group links.
    """
    if not token or len(token) > MAX_LINK_LEN or _CONTROL_OR_SPACE.search(token):
        return None
    # Authority: simplex: or https://<host>
    rest = None
    scheme = None
    if token.startswith("simplex:/"):
        scheme = "simplex:"
        rest = token[8:]  # after simplex:/
    elif token.startswith("simplex:"):
        scheme = "simplex:"
        rest = token[8:]
    elif token.startswith("https://"):
        scheme = "https://"
        # Extract host (up to the first /)
        after_https = token[8:]
        slash_idx = after_https.find("/")
        if slash_idx < 0:
            return None
        host = after_https[:slash_idx]
        if not host or not _HOST_RE.match(host):
            return None
        rest = after_https[slash_idx:]
    elif token.startswith("http://"):
        scheme = "http://"
        after_http = token[7:]
        slash_idx = after_http.find("/")
        if slash_idx < 0:
            return None
        host = after_http[:slash_idx]
        if not host or not _HOST_RE.match(host):
            return None
        rest = after_http[slash_idx:]
    else:
        # Maybe it is a scheme-less domain (e.g. smp4.simplex.im/g#...)
        # Check whether it has /g# or /contact# etc
        m = re.match(
            r"^([a-zA-Z0-9.-]+\.(?:im|chat|com|onion|moe|net|org|io))/([iacgrIACGR])(?:#|\?|/)",
            token,
        )
        if m:
            scheme = "https://"
            rest = "/" + token[len(m.group(1)) :]
        else:
            return None

    if not rest or not rest.startswith("/"):
        return None

    # /<type>#<key>[?query]
    if len(rest) < 3 or rest[1] not in _LINK_TYPES:
        return None

    link_type = rest[1].lower()
    after_type = rest[2:]

    # Only /<type>#<...> is accepted; /<type>? and /<type>/ variants and any
    # other suffix are rejected.
    if not after_type.startswith("#"):
        if after_type.startswith(("?", "/")):
            return None
        return None

    after_hash = after_type[1:]

    # For contact/group (not invitation): after # there is only <key>
    # For invitation: after # there is <linkId>/<key>
    if link_type == "i":
        # Invitation: <linkId>/<key>
        slash_idx = after_hash.find("/")
        if slash_idx < 0:
            return None
        link_id = after_hash[:slash_idx]
        rest_after = after_hash[slash_idx + 1 :]
        if not _is_b64url(link_id):
            return None
        # the key runs until ? or the end of the string
        q_idx = rest_after.find("?")
        if q_idx >= 0:
            key = rest_after[:q_idx]
            query = rest_after[q_idx + 1 :]
        else:
            key = rest_after
            query = ""
        if not _is_b64url(key):
            return None
    else:
        # Contact/Group: <key>[?query]
        q_idx = after_hash.find("?")
        if q_idx >= 0:
            key = after_hash[:q_idx]
            query = after_hash[q_idx + 1 :]
        else:
            key = after_hash
            query = ""

        # The key must be valid base64url
        # BUT it may have prose glued on! This is the key point:
        # The Haskell parser uses base64urlP which does A.takeWhile1 (isAlphaNum || '-' || '_')
        # So it takes only base64url characters and stops at the first invalid one
        # Then it requires endOfInput (or ? for a query)
        # So if prose follows the key (e.g. 'tknowwheretoshare'), base64urlP stops
        # and then endOfInput fails → invalid link
        # SOLUTION: extract only the base64url characters from the key
        # (recovery heuristic; validate_group_link remains the final gate)
        clean_key = ""
        for c in key:
            if c in _B64URL_CHARS:
                clean_key += c
            else:
                break
        if clean_key != key:
            # There was prose glued to the key!
            # The Haskell parser would fail here (endOfInput)
            # But we want to recover the link: cut the prose
            key = clean_key
        if not _is_b64url(key):
            return None

    # Parse query params (if present)
    clean_query = ""
    if query:
        params = _parse_query_params(query)
        if params is None:
            # Invalid query — glued prose. Extract the valid parameters.
            # For each parameter, take only the valid characters of the value
            clean_parts = []
            remaining = query
            while remaining:
                # Find the next parameter
                eq_idx = remaining.find("=")
                if eq_idx < 0:
                    break
                k = remaining[:eq_idx]
                remaining = remaining[eq_idx + 1 :]
                if k not in _SHORT_PARAMS:
                    break
                # Extract only the valid characters from the value
                valid_chars = (
                    _B64URL_CHARS
                    if k == "c"
                    else (_B64URL_CHARS | set(".,:-"))
                    if k == "h"
                    else set("0123456789")
                )
                v = ""
                for c in remaining:
                    if c in valid_chars:
                        v += c
                    else:
                        break
                if not v:
                    break
                clean_parts.append(f"{k}={v}")
                # Advance past the value
                remaining = remaining[len(v) :]
                # If the next char is &, advance
                if remaining.startswith("&"):
                    remaining = remaining[1:]
                else:
                    break  # prose or end
            if clean_parts:
                clean_query = "?" + "&".join(clean_parts)
        else:
            clean_query = "?" + query

    # Rebuild the clean link
    if scheme == "simplex:":
        result = f"simplex:/{link_type}#{key}{clean_query}"
    else:
        # https:// or http://
        if token.startswith("https://"):
            host_part = token[8:].split("/")[0]
        elif token.startswith("http://"):
            host_part = token[7:].split("/")[0]
        else:
            # domain without scheme
            host_part = token.split("/")[0]
        result = f"{scheme}{host_part}/{link_type}#{key}{clean_query}"

    return result


def _parse_full_link(token):
    """Parser for full links — replicates connReqUriP.
    simplex:/contact#/?v=..&smp=..&data=..
    Returns the cleaned link, or None if invalid.

    Accepts simplex:/ and simple.chat http(s) contact/invitation prefixes,
    requires the ``#/?`` query marker, and validates query parameters. Strict
    parsing requires both v and smp; if query parsing fails, a best-effort recovery
    path extracts allowlisted key=value parts (cutting data at its closing
    brace) without re-checking required parameters. Extraction/validation
    callers still filter for groupLinkId and channel exclusions.
    """
    if not token or len(token) > MAX_LINK_LEN or _CONTROL_OR_SPACE.search(token):
        return None
    low_token = token.lower()
    allowed_prefixes = (
        "simplex:/contact#/?",
        "simplex:/invitation#/?",
        "https://simplex.chat/contact#/?",
        "https://www.simplex.chat/contact#/?",
        "http://simplex.chat/contact#/?",
        "http://www.simplex.chat/contact#/?",
    )
    if not low_token.startswith(allowed_prefixes):
        return None
    if "/contact#/?" not in low_token and "/invitation#/?" not in low_token:
        return None

    # Extract the part after #/?
    hash_idx = token.lower().find("#/?")
    if hash_idx < 0:
        return None

    prefix = token[: hash_idx + 3]  # scheme:///mode#/?
    query = token[hash_idx + 3 :]

    # Parse query params
    params = _parse_query_params(query, short_link=False)
    if params is None:
        # Strict parsing failed (usually glued prose): best-effort extraction
        # of allowlisted parameters. This path does not enforce v/smp presence.
        clean_params = []
        for part in query.split("&"):
            if "=" in part:
                k, _, v = part.partition("=")
                if k in _FULL_PARAMS and v:
                    # Check whether the value contains prose
                    # For data= (JSON), check that it ends with }
                    if k == "data":
                        if "%7D" in v or "}" in v:
                            # Cut after the last } or %7D
                            for end_marker in ["%7D", "}"]:
                                idx = v.rfind(end_marker)
                                if idx >= 0:
                                    v = v[: idx + len(end_marker)]
                                    break
                        else:
                            break  # data without closure = prose
                    clean_params.append(f"{k}={v}")
                else:
                    break
            else:
                break
        if clean_params:
            return prefix + "&".join(clean_params)
        return None

    # Check the required parameters
    if "v" not in params or "smp" not in params:
        return None

    return prefix + query


def extract_simplex_links(text):
    """Extracts ALL SimpleX group links from a text.

    Replicates the behaviour of Markdown.hs wordMD:
    1. Splits on spaces
    2. For each token, strip trailing punctuation
    3. Tries to parse it as a SimpleX link (short or full)
    4. If valid, adds it to the list

    Also supports links obfuscated with spaces (hasObfuscatedSimplexLink).
    Input is treated as untrusted: input length and token count are truncated,
    tokens containing control/space characters are rejected, query/link
    lengths are bounded, and at most
    MAX_LINKS_PER_MESSAGE links are returned. Only group links are returned
    (personal contact links, invitations without groupLinkId and channel links
    are dropped). The space-obfuscated second pass runs only when the normal
    pass finds nothing and only recognizes /g# short links. Duplicates and
    links that are prefixes of another found link are removed.
    """
    if not text or not isinstance(text, str):
        return []
    if len(text) > MAX_INPUT_LEN:
        text = text[:MAX_INPUT_LEN]
    # Reject non-text control bytes instead of silently stripping them; this
    # prevents a control character from turning an invalid token into a valid
    # prefix link during recovery.
    if any((ord(ch) < 32 and ch not in "\t\n\r") or ord(ch) == 127 for ch in text):
        return []

    # Separate concatenated links without spaces: when a user pastes
    # several links stuck together (...1230https://...), text.split()
    # sees them as a single token, so we insert a space before each
    # URL scheme to separate them.
    text = re.sub(r"(https?://)", r" \1", text)
    text = re.sub(r"(simplex:/)", r" \1", text)
    text = text.strip()

    links = []

    # First pass: split on spaces (like Markdown.hs)
    tokens = text.split()
    if len(tokens) > 2000:
        tokens = tokens[:2000]
    for token in tokens:
        if len(links) >= MAX_LINKS_PER_MESSAGE:
            break
        # Strip trailing punctuation (like isPunctuation')
        clean = token.rstrip(_STRIP_TRAILING)
        if len(clean) < 10 or len(clean) > MAX_LINK_LEN:
            continue
        if _CONTROL_OR_SPACE.search(clean):
            continue

        # Check whether it starts with a valid scheme
        is_simplex = False
        for scheme in _SCHEMES:
            if clean.lower().startswith(scheme):
                is_simplex = True
                break

        # Check whether it is a domain with /g# etc
        if not is_simplex and re.match(
            r"^[a-zA-Z0-9.-]+\.(?:im|chat|com|onion|moe|net|org|io)/[iacgrIACGR][#/]",
            clean,
        ):
            is_simplex = True

        if not is_simplex:
            continue

        # Try the short link first
        result = _parse_short_link(clean)
        if result:
            # Filter: only /g# (group). /a# personal contacts and /c# channels
            # must never be queued as joinable group links.
            low = result.lower()
            if "/g#" in low:
                links.append(result)
                continue
            if (
                "/contact#" in low
                and "grouplinkid" in urllib.parse.unquote(low).lower()
            ):
                links.append(result)
                continue
            # Skip /a#, /i#, /c#, /invitation and channel links
            continue

        # Try the full link
        result = _parse_full_link(clean)
        if result:
            low = result.lower()
            decoded = urllib.parse.unquote(low)
            if "grouplinkid" in decoded and "/channel" not in decoded:
                links.append(result)
                continue
        # If both short link and full link failed, do NOT use the raw token
        # (the old regex captured glued prose)

    # Second pass: links obfuscated with spaces (hasObfuscatedSimplexLink)
    # Only if the first pass found no links
    if not links:
        no_spaces = text.replace(" ", "")
        if len(no_spaces) <= MAX_INPUT_LEN:
            for m in re.finditer(
                r"(?:simplex:/|https?://[a-zA-Z0-9.-]+/)(?:[gG])#[A-Za-z0-9_-]+(?:\?[a-zA-Z0-9%._~+-=&]+)?",
                no_spaces,
            ):
                if len(links) >= MAX_LINKS_PER_MESSAGE:
                    break
                raw = m.group(0)
                if len(raw) > MAX_LINK_LEN:
                    continue
                result = _parse_short_link(raw)
                if result:
                    links.append(result)

    # Dedup: remove duplicates and links that are prefixes of others
    unique = []
    for l in links:
        if l not in unique:
            # Check that it is not a prefix of another link already present
            is_prefix = any(other != l and other.startswith(l) for other in links)
            if not is_prefix:
                unique.append(l)
    return unique[:MAX_LINKS_PER_MESSAGE]


def validate_group_link(link: str) -> str:
    """Validate and return a single group link, or '' if unsafe/invalid.

    Rejects control characters, whitespace, command-looking tokens, channel
    links, personal contact links and overlong values. This is the final gate
    before a link is stored or passed to the SimpleX CLI. Strips surrounding
    whitespace, requires an http(s)/simplex scheme, rejects quote/shell
    metacharacters, and requires the extractor's result to match the whole
    candidate (equal or suffix relationship); returns the cleaned link.
    """
    if not link or not isinstance(link, str):
        return ""
    candidate = link.strip()
    if not candidate or len(candidate) > MAX_LINK_LEN:
        return ""
    if _CONTROL_OR_SPACE.search(candidate) or any(
        ch in candidate for ch in ('"', "'", "`", ";", "|")
    ):
        return ""
    low = candidate.lower()
    if low.startswith(("http://", "https://", "simplex:/", "simplex:")):
        pass
    else:
        return ""
    extracted = extract_simplex_links(candidate)
    if not extracted:
        return ""
    # Require the parser to accept the whole candidate as one link (no glued prose).
    for link_out in extracted:
        if (
            link_out == candidate
            or link_out.endswith(candidate)
            or candidate.endswith(link_out)
        ):
            decoded = urllib.parse.unquote(link_out.lower())
            if "/channel" in decoded or "simplex:/channel" in decoded:
                return ""
            return link_out
    return ""


def classify_link_kind(link: str) -> str:
    """Return 'channel', 'contact', 'invitation', 'group' or 'unknown'.

    Classification is a lowercase/percent-decoded substring heuristic used for
    labeling untrusted input, not a safety validator: channel indicators take
    precedence, then /a#, decoded groupLinkId, invitation/contact prefixes and
    finally /g#.
    """
    if not link or not isinstance(link, str):
        return "unknown"
    low = link.lower()
    decoded = urllib.parse.unquote(low)
    if (
        "/c#" in low
        or "simplex:/channel" in low
        or "type=channel" in decoded
        or '"type":"channel"' in decoded
    ):
        return "channel"
    if "/a#" in low or "simplex:/a#" in low:
        return "contact"
    if "grouplinkid" in decoded:
        return "group"
    if "/invitation#" in low:
        return "invitation"
    if "/contact#" in low:
        return "contact"
    if "/g#" in low:
        return "group"
    return "unknown"


# Manual smoke test (not part of the unit test suite).
if __name__ == "__main__":
    test_cases = [
        # Link with glued prose (the original bug)
        "https://smp2.taurix.net/g#I30wHTKrkDaL8MF4c4cF0F8FL9qkss97SKirxP_53qM?c=JBPzhoYceX_5Whpk5udGO8arTdXNDF2vi0SD0yQQWfI'tknowwheretoshareyourlink?Wanttofindotherlinks?TryOnlyLinks",
        # Normal link
        "https://203.0.113.7/g#XvY6X36Aa5-bVSaoBf0A9O8kVJtYz2_FUZ04KQAuzVw?p=5223&c=nfm-LwDDqi9KDPzebYMbriFXdbE3cHvcfHeEhS-1230",
        # Link with (Found glued on
        "https://203.0.113.7/g#XvY6X36Aa5-bVSaoBf0A9O8kVJtYz2_FUZ04KQAuzVw?p=5223&c=nfm-LwDDqi9KDPzebYMbriFXdbE3cHvcfHeEhS-1230(Found",
        # Link obfuscated with spaces
        "simplex :/ g# KEY ?c= VALUE",
        # Link in the middle of text
        "Hey check out https://smp4.simplex.im/g#72X2DR7TekQ4RP-5sUaH_wdRkBBR0NHbcCHS408Jpi8 this group",
        # Personal contact link (must be SKIPPED)
        "https://203.0.113.7/a#tAKEesrXArisTK3ZrLzscwahWa_lhZ0Vus3k8dUUd_4",
        # Full link
        "simplex:/contact#/?v=2-7&smp=smp%3A%2F%2F...&data=%7B%22groupLinkId%22%3A%22...%22%7D",
    ]

    for t in test_cases:
        links = extract_simplex_links(t)
        print(f"Input:  {t[:80]}...")
        print(f"Links:  {links}")
        print()
