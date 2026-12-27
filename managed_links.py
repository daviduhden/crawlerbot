"""Managed and discovered community invitation links for crawlerbot.

All permanent addresses and reusable group/channel links are created, retrieved,
rotated and revoked only through official SimpleX Chat CLI operations. This
module persists link metadata, community/link roles and publication policy; it
never fabricates SimpleX links or modifies SimpleX internal databases.

Security rules:
- Private one-time invitations are never stored as managed links.
- Managed links require explicit operator publication authorization and a
  confirmed admin/owner role in the community; SimpleX CLI still enforces its
  own role check.
- Discovered links are stored with provenance ``discovered`` and are never
  published automatically; their role remains unknown unless verified from an
  official CLI response.
- Channel contributor links (SimpleX CLI role ``member``) additionally require
  an explicit per-link contributor publication authorization.
- Rotating/replacing an active managed link requires an explicit operator
  action and preserves the prior row as revoked for audit.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from typing import Any

import community_model as cm
import db as db_layer

LINK_TYPES = ("address", "group")
COMPONENTS = ("scraper", "frontend")
ADMIN_ROLES = cm.ADMIN_ROLES
GROUP_ACTION_NAMES = (
    "check_group_link",
    "create_group_link",
    "revoke_group_link",
    "set_group_link_role",
    "rotate_group_link",
    "refresh_group_permissions",
)
ADDRESS_ACTION_NAMES = (
    "refresh_address",
    "create_address",
    "rotate_address",
    "revoke_address",
)


def _lock_group_for_update(conn: Any, group_id: int | None) -> None:
    """Serialize PostgreSQL read-modify-write transactions for one community."""
    if group_id is None or getattr(db_layer, "BACKEND", "") != "postgres":
        return
    conn.execute(
        "SELECT group_id FROM groups WHERE group_id=? FOR UPDATE", (int(group_id),)
    ).fetchone()


NEW_GROUP_ACTION_NAMES = ("set_group_link_role", "rotate_group_link")


class GroupLinkConflictError(ValueError):
    """Raised when a single active managed link conflicts with a different link."""

    def __init__(self, existing: dict[str, Any], requested_role: str = ""):
        self.existing = existing
        self.requested_role = requested_role
        super().__init__(
            "community already has an active managed link with a different "
            "identity/role; use an explicit rotate or role-change action"
        )


class GroupLinkRoleMismatchError(ValueError):
    """Raised when CLI link role verification does not match the request."""


def _as_dict(row: Any) -> dict[str, Any] | None:
    """Convert a sqlite3.Row/HybridRow to a plain dict, or None if unavailable."""
    if row is None:
        return None
    try:
        return dict(row)
    except (TypeError, ValueError):
        return None


def parse_created_link_contact(payload: dict[str, Any] | None) -> tuple[str, str]:
    """Extract (full_link, short_link) from a SimpleX response payload."""
    if not isinstance(payload, dict):
        return "", ""
    candidates = []
    for source in (
        payload,
        payload.get("contactLink"),
        payload.get("connLinkContact"),
        payload.get("groupLink"),
    ):
        if isinstance(source, dict):
            if isinstance(source.get("connLinkContact"), dict):
                candidates.append(source["connLinkContact"])
            candidates.append(source)
    for item in candidates:
        full = str(item.get("connFullLink") or "").strip()
        short = str(item.get("connShortLink") or "").strip()
        if full or short:
            return full, short
    return "", ""


def parse_group_link(payload: dict[str, Any] | None) -> dict[str, Any] | None:
    """Parse a CRGroupLink/CRGroupLinkCreated response into normalized fields."""
    if not isinstance(payload, dict):
        return None
    group_link = payload.get("groupLink")
    if not isinstance(group_link, dict):
        return None
    full, short = parse_created_link_contact(group_link)
    if not full and not short:
        return None
    link_id = str(group_link.get("groupLinkId") or "").strip()
    role = str(group_link.get("acceptMemberRole") or "").strip().lower()
    return {
        "full_link": full,
        "short_link": short,
        "link_id": link_id,
        "accept_member_role": role,
    }


def _group_community_type(conn: Any, group_id: int) -> str:
    try:
        row = conn.execute(
            "SELECT community_type FROM groups WHERE group_id=?",
            (int(group_id),),
        ).fetchone()
    except sqlite3.Error:
        row = None
    if row is not None:
        try:
            return cm.normalize_community_type(row["community_type"])
        except (KeyError, IndexError, TypeError, ValueError):
            return cm.COMMUNITY_UNKNOWN
    return cm.COMMUNITY_UNKNOWN


def get_group_community_type(conn: Any, group_id: int) -> str:
    """Public wrapper returning the stored normalized community type."""
    return _group_community_type(conn, group_id)


def _infer_link_community_type(full_link: str, short_link: str) -> str:
    import simplex_link_parser as parser

    kind = parser.classify_link_kind(short_link or full_link)
    return cm.link_kind_to_community_type(kind)


def get_active_address(conn: Any, component: str) -> dict[str, Any] | None:
    """Return the newest active permanent address for a component, if any."""
    row = conn.execute(
        "SELECT * FROM managed_links WHERE link_type='address' AND component=? "
        "AND state='active' ORDER BY id DESC LIMIT 1",
        (component,),
    ).fetchone()
    return _as_dict(row)


def record_address(
    conn: Any,
    component: str,
    full_link: str,
    short_link: str,
    link_id: str = "",
) -> dict[str, Any] | None:
    """Idempotently persist the permanent address for a component."""
    full_link = (full_link or "").strip()
    short_link = (short_link or "").strip()
    link_id = str(link_id or "").strip()
    if not full_link and not short_link:
        return None
    with db_layer.transaction(conn):
        existing = get_active_address(conn, component)
        if existing and (
            (full_link and existing.get("full_link") == full_link)
            or (short_link and existing.get("short_link") == short_link)
        ):
            conn.execute(
                "UPDATE managed_links SET "
                "full_link=CASE WHEN ?!='' THEN ? ELSE full_link END, "
                "short_link=CASE WHEN ?!='' THEN ? ELSE short_link END, "
                "last_checked_at=datetime('now') WHERE id=?",
                (full_link, full_link, short_link, short_link, existing["id"]),
            )
            row = conn.execute(
                "SELECT * FROM managed_links WHERE id=?", (existing["id"],)
            ).fetchone()
            return _as_dict(row)
        conn.execute(
            "UPDATE managed_links SET state='revoked', revoked_at=datetime('now'), "
            "availability_state='revoked' "
            "WHERE link_type='address' AND component=? AND state='active'",
            (component,),
        )
        if not link_id:
            link_id = (
                "h:"
                + hashlib.sha256((full_link or short_link).encode()).hexdigest()[:24]
            )
        while conn.execute(
            "SELECT 1 FROM managed_links WHERE link_type='address' "
            "AND component=? AND owner_id=? AND link_id=?",
            (component, component, link_id),
        ).fetchone():
            link_id = f"{link_id}:{uuid.uuid4().hex[:8]}"
        cur = conn.execute(
            "INSERT INTO managed_links "
            "(link_type, component, owner_id, link_id, full_link, short_link, state, "
            "publication_authorized, community_type, join_role, provenance, is_managed, "
            "verification_state, availability_state, last_checked_at) "
            "VALUES ('address', ?, ?, ?, ?, ?, 'active', 1, 'unknown', 'unknown', "
            "'managed', 1, 'verified', 'available', datetime('now'))",
            (component, component, link_id, full_link, short_link),
        )
        row = conn.execute(
            "SELECT * FROM managed_links WHERE id=?",
            (getattr(cur, "lastrowid", None),),
        ).fetchone()
        return _as_dict(row)


def revoke_address(conn: Any, component: str) -> int:
    """Mark active permanent address rows revoked; return the number affected."""
    with db_layer.transaction(conn):
        cur = conn.execute(
            "UPDATE managed_links SET state='revoked', revoked_at=datetime('now'), "
            "last_checked_at=datetime('now'), availability_state='revoked' "
            "WHERE link_type='address' AND component=? AND state='active'",
            (component,),
        )
        return int(cur.rowcount or 0)


def record_discovered_link(
    conn: Any,
    link: str,
    *,
    group_id: int | None = None,
    source: str = "",
    evidence: str = "",
) -> dict[str, Any] | None:
    """Store a discovered group/channel link without granting publication rights.

    Preserves existing managed records and publication decisions. The role is
    explicitly unknown because a plain link URI does not encode the accept
    role. Community type is only parsed from the link format and marked
    unverified until reconciled with official CLI group metadata.
    """
    import simplex_link_parser as parser

    link = (link or "").strip()
    if not link:
        return None
    try:
        validated = parser.validate_group_link(link)
    except (TypeError, ValueError):
        return None
    if not validated:
        return None
    link = validated
    kind = parser.classify_link_kind(link)
    ctype = cm.link_kind_to_community_type(kind)
    link_id = "h:" + hashlib.sha256(link.encode()).hexdigest()[:24]
    is_short = "/g#" in link.lower() or "/c#" in link.lower()
    full_link = "" if is_short else link
    short_link = link if is_short else ""
    source_clean = str(source or "")[:200]
    evidence_clean = str(evidence or "")[:500]
    with db_layer.transaction(conn):
        existing = conn.execute(
            "SELECT * FROM managed_links WHERE link_type='group' AND component='scraper' "
            "AND owner_id='scraper' AND link_id=?",
            (link_id,),
        ).fetchone()
        if existing:
            d = _as_dict(existing) or {}
            old_ctype = cm.normalize_community_type(d.get("community_type"))
            new_group = (
                d.get("group_id")
                if d.get("group_id") is not None
                else (int(group_id) if group_id else None)
            )
            new_ctype = (
                ctype
                if ctype != cm.COMMUNITY_UNKNOWN and old_ctype == cm.COMMUNITY_UNKNOWN
                else old_ctype
            )
            new_evidence = (
                evidence_clean
                if evidence_clean and not d.get("public_evidence")
                else (d.get("public_evidence") or "")
            )
            existing_metadata: dict[str, Any] = {}
            raw_metadata = d.get("metadata") or ""
            if raw_metadata:
                try:
                    parsed_metadata = json.loads(raw_metadata)
                    if isinstance(parsed_metadata, dict):
                        existing_metadata = parsed_metadata
                except (TypeError, ValueError):
                    existing_metadata = {"previous": str(raw_metadata)[:500]}
            if source_clean:
                existing_metadata["source"] = source_clean
            new_metadata = (
                json.dumps(existing_metadata, sort_keys=True)
                if existing_metadata
                else (d.get("metadata") or "")
            )
            conn.execute(
                "UPDATE managed_links SET group_id=?, community_type=?, "
                "public_evidence=?, metadata=? WHERE id=?",
                (new_group, new_ctype, new_evidence, new_metadata, d["id"]),
            )
            row = conn.execute(
                "SELECT * FROM managed_links WHERE id=?", (d["id"],)
            ).fetchone()
            return _as_dict(row)
        cur = conn.execute(
            "INSERT INTO managed_links "
            "(link_type, component, owner_id, group_id, link_id, full_link, short_link, "
            "state, publication_authorized, accept_member_role, community_type, join_role, "
            "provenance, is_managed, verification_state, availability_state, "
            "contributor_publication_authorized, public_evidence, metadata) "
            "VALUES ('group', 'scraper', 'scraper', ?, ?, ?, ?, 'active', 0, '', ?, "
            "'unknown', 'discovered', 0, 'link_format', 'unknown', 0, ?, ?)",
            (
                int(group_id) if group_id else None,
                link_id,
                full_link,
                short_link,
                ctype,
                evidence_clean,
                json.dumps({"source": source_clean}),
            ),
        )
        row = conn.execute(
            "SELECT * FROM managed_links WHERE id=?",
            (getattr(cur, "lastrowid", None),),
        ).fetchone()
        return _as_dict(row)


def get_active_group_link(
    conn: Any, component: str, group_id: int
) -> dict[str, Any] | None:
    """Return the newest active *managed* link for component/community."""
    row = conn.execute(
        "SELECT * FROM managed_links WHERE link_type='group' AND component=? "
        "AND group_id=? AND state='active' AND COALESCE(provenance,'managed')='managed' "
        "AND COALESCE(is_managed,1)=1 ORDER BY id DESC LIMIT 1",
        (component, int(group_id)),
    ).fetchone()
    return _as_dict(row)


def get_group_publication_authorization(
    conn: Any, component: str, group_id: int
) -> bool:
    """Return the explicit operator publication decision for a group/component."""
    row = conn.execute(
        "SELECT publication_authorized FROM managed_group_publications "
        "WHERE component=? AND group_id=?",
        (component, int(group_id)),
    ).fetchone()
    return bool(row and row["publication_authorized"])


def set_group_publication_authorization(
    conn: Any, component: str, group_id: int, authorized: bool
) -> None:
    """Explicit operator publication decision for managed links of a community."""
    if component not in COMPONENTS:
        raise ValueError("invalid component")
    with db_layer.transaction(conn):
        conn.execute(
            "INSERT INTO managed_group_publications "
            "(component, group_id, publication_authorized, authorized_at, updated_at) "
            "VALUES (?, ?, ?, CASE WHEN ? = 1 THEN datetime('now') ELSE NULL END, datetime('now')) "
            "ON CONFLICT(component, group_id) DO UPDATE SET "
            "publication_authorized=excluded.publication_authorized, "
            "authorized_at=CASE WHEN excluded.publication_authorized=1 THEN datetime('now') ELSE NULL END, "
            "updated_at=datetime('now')",
            (component, int(group_id), 1 if authorized else 0, 1 if authorized else 0),
        )
        if authorized:
            conn.execute(
                "UPDATE managed_links SET publication_authorized=1 "
                "WHERE link_type='group' AND component=? AND group_id=? "
                "AND state='active' AND COALESCE(is_managed,0)=1 "
                "AND COALESCE(provenance,'managed')='managed'",
                (component, int(group_id)),
            )
        else:
            conn.execute(
                "UPDATE managed_links SET publication_authorized=0, "
                "contributor_publication_authorized=0 "
                "WHERE link_type='group' AND component=? AND group_id=?",
                (component, int(group_id)),
            )


def set_link_publication_authorization(
    conn: Any,
    link_id: int,
    authorized: bool,
    *,
    contributor_publication_authorized: bool | None = None,
) -> dict[str, Any] | None:
    """Set per-link publication flags (contributor requires explicit extra flag)."""
    with db_layer.transaction(conn):
        row = conn.execute(
            "SELECT * FROM managed_links WHERE id=? AND link_type='group'",
            (int(link_id),),
        ).fetchone()
        if not row:
            return None
        row_d = _as_dict(row) or {}
        row_ctype = cm.normalize_community_type(row_d.get("community_type"))
        row_role = cm.normalize_join_role(row_d.get("join_role"), row_ctype)
        existing_contrib = int(row_d.get("contributor_publication_authorized") or 0)
        if contributor_publication_authorized is not None:
            allowed_contrib = (
                bool(contributor_publication_authorized)
                and bool(authorized)
                and row_ctype == cm.COMMUNITY_CHANNEL
                and row_role == cm.JOIN_ROLE_CONTRIBUTOR
            )
            new_contrib = 1 if allowed_contrib else 0
        else:
            new_contrib = existing_contrib if authorized else 0
        conn.execute(
            "UPDATE managed_links SET publication_authorized=?, "
            "contributor_publication_authorized=?, last_checked_at=datetime('now') "
            "WHERE id=?",
            (1 if authorized else 0, new_contrib, int(link_id)),
        )
        updated = conn.execute(
            "SELECT * FROM managed_links WHERE id=?", (int(link_id),)
        ).fetchone()
        return _as_dict(updated)


def record_group_link(
    conn: Any,
    component: str,
    group_id: int,
    parsed: dict[str, Any],
    *,
    authorized: bool | None = None,
    community_type: str | None = None,
    expected_join_role: str | None = None,
    contributor_publication_authorized: bool = False,
    allow_replace: bool = False,
) -> dict[str, Any] | None:
    """Idempotently persist a parsed official managed group/channel link.

    If an active managed link already exists for this component/community,
    updating the same link_id refreshes metadata; a different link_id raises
    GroupLinkConflictError unless ``allow_replace=True`` is passed by an
    explicit rotation action. The previous row is kept revoked for audit.
    """
    if not parsed or not parsed.get("full_link") and not parsed.get("short_link"):
        return None
    full_link = str(parsed.get("full_link") or "").strip()
    short_link = str(parsed.get("short_link") or "").strip()
    link_id = str(parsed.get("link_id") or "").strip()
    if not link_id:
        link_id = (
            "h:" + hashlib.sha256((full_link or short_link).encode()).hexdigest()[:24]
        )
    ctype = cm.normalize_community_type(community_type)
    if ctype == cm.COMMUNITY_UNKNOWN:
        ctype = _group_community_type(conn, group_id)
    if ctype == cm.COMMUNITY_UNKNOWN:
        inferred = _infer_link_community_type(full_link, short_link)
        if inferred != cm.COMMUNITY_UNKNOWN:
            ctype = inferred
    raw_role = str(parsed.get("accept_member_role") or "").strip().lower()
    join_role = cm.join_role_from_cli_role(ctype, raw_role)
    if expected_join_role:
        expected = cm.normalize_join_role(expected_join_role, ctype)
        if join_role != expected:
            raise GroupLinkRoleMismatchError(
                f"link role {join_role or 'unknown'} does not match requested {expected}"
            )
    with db_layer.transaction(conn):
        _lock_group_for_update(conn, group_id)
        existing = get_active_group_link(conn, component, group_id)
        if existing:
            if existing.get("link_id") == link_id:
                old_ctype = cm.normalize_community_type(existing.get("community_type"))
                old_role = cm.normalize_join_role(existing.get("join_role"), old_ctype)
                role_changed = (old_ctype != ctype) or (old_role != join_role)
                publication_flag = (
                    0
                    if role_changed
                    else int(existing.get("publication_authorized") or 0)
                )
                keep_contributor = (
                    1
                    if (
                        join_role == cm.JOIN_ROLE_CONTRIBUTOR
                        and (
                            contributor_publication_authorized
                            or int(
                                existing.get("contributor_publication_authorized") or 0
                            )
                        )
                        and not role_changed
                    )
                    else 0
                )
                conn.execute(
                    "UPDATE managed_links SET full_link=?, short_link=?, "
                    "accept_member_role=?, community_type=?, join_role=?, "
                    "publication_authorized=?, "
                    "provenance='managed', is_managed=1, verification_state='verified', "
                    "availability_state='available', contributor_publication_authorized=?, "
                    "last_checked_at=datetime('now') "
                    "WHERE id=?",
                    (
                        full_link,
                        short_link,
                        raw_role,
                        ctype,
                        join_role,
                        publication_flag,
                        keep_contributor,
                        existing["id"],
                    ),
                )
                updated = conn.execute(
                    "SELECT * FROM managed_links WHERE id=?", (existing["id"],)
                ).fetchone()
                return _as_dict(updated)
            if not allow_replace:
                raise GroupLinkConflictError(existing, join_role)
        if authorized is None:
            authorized = get_group_publication_authorization(conn, component, group_id)
        if allow_replace and existing:
            conn.execute(
                "UPDATE managed_links SET state='revoked', revoked_at=datetime('now'), "
                "availability_state='revoked', verification_state='revoked', "
                "publication_authorized=0, contributor_publication_authorized=0 "
                "WHERE link_type='group' AND component=? AND group_id=? "
                "AND state='active' AND COALESCE(provenance,'managed')='managed'",
                (component, int(group_id)),
            )
        # Reuse a discovered row with the same link identity instead of
        # violating the unique link_id key. A revoked row is never silently
        # reactivated; an explicit rotation action must be used instead.
        same_id = conn.execute(
            "SELECT id, state FROM managed_links WHERE link_type='group' "
            "AND component=? AND owner_id=? AND link_id=?",
            (component, str(int(group_id)), link_id),
        ).fetchone()
        if same_id and str(same_id["state"] or "") != "active" and not allow_replace:
            revoked_row = conn.execute(
                "SELECT * FROM managed_links WHERE id=?", (same_id["id"],)
            ).fetchone()
            raise GroupLinkConflictError(_as_dict(revoked_row) or {}, join_role)
        if same_id:
            conn.execute(
                "UPDATE managed_links SET group_id=?, full_link=?, short_link=?, "
                "state='active', revoked_at=NULL, publication_authorized=?, "
                "accept_member_role=?, community_type=?, join_role=?, "
                "provenance='managed', is_managed=1, verification_state='verified', "
                "availability_state='available', contributor_publication_authorized=?, "
                "last_checked_at=datetime('now') WHERE id=?",
                (
                    int(group_id),
                    full_link,
                    short_link,
                    1 if authorized else 0,
                    raw_role,
                    ctype,
                    join_role,
                    1 if contributor_publication_authorized else 0,
                    same_id["id"],
                ),
            )
            row = conn.execute(
                "SELECT * FROM managed_links WHERE id=?", (same_id["id"],)
            ).fetchone()
            return _as_dict(row)
        cur = conn.execute(
            "INSERT INTO managed_links "
            "(link_type, component, owner_id, group_id, link_id, full_link, short_link, "
            "state, publication_authorized, accept_member_role, community_type, join_role, "
            "provenance, is_managed, verification_state, availability_state, "
            "contributor_publication_authorized, last_checked_at) "
            "VALUES ('group', ?, ?, ?, ?, ?, ?, 'active', ?, ?, ?, ?, 'managed', 1, "
            "'verified', 'available', ?, datetime('now'))",
            (
                component,
                str(int(group_id)),
                int(group_id),
                link_id,
                full_link,
                short_link,
                1 if authorized else 0,
                raw_role,
                ctype,
                join_role,
                1 if contributor_publication_authorized else 0,
            ),
        )
        row = conn.execute(
            "SELECT * FROM managed_links WHERE id=?",
            (getattr(cur, "lastrowid", None),),
        ).fetchone()
        return _as_dict(row)


def set_group_link_role(
    conn: Any,
    component: str,
    group_id: int,
    parsed: dict[str, Any],
    *,
    expected_join_role: str,
    community_type: str | None = None,
    contributor_publication_authorized: bool = False,
) -> dict[str, Any] | None:
    """Update persisted role for an explicitly role-changed managed link."""
    existing = get_active_group_link(conn, component, group_id)
    if not existing:
        raise ValueError("community has no active managed link")
    ctype = (
        cm.normalize_community_type(community_type)
        if community_type
        else _group_community_type(conn, group_id)
    )
    if ctype == cm.COMMUNITY_UNKNOWN:
        ctype = cm.normalize_community_type(existing.get("community_type"))
    raw_role = str(parsed.get("accept_member_role") or "").strip().lower()
    join_role = cm.join_role_from_cli_role(ctype, raw_role)
    expected = cm.normalize_join_role(expected_join_role, ctype)
    if join_role != expected:
        raise GroupLinkRoleMismatchError(
            f"link role {join_role or 'unknown'} does not match requested {expected}"
        )
    contrib_flag = (
        1
        if ctype == cm.COMMUNITY_CHANNEL
        and join_role == cm.JOIN_ROLE_CONTRIBUTOR
        and contributor_publication_authorized
        else 0
    )
    with db_layer.transaction(conn):
        _lock_group_for_update(conn, group_id)
        existing = get_active_group_link(conn, component, group_id) or existing
        old_ctype = cm.normalize_community_type(existing.get("community_type"))
        old_role = cm.normalize_join_role(existing.get("join_role"), old_ctype)
        role_changed = (old_ctype != ctype) or (old_role != join_role)
        publication_flag = (
            0 if role_changed else int(existing.get("publication_authorized") or 0)
        )
        conn.execute(
            "UPDATE managed_links SET accept_member_role=?, community_type=?, "
            "join_role=?, publication_authorized=?, verification_state='verified', "
            "availability_state='available', contributor_publication_authorized=?, "
            "last_checked_at=datetime('now') WHERE id=?",
            (
                raw_role,
                ctype,
                join_role,
                publication_flag,
                contrib_flag,
                existing["id"],
            ),
        )
        row = conn.execute(
            "SELECT * FROM managed_links WHERE id=?", (existing["id"],)
        ).fetchone()
        return _as_dict(row)


def mark_group_link_revoked(
    conn: Any, component: str, group_id: int, *, reason: str = "remote_revoked"
) -> int:
    """Mark active group links revoked with a JSON audit reason."""
    with db_layer.transaction(conn):
        cur = conn.execute(
            "UPDATE managed_links SET state='revoked', revoked_at=datetime('now'), "
            "last_checked_at=datetime('now'), availability_state='revoked', "
            "verification_state='revoked', publication_authorized=0, "
            "contributor_publication_authorized=0, metadata=? "
            "WHERE link_type='group' AND component=? AND group_id=? AND state='active'",
            (json.dumps({"revoked_reason": reason}), component, int(group_id)),
        )
        return int(cur.rowcount or 0)


def reconcile_group_community_type(
    conn: Any, group_id: int, old_type: str, new_type: str
) -> int:
    """Recompute stored link roles after a community type change.

    Does not transfer publication authorization across a type change: if the
    type changed, publication flags are cleared so an operator must explicitly
    authorize the newly classified community/roles.
    """
    old = cm.normalize_community_type(old_type)
    new = cm.normalize_community_type(new_type)
    if old == new:
        return 0
    rows = conn.execute(
        "SELECT id, accept_member_role, community_type FROM managed_links "
        "WHERE link_type='group' AND group_id=?",
        (int(group_id),),
    ).fetchall()
    changed = 0
    with db_layer.transaction(conn):
        for r in rows:
            d = _as_dict(r) or {}
            raw_role = str(d.get("accept_member_role") or "").lower()
            new_role = cm.join_role_from_cli_role(new, raw_role)
            conn.execute(
                "UPDATE managed_links SET community_type=?, join_role=?, "
                "publication_authorized=0, contributor_publication_authorized=0, "
                "verification_state='unknown' WHERE id=?",
                (new, new_role, d["id"]),
            )
            changed += 1
        # Group-level stored publication decision remains for explicit operator
        # visibility, but publishable-link queries require type-compatible
        # verification and per-link flags; clear it on type changes.
        conn.execute(
            "UPDATE managed_group_publications SET publication_authorized=0, "
            "updated_at=datetime('now') WHERE group_id=?",
            (int(group_id),),
        )
    return changed


def has_group_admin_permission(conn: Any, group_id: int) -> bool:
    """Return True only for a joined community where the bot is owner/admin."""
    row = conn.execute(
        "SELECT member_role, status, membership_status FROM groups WHERE group_id=?",
        (int(group_id),),
    ).fetchone()
    if not row:
        return False
    role = str(row["member_role"] or "").strip().lower()
    status = str(row["status"] or "").strip().lower()
    return role in ADMIN_ROLES and status == "joined"


def enqueue_action(
    conn: Any,
    component: str,
    action: str,
    group_id: int | None = None,
    *,
    join_role: str | None = None,
    contributor_publication_authorized: bool = False,
) -> int:
    """Queue an official CLI action request, returning its action id."""
    if component not in COMPONENTS:
        raise ValueError("invalid component")
    allowed = GROUP_ACTION_NAMES if component == "scraper" else ADDRESS_ACTION_NAMES
    if action not in allowed:
        raise ValueError("invalid action for component")
    role_value = ""
    contrib_value = 0
    if action in GROUP_ACTION_NAMES:
        if action != "refresh_group_permissions" and group_id is None:
            raise ValueError("group_id is required for group link actions")
        if group_id is not None:
            gid = int(group_id)
            if not has_group_admin_permission(conn, gid):
                raise PermissionError("bot is not a joined admin/owner of this group")
            ctype = _group_community_type(conn, gid)
            if action == "create_group_link":
                if not get_group_publication_authorization(conn, component, gid):
                    raise PermissionError("group publication is not authorized")
                if ctype == cm.COMMUNITY_UNKNOWN:
                    raise PermissionError(
                        "community type is unknown; reconcile with SimpleX Chat first"
                    )
                requested = (
                    cm.default_join_role(ctype)
                    if not join_role
                    else cm.normalize_join_role(join_role, ctype)
                )
                if not cm.join_role_allowed(ctype, requested):
                    raise ValueError(
                        f"join role {requested or 'unknown'} is not allowed for {ctype}"
                    )
                role_value = requested
            elif action in NEW_GROUP_ACTION_NAMES:
                if not join_role:
                    raise ValueError("join_role is required for link role actions")
                if ctype == cm.COMMUNITY_UNKNOWN:
                    raise PermissionError(
                        "community type is unknown; reconcile with SimpleX Chat first"
                    )
                requested = cm.normalize_join_role(join_role, ctype)
                if not cm.join_role_allowed(ctype, requested):
                    raise ValueError(
                        f"join role {requested or 'unknown'} is not allowed for {ctype}"
                    )
                role_value = requested
            if (
                contributor_publication_authorized
                and ctype == cm.COMMUNITY_CHANNEL
                and role_value == cm.JOIN_ROLE_CONTRIBUTOR
            ):
                contrib_value = 1
    with db_layer.transaction(conn):
        _lock_group_for_update(conn, group_id)
        existing = conn.execute(
            "SELECT id FROM managed_link_actions WHERE component=? AND action=? "
            "AND COALESCE(group_id, 0)=COALESCE(?, 0) "
            "AND COALESCE(join_role, '')=COALESCE(?, '') "
            "AND COALESCE(contributor_publication_authorized, 0)=? "
            "AND status IN ('pending','processing') "
            "ORDER BY id DESC LIMIT 1",
            (component, action, group_id, role_value, contrib_value),
        ).fetchone()
        if existing:
            return int(existing["id"])
        cur = conn.execute(
            "INSERT INTO managed_link_actions "
            "(component, action, group_id, join_role, contributor_publication_authorized) "
            "VALUES (?, ?, ?, ?, ?)",
            (
                component,
                action,
                group_id,
                role_value,
                contrib_value,
            ),
        )
        return int(getattr(cur, "lastrowid", 0) or 0)


def list_managed_links(
    conn: Any,
    *,
    component: str | None = None,
    group_id: int | None = None,
    include_revoked: bool = False,
    public_only: bool = False,
    include_discovered: bool = True,
) -> list[dict[str, Any]]:
    """List stored managed/discovered links with filters, newest first."""
    gid_param = int(group_id) if group_id is not None else None
    rows = conn.execute(
        """
        SELECT * FROM managed_links
        WHERE (CAST(? AS TEXT) IS NULL OR component=CAST(? AS TEXT))
          AND (CAST(? AS BIGINT) IS NULL OR group_id=CAST(? AS BIGINT))
          AND (?=1 OR COALESCE(is_managed,1)=1)
          AND (?=1 OR state='active')
          AND (?=0 OR (link_type='group' AND state='active' AND publication_authorized=1))
        ORDER BY link_type, component, id DESC
        """,
        (
            component,
            component,
            gid_param,
            gid_param,
            1 if include_discovered else 0,
            1 if (include_revoked or public_only) else 0,
            1 if public_only else 0,
        ),
    ).fetchall()
    out = []
    for row in rows:
        d = _as_dict(row)
        if not d:
            continue
        if public_only and not cm.publication_allowed(
            d.get("community_type"),
            d.get("join_role"),
            publication_authorized=bool(d.get("publication_authorized")),
            contributor_publication_authorized=bool(
                d.get("contributor_publication_authorized")
            ),
            verified=str(d.get("verification_state") or "") == cm.VERIFICATION_VERIFIED,
        ):
            continue
        out.append(d)
    return out


def list_pending_actions(conn: Any, component: str) -> list[dict[str, Any]]:
    """Return up to five oldest pending action requests for a component."""
    rows = conn.execute(
        "SELECT * FROM managed_link_actions WHERE component=? AND status='pending' "
        "ORDER BY id ASC LIMIT 5",
        (component,),
    ).fetchall()
    out = []
    for row in rows:
        d = _as_dict(row)
        if d:
            out.append(d)
    return out


def search_authorized_group_links(
    conn: Any,
    component: str | None = None,
    *,
    group_id: int | None = None,
    community_type: str | None = None,
    join_role: str | None = None,
) -> list[dict[str, Any]]:
    """Return only active, authorized, policy-compatible public links."""
    params: list[Any] = []
    sql = (
        "SELECT * FROM managed_links WHERE link_type='group' AND state='active' "
        "AND publication_authorized=1"
    )
    if component:
        sql += " AND component=?"
        params.append(component)
    if group_id is not None:
        sql += " AND group_id=?"
        params.append(int(group_id))
    sql += " ORDER BY id DESC"
    rows = conn.execute(sql, tuple(params)).fetchall()
    out = []
    for d in (_as_dict(r) for r in rows):
        if not d:
            continue
        if community_type and cm.normalize_community_type(
            d.get("community_type")
        ) != cm.normalize_community_type(community_type):
            continue
        if join_role and cm.normalize_join_role(
            d.get("join_role"), d.get("community_type")
        ) != cm.normalize_join_role(join_role, d.get("community_type")):
            continue
        if not cm.publication_allowed(
            d.get("community_type"),
            d.get("join_role"),
            publication_authorized=bool(d.get("publication_authorized")),
            contributor_publication_authorized=bool(
                d.get("contributor_publication_authorized")
            ),
            verified=str(d.get("verification_state") or "") == cm.VERIFICATION_VERIFIED,
        ):
            continue
        out.append(d)
    return out


def validate_search_authorized(conn: Any, group_id: int) -> bool:
    """Return whether a community has a publishable active managed link."""
    return bool(search_authorized_group_links(conn, group_id=int(group_id)))


def public_links_for_group(
    conn: Any,
    group_id: int,
    *,
    community_type: str | None = None,
) -> list[dict[str, Any]]:
    """Return publishable links for a group ordered by presentation preference."""
    ctype = (
        cm.normalize_community_type(community_type)
        if community_type
        else _group_community_type(conn, group_id)
    )
    rows = search_authorized_group_links(
        conn, group_id=int(group_id), community_type=ctype
    )
    pref = cm.PREFERRED_JOIN_ROLE.get(ctype, cm.JOIN_ROLE_UNKNOWN)

    def score(r: dict[str, Any]) -> tuple[int, int]:
        role = cm.normalize_join_role(r.get("join_role"), ctype)
        return (0 if role == pref else 1, -int(r.get("id") or 0))

    rows.sort(key=score)
    return rows


def sync_link_group_id(conn: Any, link: str, group_id: int) -> None:
    """Attach a discovered link row to its canonical community after join."""
    import simplex_link_parser as parser

    link = (link or "").strip()
    if not link or not group_id:
        return
    try:
        validated = parser.validate_group_link(link)
    except (TypeError, ValueError):
        return
    if not validated:
        return
    link = validated
    link_id = "h:" + hashlib.sha256(link.encode()).hexdigest()[:24]
    with db_layer.transaction(conn):
        conn.execute(
            "UPDATE managed_links SET group_id=COALESCE(group_id, ?), "
            "last_checked_at=datetime('now') WHERE link_type='group' "
            "AND component='scraper' AND owner_id='scraper' AND link_id=?",
            (int(group_id), link_id),
        )
