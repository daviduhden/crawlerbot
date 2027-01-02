"""Static/unit tests for simplex_link_parser (synthetic inputs only)."""

import unittest

import simplex_link_parser as p


class LinkParserTests(unittest.TestCase):
    def test_short_group_link_preserved(self):
        """A valid /g# link embedded in prose is extracted unchanged."""
        link = "https://smp4.simplex.im/g#72X2DR7TekQ4RP-5sUaH_wdRkBBR0NHbcCHS408Jpi8"
        self.assertEqual(p.extract_simplex_links("see " + link + " here"), [link])

    def test_spaced_link_query_keeps_hyphens_and_stops_at_punctuation(self):
        """The second pass must treat the hyphen as a literal."""
        link = "https://smp.example/g#" + "A" * 43 + "?h=test-host"
        spaced = link.replace("https://", "https ://")
        self.assertEqual(p.extract_simplex_links(spaced + ",next"), [link])

    def test_personal_contact_link_ignored(self):
        """/a# personal contact links are never treated as joinable groups."""
        link = "https://203.0.113.7/a#tAKEesrXArisTK3ZrLzscwahWa_lhZ0Vus3k8dUUd_4"
        self.assertEqual(p.extract_simplex_links(link), [])

    def test_channel_link_accepted(self):
        """/c# channel links are extracted and accepted as community links."""
        link = "https://smp4.simplex.im/c#abcdefghijklmnopqrstuvwxyz0123456789ABCDEFG"
        self.assertEqual(p.extract_simplex_links(link), [link])
        self.assertEqual(p.validate_group_link(link), link)
        self.assertEqual(p.classify_link_kind(link), "channel")

    def test_glued_prose_trimmed(self):
        """Trailing prose glued to a key/query is trimmed from recovered links."""
        raw = (
            "https://smp2.taurix.net/g#I30wHTKrkDaL8MF4c4cF0F8FL9qkss97SKirxP_53qM"
            "?c=JBPzhoYceX_5Whpk5udGO8arTdXNDF2vi0SD0yQQWfI'tknowwhere"
        )
        links = p.extract_simplex_links(raw)
        self.assertEqual(len(links), 1)
        self.assertTrue(
            links[0].startswith(
                "https://smp2.taurix.net/g#I30wHTKrkDaL8MF4c4cF0F8FL9qkss97SKirxP_53qM"
            )
        )
        self.assertNotIn("knowwhere", links[0])

    def test_contact_link_without_grouplinkid_ignored(self):
        """Full contact invitations require groupLinkId to count as group links."""
        raw = "simplex:/contact#/?v=2-7&smp=smp%3A%2F%2Fabc%40smp.example%2F"
        self.assertEqual(p.extract_simplex_links(raw), [])

    def test_contact_link_with_grouplinkid_accepted(self):
        """A full contact link carrying groupLinkId is accepted as a group link."""
        raw = (
            "simplex:/contact#/?v=2-7&smp=smp%3A%2F%2Fabc%40smp.example%2F"
            "&data=%7B%22groupLinkId%22%3A%22gid123%22%7D"
        )
        links = p.extract_simplex_links(raw)
        self.assertEqual(len(links), 1)
        self.assertIn("groupLinkId", links[0].replace("%22", '"'))

    def test_control_chars_rejected(self):
        """Control characters must not produce accepted/extracted group links."""
        self.assertEqual(
            p.extract_simplex_links("https://smp.example/g#abc\x00def"), []
        )
        self.assertEqual(p.validate_group_link("https://smp.example/g#abc\ndef"), "")

    def test_oversized_link_rejected(self):
        """The per-link length cap rejects overlong candidate links."""
        huge = "https://smp.example/g#" + "A" * (p.MAX_LINK_LEN + 10)
        self.assertEqual(p.validate_group_link(huge), "")

    def test_validate_group_link_accepts_valid_group(self):
        """The final validation gate accepts a canonical Base64URL group link."""
        valid = "https://smp.example/g#I30wHTKrkDaL8MF4c4cF0F8FL9qkss97SKirxP_53qM"
        self.assertTrue(p.validate_group_link(valid))

    def test_classification(self):
        """Link-kind heuristics distinguish channel, contact and group URLs."""
        self.assertEqual(p.classify_link_kind("https://smp.example/c#abc"), "channel")
        self.assertEqual(p.classify_link_kind("https://smp.example/a#abc"), "contact")
        self.assertEqual(p.classify_link_kind("https://smp.example/g#abc"), "group")

    def test_many_links_bounded(self):
        """Extraction caps the number of links returned per message."""
        text = " ".join(f"https://smp.example/g#A{i:042d}" for i in range(200))
        self.assertLessEqual(
            len(p.extract_simplex_links(text)), p.MAX_LINKS_PER_MESSAGE
        )


if __name__ == "__main__":
    unittest.main()
