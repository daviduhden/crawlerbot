"""Unit tests for search query parsing, tokenization and matching."""

from __future__ import annotations

import unittest

import community_search as cs


class CommunitySearchTests(unittest.TestCase):
    def test_flags_are_removed_only_outside_quotes(self):
        safe_q, exact, use_regex, sort, hide_dead = cs.parse_search_query(
            '"foo -regex" -name'
        )
        self.assertEqual(exact, "foo -regex")
        self.assertEqual(safe_q, "")
        self.assertFalse(use_regex)
        self.assertEqual(sort, "name")
        self.assertFalse(hide_dead)
        safe_q, exact, use_regex, sort, hide_dead = cs.parse_search_query(
            "linux -regex -hidedead -members"
        )
        self.assertEqual(safe_q, "linux")
        self.assertIsNone(exact)
        self.assertTrue(use_regex)
        self.assertEqual(sort, "members")
        self.assertTrue(hide_dead)

    def test_flag_removal_preserves_single_whitespace(self):
        safe_q, _exact, use_regex, _sort, _hide = cs.parse_search_query(
            "linux -regex arch"
        )
        self.assertEqual(safe_q, "linux arch")
        self.assertTrue(use_regex)
        self.assertTrue(
            cs.row_matches_search(
                {
                    "name": "linux arch",
                    "full_name": "",
                    "description": "",
                    "short_descr": "",
                },
                safe_q,
                None,
                False,
            )
        )
        safe_q, _exact, _use_regex, _sort, hide = cs.parse_search_query(
            "linux -hidedead arch"
        )
        self.assertEqual(safe_q, "linux arch")
        self.assertTrue(hide)

    def test_dangling_boolean_operators_do_not_match(self):
        row = {
            "name": "foo bar",
            "full_name": "",
            "description": "",
            "short_descr": "",
        }
        for query in ("NOT", "foo NOT", "NOT AND foo", "AND foo", "(foo"):
            self.assertFalse(cs.row_matches_search(row, query, None, False), query)

    def test_boolean_depth_boundary(self):
        for depth in (32, 33):
            query = "(" * depth + "foo" + ")" * depth
            self.assertEqual(cs.eval_boolean_search(query, "foo"), depth == 32)
        self.assertFalse(cs.eval_boolean_search("(" * 33, "foo"))

    def test_regex_parentheses_are_pattern_not_boolean_grouping(self):
        foo_baz = {
            "name": "foo baz",
            "full_name": "",
            "description": "",
            "short_descr": "",
        }
        literal = {
            "name": "foobar",
            "full_name": "",
            "description": "",
            "short_descr": "",
        }
        self.assertFalse(cs.row_matches_search(foo_baz, "foo(bar|baz)", None, True))
        self.assertTrue(cs.row_matches_search(literal, "foo(bar|baz)", None, True))

    def test_invalid_regex_invalidates_boolean_expression(self):
        for query in ("NOT [", "foo OR [", 'NOT "(a+)+"', 'foo OR "a{1000}"'):
            self.assertFalse(
                cs.row_matches_search({"name": "foo"}, query, None, True), query
            )
        self.assertTrue(
            cs.row_matches_search({"name": "foo"}, "foo AND NOT bar", None, True)
        )

    def test_regex_preserves_precomposed_unicode(self):
        row = {
            "name": "Café community",
            "full_name": "",
            "description": "",
            "short_descr": "",
        }
        self.assertTrue(cs.row_matches_search(row, "Café", None, True))

    def test_quoted_phrases_combine_with_adjacent_terms(self):
        row = {
            "name": "linux arch guide",
            "full_name": "",
            "description": "",
            "short_descr": "",
        }
        safe_q, exact, use_regex, _sort, _hide = cs.parse_search_query(
            '"linux arch" guide'
        )
        self.assertIsNone(exact)
        self.assertIn('"linux arch"', safe_q)
        self.assertTrue(cs.row_matches_search(row, safe_q, exact, use_regex))
        self.assertFalse(
            cs.row_matches_search(
                {**row, "name": "linux only guide"},
                safe_q,
                exact,
                use_regex,
            )
        )
        self.assertFalse(
            cs.row_matches_search(
                {**row, "name": "linux arch only"},
                safe_q,
                exact,
                use_regex,
            )
        )
        # Entirely quoted queries retain the exact-phrase fast path.
        safe_q, exact, use_regex, _sort, _hide = cs.parse_search_query('"linux arch"')
        self.assertEqual(safe_q, "")
        self.assertEqual(exact, "linux arch")
        self.assertTrue(cs.row_matches_search(row, safe_q, exact, use_regex))

    def test_quoted_terms_are_atomic_in_tokenizer(self):
        tokens = cs.boolean_tokenize('foo "bar baz" qux')
        self.assertEqual(
            tokens,
            [("TERM", "foo"), ("TERM", "bar baz"), ("TERM", "qux")],
        )

    def test_deep_parentheses_terminate_safely(self):
        query = "(" * 40 + "linux" + ")" * 40
        self.assertFalse(cs.eval_boolean_search(query, "linux arch"))
        self.assertFalse(
            cs.row_matches_search(
                {
                    "name": "linux",
                    "full_name": "",
                    "description": "",
                    "short_descr": "",
                },
                query,
                None,
                False,
            )
        )

    def test_tabs_act_as_boolean_separators(self):
        row = {
            "name": "linux arch",
            "full_name": "",
            "description": "",
            "short_descr": "",
        }
        self.assertTrue(cs.row_matches_search(row, "linux\tAND\tarch", None, False))
        self.assertFalse(cs.row_matches_search(row, "linux\tAND\tbsd", None, False))

    def test_unicode_normalization_in_substring_and_regex(self):
        row = {
            "name": "𝕸𝖆𝖌𝖎𝖈 group",
            "full_name": "",
            "description": "",
            "short_descr": "",
        }
        self.assertTrue(cs.row_matches_search(row, "magic", None, False))
        self.assertTrue(cs.row_matches_search(row, "magic", None, True))


if __name__ == "__main__":
    unittest.main()
