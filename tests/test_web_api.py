"""HTTP/API integration tests using FastAPI TestClient and synthetic SQLite data."""

from __future__ import annotations

import base64
import os
import tempfile
import unittest
from unittest import mock

_TMP = tempfile.mkdtemp(prefix="crawlerbot-web-api-tests-")
os.environ["BOT_DB_PATH"] = os.path.join(_TMP, "crawler.db")
os.environ["CRAWLER_DB_BACKEND"] = "sqlite"
os.environ["BOT_LOG_DIR"] = os.path.join(_TMP, "logs")
os.environ["BOT_LOG_TO_FILE"] = "0"
os.environ["OSINT_ENABLED"] = "0"
os.environ["SIMPLEX_WS_URL"] = "ws://127.0.0.1:5225"
os.environ["WEBUI_PASSWORD"] = ""

from fastapi.testclient import TestClient

import bot
import managed_links
import web_ui


class WebApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        bot.init_db()
        cls._loopback_patch = mock.patch.object(
            web_ui,
            "_is_loopback",
            side_effect=lambda ip: (
                (ip or "").strip("[]").removeprefix("::ffff:")
                in ("127.0.0.1", "::1", "localhost", "testclient")
            ),
        )
        cls._loopback_patch.start()
        cls.client = TestClient(web_ui.app, base_url="http://127.0.0.1:8000")

    @classmethod
    def tearDownClass(cls):
        cls._loopback_patch.stop()

    def test_queue_connections_close_on_database_errors(self):
        for handler, failed_statement in (
            (web_ui.queue_links, 1),
            (web_ui.queue_links, 2),
            (web_ui.transient_reset_api, 1),
        ):
            with (
                self.subTest(handler=handler.__name__, statement=failed_statement),
                mock.patch.object(web_ui, "_connect") as connect,
            ):
                conn = connect.return_value
                conn.execute.side_effect = [mock.MagicMock()] * (
                    failed_statement - 1
                ) + [RuntimeError("synthetic database failure")]
                with self.assertRaisesRegex(RuntimeError, "synthetic"):
                    handler()
                conn.close.assert_called_once_with()

    def test_catalog_offset_counts_only_matching_rows(self):
        rows = [
            {"id": i, "group_id": i, "name": name}
            for i, name in enumerate(("other", "match", "other", "match", "match"), 1)
        ]
        with (
            mock.patch.object(web_ui, "_connect") as connect,
            mock.patch.object(
                managed_links, "search_authorized_group_links", return_value=[]
            ),
        ):
            conn = connect.return_value
            conn.execute.return_value.fetchall.side_effect = [[], rows]
            page = web_ui.get_groups(
                q="match",
                sort="members",
                filter="active",
                community_type="all",
                join_role="",
                publication="all",
                limit=1,
                offset=1,
            )
            self.assertEqual([row["id"] for row in page], [4])
            conn.close.assert_called_once_with()

    def test_host_validation_and_basic_auth(self):
        """Foreign Host headers are rejected; configured password applies to loopback."""
        bad = self.client.get("/api/stats", headers={"host": "evil.example"})
        self.assertEqual(bad.status_code, 400)
        ok = self.client.get("/api/stats")
        self.assertLess(ok.status_code, 500)
        with mock.patch.dict(
            os.environ,
            {"WEBUI_PASSWORD": "secret", "WEBUI_ALLOW_LOOPBACK_NO_AUTH": "0"},
            clear=False,
        ):
            unauth = self.client.get("/api/stats")
            self.assertEqual(unauth.status_code, 401)
            auth = "Basic " + base64.b64encode(b"admin:secret").decode("ascii")
            authed = self.client.get("/api/stats", headers={"Authorization": auth})
            self.assertEqual(authed.status_code, 200)

    def test_channel_contributor_export_and_filters(self):
        """Unauthorized channel contributor links stay out of public exports."""
        gid = 880101
        conn = bot._connect()
        try:
            conn.execute("DELETE FROM groups WHERE group_id=?", (gid,))
            conn.execute(
                "DELETE FROM managed_links WHERE group_id=? OR full_link LIKE ?",
                (gid, "%web-api-channel-test%"),
            )
            conn.execute(
                "DELETE FROM managed_group_publications WHERE group_id=?", (gid,)
            )
            conn.commit()
        finally:
            conn.close()
        try:
            bot.upsert_group(
                gid,
                "Web API Channel Test",
                "simplex:/contact#/?g=private-token",
                "About https://smp.example/c#private-token",
                link="",
                member_count=7,
                short_descr="",
                membership_status="connected",
                public_group_id="",
                image_file="",
                member_role="admin",
                community_type="channel",
                member_count_known=True,
            )
            conn = bot._connect()
            try:
                managed_links.set_group_publication_authorization(
                    conn, "scraper", gid, True
                )
                row = managed_links.record_group_link(
                    conn,
                    "scraper",
                    gid,
                    {
                        "full_link": "simplex:/contact#/?g=web-api-channel-test",
                        "short_link": "https://smp.example/c#web-api-channel-test",
                        "link_id": "web-api-channel-test-link",
                        "accept_member_role": "member",
                    },
                    community_type="channel",
                    expected_join_role="contributor",
                    contributor_publication_authorized=False,
                )
                conn.commit()
            finally:
                conn.close()
            exp = self.client.get("/api/exportdatabase")
            self.assertEqual(exp.status_code, 200)
            self.assertNotIn("private-token", exp.text)
            groups = {g["name"]: g for g in exp.json()["groups"]}
            self.assertNotIn(
                "https://smp.example/c#web-api-channel-test",
                [lnk["url"] for lnk in groups["Web API Channel Test"]["links"]],
            )
            filtered = self.client.get(
                "/api/groups?community_type=channel&join_role=contributor"
            )
            self.assertEqual(filtered.status_code, 200)
            self.assertNotIn(gid, [int(g["group_id"]) for g in filtered.json()])
            conn = bot._connect()
            try:
                managed_links.set_link_publication_authorization(
                    conn,
                    int(row["id"]),
                    True,
                    contributor_publication_authorized=True,
                )
                conn.commit()
            finally:
                conn.close()
            exp2 = self.client.get("/api/exportdatabase")
            groups2 = {g["name"]: g for g in exp2.json()["groups"]}
            self.assertIn(
                "https://smp.example/c#web-api-channel-test",
                [lnk["url"] for lnk in groups2["Web API Channel Test"]["links"]],
            )
        finally:
            conn = bot._connect()
            try:
                conn.execute("DELETE FROM groups WHERE group_id=?", (gid,))
                conn.execute("DELETE FROM managed_links WHERE group_id=?", (gid,))
                conn.execute(
                    "DELETE FROM managed_group_publications WHERE group_id=?",
                    (gid,),
                )
                conn.commit()
            finally:
                conn.close()

    def test_submit_records_discovered_unpublished_and_requires_csrf(self):
        """Web submissions are stored as discovered/unpublished and need CSRF header."""
        link = "https://smp.example/c#abcdefghijklmnopqrstuvwxyz0123456789ABCDEFH"
        conn = bot._connect()
        try:
            conn.execute("DELETE FROM submitted_links WHERE link=?", (link,))
            conn.execute(
                "DELETE FROM managed_links WHERE short_link=? OR full_link=?",
                (link, link),
            )
            conn.commit()
        finally:
            conn.close()
        try:
            no_csrf = self.client.post("/api/submit", json={"link": link})
            self.assertEqual(no_csrf.status_code, 403)
            ok = self.client.post(
                "/api/submit",
                json={"link": link},
                headers={"X-Requested-With": "XMLHttpRequest"},
            )
            self.assertEqual(ok.status_code, 200, ok.text)
            conn = bot._connect()
            try:
                m = conn.execute(
                    "SELECT provenance, publication_authorized, join_role, community_type "
                    "FROM managed_links WHERE short_link=?",
                    (link,),
                ).fetchone()
            finally:
                conn.close()
            self.assertIsNotNone(m)
            self.assertEqual(m["provenance"], "discovered")
            self.assertEqual(m["publication_authorized"], 0)
            self.assertEqual(m["join_role"], "unknown")
            self.assertEqual(m["community_type"], "channel")
        finally:
            conn = bot._connect()
            try:
                conn.execute("DELETE FROM submitted_links WHERE link=?", (link,))
                conn.execute(
                    "DELETE FROM managed_links WHERE short_link=? OR full_link=?",
                    (link, link),
                )
                conn.commit()
            finally:
                conn.close()


if __name__ == "__main__":
    unittest.main()
