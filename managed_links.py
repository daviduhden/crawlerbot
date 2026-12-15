"""Managed permanent invitation links for crawlerbot.

Permanent contact addresses and reusable group links are always created,
retrieved, rotated and revoked through the official SimpleX Chat CLI
operations. This module only persists metadata and orchestrates explicit
administrative actions; it never fabricates SimpleX links.

Security rules:
- Private one-time invitations are never stored as managed links.
- A group reusable link is created only when the operator has set
  ``publication_authorized`` and the bot has a confirmed admin/owner role in
  that group; the SimpleX CLI still enforces its own role check.
- Merely being a member of a group is never treated as publication consent.
- Revoking a publication or link is explicit and reversible only by a new
  explicit create action, never by automatic recovery.

Link rows are retained for audit: rotating or replacing an active link marks
the prior row ``revoked`` instead of deleting it. Public/search queries require
both ``state='active'`` and ``publication_authorized=1`` for group links, and
pending CLI actions are deduplicated per component/action/group.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from typing import Any

import db as db_layer

LINK_TYPES = ("address", "group")
COMPONENTS = ("scraper", "frontend")
ADMIN_ROLES = ("owner", "admin")
GROUP_ACTION_NAMES = (
    "check_group_link",
    "create_group_link",
    "revoke_group_link",
    "refresh_group_permissions",
)
ADDRESS_ACTION_NAMES = (
    "refresh_address",
    "create_address",
    "rotate_address",
    "revoke_address",
)


def _as_dict(row: Any) -> dict[str, Any] | None:
    """Convert a sqlite3.Row/HybridRow to a plain dict, or None if unavailable."""
    if row is None:
        return None
    try:
        return dict(row)
    except (TypeError, ValueError):
        return None


def parse_created_link_contact(payload: dict[str, Any] | None) -> tuple[str, str]:
    """Extract (full_link, short_link) from a SimpleX response payload.

    Official CLI response shapes vary by event/command; this checks the common
    nested locations and returns the first entry containing either link. It
    only extracts values from the payload and never constructs a link itself.
    """
    if not isinstance(payload, dict):
        return "", ""
    # userContactLink response wraps the created link in contactLink;
    # userContactLinkCreated and groupLink responses place it directly or in
    # groupLink.connLinkContact.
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
    """Parse a CRGroupLink/CRGroupLinkCreated response into normalized fields.

    Expects the ``groupLink`` object in the CLI response; returns None when the
    payload or its link fields are missing. The parser is purely structural and
    does not validate link safety (use simplex_link_parser for untrusted text).
    """
    if not isinstance(payload, dict):
        return None
    group_link = payload.get("groupLink")
    if not isinstance(group_link, dict):
        return None
    full, short = parse_created_link_contact(group_link)
    if not full and not short:
        return None
    link_id = str(group_link.get("groupLinkId") or "").strip()
    role = str(group_link.get("acceptMemberRole") or "").strip()
    return {
        "full_link": full,
        "short_link": short,
        "link_id": link_id,
        "accept_member_role": role,
    }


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
    """Idempotently persist the permanent address for a component.

    Callers must only pass links returned by official SimpleX CLI operations.
    An active row matching the same full link, or a non-empty matching short
    link, is refreshed in place (updating provided link fields). Otherwise the
    previous active address is marked revoked for audit and a new active row is
    inserted.
    """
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
        # A changed/new address replaces the active row; previous rows remain
        # revoked for audit. Callers are responsible for only passing addresses
        # produced or returned by official SimpleX operations.
        conn.execute(
            "UPDATE managed_links SET state='revoked', revoked_at=datetime('now') "
            "WHERE link_type='address' AND component=? AND state='active'",
            (component,),
        )
        # The unique key includes link_id and revoked rows are retained for
        # audit, so every replacement needs a distinct identity even when the
        # CLI omits its link id or reuses it for a rotated address.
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
            "publication_authorized, last_checked_at) "
            "VALUES ('address', ?, ?, ?, ?, ?, 'active', 1, datetime('now'))",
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
            "last_checked_at=datetime('now') "
            "WHERE link_type='address' AND component=? AND state='active'",
            (component,),
        )
        return int(cur.rowcount or 0)


def get_active_group_link(
    conn: Any, component: str, group_id: int
) -> dict[str, Any] | None:
    """Return the newest active managed group link for component/group."""
    row = conn.execute(
        "SELECT * FROM managed_links WHERE link_type='group' AND component=? "
        "AND group_id=? AND state='active' ORDER BY id DESC LIMIT 1",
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
    """Explicit operator decision to publish/unpublish reusable group link.

    Upserts the standalone authorization record (updating authorized_at) and
    mirrors the flag onto existing managed_links rows for that group/component.
    Public queries still require ``state='active'`` as well. This only records
    consent; it does not itself call the SimpleX CLI or queue an action.
    """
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
        conn.execute(
            "UPDATE managed_links SET publication_authorized=? "
            "WHERE link_type='group' AND component=? AND group_id=?",
            (1 if authorized else 0, component, int(group_id)),
        )


def record_group_link(
    conn: Any,
    component: str,
    group_id: int,
    parsed: dict[str, Any],
    *,
    authorized: bool | None = None,
) -> dict[str, Any] | None:
    """Idempotently persist a parsed official group link for component/group.

    Missing link_id values are replaced by a deterministic hash of the link so
    repeated observations of the same link stay idempotent. Updating the same
    active link_id refreshes link fields only; a different link_id revokes the
    previous active row (kept for audit) and inserts a new row whose publication
    flag comes from ``authorized`` or the stored operator decision.
    """
    if not parsed or not parsed.get("full_link") and not parsed.get("short_link"):
        return None
    full_link = str(parsed.get("full_link") or "")
    short_link = str(parsed.get("short_link") or "")
    link_id = str(parsed.get("link_id") or "")
    if not link_id:
        link_id = (
            "h:" + hashlib.sha256((full_link or short_link).encode()).hexdigest()[:24]
        )
    role = str(parsed.get("accept_member_role") or "")
    with db_layer.transaction(conn):
        existing = get_active_group_link(conn, component, group_id)
        if existing and existing.get("link_id") == link_id:
            conn.execute(
                "UPDATE managed_links SET full_link=?, short_link=?, accept_member_role=?, "
                "last_checked_at=datetime('now') WHERE id=?",
                (full_link, short_link, role, existing["id"]),
            )
            return get_active_group_link(conn, component, group_id)
        if authorized is None:
            authorized = get_group_publication_authorization(conn, component, group_id)
        conn.execute(
            "UPDATE managed_links SET state='revoked', revoked_at=datetime('now') "
            "WHERE link_type='group' AND component=? AND group_id=? AND state='active'",
            (component, int(group_id)),
        )
        cur = conn.execute(
            "INSERT INTO managed_links "
            "(link_type, component, owner_id, group_id, link_id, full_link, short_link, "
            "state, publication_authorized, accept_member_role, last_checked_at) "
            "VALUES ('group', ?, ?, ?, ?, ?, ?, 'active', ?, ?, datetime('now'))",
            (
                component,
                str(int(group_id)),
                int(group_id),
                link_id,
                full_link,
                short_link,
                1 if authorized else 0,
                role,
            ),
        )
        row = conn.execute(
            "SELECT * FROM managed_links WHERE id=?",
            (getattr(cur, "lastrowid", None),),
        ).fetchone()
        return _as_dict(row)


def mark_group_link_revoked(
    conn: Any, component: str, group_id: int, *, reason: str = "remote_revoked"
) -> int:
    """Mark active group link rows revoked with a JSON reason; return count.

    The metadata column is replaced with ``{"revoked_reason": reason}``.
    """
    with db_layer.transaction(conn):
        cur = conn.execute(
            "UPDATE managed_links SET state='revoked', revoked_at=datetime('now'), "
            "last_checked_at=datetime('now'), metadata=? "
            "WHERE link_type='group' AND component=? AND group_id=? AND state='active'",
            (json.dumps({"revoked_reason": reason}), component, int(group_id)),
        )
        return int(cur.rowcount or 0)


def has_group_admin_permission(conn: Any, group_id: int) -> bool:
    """Return True only for a joined group where the bot is owner/admin.

    Requires the local groups row to report role owner/admin and status
    ``joined``. Being a plain member never grants permission.
    """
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
) -> int:
    """Queue an official CLI action request, returning its action id.

    Component/action pairs are restricted (scraper owns group link actions and
    frontend owns address actions). Group actions require group_id except
    refresh_group_permissions; create_group_link additionally requires a joined
    admin/owner role and explicit operator publication authorization. Pending or
    processing duplicates with the same component/action/group_id return the
    existing id instead of queueing another request.
    """
    if component not in COMPONENTS:
        raise ValueError("invalid component")
    allowed = GROUP_ACTION_NAMES if component == "scraper" else ADDRESS_ACTION_NAMES
    if action not in allowed:
        raise ValueError("invalid action for component")
    if action in GROUP_ACTION_NAMES:
        if action != "refresh_group_permissions" and group_id is None:
            raise ValueError("group_id is required for group link actions")
        if action == "create_group_link":
            if group_id is None:
                raise ValueError("group_id is required for group link actions")
            gid = int(group_id)
            if not has_group_admin_permission(conn, gid):
                raise PermissionError("bot is not a joined admin/owner of this group")
            if not get_group_publication_authorization(conn, component, gid):
                raise PermissionError("group publication is not authorized")
    # Idempotency: duplicate pending/processing actions return the existing
    # id. The transaction plus SQLite BEGIN IMMEDIATE serialize concurrent
    # enqueues within a deployment; completed/error actions may be queued again.
    with db_layer.transaction(conn):
        existing = conn.execute(
            "SELECT id FROM managed_link_actions WHERE component=? AND action=? "
            "AND COALESCE(group_id, 0)=COALESCE(?, 0) AND status IN ('pending','processing') "
            "ORDER BY id DESC LIMIT 1",
            (component, action, group_id),
        ).fetchone()
        if existing:
            return int(existing["id"])
        cur = conn.execute(
            "INSERT INTO managed_link_actions (component, action, group_id) VALUES (?, ?, ?)",
            (component, action, group_id),
        )
        return int(getattr(cur, "lastrowid", 0) or 0)


def list_managed_links(
    conn: Any,
    *,
    component: str | None = None,
    group_id: int | None = None,
    include_revoked: bool = False,
    public_only: bool = False,
) -> list[dict[str, Any]]:
    """List stored managed links with filters, newest first within each kind.

    By default only active rows are returned. ``include_revoked`` includes
    history; ``public_only`` restricts to active, explicitly authorized group
    links (revoked rows remain excluded regardless of ``include_revoked``).
    The WHERE clauses are fixed strings and all values are bound parameters.
    """
    clauses = []
    params: list[Any] = []
    if component:
        clauses.append("component=?")
        params.append(component)
    if group_id is not None:
        clauses.append("group_id=?")
        params.append(int(group_id))
    if public_only:
        clauses.append("link_type='group'")
        clauses.append("state='active'")
        clauses.append("publication_authorized=1")
    elif not include_revoked:
        clauses.append("state='active'")
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    # where is built only from the fixed clauses above; all values are bound.
    query = (
        f"SELECT * FROM managed_links {where} ORDER BY link_type, component, id DESC"  # nosec B608
    )
    rows = conn.execute(query, tuple(params)).fetchall()
    out = []
    for row in rows:
        d = _as_dict(row)
        if d:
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
    conn: Any, component: str | None = None
) -> list[dict[str, Any]]:
    """Return only active, explicitly authorized group links for public catalog use."""
    params: list[Any] = []
    sql = (
        "SELECT * FROM managed_links WHERE link_type='group' AND state='active' "
        "AND publication_authorized=1"
    )
    if component:
        sql += " AND component=?"
        params.append(component)
    sql += " ORDER BY id DESC"
    rows = conn.execute(sql, tuple(params)).fetchall()
    return [d for d in (_as_dict(r) for r in rows) if d]


def validate_search_authorized(conn: Any, group_id: int) -> bool:
    """Return whether a group has an active, explicitly authorized managed link."""
    row = conn.execute(
        "SELECT 1 FROM managed_links WHERE link_type='group' AND group_id=? "
        "AND state='active' AND publication_authorized=1 LIMIT 1",
        (int(group_id),),
    ).fetchone()
    return bool(row)
