"""Unit tests for shared link normalization helpers (synthetic inputs only)."""

import unittest

import link_utils as lu


class LinkUtilsTests(unittest.TestCase):
    def test_public_profile_redaction(self):
        for value in (
            "[join](simplex:/g#token)",
            "example.test/c#token",
            "https%3A%2F%2Fexample.test%2Fg%23token",
            "simplex:/invitation#token",
        ):
            self.assertEqual(lu.public_profile_text("主题 " + value), "主题 …")

    def test_short_community_links_trim_and_normalize(self):
        """Bot/web shared cleanup accepts /g# and /c# without altering valid links."""
        group_link = "https://smp.example/g#I30wHTKrkDaL8MF4c4cF0F8FL9qkss97SKirxP_53qM"
        channel_link = (
            "https://smp.example/c#I30wHTKrkDaL8MF4c4cF0F8FL9qkss97SKirxP_53qM"
        )
        self.assertEqual(lu.canonicalize_link_for_storage(group_link), group_link)
        self.assertEqual(lu.canonicalize_link_for_storage(channel_link), channel_link)
        self.assertTrue(lu.is_short_community_link(channel_link))
        glued = group_link + "?c=" + "A" * 43 + "trailing-prose"
        cleaned = lu.canonicalize_link_for_storage(group_link + "trailing-prose")
        self.assertEqual(cleaned, group_link)
        self.assertIn("A" * 43, lu.canonicalize_link_for_storage(glued))

    def test_canonicalize_rejects_unsafe_characters(self):
        """Control characters, quotes and shell metacharacters are rejected."""
        self.assertEqual(
            lu.canonicalize_link_for_storage("https://smp.example/g#abc\x00"), ""
        )
        self.assertEqual(
            lu.canonicalize_link_for_storage("https://smp.example/g#abc;rm"), ""
        )
        self.assertEqual(
            lu.canonicalize_link_for_storage("https://smp.example/g#abc'd"), ""
        )
        self.assertEqual(
            lu.canonicalize_link_for_storage("https://smp.example/g#abc\ndef"), ""
        )
        self.assertEqual(
            lu.canonicalize_link_for_storage("https://smp.example/g#abc\tdef"), ""
        )
        self.assertEqual(
            lu.canonicalize_link_for_storage("https://smp.example/g#abc\rdef"), ""
        )

    def test_group_link_id_extraction(self):
        """groupLinkId extraction works for encoded and raw JSON forms."""
        raw = "simplex:/contact#/?data=%7B%22groupLinkId%22%3A%22gid123%22%7D"
        self.assertEqual(lu.extract_group_link_id(raw), "gid123")
        self.assertEqual(lu.extract_group_link_id("https://smp.example/g#abc"), "")

    def test_clean_link_repeated_glue_suffixes(self):
        """Repeated Added/Crawlersimplex glue and protocol suffixes are trimmed."""
        link = "https://smp.example/g#abcAddedadded"
        self.assertEqual(lu.clean_link(link), "https://smp.example/g#abc")
        self.assertEqual(
            lu.canonicalize_link_for_storage(
                "https://smp.example/g#abcCrawlersimplexAdded"
            ),
            "https://smp.example/g#abc",
        )


if __name__ == "__main__":
    unittest.main()
