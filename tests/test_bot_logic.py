"""Tests for bot-side pure logic and SQLite migrations using synthetic data."""

import os
import tempfile
import unittest

# Configure a disposable SQLite database and disable optional features before
# importing bot: its config/database constants are read at import time.
_TMP = tempfile.mkdtemp(prefix="crawlerbot-tests-")
os.environ["BOT_DB_PATH"] = os.path.join(_TMP, "crawler.db")
os.environ["CRAWLER_DB_BACKEND"] = "sqlite"
os.environ["BOT_LOG_DIR"] = os.path.join(_TMP, "logs")
os.environ["BOT_LOG_TO_FILE"] = "0"
os.environ["OSINT_ENABLED"] = "0"
os.environ["SIMPLEX_WS_URL"] = "ws://127.0.0.1:5225"

import bot


class BotLogicTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        bot.init_db()

    def test_source_archive_download_and_cache(self):
        """Source ZIP download is validated, bounded and cached before send."""
        import io
        import zipfile
        from unittest import mock

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("crawlerbot-main/README.md", "# synthetic source")
        payload = buf.getvalue()
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(bot, "EXPORT_DIR", tmp),
            mock.patch.object(bot, "http_get_via_socks", return_value=payload) as fetch,
        ):
            first = bot.build_source_archive_file()
            second = bot.build_source_archive_file()
            self.assertNotEqual(first, second)
            self.assertTrue(zipfile.is_zipfile(first))
            self.assertTrue(zipfile.is_zipfile(second))
            self.assertEqual(fetch.call_count, 1)

    def test_default_profile_image_is_available(self):
        """The tracked default profile image is found by the resolver."""
        old = os.environ.pop("BOT_PROFILE_IMAGE", None)
        try:
            path = bot._find_bot_profile_image()
        finally:
            if old is not None:
                os.environ["BOT_PROFILE_IMAGE"] = old
        self.assertTrue(path)
        self.assertEqual(os.path.basename(path), "bot_small.jpg")
        self.assertTrue(os.path.isfile(path))

    def test_search_boolean_and_quotes(self):
        """Boolean AND/OR/NOT combinations and quoted/substring queries match."""
        row = {
            "name": "Linux Arch",
            "full_name": "",
            "description": "kernel",
            "short_descr": "",
        }
        self.assertTrue(bot._row_matches_search(row, "linux AND arch", None, False))
        self.assertFalse(bot._row_matches_search(row, "linux AND bsd", None, False))
        self.assertTrue(bot._row_matches_search(row, "linux OR bsd", None, False))
        self.assertTrue(bot._row_matches_search(row, "linux NOT ubuntu", None, False))
        self.assertTrue(bot._row_matches_search(row, "", "linux arch", False))

    def test_search_regex_is_safe(self):
        """Pathological regexes are rejected while simple patterns still match."""
        row = {"name": "aaaa", "full_name": "", "description": "", "short_descr": ""}
        self.assertFalse(bot._row_matches_search(row, r"(a+)+$", None, True))
        self.assertTrue(bot._row_matches_search(row, r"a+", None, True))

    def test_permanent_error_classification(self):
        """Permanent SimpleX failures are distinguished from transient errors."""
        self.assertTrue(bot._is_permanently_dead_link("failed", "SMP AUTH"))
        self.assertTrue(bot._is_permanently_dead_link("failed", "BLOCKED blockInfo"))
        self.assertTrue(bot._is_permanently_dead_link("failed", "grouplinknotfound"))
        self.assertFalse(bot._is_permanently_dead_link("failed", "database is locked"))
        self.assertFalse(bot._is_permanently_dead_link("connected", "auth"))

    def test_connect_error_classification(self):
        """Error-text buckets protect retry/backoff policy decisions."""
        self.assertEqual(bot.classify_connect_error("SMP AUTH failed"), "permanent")
        self.assertEqual(bot.classify_connect_error("BLOCKED blockInfo"), "blocked")
        self.assertEqual(bot.classify_connect_error("SMP QUOTA"), "quota")
        self.assertEqual(
            bot.classify_connect_error("SocksErrorConnectionRefused"), "broker_network"
        )
        self.assertEqual(
            bot.classify_connect_error("database is locked"), "db_transaction"
        )
        self.assertEqual(
            bot.classify_connect_error("some temporary failure"), "transient"
        )
        self.assertEqual(bot.classify_connect_error("rejected by admins"), "permanent")

    def test_queue_status_transitions_and_attempt_cap(self):
        """Links are due only when backoff elapsed and attempts remain."""
        conn = bot._connect()
        conn.execute("DELETE FROM submitted_links")
        conn.execute(
            "INSERT INTO submitted_links (link, submitted_by, status, attempts, next_attempt_at) VALUES (?,?,?,?,?)",
            (
                "https://smp.example/g#Q" + "A" * 42,
                "test",
                "pending",
                0,
                bot._utc_after_str(600),
            ),
        )
        row = conn.execute(
            "SELECT status, attempts, next_attempt_at FROM submitted_links"
        ).fetchone()
        self.assertEqual(row["status"], "pending")
        # not yet due
        due = conn.execute(
            "SELECT COUNT(*) FROM submitted_links WHERE status='pending' AND COALESCE(attempts,0) < ?"
            " AND (next_attempt_at IS NULL OR datetime(next_attempt_at) <= datetime('now'))",
            (bot.JOIN_MAX_ATTEMPTS,),
        ).fetchone()[0]
        self.assertEqual(due, 0)
        conn.execute("UPDATE submitted_links SET next_attempt_at=NULL")
        due = conn.execute(
            "SELECT COUNT(*) FROM submitted_links WHERE status='pending' AND COALESCE(attempts,0) < ?"
            " AND (next_attempt_at IS NULL OR datetime(next_attempt_at) <= datetime('now'))",
            (bot.JOIN_MAX_ATTEMPTS,),
        ).fetchone()[0]
        self.assertEqual(due, 1)
        conn.execute("DELETE FROM submitted_links")
        conn.commit()
        conn.close()

    def test_backoff_bounded_and_jittered(self):
        """Join retry delays stay non-negative and capped."""
        values = [bot._join_backoff_seconds(i) for i in range(1, 15)]
        self.assertTrue(all(v >= 0 for v in values))
        self.assertLessEqual(max(values), bot.JOIN_BACKOFF_MAX_SECONDS)

    def test_save_submitted_link_rejects_contact_and_keeps_channel_ignored(self):
        """Personal contacts are not stored; channels are recorded but not queued."""
        self.assertFalse(
            bot.save_submitted_link(
                "https://203.0.113.7/a#tAKEesrXArisTK3ZrLzscwahWa_lhZ0Vus3k8dUUd_4",
                "test",
            )
        )
        # Channel links may be recorded for visibility but never queued.
        self.assertTrue(
            bot.save_submitted_link(
                "https://smp4.simplex.im/c#abcdefghijklmnopqrstuvwxyz0123456789ABCDEFG",
                "test",
            )
        )
        conn = bot._connect()
        n_pending = conn.execute(
            "SELECT COUNT(*) FROM submitted_links WHERE status='pending'"
        ).fetchone()[0]
        n_channel = conn.execute(
            "SELECT COUNT(*) FROM submitted_links WHERE status='channel_ignored'"
        ).fetchone()[0]
        conn.close()
        self.assertEqual(n_pending, 0)
        self.assertEqual(n_channel, 1)

    def test_fresh_db_has_retry_columns(self):
        """Fresh-schema initialization includes join retry metadata columns."""
        conn = bot._connect()
        cols = {
            r[1] for r in conn.execute("PRAGMA table_info(submitted_links)").fetchall()
        }
        tables = {
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        conn.close()
        self.assertIn("next_attempt_at", cols)
        self.assertIn("last_attempt_at", cols)
        self.assertIn("read_state", tables)

    def test_search_groups_parameterized_and_bounded(self):
        """Injection-shaped input is treated as a literal query, not SQL."""
        rows, total = bot.search_groups("' OR 1=1 --", limit=10)
        self.assertEqual(rows, [])
        self.assertEqual(total, 0)

    def test_prune_retention_runs(self):
        """Retention pruning executes cleanly against an empty messages table."""
        bot.prune_messages()
        conn = bot._connect()
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0], 0)
        conn.close()

    def test_pinned_cli_command_builders(self):
        """Official pinned CLI command syntax rejects unsafe arguments."""
        self.assertEqual(bot.build_join_group_command(42), "/_join #42")
        self.assertEqual(
            bot.build_delete_item_command("#7(_support)", 12345),
            "/_delete item #7(_support) 12345 internal",
        )
        with self.assertRaises(ValueError):
            bot.build_join_group_command("7; rm -rf /")
        with self.assertRaises(ValueError):
            bot.build_delete_item_command("@1", "1; rm")
        with self.assertRaises(ValueError):
            bot.build_delete_item_command("garbage", 1)

    def test_explicit_no_user_detection_pinned_shape(self):
        """Newer CLI noActiveUser error is recognized as safe first-run signal."""
        resp = {
            "type": "chatCmdError",
            "chatError": {
                "type": "error",
                "errorType": {"type": "noActiveUser"},
            },
        }
        self.assertTrue(bot._is_explicit_no_user(resp))
        self.assertFalse(bot._is_explicit_no_user({"type": "chatCmdError"}))

    def test_bot_avatar_path_traversal_rejected(self):
        """Bot-side avatar resolution rejects traversal, symlinks and non-images."""
        import tempfile
        from pathlib import Path
        from unittest import mock

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "avatars"
            outer = Path(tmp) / "outside.jpg"
            root.mkdir()
            outer.write_bytes(b"secret")
            (root / "ok.jpg").write_bytes(b"image")
            try:
                (root / "link.jpg").symlink_to(outer)
            except OSError:
                pass
            with mock.patch.object(bot, "AVATAR_DIR", str(root)):
                self.assertIsNotNone(bot._safe_avatar_path("ok.jpg"))
                self.assertIsNone(bot._safe_avatar_path("../outside.jpg"))
                self.assertIsNone(bot._safe_avatar_path("link.jpg"))
                self.assertIsNone(bot._safe_avatar_path("evil.svg"))

    def test_source_archive_validation_rejects_unsafe_entries(self):
        """Source ZIP validation rejects traversal and secret-looking entries."""
        import io
        import zipfile

        def make_zip(name: str) -> bytes:
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as zf:
                zf.writestr(name, "x")
            return buf.getvalue()

        bot._validate_source_archive(make_zip("crawlerbot-main/README.md"))
        for bad in (
            "../escape.txt",
            "/absolute",
            "crawlerbot-main/.git/config",
            "crawlerbot-main/.env",
            "crawlerbot-main/secrets/token",
            "crawlerbot-main/data.db",
            "crawlerbot-main/id_rsa",
        ):
            with self.assertRaises(RuntimeError, msg=bad):
                bot._validate_source_archive(make_zip(bad))


if __name__ == "__main__":
    unittest.main()
