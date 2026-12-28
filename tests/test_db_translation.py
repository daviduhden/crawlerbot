"""SQL translation, SQLite transactions and simulated PostgreSQL pool failures."""

import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

# Select the compatibility backend before importing db (read at import time).
os.environ["CRAWLER_DB_BACKEND"] = "sqlite"

import db


class DbTranslationTests(unittest.TestCase):
    def test_placeholders_and_percent_escape(self):
        """Parameterized LIKE queries get %s placeholders and doubled literal %."""
        sql = "SELECT * FROM groups WHERE name LIKE '%abc%' AND id=?"
        out = db.translate_sql(sql, has_params=True)
        self.assertIn("%s", out)
        self.assertIn("'%%abc%%'", out)

    def test_insert_or_ignore(self):
        """INSERT OR IGNORE becomes ON CONFLICT DO NOTHING with serial id return."""
        out = db.translate_sql(
            "INSERT OR IGNORE INTO submitted_links (link) VALUES (?)", has_params=True
        )
        self.assertTrue(out.upper().startswith("INSERT INTO SUBMITTED_LINKS"))
        self.assertIn("ON CONFLICT DO NOTHING", out.upper())
        self.assertIn("RETURNING ID", out.upper())

    def test_insert_or_replace_bot_state(self):
        """Known-key INSERT OR REPLACE becomes an upsert of non-key columns."""
        out = db.translate_sql(
            "INSERT OR REPLACE INTO bot_state (key, value) VALUES (?, ?)",
            has_params=True,
        )
        self.assertIn("ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value", out)
        self.assertNotIn("OR REPLACE", out.upper())

    def test_hybrid_row_supports_name_and_index(self):
        """Rows support both sqlite3.Row-style indexing and dict conversion."""
        row = db.HybridRow(["id", "name"], (7, "g"))
        self.assertEqual(row["id"], 7)
        self.assertEqual(row[0], 7)
        self.assertEqual(row[1], "g")
        self.assertEqual(dict(row), {"id": 7, "name": "g"})

    def test_collate_nocase_is_rewritten(self):
        """SQLite case-insensitive ordering syntax is rewritten for PostgreSQL."""
        out = db.translate_sql(
            "SELECT * FROM groups ORDER BY name COLLATE NOCASE ASC", has_params=False
        )
        self.assertIn("LOWER(name)", out)
        self.assertNotIn("NOCASE", out.upper())

    def test_executemany_can_omit_returning(self):
        """Bulk INSERT translation omits RETURNING id for executemany."""
        out = db.translate_sql(
            "INSERT INTO messages (text) VALUES (?)",
            has_params=True,
            add_returning=False,
        )
        self.assertNotIn("RETURNING", out.upper())

    def test_transaction_helper_rolls_back_sqlite(self):
        """The shared transaction helper provides atomic rollback on SQLite."""
        conn = sqlite3.connect(":memory:", isolation_level=None)
        conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, value TEXT)")
        try:
            with self.assertRaises(RuntimeError), db.transaction(conn):
                conn.execute("INSERT INTO t (value) VALUES ('a')")
                raise RuntimeError("boom")
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM t").fetchone()[0], 0)
            with db.transaction(conn):
                conn.execute("INSERT INTO t (value) VALUES ('b')")
            self.assertEqual(conn.execute("SELECT value FROM t").fetchone()[0], "b")
        finally:
            conn.close()

    def test_identifies_ignorable_ddl(self):
        """Legacy startup DDL/PRAGMA is ignored; DML is not."""
        self.assertTrue(db._is_ignorable_pg_ddl("PRAGMA journal_mode=WAL"))
        self.assertTrue(
            db._is_ignorable_pg_ddl("ALTER TABLE contacts ADD COLUMN x TEXT")
        )
        self.assertFalse(db._is_ignorable_pg_ddl("INSERT INTO contacts VALUES (1)"))


class PoolCleanupTests(unittest.TestCase):
    def test_finalizer_suppresses_known_cleanup_errors(self):
        conn = db.PGConnection(MagicMock(), MagicMock(), None)
        with patch.object(conn, "close", side_effect=RuntimeError):
            conn.__del__()
        with (
            patch.object(conn, "close", side_effect=ValueError),
            self.assertRaises(ValueError),
        ):
            conn.__del__()
        conn.close()

    def test_pool_errors_exclude_driver_text(self):
        with (
            patch.object(db, "BACKEND", "postgres"),
            patch.object(db, "_get_pool") as get_pool,
        ):
            get_pool.return_value.getconn.side_effect = RuntimeError("private detail")
            with self.assertRaises(sqlite3.OperationalError) as raised:
                db.connect()
            self.assertNotIn("private detail", str(raised.exception))
            self.assertIn("RuntimeError", str(raised.exception))

    def test_missing_migrations_prevent_pool_checkout(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(db, "MIGRATIONS_DIR", Path(tmp)),
            patch.object(db, "BACKEND", "postgres"),
            patch.object(db, "_MIGRATIONS_DONE", False),
            patch.object(db, "_get_pool") as get_pool,
            self.assertRaisesRegex(sqlite3.OperationalError, "files are missing"),
        ):
            db.ensure_migrations()
        get_pool.assert_not_called()

    def test_failed_unlock_discards_session_before_retry(self):
        with (
            patch.object(db, "BACKEND", "postgres"),
            patch.object(db, "_MIGRATIONS_DONE", False),
            patch.object(db, "_get_pool") as get_pool,
        ):
            pool = get_pool.return_value
            failed, retry = MagicMock(), MagicMock()
            pool.getconn.side_effect = [failed, retry]
            for conn, unlocked in ((failed, False), (retry, True)):
                cursor = conn.cursor.return_value.__enter__.return_value
                cursor.fetchall.return_value = [
                    (p.name,) for p in db.MIGRATIONS_DIR.glob("*.sql")
                ]
                cursor.fetchone.return_value = (unlocked,)
            pool.putconn.side_effect = lambda conn: (
                conn.close.assert_called_once() if conn is failed else None
            )
            with self.assertRaisesRegex(sqlite3.OperationalError, "advisory lock"):
                db.ensure_migrations()
            pool.putconn.assert_called_once_with(failed)
            self.assertFalse(db._MIGRATIONS_DONE)
            db.ensure_migrations()
            pool.putconn.assert_called_with(retry)
            retry.close.assert_not_called()
            self.assertTrue(db._MIGRATIONS_DONE)


if __name__ == "__main__":
    unittest.main()
