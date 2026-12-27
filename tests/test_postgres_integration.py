"""PostgreSQL integration tests using a disposable CI service (synthetic data)."""

import contextlib
import hashlib
import io
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import migrate_sqlite_to_pg as migration

# Integration tests run only against a disposable PostgreSQL service supplied
# by CI; they must never be pointed at operator data (they create and delete
# synthetic rows, and the managed-links test clears frontend address rows).
TEST_DSN = os.environ.get("TEST_DATABASE_URL", "")


class MigrationPlanTests(unittest.TestCase):
    def run_plan(self, source: Path, report: Path, *flags: str) -> int:
        argv = [
            "migrate_sqlite_to_pg.py",
            "--sqlite",
            str(source),
            "--postgres",
            "unused",
            "--report",
            str(report),
            *flags,
        ]
        with (
            patch.object(sys, "argv", argv),
            patch.dict(sys.modules, {"psycopg": None, "db": None}),
            patch.dict(os.environ),
            contextlib.redirect_stderr(io.StringIO()),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            return migration.main()

    def test_empty_plan_rejected_before_target_import(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "source.db"
            report = Path(tmp) / "plan.json"
            source.touch()
            for unrelated in (False, True):
                if unrelated:
                    with contextlib.closing(sqlite3.connect(source)) as conn:
                        conn.executescript(
                            "CREATE TABLE unrelated (value TEXT);"
                            "INSERT INTO unrelated VALUES ('private row');"
                        )
                before = source.read_bytes()
                for flags in ((), ("--dry-run",), ("--verify-only",)):
                    with self.subTest(unrelated=unrelated, flags=flags):
                        report.unlink(missing_ok=True)
                        self.assertEqual(self.run_plan(source, report, *flags), 2)
                        text = report.read_text(encoding="utf-8")
                        self.assertNotIn("private row", text)
                        plan = json.loads(text)
                        self.assertEqual(plan["status"], "invalid_source")
                        self.assertEqual(plan["tables"], {})
                        self.assertTrue(plan["errors"])
                        self.assertEqual(source.read_bytes(), before)
                self.assertEqual(self.run_plan(source, source), 2)
                self.assertEqual(source.read_bytes(), before)

    def test_supported_table_without_rows_is_valid(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "source.db"
            report = Path(tmp) / "plan.json"
            with contextlib.closing(sqlite3.connect(source)) as conn:
                conn.execute("CREATE TABLE groups (id INTEGER PRIMARY KEY)")
            self.assertEqual(self.run_plan(source, report, "--dry-run"), 0)
            plan = json.loads(report.read_text(encoding="utf-8"))
            self.assertEqual(plan["tables"]["groups"]["source_rows"], 0)


@unittest.skipUnless(
    TEST_DSN, "TEST_DATABASE_URL is required for PostgreSQL integration tests"
)
class PostgresIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ["CRAWLER_DB_BACKEND"] = "postgres"
        os.environ["CRAWLER_DATABASE_URL"] = TEST_DSN
        # Reload db layer with the integration DSN because backend/DSN
        # constants are resolved at module import time.
        import importlib

        global db, managed_links
        import db as db_mod

        db = importlib.reload(db_mod)
        import managed_links as ml_mod

        managed_links = importlib.reload(ml_mod)
        db.ensure_migrations()

    def test_migrations_and_compat_functions(self):
        """Migrations create required tables, SQLite time shims work, stats seeded."""
        conn = db.connect()
        try:
            tables = {
                r["table_name"]
                for r in conn.execute(
                    "SELECT table_name FROM information_schema.tables WHERE table_schema='public'"
                ).fetchall()
            }
            for required in (
                "groups",
                "submitted_links",
                "contacts",
                "managed_links",
                "managed_link_actions",
                "schema_migrations",
            ):
                self.assertIn(required, tables)
            row = conn.execute(
                "SELECT datetime('now') AS ts, strftime('%s', 'now') AS epoch"
            ).fetchone()
            self.assertRegex(str(row["ts"]), r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$")
            self.assertIsInstance(int(row["epoch"]), int)
            self.assertEqual(
                conn.execute("SELECT COUNT(*) AS c FROM stats WHERE id=1").fetchone()[
                    0
                ],
                1,
            )
            import schema_contract

            schema_contract.validate_required_schema(conn, "postgres")
        finally:
            conn.close()

    def test_managed_links_synthetic_postgres(self):
        """Managed-link persistence/authorization works through PG translation."""
        conn = db.connect()
        try:
            gid = 990001
            conn.execute("DELETE FROM groups WHERE group_id=?", (gid,))
            conn.execute(
                "INSERT INTO groups (group_id, name, community_type, member_role, status) "
                "VALUES (?, 'CI synthetic', 'group', 'admin', 'joined')",
                (gid,),
            )
            managed_links.set_group_publication_authorization(
                conn, "scraper", gid, True
            )
            action_id = managed_links.enqueue_action(
                conn, "scraper", "create_group_link", gid
            )
            self.assertGreater(action_id, 0)
            parsed = {
                "full_link": "simplex:/contact#/?g=ci",
                "short_link": "https://smp.example/g#ci",
                "link_id": "ci_link_1",
                "accept_member_role": "member",
            }
            row = managed_links.record_group_link(conn, "scraper", gid, parsed)
            self.assertIsNotNone(row)
            self.assertEqual(row["community_type"], "group")
            self.assertEqual(row["join_role"], "member")
            self.assertTrue(managed_links.validate_search_authorized(conn, gid))
            # A different link conflicts unless the operator chooses rotation.
            parsed_conflict = {
                "full_link": "simplex:/contact#/?g=ci2",
                "short_link": "https://smp.example/g#ci2",
                "link_id": "ci_link_2",
                "accept_member_role": "member",
            }
            with self.assertRaises(managed_links.GroupLinkConflictError):
                managed_links.record_group_link(conn, "scraper", gid, parsed_conflict)
            addr = managed_links.record_address(
                conn, "frontend", "simplex:/contact#/?addr=ci", "simplex:/a#ci"
            )
            self.assertIsNotNone(addr)
            conn.commit()
            self.assertEqual(
                conn.execute(
                    "SELECT COUNT(*) AS c FROM managed_links WHERE group_id=?", (gid,)
                ).fetchone()[0],
                1,
            )
            conn.execute("DELETE FROM managed_links WHERE group_id=?", (gid,))
            conn.execute(
                "DELETE FROM managed_group_publications WHERE group_id=?", (gid,)
            )
            conn.execute("DELETE FROM managed_link_actions WHERE id=?", (action_id,))
            conn.execute(
                "DELETE FROM managed_links WHERE link_type='address' AND component='frontend'"
            )
            conn.execute("DELETE FROM groups WHERE group_id=?", (gid,))
            conn.commit()
        finally:
            conn.close()

    def test_postgres_transaction_rollback_and_atomic_commit(self):
        """db.transaction gives atomic multi-statement writes on PostgreSQL."""
        conn = db.connect()
        try:
            gid_rollback = 990077
            gid_commit = 990078
            conn.execute(
                "DELETE FROM groups WHERE group_id IN (?, ?)",
                (gid_rollback, gid_commit),
            )
            with self.assertRaises(RuntimeError), db.transaction(conn):
                conn.execute(
                    "INSERT INTO groups (group_id, name, status) VALUES (?, 'rollback', 'joined')",
                    (gid_rollback,),
                )
                raise RuntimeError("rollback")
            self.assertIsNone(
                conn.execute(
                    "SELECT 1 FROM groups WHERE group_id=?", (gid_rollback,)
                ).fetchone()
            )
            with db.transaction(conn):
                conn.execute(
                    "INSERT INTO groups (group_id, name, status) VALUES (?, 'commit', 'joined')",
                    (gid_commit,),
                )
            self.assertIsNotNone(
                conn.execute(
                    "SELECT 1 FROM groups WHERE group_id=?", (gid_commit,)
                ).fetchone()
            )
            conn.execute(
                "DELETE FROM groups WHERE group_id IN (?, ?)",
                (gid_rollback, gid_commit),
            )
            conn.commit()
        finally:
            conn.close()

    def test_incompatible_table_blocks_all_copy_batches(self) -> None:
        """Matching target counts cannot mask an incompatible later table."""
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "source.db"
            report = Path(tmp) / "report.json"
            with contextlib.closing(sqlite3.connect(source)) as src:
                src.executescript(
                    """
                    CREATE TABLE groups (group_id INTEGER, old_field TEXT);
                    INSERT INTO groups VALUES (990003, 'ignored');
                    CREATE TABLE contacts (old_field TEXT);
                    INSERT INTO contacts VALUES ('not mapped');
                    """
                )
            before = source.read_bytes()
            command = [
                sys.executable,
                "migrate_sqlite_to_pg.py",
                "--sqlite",
                str(source),
                "--postgres",
                TEST_DSN,
                "--report",
                str(report),
            ]
            conn = db.connect()
            try:
                conn.execute("INSERT INTO groups (group_id) VALUES (990004)")
                conn.execute("INSERT INTO contacts (contact_id) VALUES (990005)")
                conn.commit()
                root = Path(__file__).resolve().parent.parent
                verify = subprocess.run(
                    [*command, "--verify-only"],
                    cwd=root,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(verify.returncode, 0, verify.stderr)
                result = subprocess.run(
                    command, cwd=root, capture_output=True, text=True, check=False
                )
                self.assertEqual(result.returncode, 1, result.stderr)
                plan = json.loads(report.read_text(encoding="utf-8"))
                self.assertEqual(json.loads(result.stdout), plan)
                self.assertEqual(plan["status"], "incompatible_schema")
                self.assertIn("contacts: no common columns", plan["errors"])
                tables = plan["tables"]
                self.assertEqual(tables["contacts"]["status"], "no_common_columns")
                self.assertEqual(tables["groups"]["columns_skipped"], ["old_field"])
                self.assertEqual(tables["groups"]["migrated_rows"], 0)
                self.assertIsNone(
                    conn.execute(
                        "SELECT 1 FROM groups WHERE group_id=990003"
                    ).fetchone()
                )
                self.assertEqual(source.read_bytes(), before)
            finally:
                conn.execute("DELETE FROM groups WHERE group_id IN (990003, 990004)")
                conn.execute("DELETE FROM contacts WHERE contact_id=990005")
                conn.commit()
                conn.close()

    def test_sqlite_migration_dry_run_and_idempotent_copy(self):
        """Dry-run preserves source; repeated copies never duplicate target rows."""
        with tempfile.TemporaryDirectory() as tmp:
            sqlite_path = Path(tmp) / "source.db"
            src = sqlite3.connect(sqlite_path)
            src.row_factory = sqlite3.Row
            src.executescript(
                """
                CREATE TABLE unrelated (id INTEGER);
                CREATE TABLE groups (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, group_id INTEGER UNIQUE,
                    name TEXT, full_name TEXT, description TEXT, short_descr TEXT,
                    link TEXT, member_count INTEGER, discovered_at TEXT, last_updated TEXT,
                    status TEXT, msg_total INTEGER, img_total INTEGER, vid_total INTEGER,
                    file_total INTEGER, members_joined INTEGER, membership_status TEXT,
                    public_group_id TEXT, group_link_id TEXT, duplicate_of_group_id INTEGER,
                    hidden INTEGER DEFAULT 0, has_directory_captcha INTEGER DEFAULT 0,
                    image_file TEXT DEFAULT '', banned INTEGER DEFAULT 0,
                    intro_sent_at TEXT, intro_last_error TEXT DEFAULT '',
                    my_member_id TEXT, bot_display_name TEXT DEFAULT '',
                    member_role TEXT DEFAULT '', is_channel INTEGER DEFAULT 0,
                    last_chat_item_id INTEGER DEFAULT 0
                );
                CREATE TABLE stats (
                    id INTEGER PRIMARY KEY CHECK (id=1), total_searches INTEGER DEFAULT 0,
                    total_submitted INTEGER DEFAULT 0, started_at TEXT, bot_address TEXT,
                    bot_address_short TEXT, last_ping TEXT
                );
                INSERT INTO stats (id, total_searches, total_submitted, bot_address)
                VALUES (1, 7, 3, 'synthetic-address');
                """
            )
            src.execute(
                "INSERT INTO groups (group_id, name, status, member_role) VALUES (?, ?, 'joined', 'admin')",
                (990002, "CI migration synthetic"),
            )
            src.commit()
            src.close()
            # Hash before/after proves the migration tool opens SQLite read-only.
            before = hashlib.sha256(sqlite_path.read_bytes()).hexdigest()
            report_path = Path(tmp) / "report.json"
            env = dict(os.environ)
            env["CRAWLER_DB_BACKEND"] = "postgres"
            env["CRAWLER_DATABASE_URL"] = TEST_DSN
            r1 = subprocess.run(
                [
                    sys.executable,
                    "migrate_sqlite_to_pg.py",
                    "--sqlite",
                    str(sqlite_path),
                    "--postgres",
                    TEST_DSN,
                    "--dry-run",
                    "--report",
                    str(report_path),
                ],
                cwd=str(Path(__file__).resolve().parent.parent),
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(r1.returncode, 0, r1.stderr)
            report = json.loads(report_path.read_text(encoding="utf-8"))
            self.assertEqual(report["status"], "dry_run_ok")
            self.assertNotIn("unrelated", report["tables"])
            self.assertEqual(report["tables"]["groups"]["source_rows"], 1)
            self.assertEqual(
                hashlib.sha256(sqlite_path.read_bytes()).hexdigest(), before
            )
            # Actual idempotent copy into the disposable CI database: running
            # twice must leave exactly one target row for synthetic group.
            for _ in range(2):
                r2 = subprocess.run(
                    [
                        sys.executable,
                        "migrate_sqlite_to_pg.py",
                        "--sqlite",
                        str(sqlite_path),
                        "--postgres",
                        TEST_DSN,
                        "--batch-size",
                        "10",
                    ],
                    cwd=str(Path(__file__).resolve().parent.parent),
                    env=env,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(r2.returncode, 0, r2.stderr)
                self.assertEqual(
                    hashlib.sha256(sqlite_path.read_bytes()).hexdigest(), before
                )
            conn = db.connect()
            try:
                self.assertEqual(
                    conn.execute(
                        "SELECT COUNT(*) AS c FROM groups WHERE group_id=990002"
                    ).fetchone()[0],
                    1,
                )
                stats_row = conn.execute(
                    "SELECT total_searches, total_submitted, bot_address "
                    "FROM stats WHERE id=1"
                ).fetchone()
                self.assertEqual(int(stats_row["total_searches"]), 7)
                self.assertEqual(int(stats_row["total_submitted"]), 3)
                self.assertEqual(stats_row["bot_address"], "synthetic-address")
                conn.execute("DELETE FROM groups WHERE group_id=990002")
                conn.execute(
                    "UPDATE stats SET total_searches=0, total_submitted=0, "
                    "bot_address='', bot_address_short='', started_at=NULL, "
                    "last_ping=NULL WHERE id=1"
                )
                conn.commit()
            finally:
                conn.close()


if __name__ == "__main__":
    unittest.main()
