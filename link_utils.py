"""Shared SimpleX community link normalization and extraction helpers.

This module centralizes cleaning, canonicalization and short-link token
extraction so bot DMs and the web dashboard accept and store identical links.
No protocol links are fabricated; only text already extracted/validated by
``simplex_link_parser`` is normalized for deduplication and safely bounded.
"""

from __future__ import annotations

import re
import unicodedata
import urllib.parse

MAX_LINK_LEN = 4096


def public_profile_text(value: str | None) -> str:
    """Keep profile prose separate from verified managed invitations."""
    if not value:
        return ""

    if value.isascii() and not any(ch in value for ch in (":", "#", "%", "=")):
        return value

    def redact(match: re.Match[str]) -> str:
        token = match.group()
        probe = unicodedata.normalize("NFKC", token).casefold()
        for _ in range(3):
            if "%" not in probe:
                break
            probe = urllib.parse.unquote(probe).casefold()
        if any(
            marker in probe
            for marker in (
                "simplex:",
                "http:",
                "https:",
                "/g#",
                "/c#",
                "/a#",
                "/contact#",
                "/invitation#",
                "smp:",
                "smp=",
                "%25",
            )
        ):
            return "…"
        return token

    return re.sub(r"\S+", redact, value)


def is_short_community_link(link: str) -> bool:
    """True for SimpleX short group (/g#) or channel (/c#) links."""
    low = (link or "").lower()
    return "/g#" in low or "/c#" in low


def trim_short_group_link_tail(link: str) -> str:
    """Trim prose / glued URLs after short /g# and /c# community links.

    Short links pack fixed-length base64url values (community token 43 chars,
    ?c= 43 chars, ?h= 56 chars + optional .onion). When pasted without spacing,
    following words or a second URL can be glued on; cut only the fixed values
    and known protocol fragments, preserving the real link + query string.
    """
    if not is_short_community_link(link):
        return link

    # 1) Cut prose glued to the 43-char token when there is no query string.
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
    def _cut_b64(value: str, name: str, length: int) -> str:
        pat = re.compile(
            r"([?&]"
            + name
            + r"=)([A-Za-z0-9_-]{"
            + str(length)
            + r"})((?:[A-Za-z0-9_-]|\.[A-Za-z0-9_-]+)+)?"
        )
        return pat.sub(lambda mm: mm.group(1) + mm.group(2), value)

    def _cut_host(value: str) -> str:
        pat = re.compile(
            r"([?&]h=)([A-Za-z0-9_-]{56})(\.onion)?(?:[A-Za-z0-9_-]|\.[A-Za-z0-9_-]+)*"
        )
        return pat.sub(
            lambda mm: mm.group(1) + mm.group(2) + (mm.group(3) or ""), value
        )

    link = _cut_b64(link, "c", 43)
    link = _cut_host(link)

    # 3) Strip a glued trailing protocol fragment after the /g# or /c# token.
    _mtail = re.search(r"(/(?:g|c)#[A-Za-z0-9_-]{43})(.*)$", link, flags=re.IGNORECASE)
    if _mtail:
        tail = _mtail.group(2)
        # A leading ampersand can also introduce a real query parameter.
        fragment = tail[1:] if tail.startswith(("+", "&")) else tail
        fragment = fragment.lower()
        if fragment in ("http", "https") or fragment.startswith(
            ("http://", "https://", "simplex:", "simplex/")
        ):
            link = link[: _mtail.start(2)]
    return link


def _strip_link_suffixes(link: str) -> str:
    """Scan fixed-size suffixes backwards and copy the retained prefix once."""
    # A complete short-link value can itself end in a paste marker.
    if is_short_community_link(link) and re.search(
        r"(?:(?:/[gc]#|[?&]c=)[A-Za-z0-9_-]{43}|[?&]h=[A-Za-z0-9_-]{56})$",
        link,
        flags=re.IGNORECASE | re.ASCII,
    ):
        return link
    suffixes = ("added", "crawlersimplex")
    end = len(link)
    while end:
        for suffix in suffixes:
            start = end - len(suffix)
            if start >= 0 and link[start:end].lower() == suffix:
                end = start
                break
        else:
            break
    return link[:end]


def clean_link(raw: str) -> str:
    """Remove whitespace/trailing garbage and normalize the protocol of a link."""
    link = re.sub(r"\s+", "", raw or "").strip()
    # Strip glued parenthesized suffixes like (Found, (Added, (Discovered.
    open_paren = link.find("(", link.rfind(")") + 1)
    if open_paren >= 0:
        link = link[:open_paren]
    link = _strip_link_suffixes(link)
    # If a JSON-encoded groupLinkId is present, keep through its terminator.
    m_end = re.search(
        r"(%7D|})(?=[^/?#&=]*$|[A-Z][A-Za-z0-9_.-]*$)", link, flags=re.IGNORECASE
    )
    if m_end and "grouplinkid" in urllib.parse.unquote(link).lower():
        link = link[: m_end.end()]
    dot = link.rfind(".")
    if dot >= 0:
        digits_start = dot
        while digits_start > 0 and link[digits_start - 1].isdigit():
            digits_start -= 1
        if (
            digits_start < dot
            and dot + 1 < len(link)
            and link[dot + 1].isalpha()
            and digits_start > 0
            and link[digits_start - 1]
            in "}]=0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
            and all(
                ch
                in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_.-"
                for ch in link[dot + 1 :]
            )
        ):
            link = link[:digits_start]
    link = trim_short_group_link_tail(link)
    if "grouplinkid" in urllib.parse.unquote(link).lower():
        link = re.sub(r"(?<=[}\]=0-9A-Za-z])([A-Z][A-Za-z0-9_.-]{3,})$", "", link)
    if is_short_community_link(link):
        for param in ("c", "h", "p", "srv", "dh", "q", "v"):
            pat = re.compile(r"[?&]" + param + r"=([A-Za-z0-9%._~+-]+)")
            match = pat.search(link)
            if match:
                end = match.end()
                if end < len(link) and link[end] not in ("&", "/", "#"):
                    link = link[:end]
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


def canonicalize_link_for_storage(raw: str) -> str:
    """Normalize a link for storage/deduplication; reject unsafe characters.

    Applies the same control/newline/quote/metacharacter checks as the bot
    entry points so chat and dashboard submissions converge on one format.
    """
    link = (raw or "")[:MAX_LINK_LEN]
    if not link:
        return ""
    # Reject control characters in the original input before whitespace
    # normalization could silently strip newlines/tabs and accept a mangled link.
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in link):
        return ""
    link = clean_link(link)
    if not link or len(link) > MAX_LINK_LEN:
        return ""
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in link):
        return ""
    if any(ch in link for ch in ('"', "'", "`", ";", "|")):
        return ""
    link = _strip_link_suffixes(link)
    try:
        u = urllib.parse.urlsplit(link)
        if (
            u.scheme in ("http", "https")
            and u.netloc.lower() in ("simplex.chat", "www.simplex.chat")
            and u.path.startswith("/contact")
        ):
            link = "simplex:/contact" + (("#" + u.fragment) if u.fragment else "")
    except (TypeError, ValueError):
        pass
    return link.rstrip(".,;:!?)}]>\"'")


def extract_group_link_id(link: str) -> str:
    """Extract the protocol groupLinkId value from a link, if present."""
    if not link:
        return ""
    try:
        decoded = urllib.parse.unquote(link)
    except (TypeError, ValueError):
        decoded = link
    m = re.search(
        r'groupLinkId["\']?\s*[:=]\s*["\']?([A-Za-z0-9_\-+=/]+)',
        decoded,
        re.IGNORECASE,
    )
    if m:
        return m.group(1)
    m = re.search(r"groupLinkId%22%3A%22([A-Za-z0-9_\-]+(?:%3D)*)", link, re.IGNORECASE)
    if m:
        return m.group(1)
    return ""
