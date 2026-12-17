"""Shared SQLite compatibility DDL and schema contract checks.

The legacy SQLite schema is initialized in bot.py and partially mirrored by
web_ui.py; PostgreSQL uses versioned migrations. This module centralizes the
shared compatibility columns/indexes and a small required-column contract so
SQLite and PostgreSQL drift is caught by tests and startup checks.
"""

from __future__ import annotations

import sqlite3
from typing import Any

# Ordered non-destructive compatibility statements shared by bot/web startup.
# Kept idempotent for SQLite (errors for already-applied columns are ignored)
# and mirrored by PostgreSQL migrations 001..006.
SQLITE_COMPAT_STATEMENTS: tuple[str, ...] = (
    "ALTER TABLE groups ADD COLUMN community_type TEXT DEFAULT 'unknown'",
    "ALTER TABLE groups ADD COLUMN member_count_known INTEGER DEFAULT 0",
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
    "ALTER TABLE contacts ADD COLUMN rate_limit_exempt INTEGER DEFAULT 0",
    "DROP INDEX IF EXISTS idx_managed_links_active_group",
    "CREATE INDEX IF NOT EXISTS idx_managed_links_group_active ON managed_links(component, group_id, state)",
    "CREATE INDEX IF NOT EXISTS idx_managed_links_public ON managed_links(link_type, state, publication_authorized)",
    "CREATE INDEX IF NOT EXISTS idx_groups_community_type ON groups(community_type)",
)

SQLITE_PERFORMANCE_INDEXES: tuple[str, ...] = (
    "CREATE INDEX IF NOT EXISTS idx_messages_group_id_id ON messages(group_id, id)",
    "CREATE INDEX IF NOT EXISTS idx_group_review_events_group_id_id ON group_review_events(group_id, id)",
    "CREATE INDEX IF NOT EXISTS idx_submitted_links_group_id_id ON submitted_links(group_id, id)",
    "CREATE INDEX IF NOT EXISTS idx_group_votes_group_vote ON group_votes(group_id, vote)",
    "CREATE INDEX IF NOT EXISTS idx_group_activity_group_ts ON group_activity(group_id, ts)",
)

REQUIRED_COLUMNS: dict[str, frozenset[str]] = {
    "groups": frozenset(
        {
            "group_id",
            "name",
            "full_name",
            "description",
            "short_descr",
            "link",
            "member_count",
            "status",
            "membership_status",
            "public_group_id",
            "group_link_id",
            "duplicate_of_group_id",
            "hidden",
            "image_file",
            "banned",
            "member_role",
            "is_channel",
            "community_type",
            "member_count_known",
            "discovered_at",
            "last_updated",
        }
    ),
    "submitted_links": frozenset(
        {
            "link",
            "status",
            "group_id",
            "attempts",
            "last_error",
            "group_link_id",
            "next_attempt_at",
            "last_attempt_at",
        }
    ),
    "managed_links": frozenset(
        {
            "link_type",
            "component",
            "owner_id",
            "group_id",
            "link_id",
            "full_link",
            "short_link",
            "state",
            "publication_authorized",
            "accept_member_role",
            "community_type",
            "join_role",
            "provenance",
            "is_managed",
            "verification_state",
            "availability_state",
            "contributor_publication_authorized",
            "public_evidence",
        }
    ),
    "managed_link_actions": frozenset(
        {
            "component",
            "action",
            "group_id",
            "status",
            "attempts",
            "result",
            "last_error",
            "join_role",
            "contributor_publication_authorized",
        }
    ),
    "managed_group_publications": frozenset(
        {
            "component",
            "group_id",
            "publication_authorized",
            "authorized_at",
            "updated_at",
        }
    ),
    "contacts": frozenset({"contact_id", "language", "rate_limit_exempt"}),
}


def apply_sqlite_compat(conn: Any, *, include_performance: bool = True) -> list[str]:
    """Apply shared compatibility DDL; return failed statement labels (if any)."""
    errors: list[str] = []
    statements = SQLITE_COMPAT_STATEMENTS + (
        SQLITE_PERFORMANCE_INDEXES if include_performance else ()
    )
    for stmt in statements:
        try:
            conn.execute(stmt)
        except sqlite3.Error as exc:
            # Duplicate-column errors are expected on already-upgraded DBs;
            # missing-table errors mean the main schema has not been created yet.
            msg = str(exc).lower()
            if "duplicate column" not in msg:
                errors.append(f"{stmt[:80]}: {type(exc).__name__}")
    return errors


def _columns_for_table(conn: Any, table: str, backend: str) -> set[str]:
    if backend == "postgres":
        rows = conn.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema='public' AND table_name=?",
            (table,),
        ).fetchall()
        out: set[str] = set()
        for row in rows:
            try:
                out.add(str(row["column_name"]))
            except (KeyError, TypeError, IndexError):
                try:
                    out.add(str(row[0]))
                except (KeyError, TypeError, IndexError):
                    continue
        return out
    rows = conn.execute(f'PRAGMA table_info("{table}")').fetchall()
    out = set()
    for row in rows:
        try:
            out.add(str(row[1]))
        except (KeyError, TypeError, IndexError):
            try:
                out.add(str(row["name"]))
            except (KeyError, TypeError, IndexError):
                continue
    return out


def missing_required_columns(conn: Any, backend: str) -> dict[str, list[str]]:
    """Return {table: missing columns} for the shared schema contract."""
    missing: dict[str, list[str]] = {}
    for table, columns in REQUIRED_COLUMNS.items():
        present = _columns_for_table(conn, table, backend)
        gaps = sorted(columns - present)
        if gaps:
            missing[table] = gaps
    return missing


def validate_required_schema(conn: Any, backend: str) -> None:
    """Raise RuntimeError when a required table/column is absent."""
    gaps = missing_required_columns(conn, backend)
    if gaps:
        detail = "; ".join(
            f"{table}: {', '.join(cols)}" for table, cols in gaps.items()
        )
        raise RuntimeError(f"database schema contract mismatch: {detail}")
