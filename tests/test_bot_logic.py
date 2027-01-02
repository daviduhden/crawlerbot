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
        import schema_contract

        conn = bot._connect()
        try:
            schema_contract.validate_required_schema(conn, "sqlite")
            cls.schema_missing = schema_contract.missing_required_columns(
                conn, "sqlite"
            )
        finally:
            conn.close()
        assert cls.schema_missing == {}

    def test_crawler_page_respects_ignore_and_discovers_before_reply(self):
        import asyncio
        from unittest import mock

        contact_id = 882056
        item = {
            "chatInfo": {
                "type": "direct",
                "contact": {"contactId": contact_id, "localDisplayName": "crawler"},
            },
            "chatItem": {
                "chatDir": {"type": "directRcv"},
                "meta": {"itemId": 203},
                "content": {
                    "type": "rcvMsgContent",
                    "msgContent": {"type": "text"},
                },
            },
        }
        conn = bot._connect()
        try:
            conn.execute(
                "INSERT INTO contacts (contact_id, ignored) VALUES (?, 1)",
                (contact_id,),
            )
            with (
                mock.patch.dict(bot._BOT_REF),
                mock.patch.object(bot, "send_message") as send,
                mock.patch.object(bot, "extract_simplex_links", return_value=["link"]),
                mock.patch.object(bot, "save_submitted_link") as save,
            ):
                frontend = bot.CrawlerBot()
                frontend.role = "frontend"

                def process(text: str = "Next page: /all 20") -> None:
                    item["chatItem"]["content"]["msgContent"]["text"] = text
                    asyncio.run(frontend._process_chat_item(item, skip_log=True))

                process()
                process("Send /next for more")
                send.assert_not_called()
                save.assert_not_called()
                self.assertIsNone(bot.get_scrape_contact(contact_id))
                conn.execute(
                    "UPDATE contacts SET ignored=0 WHERE contact_id=?", (contact_id,)
                )
                with mock.patch.object(
                    bot, "_connect", side_effect=bot.sqlite3.OperationalError
                ):
                    process()
                send.assert_not_called()
                process()
                process()
                save.assert_called_once_with("link", f"scrape_contact:{contact_id}")
                send.assert_awaited_once_with(
                    frontend.ws, f"@{contact_id}", "/all 20", prefix_maintenance=False
                )
                for offset in ("9" * 5000, "2147483647", "-1", "3extra"):
                    self.assertIsNone(
                        bot.compute_next_scrape_command(
                            contact_id, "Next page: /all " + offset
                        )
                    )
                self.assertEqual(bot.get_scrape_contact(contact_id)["next_offset"], 30)
        finally:
            conn.execute(
                "DELETE FROM scrape_contacts WHERE contact_id=?", (contact_id,)
            )
            conn.execute("DELETE FROM contacts WHERE contact_id=?", (contact_id,))
            conn.close()

    def test_catalog_commands_and_persistent_filters(self):
        import asyncio
        from unittest import mock

        contact_id = 882057
        with (
            mock.patch.dict(bot._BOT_REF),
            mock.patch.object(bot, "send_message") as send,
            mock.patch.object(bot, "save_submitted_link") as save,
            mock.patch.object(bot, "RATE_LIMITS_ENABLED", False),
            mock.patch.object(bot, "HEAVY_DM_COMMANDS_ENABLED", True),
            mock.patch.object(bot, "search_groups", return_value=([], 0)) as search,
            mock.patch.object(bot, "get_all_groups", return_value=([{}], 3)) as browse,
            mock.patch.object(bot.CrawlerBot, "_format_result", return_value="result"),
        ):

            def process(text: str, item_id: int) -> None:
                frontend = bot.CrawlerBot()
                frontend.role = "frontend"
                item = {
                    "chatInfo": {
                        "type": "direct",
                        "contact": {
                            "contactId": contact_id,
                            "localDisplayName": "reader",
                        },
                    },
                    "chatItem": {
                        "chatDir": {"type": "directRcv"},
                        "meta": {"itemId": item_id},
                        "content": {
                            "type": "rcvMsgContent",
                            "msgContent": {"type": "text", "text": text},
                        },
                    },
                }
                asyncio.run(frontend._process_chat_item(item, skip_log=True))

            process("/search", 1)
            search.assert_not_called()
            process('/search "two words" -hidedead', 2)
            self.assertEqual(search.call_args.args[0].strip(), '"two words"')
            self.assertTrue(search.call_args.kwargs["hide_dead"])
            save.assert_not_called()
            process("/all channels -popular -filterresults", 3)
            process("/next", 4)
            self.assertEqual(browse.call_args.args[0], 1)
            self.assertEqual(browse.call_args.kwargs["sort"], "popular")
            self.assertTrue(browse.call_args.kwargs["filter_blacklist"])
            self.assertEqual(browse.call_args.kwargs["community_type"], "channel")
            send.reset_mock()
            with mock.patch.object(bot, "HEAVY_DM_COMMANDS_ENABLED", False):
                process("/fastview", 5)
            send.assert_awaited_once()
            self.assertIn("/fastview", send.call_args.args[2])

            send.reset_mock()
            with (
                mock.patch.object(bot, "OSINT_ENABLED", True),
                mock.patch.object(bot, "MEMBER_INDEX_ENABLED", False),
                mock.patch.object(bot, "_osint_connect") as roster,
                mock.patch.object(bot.i18n, "t", wraps=bot.i18n.t) as translate,
            ):
                process("/osint fixture", 6)
                send.assert_awaited_once()
                translate.assert_any_call(mock.ANY, "bot.osint_disabled")
                roster.assert_not_called()

    def test_disabled_index_skips_passive_member_storage(self):
        from unittest import mock

        with (
            mock.patch.object(bot, "OSINT_ENABLED", True),
            mock.patch.object(bot, "MEMBER_INDEX_ENABLED", False),
            mock.patch.object(bot, "_connect") as connect,
            mock.patch.object(bot, "_write_avatar_if_changed") as write,
        ):
            bot.upsert_member_presence(123, "fixture")
            avatar = bot.save_member_avatar("fixture", "data:image/png;base64,YQ==")
            self.assertEqual(avatar, ("", ""))
            connect.assert_not_called()
            write.assert_not_called()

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
        self.assertTrue(
            bot._row_matches_search(row, "(linux OR bsd) AND arch", None, False)
        )
        self.assertFalse(
            bot._row_matches_search(row, "(bsd OR plan9) AND arch", None, False)
        )

    def test_profile_collision_is_not_group_identity(self):
        conn = bot._connect()
        try:
            for gid in (882057, 882058):
                conn.execute(
                    "INSERT INTO groups(group_id,name,public_group_id) VALUES(?,?,?)",
                    (gid, "Identical profile", "profile:same"),
                )
            self.assertIsNone(
                bot._choose_existing_canonical(conn, 882058, "profile:same")
            )
            self.assertIsNone(
                bot._check_dedup_after_update(conn, 882058, "profile:same")
            )
            bot.repair_dedup_invariants(conn)
            self.assertEqual(
                conn.execute(
                    "SELECT COUNT(*) FROM groups WHERE public_group_id=? AND duplicate_of_group_id IS NULL",
                    ("profile:same",),
                ).fetchone()[0],
                2,
            )
            conn.execute(
                "UPDATE groups SET public_group_id=? WHERE group_id=?",
                ("protocol-test", 882057),
            )
            self.assertEqual(
                bot._choose_existing_canonical(conn, 882058, "protocol-test"), 882057
            )
        finally:
            conn.execute("DELETE FROM groups WHERE group_id IN (882057,882058)")
            conn.close()

    def test_private_invitations_are_not_public_profile_text(self):
        row = dict.fromkeys(
            ("name", "full_name", "short_descr", "description"),
            "Topic https://smp.example/c#private-token",
        )
        self.assertNotIn("private-token", bot._notify_format_entry(row))
        self.assertFalse(bot._row_matches_search(row, "private-token", None, False))
        self.assertTrue(bot._row_matches_search(row, "Topic", None, False))
        self.assertIn("private-token", row["name"])

    def test_incoming_file_policy(self):
        from unittest import mock

        contact = 882059
        item = {
            "chatDir": {"type": "directRcv"},
            "file": {"fileId": 1, "fileSize": 100},
        }
        info = {"type": "direct", "contact": {"contactId": contact}}
        event = {"chatItem": {"chatInfo": info, "chatItem": item}}
        self.assertEqual(bot._incoming_transfer(event), (contact, 1, 100))
        info["type"] = "group"
        self.assertIsNone(bot._incoming_transfer(event))
        info["type"] = "direct"
        item["file"]["fileId"] = True
        self.assertIsNone(bot._incoming_transfer(event))
        conn = bot._connect()
        try:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS bot_state (key TEXT PRIMARY KEY, value TEXT)"
            )
            conn.execute(
                "INSERT INTO contacts(contact_id,ignored) VALUES(?,1)", (contact,)
            )
            with mock.patch.object(bot.shutil, "disk_usage") as disk:
                disk.return_value.free = 1024**3
                self.assertFalse(bot._allow_transfer(contact, 1, 100, complete=False))
                conn.execute(
                    "UPDATE contacts SET ignored=0 WHERE contact_id=?", (contact,)
                )
                disk.return_value.free = 0
                self.assertFalse(bot._allow_transfer(contact, 1, 100, complete=False))
                disk.return_value.free = 1024**3
                for fid in range(1, 5):
                    self.assertTrue(
                        bot._allow_transfer(contact, fid, 100, complete=False)
                    )
                self.assertFalse(bot._allow_transfer(contact, 1, 100, complete=False))
                self.assertTrue(bot._allow_transfer(contact, 1, 100, complete=True))
                self.assertFalse(bot._allow_transfer(contact, 1, 100, complete=True))
                self.assertFalse(bot._allow_transfer(contact, 5, 100, complete=False))
        finally:
            conn.execute("DELETE FROM bot_state WHERE key='frontend_file_reservations'")
            conn.execute("DELETE FROM contacts WHERE contact_id=?", (contact,))
            conn.close()

    def test_search_regex_is_safe(self):
        """Pathological regexes are rejected while simple patterns still match."""
        row = {"name": "aaaa", "full_name": "", "description": "", "short_descr": ""}
        import security_utils

        with self.assertRaises(security_utils.UnsafeRegexError):
            security_utils.compile_safe_regex(r"(a+)+$")
        self.assertFalse(bot._row_matches_search(row, r"(a+)+$", None, True))
        self.assertTrue(bot._row_matches_search(row, r"a+", None, True))

    def test_simplex_protocol_public_group_id_uses_public_group_profile(self):
        """Protocol publicGroupId comes from groupProfile.publicGroup, not groupKeys."""
        profile = {"publicGroup": {"publicGroupId": "public-group-1"}}
        self.assertEqual(
            bot._simplex_protocol_public_group_id(
                {"groupId": 1, "groupProfile": profile}, profile
            ),
            "public-group-1",
        )
        self.assertEqual(
            bot._simplex_protocol_public_group_id({"groupProfile": profile}),
            "public-group-1",
        )
        self.assertEqual(bot._simplex_protocol_public_group_id({}, {}), "")

    def test_banned_and_dont_join_groups_are_not_publicly_visible(self):
        """Visibility SQL excludes banned/dont_join/hidden/deleted/duplicates."""
        test_ids = tuple(range(880901, 880908))
        conn = bot._connect()
        try:
            conn.execute(
                "DELETE FROM groups WHERE group_id IN (?,?,?,?,?,?,?)", test_ids
            )
            rows_to_insert = [
                (880901, "Banned public test", "joined", 1, 0, "group", None),
                (880902, "Dontjoin public test", "dont_join", 0, 0, "group", None),
                (880903, "Hidden public test", "joined", 0, 1, "group", None),
                (880904, "Deleted public test", "deleted", 0, 0, "group", None),
                (
                    880905,
                    "Creator deleted public test",
                    "deleted_by_creator",
                    0,
                    0,
                    "group",
                    None,
                ),
                (880906, "Duplicate public test", "joined", 0, 0, "group", 880907),
                (880907, "Visible public test", "joined", 0, 0, "group", None),
            ]
            for gid, name, status, banned, hidden, ctype, dup in rows_to_insert:
                conn.execute(
                    "INSERT INTO groups (group_id, name, status, banned, hidden, "
                    "community_type, duplicate_of_group_id) VALUES (?,?,?,?,?,?,?)",
                    (gid, name, status, banned, hidden, ctype, dup),
                )
            conn.commit()
            rows, _total = bot.search_groups("public test", limit=50)
            ids = {int(r["group_id"]) for r in rows}
            self.assertEqual(ids & set(test_ids), {880907})
        finally:
            conn.execute(
                "DELETE FROM groups WHERE group_id IN (?,?,?,?,?,?,?)", test_ids
            )
            conn.commit()
            conn.close()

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

    def test_save_submitted_link_rejects_contact_and_accepts_channel(self):
        """Personal contacts are rejected; channels queue and stay unpublished."""
        self.assertFalse(
            bot.save_submitted_link(
                "https://203.0.113.7/a#tAKEesrXArisTK3ZrLzscwahWa_lhZ0Vus3k8dUUd_4",
                "test",
            )
        )
        channel_link = (
            "https://smp4.simplex.im/c#abcdefghijklmnopqrstuvwxyz0123456789ABCDEFG"
        )
        self.assertTrue(bot.save_submitted_link(channel_link, "test"))
        conn = bot._connect()
        try:
            n_pending = conn.execute(
                "SELECT COUNT(*) FROM submitted_links WHERE link=? AND status='pending'",
                (channel_link,),
            ).fetchone()[0]
            n_ignored = conn.execute(
                "SELECT COUNT(*) FROM submitted_links WHERE status='channel_ignored'"
            ).fetchone()[0]
            managed = conn.execute(
                "SELECT provenance, publication_authorized, join_role, community_type "
                "FROM managed_links WHERE short_link=? AND link_type='group'",
                (channel_link,),
            ).fetchone()
        finally:
            conn.close()
        self.assertEqual(n_pending, 1)
        self.assertEqual(n_ignored, 0)
        self.assertIsNotNone(managed)
        self.assertEqual(managed["provenance"], "discovered")
        self.assertEqual(managed["publication_authorized"], 0)
        self.assertEqual(managed["join_role"], "unknown")
        self.assertEqual(managed["community_type"], "channel")

    def test_search_type_and_role_use_only_authorized_public_links(self):
        """Type/role filters ignore unauthorized contributor channel links."""
        import managed_links

        gid = 880001
        conn = bot._connect()
        try:
            conn.execute("DELETE FROM groups WHERE group_id=?", (gid,))
            conn.execute(
                "DELETE FROM managed_links WHERE group_id=? OR full_link LIKE ?",
                (gid, "%bot-test-channel-role%"),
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
                "Community Filter Test",
                "",
                "",
                link="",
                member_count=12,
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
                        "full_link": "simplex:/contact#/?g=bot-test-channel-role",
                        "short_link": "https://smp.example/c#bot-test-channel-role",
                        "link_id": "bot-test-channel-role-link",
                        "accept_member_role": "member",
                    },
                    community_type="channel",
                    expected_join_role="contributor",
                    contributor_publication_authorized=False,
                )
                conn.commit()
            finally:
                conn.close()
            rows, total = bot.search_groups(
                "Community Filter Test type:channel role:contributor", limit=10
            )
            self.assertEqual(total, 0)
            self.assertEqual(rows, [])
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
            rows, total = bot.search_groups(
                "Community Filter Test type:channel role:contributor", limit=10
            )
            self.assertGreaterEqual(total, 1)
            self.assertTrue(any(int(r["group_id"]) == gid for r in rows))
            rows, total = bot.search_groups(
                "Community Filter Test type:group", limit=10
            )
            self.assertEqual(total, 0)
        finally:
            conn = bot._connect()
            conn.execute("DELETE FROM groups WHERE group_id=?", (gid,))
            conn.execute("DELETE FROM managed_links WHERE group_id=?", (gid,))
            conn.execute(
                "DELETE FROM managed_group_publications WHERE group_id=?", (gid,)
            )
            conn.commit()
            conn.close()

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

    def test_restart_reindex_skips_ignored_outgoing_and_search_messages(self):
        from unittest import mock

        conn = bot._connect()
        try:
            conn.execute(
                "INSERT INTO contacts (contact_id, ignored) VALUES (882058, 1)"
            )
            conn.executemany(
                "INSERT INTO messages (contact_id, sender, text) VALUES (?, ?, ?)",
                [
                    (882059, "reader", "/add allowed"),
                    (882059, "reader", "allowed"),
                    (882058, "ignored", "skip"),
                    (882059, "Bot", "skip"),
                    (882059, "reader", " /search skip"),
                ],
            )
            with (
                mock.patch.object(
                    bot, "extract_simplex_links", return_value=["link"]
                ) as extract,
                mock.patch.object(bot, "save_submitted_link", return_value=True),
            ):
                self.assertEqual(bot.reindex_dm_links(3), 2)
                self.assertEqual(
                    extract.call_args_list,
                    [mock.call("allowed"), mock.call("/add allowed")],
                )
        finally:
            conn.execute("DELETE FROM messages WHERE contact_id IN (882058,882059)")
            conn.execute("DELETE FROM contacts WHERE contact_id=882058")
            conn.close()

    def test_reconnect_cannot_recreate_user_from_stale_or_ambiguous_errors(self):
        import asyncio
        from unittest import mock

        missing = {
            "type": "chatCmdError",
            "chatError": {"type": "error", "errorType": {"type": "noActiveUser"}},
        }
        ambiguous = {"type": "chatCmdError", "message": "no address, no active user"}
        self.assertFalse(bot._is_explicit_no_user(ambiguous))
        self.assertFalse(bot._is_explicit_no_address(ambiguous))
        self.assertTrue(
            bot._is_explicit_no_address(
                {
                    "type": "chatCmdError",
                    "chatError": {
                        "type": "errorStore",
                        "storeError": {"type": "userContactLinkNotFound"},
                    },
                }
            )
        )
        for previous, replies in [(1, [missing] * 5), (None, [missing] + [None] * 4)]:
            with (
                mock.patch.dict(bot._BOT_REF),
                mock.patch.object(bot, "send_cmd", return_value="request") as send,
                mock.patch.object(bot.asyncio, "sleep"),
                mock.patch.object(
                    bot.CrawlerBot, "_wait_response", side_effect=replies
                ),
            ):
                frontend = bot.CrawlerBot()
                frontend.user_id = previous
                with self.assertRaisesRegex(RuntimeError, "active user"):
                    asyncio.run(frontend.initialize(None))
                self.assertEqual(send.await_args_list, [mock.call(None, "/user")] * 5)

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
