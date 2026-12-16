"""Shared community (group/channel) and join-role model for crawlerbot.

SimpleX Chat models channels as relay-backed groups (``useRelays`` true and
``groupProfile.publicGroup.groupType == "channel"``) while classic groups are
non-relay groups. The CLI/API role enum has no literal ``contributor`` value:
in a channel a ``member`` can publish posts while an ``observer`` can only
read, so crawlerbot exposes the channel ``member`` CLI role as the
``contributor`` join role and always maps it back to ``member`` for CLI calls.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

COMMUNITY_GROUP = "group"
COMMUNITY_CHANNEL = "channel"
COMMUNITY_UNKNOWN = "unknown"
COMMUNITY_TYPES = (COMMUNITY_GROUP, COMMUNITY_CHANNEL, COMMUNITY_UNKNOWN)

JOIN_ROLE_MEMBER = "member"
JOIN_ROLE_OBSERVER = "observer"
JOIN_ROLE_CONTRIBUTOR = "contributor"
JOIN_ROLE_UNKNOWN = "unknown"
JOIN_ROLES = (
    JOIN_ROLE_MEMBER,
    JOIN_ROLE_OBSERVER,
    JOIN_ROLE_CONTRIBUTOR,
    JOIN_ROLE_UNKNOWN,
)

CLI_EFFECTIVE_ROLES = {
    "owner",
    "admin",
    "moderator",
    "member",
    "author",
    "observer",
    "relay",
}
ADMIN_ROLES = {"owner", "admin"}
CHANNEL_PUBLISH_ROLES = {"member", "author", "moderator", "admin", "owner"}

ALLOWED_JOIN_ROLES: dict[str, tuple[str, ...]] = {
    COMMUNITY_GROUP: (JOIN_ROLE_MEMBER, JOIN_ROLE_OBSERVER),
    COMMUNITY_CHANNEL: (JOIN_ROLE_OBSERVER, JOIN_ROLE_CONTRIBUTOR),
    COMMUNITY_UNKNOWN: (),
}
DEFAULT_JOIN_ROLE: dict[str, str] = {
    COMMUNITY_GROUP: JOIN_ROLE_MEMBER,
    COMMUNITY_CHANNEL: JOIN_ROLE_OBSERVER,
    COMMUNITY_UNKNOWN: JOIN_ROLE_UNKNOWN,
}

# Role preference for public result presentation when several links exist.
PREFERRED_JOIN_ROLE = {
    COMMUNITY_GROUP: JOIN_ROLE_MEMBER,
    COMMUNITY_CHANNEL: JOIN_ROLE_OBSERVER,
    COMMUNITY_UNKNOWN: JOIN_ROLE_UNKNOWN,
}

LINK_TYPE_FILTERS = set(COMMUNITY_TYPES)
ROLE_FILTERS = set(JOIN_ROLES)

# Link verification / availability vocabulary persisted in managed_links.
VERIFICATION_UNKNOWN = "unknown"
VERIFICATION_LINK_FORMAT = "link_format"
VERIFICATION_VERIFIED = "verified"
VERIFICATION_REVOKED = "revoked"
VERIFICATION_ABSENT = "absent"
AVAILABILITY_UNKNOWN = "unknown"
AVAILABILITY_AVAILABLE = "available"
AVAILABILITY_UNAVAILABLE = "unavailable"
AVAILABILITY_REVOKED = "revoked"

PROVENANCE_MANAGED = "managed"
PROVENANCE_DISCOVERED = "discovered"


def normalize_community_type(value: Any) -> str:
    """Normalize an external or stored community type; unknown stays explicit."""
    raw = str(value or "").strip().lower()
    if raw in (COMMUNITY_GROUP, COMMUNITY_CHANNEL):
        return raw
    return COMMUNITY_UNKNOWN


def normalize_effective_role(value: Any) -> str:
    """Return a known CLI role or the explicit ``unknown`` sentinel."""
    raw = str(value or "").strip().lower()
    return raw if raw in CLI_EFFECTIVE_ROLES else "unknown"


def normalize_join_role(value: Any, community_type: str = COMMUNITY_UNKNOWN) -> str:
    """Normalize a stored/requested join role against a community type.

    Unknown or incompatible values become ``unknown`` rather than silently
    falling back to a default role.
    """
    ctype = normalize_community_type(community_type)
    raw = str(value or "").strip().lower()
    if raw in ALLOWED_JOIN_ROLES.get(ctype, ()):
        return raw
    if ctype == COMMUNITY_CHANNEL and raw in ("member", "contributor"):
        return JOIN_ROLE_CONTRIBUTOR
    if ctype == COMMUNITY_GROUP and raw == "member":
        return JOIN_ROLE_MEMBER
    if ctype == COMMUNITY_GROUP and raw == "observer":
        return JOIN_ROLE_OBSERVER
    if ctype == COMMUNITY_CHANNEL and raw == "observer":
        return JOIN_ROLE_OBSERVER
    return JOIN_ROLE_UNKNOWN


def join_role_from_cli_role(community_type: Any, cli_role: Any) -> str:
    """Map a SimpleX GroupMemberRole value to crawlerbot's join role."""
    ctype = normalize_community_type(community_type)
    raw = str(cli_role or "").strip().lower()
    if ctype == COMMUNITY_GROUP:
        if raw == "member":
            return JOIN_ROLE_MEMBER
        if raw == "observer":
            return JOIN_ROLE_OBSERVER
        return JOIN_ROLE_UNKNOWN
    if ctype == COMMUNITY_CHANNEL:
        if raw == "observer":
            return JOIN_ROLE_OBSERVER
        # SimpleX has no "contributor" role string: channel members may post
        # (GRAuthor <= GRMember), so ``member`` is the contributor join role.
        if raw == "member":
            return JOIN_ROLE_CONTRIBUTOR
        return JOIN_ROLE_UNKNOWN
    return JOIN_ROLE_UNKNOWN


def cli_role_for_join_role(community_type: Any, join_role: Any) -> str | None:
    """Return the official CLI role string for a managed link role, or None."""
    ctype = normalize_community_type(community_type)
    role = normalize_join_role(join_role, ctype)
    if ctype == COMMUNITY_GROUP:
        if role in (JOIN_ROLE_MEMBER, JOIN_ROLE_OBSERVER):
            return role
    elif ctype == COMMUNITY_CHANNEL:
        if role == JOIN_ROLE_OBSERVER:
            return "observer"
        if role == JOIN_ROLE_CONTRIBUTOR:
            return "member"
    return None


def allowed_join_roles(community_type: Any) -> tuple[str, ...]:
    return ALLOWED_JOIN_ROLES.get(normalize_community_type(community_type), ())


def default_join_role(community_type: Any) -> str:
    """Default only for newly created managed links; never for discovered links."""
    return DEFAULT_JOIN_ROLE.get(normalize_community_type(community_type), JOIN_ROLE_UNKNOWN)


def join_role_allowed(community_type: Any, join_role: Any) -> bool:
    ctype = normalize_community_type(community_type)
    role = str(join_role or "").strip().lower()
    return role in ALLOWED_JOIN_ROLES.get(ctype, ())


def is_admin_role(cli_role: Any) -> bool:
    return normalize_effective_role(cli_role) in ADMIN_ROLES


def can_publish_in_channel(cli_role: Any) -> bool:
    return normalize_effective_role(cli_role) in CHANNEL_PUBLISH_ROLES


def publication_allowed(
    community_type: Any,
    join_role: Any,
    *,
    publication_authorized: bool,
    contributor_publication_authorized: bool = False,
    verified: bool = True,
) -> bool:
    """Central publication policy for public links.

    - Unknown communities/roles are never published.
    - Group Member/Observer and Channel Observer follow the operator's
      publication authorization for the link.
    - Channel Contributor additionally requires the explicit per-link
      contributor publication authorization because it grants posting rights.
    """
    ctype = normalize_community_type(community_type)
    role = normalize_join_role(join_role, ctype)
    if not verified or not publication_authorized:
        return False
    if not join_role_allowed(ctype, role):
        return False
    if ctype == COMMUNITY_CHANNEL and role == JOIN_ROLE_CONTRIBUTOR:
        return bool(contributor_publication_authorized)
    return True


def link_kind_to_community_type(kind: Any) -> str:
    """Map a classified link kind to a community type (format-level only)."""
    raw = str(kind or "").strip().lower()
    if raw in (COMMUNITY_GROUP, COMMUNITY_CHANNEL):
        return raw
    return COMMUNITY_UNKNOWN


def community_type_from_cli(group_info: Any) -> tuple[str, bool]:
    """Extract ``(community_type, verified)`` from a SimpleX GroupInfo JSON object.

    Verified SimpleX Chat shapes (pinned 7.2 source):
    - channel: ``groupProfile.publicGroup.groupType == "channel"``;
    - classic group: ``useRelays == false`` and no ``publicGroup`` (P2P group),
      or ``publicGroup.groupType == "group"``;
    - any unknown/newer groupType string, relay group without a recognized
      publicGroup type, or inconsistent ``useRelays``/``publicGroup`` remains
      ``unknown`` instead of being guessed as group.
    """
    if not isinstance(group_info, dict):
        return COMMUNITY_UNKNOWN, False
    profile = group_info.get("groupProfile")
    if not isinstance(profile, dict):
        profile = {}
    public = profile.get("publicGroup")
    use_relays = group_info.get("useRelays")
    public_raw = public.get("groupType") if isinstance(public, dict) else None
    public_type = (
        public_raw.strip().lower() if isinstance(public_raw, str) else ""
    )
    if isinstance(public, dict):
        if public_type == COMMUNITY_CHANNEL:
            if use_relays is False:
                return COMMUNITY_UNKNOWN, False
            return COMMUNITY_CHANNEL, True
        if public_type == COMMUNITY_GROUP:
            if use_relays is False:
                return COMMUNITY_UNKNOWN, False
            return COMMUNITY_GROUP, True
        if isinstance(public_raw, str) and public_raw.strip():
            return COMMUNITY_UNKNOWN, True
        # publicGroup without a usable type is not enough to classify.
        return COMMUNITY_UNKNOWN, False
    if use_relays is False:
        return COMMUNITY_GROUP, True
    return COMMUNITY_UNKNOWN, False


@dataclass(frozen=True)
class SearchFilters:
    clean_query: str
    types: frozenset[str]
    roles: frozenset[str]
    invalid: bool = False


_QUERY_TOKEN_RE = re.compile(r'"[^"]*"|\(|\)|[^\s()]+')


def _cleanup_filtered_query(text: str) -> str:
    """Remove empty parens and dangling/duplicated boolean operators safely.

    Preserves quoted phrases and parentheses. Only uppercase AND/OR tokens are
    treated as operators, matching the bot search grammar.
    """
    tokens = _QUERY_TOKEN_RE.findall(text or "")
    changed = True
    while changed:
        changed = False
        out: list[str] = []
        for idx, tok in enumerate(tokens):
            nxt = tokens[idx + 1] if idx + 1 < len(tokens) else ""
            prev = tokens[idx - 1] if idx > 0 else ""
            if tok in ("AND", "OR"):
                if not out or not nxt or out[-1] in ("(", "AND", "OR"):
                    changed = True
                    continue
                if nxt in (")", "AND", "OR"):
                    changed = True
                    continue
                if prev == "NOT":
                    # NOT is unary; AND/OR after NOT is dangling.
                    changed = True
                    continue
            out.append(tok)
        # Remove adjacent empty parentheses repeatedly.
        collapsed = list(out)
        idx = 0
        while idx + 1 < len(collapsed):
            if collapsed[idx] == "(" and collapsed[idx + 1] == ")":
                del collapsed[idx : idx + 2]
                changed = True
                idx = max(0, idx - 1)
            else:
                idx += 1
        tokens = collapsed
    return " ".join(tokens).strip()


def extract_search_filters(query: str) -> SearchFilters:
    """Remove ``type:``/``role:`` filter tokens (outside quotes) from a query.

    Returns normalized remaining query and filter sets. Invalid filter values
    mark ``invalid=True`` so callers return no matches instead of silently
    ignoring the filter. Keeps existing AND/OR/NOT, parentheses and quoted
    phrases intact (including when a filter token is adjacent to an operator).
    """
    raw = str(query or "")
    out: list[str] = []
    types: set[str] = set()
    roles: set[str] = set()
    invalid = False
    i = 0
    n = len(raw)
    in_quote = False
    while i < n:
        ch = raw[i]
        if ch == '"':
            in_quote = not in_quote
            out.append(ch)
            i += 1
            continue
        if not in_quote:
            j = i
            while j < n and (raw[j].isalnum() or raw[j] == "_"):
                j += 1
            if j > i and j < n and raw[j] == ":":
                key = raw[i:j].lower()
                if key in ("type", "role"):
                    k = j + 1
                    while k < n and (raw[k].isalnum() or raw[k] == "_"):
                        k += 1
                    val = raw[j + 1 : k].strip().lower()
                    before_ok = i == 0 or raw[i - 1].isspace() or raw[i - 1] in "()"
                    after_ok = k == n or raw[k].isspace() or raw[k] in "()"
                    if before_ok and after_ok and val:
                        if key == "type":
                            if val in LINK_TYPE_FILTERS:
                                types.add(val)
                            else:
                                invalid = True
                        else:
                            if val in ROLE_FILTERS:
                                roles.add(val)
                            else:
                                invalid = True
                        # Keep a separator so adjacent tokens do not merge.
                        out.append(" ")
                        i = k
                        continue
        out.append(ch)
        i += 1
    clean = _cleanup_filtered_query("".join(out))
    return SearchFilters(
        clean_query=clean,
        types=frozenset(types),
        roles=frozenset(roles),
        invalid=invalid,
    )


def row_matches_filters(
    row: Any,
    filters: SearchFilters,
    *,
    public_join_roles: set[str] | None = None,
) -> bool:
    if filters.invalid:
        return False
    if filters.types:
        if isinstance(row, dict):
            raw_type = row.get("community_type", COMMUNITY_UNKNOWN)
        else:
            try:
                raw_type = row.get("community_type", COMMUNITY_UNKNOWN)
            except (AttributeError, KeyError, TypeError, IndexError):
                raw_type = COMMUNITY_UNKNOWN
        row_type = normalize_community_type(raw_type)
        if row_type not in filters.types:
            return False
    if filters.roles:
        roles = public_join_roles if public_join_roles is not None else set()
        if not (roles & set(filters.roles)):
            return False
    return True
