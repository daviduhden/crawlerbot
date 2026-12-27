#!/usr/bin/env python3
"""Migrate crawlerbot's own SQLite database to PostgreSQL.

The source SQLite file is opened read-only and is never modified or deleted.
Only tables in MIGRATE_TABLES that exist in the source are considered; only
columns common to source and target are copied (skipped columns are reported).
Target writes are idempotent (ON CONFLICT DO NOTHING, except the seeded stats
row which is updated from source values), batched, and verified.
This tool intentionally does NOT migrate SimpleX Chat/SimpleXMQ SQLite files:
no official SQLite->PostgreSQL identity migration exists upstream in the pinned
snapshots, and converting internal cryptographic stores risks losing the bot
identity.

Known limitations:
- Verification only checks target row count >= source row count; it does not
  compare row contents/checksums.
- Batches commit individually with LIMIT/OFFSET pagination, so quiesce the
  source database for a consistent snapshot; a session-level advisory lock is
  held for the whole copy and released in finally.
- Existing rows with conflicting keys are skipped by ON CONFLICT DO NOTHING
  and are not overwritten, except the seeded stats row which preserves source
  values. Target column types/nullability are reported and text targets coerce
  values; count verification is not a content/checksum proof.
- --dry-run still requires a --postgres argument syntactically but does not
  connect to or modify the target.

Usage:
  ./migrate_sqlite_to_pg.py --sqlite bot-data/crawler.db \
      --postgres postgresql://crawlerbot@127.0.0.1:5432/crawlerbot \
      --dry-run
  ./migrate_sqlite_to_pg.py --sqlite bot-data/crawler.db \
      --postgres postgresql://crawlerbot@127.0.0.1:5432/crawlerbot \
      --batch-size 500 --report migration-report.json
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
from pathlib import Path
from typing import Any

# Table order is deterministic; all crawlerbot tables have no cross-table FKs
# in the legacy SQLite schema, but deterministic ordering aids diagnosis.
MIGRATE_TABLES = [
    "stats",
    "groups",
    "submitted_links",
    "contacts",
    "messages",
    "outbox",
    "notify_subscriptions",
    "notify_sent",
    "notify_outbox",
    "group_activity",
    "member_presence",
    "member_name_history",
    "group_alias_links",
    "group_review_events",
    "commands",
    "group_votes",
    "captcha_pending",
    "scrape_contacts",
    "directory_import_runs",
    "export_rate_limits",
    "user_reports",
    "bot_state",
    "read_state",
    "broadcasts",
    "osint_members",
    "osint_index_state",
    "managed_links",
    "managed_link_actions",
    "managed_group_publications",
]


def sqlite_tables(conn: sqlite3.Connection) -> set[str]:
    """Return user table names from the SQLite source (internal ones excluded)."""
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
    ).fetchall()
    return {r[0] for r in rows}


def _safe_identifier(name: str) -> str:
    """Validate an ASCII SQL identifier before quoting it into generated SQL."""
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", str(name or "")):
        raise ValueError(f"unsafe SQL identifier in migration: {name!r}")
    return str(name)


_TEXT_TARGET_TYPES = {
    "text",
    "character varying",
    "character",
    "varchar",
    "char",
    "name",
    "citext",
}


def _coerce_value(value: Any, data_type: str) -> Any:
    """Convert SQLite values to safe PostgreSQL parameter types."""
    if value is None:
        return None
    if str(data_type or "").lower() in _TEXT_TARGET_TYPES:
        return str(value)
    return value


def sqlite_columns(conn: sqlite3.Connection, table: str) -> list[dict[str, Any]]:
    """Return PRAGMA table_info rows as normalized column metadata dicts."""
    table = _safe_identifier(table)
    rows = conn.execute(f'PRAGMA table_info("{table}")').fetchall()
    return [
        {
            "name": r[1],
            "type": r[2],
            "notnull": bool(r[3]),
            "default": r[4],
            "pk_order": int(r[5] or 0),
        }
        for r in rows
    ]


def parse_args() -> argparse.Namespace:
    """Parse migration CLI arguments (validation happens in main)."""
    ap = argparse.ArgumentParser(
        description="Migrate crawlerbot SQLite data to PostgreSQL"
    )
    ap.add_argument(
        "--sqlite",
        required=True,
        help="Path to legacy crawlerbot SQLite DB (read-only)",
    )
    ap.add_argument(
        "--postgres",
        required=True,
        help="Target PostgreSQL DSN (crawlerbot role/database)",
    )
    ap.add_argument(
        "--dry-run",
        action="store_true",
        help="Inspect and report only; do not connect/write target",
    )
    ap.add_argument("--batch-size", type=int, default=500)
    ap.add_argument("--report", help="Write JSON migration report to this path")
    ap.add_argument(
        "--verify-only",
        action="store_true",
        help="Only compare source/target row counts",
    )
    return ap.parse_args()


def main() -> int:
    """Run migration/report and return process exit code (0/1/2).

    Exit 2 for invalid arguments/source (including refused SimpleX data paths),
    1 for incompatible schemas or insufficient target rows, 0 otherwise.
    Source is opened read-only; dry-run exits before importing the DB layer or
    connecting to PostgreSQL. Copy mode applies migrations, copies common
    columns in idempotent batches, advances serial sequences, then verifies
    target row counts at least match source counts.
    """
    args = parse_args()
    if not (1 <= args.batch_size <= 5000):
        print("ERROR: --batch-size must be between 1 and 5000", file=sys.stderr)
        return 2
    src_path = Path(args.sqlite)
    if not src_path.is_file():
        print(f"ERROR: SQLite source not found: {src_path}", file=sys.stderr)
        return 2
    # Refuse accidental paths into SimpleX CLI data directories.
    resolved = src_path.resolve()
    parts = {p.lower() for p in resolved.parts}
    if any("simplex-data" in p for p in parts):
        print(
            "ERROR: refusing to migrate a SimpleX CLI database; only crawlerbot's own DB is supported",
            file=sys.stderr,
        )
        return 2

    # Build a percent-encoded read-only SQLite URI so unusual path characters
    # cannot alter the URI query string.
    try:
        src_uri = resolved.as_uri()
    except ValueError as exc:
        print(f"ERROR: invalid SQLite source path: {exc}", file=sys.stderr)
        return 2
    if args.report and Path(args.report).exists() and resolved.samefile(args.report):
        print("ERROR: report would overwrite the SQLite source", file=sys.stderr)
        return 2
    src = sqlite3.connect(f"{src_uri}?mode=ro", uri=True, timeout=10)
    src.row_factory = sqlite3.Row
    existing = sqlite_tables(src)

    report: dict[str, Any] = {
        "source": str(resolved),
        "dry_run": bool(args.dry_run),
        "tables": {},
        "warnings": [],
        "errors": [],
    }
    for table in MIGRATE_TABLES:
        if table not in existing:
            continue
        cols = sqlite_columns(src, table)
        count = int(src.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0])
        report["tables"][table] = {
            "source_rows": count,
            "source_columns": [c["name"] for c in cols],
            "migrated_rows": 0,
            "target_rows": None,
            "columns_skipped": [],
            "status": "planned",
        }

    # An empty plan would verify successfully without checking a single table.
    # Reject it before configuring or importing the target backend in any mode.
    if not report["tables"]:
        src.close()
        reason = (
            "SQLite source contains no supported crawlerbot tables"
            if existing
            else "SQLite source contains no tables"
        )
        print(f"ERROR: {reason}", file=sys.stderr)
        if args.report:
            report["status"] = "invalid_source"
            report["errors"].append(reason)
            Path(args.report).write_text(
                json.dumps(report, indent=2) + "\n", encoding="utf-8"
            )
        return 2

    if args.dry_run:
        report["status"] = "dry_run_ok"
        print(json.dumps(report, indent=2), flush=True)
        if args.report:
            Path(args.report).write_text(
                json.dumps(report, indent=2) + "\n", encoding="utf-8"
            )
        src.close()
        return 0

    # Configure env before importing db: its backend/DSN constants are read at
    # import time. Migrations create/verify the target schema.
    os.environ["CRAWLER_DB_BACKEND"] = "postgres"
    os.environ["CRAWLER_DATABASE_URL"] = args.postgres
    os.environ.setdefault("BOT_DB_PATH", "/app/data/crawler.db")
    import psycopg
    from psycopg.rows import dict_row

    import db as db_layer

    if args.verify_only:
        # Verification must be strictly read-only; do not create/apply schema.
        pass
    else:
        db_layer.ensure_migrations()
    pg_kwargs: dict[str, Any] = {
        "row_factory": dict_row,
        "autocommit": False,
        "application_name": "crawlerbot-migrate",
    }
    password_file = (os.environ.get("CRAWLER_DB_PASSWORD_FILE") or "").strip()
    if password_file:
        try:
            pg_kwargs["password"] = (
                Path(password_file).read_text(encoding="utf-8", errors="strict").strip()
            )
        except (OSError, UnicodeError) as exc:
            print(
                f"ERROR: cannot read CRAWLER_DB_PASSWORD_FILE: {exc}",
                file=sys.stderr,
            )
            src.close()
            return 2
    pg = psycopg.connect(args.postgres, **pg_kwargs)
    migration_lock_held = False
    try:
        if not args.verify_only:
            # Hold a session-level advisory lock for the whole copy so two
            # migrations cannot run concurrently across batches/commits.
            with pg.cursor() as cur:
                cur.execute(
                    "SELECT pg_advisory_lock(hashtext('crawlerbot_sqlite_migration'))"
                )
            pg.commit()
            migration_lock_held = True
            # Check every mapping before committing the first data batch.
            # Pre-existing target rows could otherwise hide an omitted table.
            mappings: dict[str, list[str]] = {}
            target_types: dict[str, dict[str, str]] = {}
            for table, info in report["tables"].items():
                with pg.cursor() as cur:
                    cur.execute(
                        "SELECT column_name, data_type, is_nullable "
                        "FROM information_schema.columns "
                        "WHERE table_schema='public' AND table_name=%s",
                        (table,),
                    )
                    target_cols = {
                        r["column_name"]: {
                            "data_type": r["data_type"],
                            "is_nullable": r["is_nullable"],
                        }
                        for r in cur.fetchall()
                    }
                src_cols = [_safe_identifier(c) for c in info["source_columns"]]
                common = [c for c in src_cols if c in target_cols]
                skipped = [c for c in src_cols if c not in target_cols]
                info["columns_skipped"] = skipped
                info["target_columns"] = {c: target_cols[c] for c in common}
                if not common:
                    info["status"] = "no_common_columns"
                    report["errors"].append(f"{table}: no common columns")
                else:
                    mappings[table] = common
                    target_types[table] = {
                        c: str(target_cols[c].get("data_type") or "") for c in common
                    }

            if report["errors"]:
                report["status"] = "incompatible_schema"
                print(json.dumps(report, indent=2), flush=True)
                if args.report:
                    Path(args.report).write_text(
                        json.dumps(report, indent=2) + "\n", encoding="utf-8"
                    )
                return 1

            for table, common in mappings.items():
                info = report["tables"][table]
                quoted_cols = ", ".join(f'"{c}"' for c in common)
                placeholders = ", ".join(["%s"] * len(common))
                if table == "stats" and "id" in common:
                    # 001 seeds stats id=1; preserve the SQLite counters and
                    # metadata instead of skipping the source row.
                    updates = ", ".join(
                        f'"{c}"=excluded."{c}"' for c in common if c != "id"
                    )
                    conflict = (
                        f"ON CONFLICT (id) DO UPDATE SET {updates}"
                        if updates
                        else "ON CONFLICT DO NOTHING"
                    )
                else:
                    conflict = "ON CONFLICT DO NOTHING"
                upsert = (
                    f'INSERT INTO "{table}" ({quoted_cols}) VALUES ({placeholders}) '
                    + conflict
                )
                migrated = 0
                column_meta = sqlite_columns(src, table)
                pk_cols = [
                    c["name"]
                    for c in sorted(column_meta, key=lambda x: x["pk_order"])
                    if c["pk_order"] > 0 and c["name"] in common
                ]
                order_cols = pk_cols or (["id"] if "id" in common else common)
                order_sql = ", ".join(f'"{c}"' for c in order_cols)
                table_types = target_types.get(table, {})
                offset = 0
                # LIMIT/OFFSET pagination with per-batch commit: a stable source
                # ordering is required and concurrent source writes can shift
                # rows between batches.
                while True:
                    batch = src.execute(
                        f'SELECT {", ".join(chr(34) + c + chr(34) for c in common)} FROM "{table}" '
                        f"ORDER BY {order_sql} LIMIT ? OFFSET ?",
                        (args.batch_size, offset),
                    ).fetchall()
                    if not batch:
                        break
                    rows = [
                        tuple(
                            _coerce_value(r[c], table_types.get(c, "")) for c in common
                        )
                        for r in batch
                    ]
                    try:
                        with pg.cursor() as cur:
                            cur.executemany(upsert, rows)
                            migrated += max(0, cur.rowcount or 0)
                        pg.commit()
                    except psycopg.Error as exc:
                        pg.rollback()
                        info["status"] = "copy_failed"
                        info["migrated_rows"] = migrated
                        report["errors"].append(
                            f"{table}: batch at offset {offset} failed: {exc}"
                        )
                        report["status"] = "copy_failed"
                        print(json.dumps(report, indent=2), flush=True)
                        if args.report:
                            Path(args.report).write_text(
                                json.dumps(report, indent=2) + "\n",
                                encoding="utf-8",
                            )
                        return 1
                    offset += len(batch)
                info["migrated_rows"] = migrated
                info["status"] = "copied"

            # Advance serial sequences to the maximum id present in target
            # tables that have an id column (includes pre-existing rows).
            with pg.cursor() as cur:
                for table in report["tables"]:
                    cur.execute(
                        "SELECT column_name FROM information_schema.columns "
                        "WHERE table_schema='public' AND table_name=%s AND column_name='id'",
                        (table,),
                    )
                    if not cur.fetchone():
                        continue
                    cur.execute(
                        "SELECT pg_get_serial_sequence(%s, 'id') AS seq", (table,)
                    )
                    seq_row = cur.fetchone()
                    seq = seq_row["seq"] if seq_row else None
                    if not seq:
                        continue
                    cur.execute(f'SELECT COALESCE(MAX(id), 0) AS mx FROM "{table}"')
                    mx = int(cur.fetchone()["mx"] or 0)
                    if mx > 0:
                        cur.execute("SELECT setval(%s::regclass, %s, true)", (seq, mx))
            pg.commit()

        # Verification: row counts in target must be at least source rows
        # (counts only; row contents and checksums are not compared).
        all_ok = True
        with pg.cursor() as cur:
            for table, info in report["tables"].items():
                cur.execute(f'SELECT COUNT(*) AS c FROM "{table}"')
                target_count = int(cur.fetchone()["c"])
                info["target_rows"] = target_count
                if target_count < info["source_rows"]:
                    info["status"] = "count_mismatch"
                    report["errors"].append(
                        f"{table}: target rows {target_count} < source rows {info['source_rows']}"
                    )
                    all_ok = False
        report["status"] = "ok" if all_ok else "verification_failed"
        print(json.dumps(report, indent=2), flush=True)
        if args.report:
            Path(args.report).write_text(
                json.dumps(report, indent=2) + "\n", encoding="utf-8"
            )
        return 0 if all_ok else 1
    finally:
        if migration_lock_held:
            try:
                with pg.cursor() as cur:
                    cur.execute(
                        "SELECT pg_advisory_unlock(hashtext('crawlerbot_sqlite_migration'))"
                    )
                pg.commit()
            except (OSError, RuntimeError, sqlite3.Error, psycopg.Error):
                try:
                    pg.rollback()
                except (OSError, RuntimeError, sqlite3.Error, psycopg.Error):
                    pass
        src.close()
        pg.close()
        db_layer.close_pool()


if __name__ == "__main__":
    raise SystemExit(main())
