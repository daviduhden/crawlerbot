"""PostgreSQL-backed bot integration tests (synthetic data, disposable DB)."""

import os
import tempfile
import unittest

TEST_DSN = os.environ.get("TEST_DATABASE_URL", "")


@unittest.skipUnless(
    TEST_DSN, "TEST_DATABASE_URL is required for PostgreSQL bot integration tests"
)
class BotPostgresTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.mkdtemp(prefix="crawlerbot-bot-pg-tests-")
        os.environ["CRAWLER_DB_BACKEND"] = "postgres"
        os.environ["CRAWLER_DATABASE_URL"] = TEST_DSN
        os.environ["BOT_DB_PATH"] = os.path.join(tmp, "crawler.db")
        os.environ["BOT_LOG_DIR"] = os.path.join(tmp, "logs")
        os.environ["BOT_LOG_TO_FILE"] = "0"
        os.environ["OSINT_ENABLED"] = "0"
        os.environ["SIMPLEX_WS_URL"] = "ws://127.0.0.1:5225"
        import bot

        cls.bot = bot
        bot.init_db()

    def test_bot_submitted_link_and_group_search_roundtrip(self):
        """Bot DB wrappers and group search work against PostgreSQL."""
        bot = self.bot
        gid = 990010
        link = "https://smp.example/g#I30wHTKrkDaL8MF4c4cF0F8FL9qkss97SKirxP_53qM"
        conn = bot._connect()
        try:
            conn.execute("DELETE FROM submitted_links WHERE link=?", (link,))
            conn.execute("DELETE FROM groups WHERE group_id=?", (gid,))
            conn.commit()
            self.assertTrue(bot.save_submitted_link(link, "ci-pg-test"))
            row = conn.execute(
                "SELECT status FROM submitted_links WHERE link=?", (link,)
            ).fetchone()
            self.assertEqual(row["status"], "pending")
            bot.upsert_group(
                gid,
                "CI PG crawler group",
                "CI PG crawler group",
                "PostgreSQL bot integration",
                link,
                3,
                "ci pg",
                "joined",
                "",
            )
            rows, total = bot.search_groups("CI PG crawler group", limit=10)
            self.assertGreaterEqual(total, 1)
            self.assertTrue(any(int(r["group_id"]) == gid for r in rows))
        finally:
            conn.execute("DELETE FROM submitted_links WHERE link=?", (link,))
            conn.execute(
                "DELETE FROM group_alias_links WHERE group_id=? OR canonical_group_id=?",
                (gid, gid),
            )
            conn.execute(
                "DELETE FROM managed_links WHERE link_type='group' "
                "AND (group_id=? OR short_link=? OR full_link=?)",
                (gid, link, link),
            )
            conn.execute("DELETE FROM groups WHERE group_id=?", (gid,))
            conn.commit()
            conn.close()


if __name__ == "__main__":
    unittest.main()
