"""Managed/discovered link persistence and community publication policy tests."""

import sqlite3
import unittest

import community_model as cm
import managed_links


def make_conn():
    """Create an in-memory schema covering the managed-link tables under test."""
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE groups (
            group_id INTEGER PRIMARY KEY,
            community_type TEXT DEFAULT 'unknown',
            member_role TEXT DEFAULT '',
            status TEXT DEFAULT 'joined',
            membership_status TEXT DEFAULT ''
        );
        CREATE TABLE managed_links (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            link_type TEXT NOT NULL,
            component TEXT NOT NULL,
            owner_id TEXT NOT NULL DEFAULT '',
            group_id INTEGER,
            link_id TEXT NOT NULL DEFAULT '',
            full_link TEXT NOT NULL DEFAULT '',
            short_link TEXT NOT NULL DEFAULT '',
            state TEXT NOT NULL DEFAULT 'active',
            publication_authorized INTEGER NOT NULL DEFAULT 0,
            accept_member_role TEXT DEFAULT '',
            community_type TEXT DEFAULT 'unknown',
            join_role TEXT DEFAULT 'unknown',
            provenance TEXT DEFAULT 'managed',
            is_managed INTEGER DEFAULT 1,
            verification_state TEXT DEFAULT 'unknown',
            availability_state TEXT DEFAULT 'unknown',
            contributor_publication_authorized INTEGER DEFAULT 0,
            public_evidence TEXT DEFAULT '',
            created_at TEXT DEFAULT (datetime('now')),
            last_checked_at TEXT,
            revoked_at TEXT,
            metadata TEXT DEFAULT '',
            UNIQUE(link_type, component, owner_id, link_id)
        );
        CREATE TABLE managed_link_actions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            component TEXT NOT NULL,
            action TEXT NOT NULL,
            group_id INTEGER,
            requested_at TEXT DEFAULT (datetime('now')),
            started_at TEXT,
            completed_at TEXT,
            status TEXT NOT NULL DEFAULT 'pending',
            attempts INTEGER NOT NULL DEFAULT 0,
            result TEXT DEFAULT '',
            last_error TEXT DEFAULT '',
            join_role TEXT DEFAULT '',
            contributor_publication_authorized INTEGER DEFAULT 0
        );
        CREATE TABLE managed_group_publications (
            component TEXT NOT NULL,
            group_id INTEGER NOT NULL,
            publication_authorized INTEGER NOT NULL DEFAULT 0,
            authorized_at TEXT,
            updated_at TEXT DEFAULT (datetime('now')),
            PRIMARY KEY(component, group_id)
        );
        """
    )
    return conn


class ManagedLinkTests(unittest.TestCase):
    def test_parse_address_and_group_link_shapes(self):
        """Nested official CLI payload variants normalize into link fields."""
        full, short = managed_links.parse_created_link_contact(
            {
                "connLinkContact": {
                    "connFullLink": "simplex:/contact#/?x=1",
                    "connShortLink": "simplex:/a#abc",
                }
            }
        )
        self.assertEqual(full, "simplex:/contact#/?x=1")
        self.assertEqual(short, "simplex:/a#abc")
        parsed = managed_links.parse_group_link(
            {
                "groupLink": {
                    "groupLinkId": "gid123",
                    "acceptMemberRole": "member",
                    "connLinkContact": {
                        "connFullLink": "simplex:/contact#/?grouplinkid=1",
                        "connShortLink": "https://smp.example/g#abc",
                    },
                }
            }
        )
        self.assertEqual(parsed["link_id"], "gid123")
        self.assertEqual(parsed["accept_member_role"], "member")

    def test_address_idempotent_and_revoked(self):
        """Recording the same address keeps one active row; revoke clears it."""
        conn = make_conn()
        first = managed_links.record_address(
            conn, "frontend", "simplex:/contact#/?a=1", "simplex:/a#1"
        )
        self.assertIsNotNone(first)
        again = managed_links.record_address(
            conn, "frontend", "simplex:/contact#/?a=1", "simplex:/a#1"
        )
        self.assertEqual(first["id"], again["id"])
        self.assertEqual(
            conn.execute(
                "SELECT COUNT(*) FROM managed_links WHERE link_type='address'"
            ).fetchone()[0],
            1,
        )
        # A different full address with an empty short link must replace the
        # active row instead of being treated as an empty-short match.
        changed = managed_links.record_address(
            conn, "frontend", "simplex:/contact#/?a=2", ""
        )
        self.assertNotEqual(changed["id"], first["id"])
        self.assertEqual(changed["full_link"], "simplex:/contact#/?a=2")
        self.assertEqual(
            conn.execute(
                "SELECT state FROM managed_links WHERE id=?", (first["id"],)
            ).fetchone()[0],
            "revoked",
        )
        self.assertEqual(managed_links.revoke_address(conn, "frontend"), 1)
        self.assertIsNone(managed_links.get_active_address(conn, "frontend"))

    def test_group_link_requires_permission_and_authorization(self):
        """Creation needs joined admin/owner role plus explicit operator consent."""
        conn = make_conn()
        conn.execute(
            "INSERT INTO groups (group_id, community_type, member_role, status) "
            "VALUES (10, 'group', 'member', 'joined')"
        )
        conn.execute(
            "INSERT INTO groups (group_id, community_type, member_role, status) "
            "VALUES (11, 'group', 'admin', 'joined')"
        )
        with self.assertRaises(PermissionError):
            managed_links.enqueue_action(conn, "scraper", "create_group_link", 10)
        with self.assertRaises(PermissionError):
            managed_links.enqueue_action(conn, "scraper", "create_group_link", 11)
        managed_links.set_group_publication_authorization(conn, "scraper", 11, True)
        action_id = managed_links.enqueue_action(
            conn, "scraper", "create_group_link", 11
        )
        self.assertGreater(action_id, 0)
        # Duplicate pending action is idempotent.
        self.assertEqual(
            managed_links.enqueue_action(conn, "scraper", "create_group_link", 11),
            action_id,
        )
        row = conn.execute(
            "SELECT join_role FROM managed_link_actions WHERE id=?", (action_id,)
        ).fetchone()
        self.assertEqual(row["join_role"], "member")
        parsed = {
            "full_link": "simplex:/contact#/?g=1",
            "short_link": "https://smp.example/g#x",
            "link_id": "gl1",
            "accept_member_role": "member",
        }
        link = managed_links.record_group_link(conn, "scraper", 11, parsed)
        self.assertTrue(link["publication_authorized"])
        self.assertEqual(link["join_role"], "member")
        self.assertTrue(managed_links.validate_search_authorized(conn, 11))
        # A different active link conflicts; it is never silently replaced.
        parsed2 = {
            "full_link": "simplex:/contact#/?g=2",
            "short_link": "https://smp.example/g#y",
            "link_id": "gl2",
            "accept_member_role": "member",
        }
        with self.assertRaises(managed_links.GroupLinkConflictError):
            managed_links.record_group_link(conn, "scraper", 11, parsed2)
        # Explicit rotation keeps the old link revoked for audit.
        managed_links.record_group_link(
            conn, "scraper", 11, parsed2, allow_replace=True
        )
        active = managed_links.list_managed_links(
            conn, component="scraper", include_revoked=True
        )
        states = {x["link_id"]: x["state"] for x in active}
        self.assertEqual(states["gl1"], "revoked")
        self.assertEqual(states["gl2"], "active")
        self.assertTrue(managed_links.validate_search_authorized(conn, 11))
        # Role mismatch is rejected instead of silently mislabeling the link.
        parsed3 = {
            "full_link": "simplex:/contact#/?g=3",
            "short_link": "https://smp.example/g#z",
            "link_id": "gl2",
            "accept_member_role": "observer",
        }
        with self.assertRaises(managed_links.GroupLinkRoleMismatchError):
            managed_links.record_group_link(
                conn, "scraper", 11, parsed3, expected_join_role="member"
            )
        managed_links.set_group_publication_authorization(conn, "scraper", 11, False)
        self.assertFalse(managed_links.validate_search_authorized(conn, 11))

    def test_channel_contributor_requires_explicit_extra_authorization(self):
        """Channel member maps to contributor; it is public only with both flags."""
        conn = make_conn()
        conn.execute(
            "INSERT INTO groups (group_id, community_type, member_role, status) "
            "VALUES (20, 'channel', 'admin', 'joined')"
        )
        managed_links.set_group_publication_authorization(conn, "scraper", 20, True)
        # Default channel role is observer, while contributor needs explicit role.
        self.assertEqual(managed_links.get_group_community_type(conn, 20), "channel")
        action_id = managed_links.enqueue_action(
            conn,
            "scraper",
            "create_group_link",
            20,
            join_role="contributor",
            contributor_publication_authorized=False,
        )
        self.assertGreater(action_id, 0)
        parsed = {
            "full_link": "simplex:/contact#/?g=chan1",
            "short_link": "https://smp.example/c#x",
            "link_id": "glc1",
            "accept_member_role": "member",
        }
        link = managed_links.record_group_link(
            conn,
            "scraper",
            20,
            parsed,
            community_type="channel",
            expected_join_role="contributor",
        )
        self.assertEqual(link["join_role"], "contributor")
        self.assertFalse(link["contributor_publication_authorized"])
        self.assertFalse(managed_links.validate_search_authorized(conn, 20))
        # Explicit per-link contributor consent makes it publishable.
        updated = managed_links.set_link_publication_authorization(
            conn,
            int(link["id"]),
            True,
            contributor_publication_authorized=True,
        )
        self.assertTrue(updated["contributor_publication_authorized"])
        self.assertTrue(managed_links.validate_search_authorized(conn, 20))
        # Observer links are allowed without the contributor flag.
        managed_links.set_link_publication_authorization(conn, int(link["id"]), False)
        obs = {
            "full_link": "simplex:/contact#/?g=chan2",
            "short_link": "https://smp.example/c#y",
            "link_id": "glc2",
            "accept_member_role": "observer",
        }
        managed_links.record_group_link(
            conn,
            "scraper",
            20,
            obs,
            community_type="channel",
            expected_join_role="observer",
            allow_replace=True,
        )
        self.assertTrue(managed_links.validate_search_authorized(conn, 20))
        # Discovered links are never auto-published and keep an unknown role.
        disc = managed_links.record_discovered_link(
            conn,
            "https://smp.example/c#abcdefghijklmnopqrstuvwxyz0123456789ABCDEFG",
            source="contact:1",
            evidence="submitted_link",
        )
        self.assertIsNotNone(disc)
        self.assertEqual(disc["provenance"], "discovered")
        self.assertFalse(disc["publication_authorized"])
        self.assertEqual(disc["join_role"], "unknown")
        # Type reconciliation clears publication consent for role changes.
        changed = managed_links.reconcile_group_community_type(
            conn, 20, cm.COMMUNITY_CHANNEL, cm.COMMUNITY_GROUP
        )
        self.assertEqual(changed, 2)
        self.assertFalse(managed_links.validate_search_authorized(conn, 20))

    def test_group_withdrawal_clears_contributor_consent(self):
        """Re-authorizing a group never resurrects withdrawn contributor consent."""
        conn = make_conn()
        conn.execute(
            "INSERT INTO groups (group_id, community_type, member_role, status) "
            "VALUES (30, 'channel', 'admin', 'joined')"
        )
        managed_links.set_group_publication_authorization(conn, "scraper", 30, True)
        link = managed_links.record_group_link(
            conn,
            "scraper",
            30,
            {
                "full_link": "simplex:/contact#/?g=chan30",
                "short_link": "https://smp.example/c#chan30",
                "link_id": "glchan30",
                "accept_member_role": "member",
            },
            community_type="channel",
            expected_join_role="contributor",
            contributor_publication_authorized=True,
        )
        self.assertTrue(link["contributor_publication_authorized"])
        self.assertTrue(managed_links.validate_search_authorized(conn, 30))
        managed_links.set_group_publication_authorization(conn, "scraper", 30, False)
        row = conn.execute(
            "SELECT publication_authorized, contributor_publication_authorized "
            "FROM managed_links WHERE id=?",
            (int(link["id"]),),
        ).fetchone()
        self.assertEqual(int(row["publication_authorized"]), 0)
        self.assertEqual(int(row["contributor_publication_authorized"]), 0)
        managed_links.set_group_publication_authorization(conn, "scraper", 30, True)
        self.assertFalse(managed_links.validate_search_authorized(conn, 30))
        managed_links.set_link_publication_authorization(
            conn, int(link["id"]), True, contributor_publication_authorized=True
        )
        self.assertTrue(managed_links.validate_search_authorized(conn, 30))

    def test_discovered_links_require_valid_format_and_stay_unpublished(self):
        """Invalid discovered links are dropped; group authorization never publishes them."""
        conn = make_conn()
        conn.execute(
            "INSERT INTO groups (group_id, community_type, member_role, status) "
            "VALUES (40, 'channel', 'admin', 'joined')"
        )
        self.assertIsNone(
            managed_links.record_discovered_link(conn, "not-a-simplex-link")
        )
        discovered = managed_links.record_discovered_link(
            conn,
            "https://smp.example/c#abcdefghijklmnopqrstuvwxyz0123456789ABCDEFG",
            group_id=40,
            source="contact:1",
        )
        self.assertIsNotNone(discovered)
        managed_links.set_group_publication_authorization(conn, "scraper", 40, True)
        row = conn.execute(
            "SELECT publication_authorized FROM managed_links WHERE id=?",
            (int(discovered["id"]),),
        ).fetchone()
        self.assertEqual(int(row["publication_authorized"]), 0)
        self.assertFalse(managed_links.validate_search_authorized(conn, 40))


if __name__ == "__main__":
    unittest.main()
