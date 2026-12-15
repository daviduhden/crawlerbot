"""Managed permanent link persistence tests using synthetic SQLite fixtures."""

import sqlite3
import unittest

import managed_links


def make_conn():
    """Create an in-memory schema covering the managed-link tables under test."""
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE groups (
            group_id INTEGER PRIMARY KEY,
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
            result TEXT DEFAULT '',
            last_error TEXT DEFAULT ''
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
        """Creation needs joined admin/owner role plus explicit operator consent.

        Also protects pending-action idempotency, authorization inheritance,
        rotation revoking the old active link, and search authorization being
        withdrawn when consent is cleared.
        """
        conn = make_conn()
        conn.execute(
            "INSERT INTO groups (group_id, member_role, status) VALUES (10, 'member', 'joined')"
        )
        conn.execute(
            "INSERT INTO groups (group_id, member_role, status) VALUES (11, 'admin', 'joined')"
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
        parsed = {
            "full_link": "simplex:/contact#/?g=1",
            "short_link": "https://smp.example/g#x",
            "link_id": "gl1",
        }
        link = managed_links.record_group_link(conn, "scraper", 11, parsed)
        self.assertTrue(link["publication_authorized"])
        # Rotation creates a new active link and revokes old.
        parsed2 = {
            "full_link": "simplex:/contact#/?g=2",
            "short_link": "https://smp.example/g#y",
            "link_id": "gl2",
        }
        managed_links.record_group_link(conn, "scraper", 11, parsed2)
        active = managed_links.list_managed_links(
            conn, component="scraper", include_revoked=True
        )
        states = {x["link_id"]: x["state"] for x in active}
        self.assertEqual(states["gl1"], "revoked")
        self.assertEqual(states["gl2"], "active")
        self.assertTrue(managed_links.validate_search_authorized(conn, 11))
        managed_links.set_group_publication_authorization(conn, "scraper", 11, False)
        self.assertFalse(managed_links.validate_search_authorized(conn, 11))


if __name__ == "__main__":
    unittest.main()
