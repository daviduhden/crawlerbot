"""Pure unit tests for the shared communities/roles/publication model."""

import unittest

import community_model as cm


class CommunityModelTests(unittest.TestCase):
    def test_cli_community_type_detection(self):
        """GroupInfo type detection is conservative and never guesses."""
        channel = {
            "useRelays": True,
            "groupProfile": {
                "publicGroup": {"groupType": "channel"},
            },
        }
        group_p2p = {"useRelays": False, "groupProfile": {}}
        group_public = {
            "useRelays": True,
            "groupProfile": {"publicGroup": {"groupType": "group"}},
        }
        self.assertEqual(
            cm.community_type_from_cli(channel), (cm.COMMUNITY_CHANNEL, True)
        )
        self.assertEqual(
            cm.community_type_from_cli(group_p2p), (cm.COMMUNITY_GROUP, True)
        )
        self.assertEqual(
            cm.community_type_from_cli(group_public), (cm.COMMUNITY_GROUP, True)
        )
        for raw in (
            None,
            {},
            {"useRelays": True, "groupProfile": {}},
            {
                "useRelays": True,
                "groupProfile": {"publicGroup": {"groupType": "future-type"}},
            },
            {
                "useRelays": False,
                "groupProfile": {"publicGroup": {"groupType": "channel"}},
            },
        ):
            ctype, _verified = cm.community_type_from_cli(raw)
            self.assertEqual(ctype, cm.COMMUNITY_UNKNOWN, raw)

    def test_role_matrix_and_cli_mapping(self):
        """Allowed join roles and CLI role mapping match the policy matrix."""
        self.assertEqual(cm.allowed_join_roles("group"), ("member", "observer"))
        self.assertEqual(cm.allowed_join_roles("channel"), ("observer", "contributor"))
        self.assertEqual(cm.allowed_join_roles("unknown"), ())
        self.assertEqual(cm.default_join_role("group"), "member")
        self.assertEqual(cm.default_join_role("channel"), "observer")
        self.assertEqual(cm.default_join_role("unknown"), "unknown")
        self.assertEqual(cm.cli_role_for_join_role("group", "member"), "member")
        self.assertEqual(cm.cli_role_for_join_role("group", "observer"), "observer")
        self.assertIsNone(cm.cli_role_for_join_role("group", "contributor"))
        self.assertEqual(cm.cli_role_for_join_role("channel", "observer"), "observer")
        self.assertEqual(cm.cli_role_for_join_role("channel", "contributor"), "member")
        self.assertIsNone(cm.cli_role_for_join_role("channel", "member"))
        self.assertEqual(cm.join_role_from_cli_role("channel", "member"), "contributor")
        self.assertEqual(cm.join_role_from_cli_role("group", "observer"), "observer")
        self.assertEqual(cm.join_role_from_cli_role("unknown", "member"), "unknown")
        # Raw CLI role names and roles from another community type are never
        # silently promoted by normalize_join_role.
        self.assertEqual(cm.normalize_join_role("member", "channel"), "unknown")
        self.assertEqual(cm.normalize_join_role("contributor", "group"), "unknown")
        self.assertEqual(
            cm.normalize_join_role("contributor", "channel"), "contributor"
        )

    def test_publication_policy_matrix(self):
        """Publication policy enforces roles, type, verification and consent."""
        self.assertTrue(
            cm.publication_allowed("group", "member", publication_authorized=True)
        )
        self.assertTrue(
            cm.publication_allowed("group", "observer", publication_authorized=True)
        )
        self.assertFalse(
            cm.publication_allowed("group", "contributor", publication_authorized=True)
        )
        self.assertTrue(
            cm.publication_allowed("channel", "observer", publication_authorized=True)
        )
        self.assertFalse(
            cm.publication_allowed(
                "channel",
                "contributor",
                publication_authorized=True,
                contributor_publication_authorized=False,
            )
        )
        self.assertTrue(
            cm.publication_allowed(
                "channel",
                "contributor",
                publication_authorized=True,
                contributor_publication_authorized=True,
            )
        )
        self.assertFalse(
            cm.publication_allowed(
                "channel",
                "contributor",
                publication_authorized=False,
                contributor_publication_authorized=True,
            )
        )
        self.assertFalse(
            cm.publication_allowed("unknown", "member", publication_authorized=True)
        )
        self.assertFalse(
            cm.publication_allowed(
                "channel",
                "observer",
                publication_authorized=True,
                verified=False,
            )
        )

    def test_search_filter_extraction_preserves_boolean_groups(self):
        """type:/role: filters are removed without breaking grouped queries."""
        f = cm.extract_search_filters("(monero OR bitcoin) AND type:channel")
        self.assertFalse(f.invalid)
        self.assertEqual(f.clean_query, "( monero OR bitcoin )")
        self.assertEqual(f.types, frozenset({"channel"}))
        f2 = cm.extract_search_filters(
            'linux AND role:observer AND type:group AND "exact phrase"'
        )
        self.assertFalse(f2.invalid)
        self.assertIn("linux", f2.clean_query)
        self.assertIn('"exact phrase"', f2.clean_query)
        self.assertNotIn("role:", f2.clean_query)
        self.assertEqual(f2.types, frozenset({"group"}))
        self.assertEqual(f2.roles, frozenset({"observer"}))
        f3 = cm.extract_search_filters("foo AND type:channel AND bar")
        self.assertEqual(f3.clean_query, "foo AND bar")
        f4 = cm.extract_search_filters('"type:channel" plain')
        self.assertEqual(f4.clean_query, '"type:channel" plain')
        self.assertFalse(f4.types)
        bad = cm.extract_search_filters("foo type:nonsense")
        self.assertTrue(bad.invalid)

    def test_row_filters_require_public_roles(self):
        """Type/role filters evaluate stored type and authorized public roles."""
        f = cm.SearchFilters(
            clean_query="",
            types=frozenset({"channel"}),
            roles=frozenset({"contributor"}),
        )
        self.assertTrue(
            cm.row_matches_filters(
                {"community_type": "channel"},
                f,
                public_join_roles={"contributor"},
            )
        )
        self.assertFalse(
            cm.row_matches_filters(
                {"community_type": "channel"},
                f,
                public_join_roles=set(),
            )
        )
        self.assertFalse(
            cm.row_matches_filters(
                {"community_type": "group"},
                f,
                public_join_roles={"contributor"},
            )
        )


if __name__ == "__main__":
    unittest.main()
