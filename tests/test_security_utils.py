"""Tests for regex safety, escaping and config validation."""

import unittest

import security_utils as su
from config import ConfigError, load_security_config, validate_ws_url


class SecurityUtilsTests(unittest.TestCase):
    def test_catastrophic_regex_rejected(self):
        """Nested quantifiers/alternation/backrefs are denied by safe search."""
        for pat in [r"(a+)+$", r"(a|aa)+$", r"(.*)*$", r"(?:x+)+y", r"(a)\1"]:
            with self.assertRaises(su.UnsafeRegexError, msg=pat):
                su.compile_safe_regex(pat)
            self.assertFalse(su.safe_regex_search(pat, "a" * 2000 + "!"), pat)

    def test_regex_repeat_limits(self):
        for pattern in (
            "a{1000}",
            "a{1,1000}",
            "a{,1000}",
            "a{999999999999}",
            "(a{,3})+",
        ):
            with self.assertRaises(su.UnsafeRegexError, msg=pattern):
                su.compile_safe_regex(pattern)
            self.assertFalse(su.safe_regex_search(pattern, "a"), pattern)
        self.assertTrue(su.safe_regex_search("^a{,3}$", "aaa"))
        self.assertTrue(su.safe_regex_search("a{invalid}", "a{invalid}"))

    def test_overlapping_repeats_use_linear_engine(self):
        pattern = ".*" * 8 + "Z"
        self.assertFalse(su.safe_regex_search(pattern, "a" * 4096))
        self.assertTrue(su.safe_regex_search(pattern, "a" * 4096 + "z"))
        self.assertTrue(su.safe_regex_search(r"^a{,}$", "aaa"))
        self.assertTrue(su.safe_regex_search(r"^a\{,3}$", "a{,3}"))

    def test_simple_regex_allowed(self):
        """Checks a simple alternation pattern under the default regex flags."""
        self.assertTrue(su.safe_regex_search(r"lin(u|i)x", "GNU Linux"))
        self.assertFalse(su.safe_regex_search(r"lin(u|i)x", "BSD"))

    def test_invalid_regex_is_false(self):
        """Malformed regexes fail closed as False instead of raising."""
        self.assertFalse(su.safe_regex_search(r"(", "anything"))

    def test_escapes(self):
        """LIKE and GLOB helpers escape all metacharacters literally."""
        self.assertEqual(su.escape_sql_like("a%b_c\\d"), r"a\%b\_c\\d")
        self.assertEqual(su.escape_glob("a*b?[c]"), "a[*]b[?][[]c]")

    def test_safe_compare(self):
        """Token comparison accepts exact matches and rejects near matches."""
        self.assertTrue(su.safe_compare("secret", "secret"))
        self.assertFalse(su.safe_compare("secret", "secreu"))

    def test_clamp(self):
        """Values clamp to upper bound; invalid conversions use default."""
        self.assertEqual(su.clamp("9999", 1, 500, 100), 500)
        self.assertEqual(su.clamp("bad", 1, 500, 100), 100)


class ConfigTests(unittest.TestCase):
    """Fail-closed startup configuration validation."""

    def test_ws_url_must_be_local(self):
        """Only loopback ws:// CLI URLs are accepted (never remote/wss)."""
        self.assertEqual(validate_ws_url("ws://127.0.0.1:5225"), "ws://127.0.0.1:5225")
        with self.assertRaises(ConfigError):
            validate_ws_url("ws://evil.example:5225")
        with self.assertRaises(ConfigError):
            validate_ws_url("wss://127.0.0.1:5225")

    def test_osint_opt_in_default(self):
        """OSINT/member index default off; MEMBER_INDEX_ENABLED is gated by OSINT."""
        cfg = load_security_config({"CRAWLER_DB_BACKEND": "sqlite"})
        self.assertFalse(cfg.osint_enabled)
        self.assertFalse(cfg.member_index_enabled)
        cfg2 = load_security_config(
            {"CRAWLER_DB_BACKEND": "sqlite", "OSINT_ENABLED": "1"}
        )
        self.assertTrue(cfg2.osint_enabled)
        self.assertTrue(cfg2.member_index_enabled)
        cfg3 = load_security_config(
            {
                "CRAWLER_DB_BACKEND": "sqlite",
                "OSINT_ENABLED": "1",
                "MEMBER_INDEX_ENABLED": "0",
            }
        )
        self.assertFalse(cfg3.member_index_enabled)

    def test_sqlite_default_and_postgres_requires_dsn(self):
        """SQLite is the default; optional PostgreSQL requires an explicit DSN."""
        cfg = load_security_config({})
        self.assertEqual(cfg.db_backend, "sqlite")
        with self.assertRaises(ConfigError):
            load_security_config({"CRAWLER_DB_BACKEND": "postgres"})
        pg_cfg = load_security_config(
            {
                "CRAWLER_DB_BACKEND": "postgres",
                "CRAWLER_DATABASE_URL": "postgresql://crawlerbot@db/crawlerbot",
            }
        )
        self.assertEqual(pg_cfg.db_backend, "postgres")

    def test_invalid_config_rejected(self):
        """Unknown roles, out-of-range limits and bad booleans raise ConfigError."""
        with self.assertRaises(ConfigError):
            load_security_config({"CRAWLER_DB_BACKEND": "sqlite", "BOT_ROLE": "admin"})
        with self.assertRaises(ConfigError):
            load_security_config(
                {"CRAWLER_DB_BACKEND": "sqlite", "JOIN_MAX_ATTEMPTS": "0"}
            )
        with self.assertRaises(ConfigError):
            load_security_config(
                {"CRAWLER_DB_BACKEND": "sqlite", "RATE_LIMITS_ENABLED": "maybe"}
            )
        with self.assertRaises(ConfigError):
            load_security_config(
                {"CRAWLER_DB_BACKEND": "sqlite", "SEND_MESSAGE_MIN_INTERVAL": "nan"}
            )
        with self.assertRaises(ConfigError):
            load_security_config(
                {"CRAWLER_DB_BACKEND": "sqlite", "SEND_MESSAGE_MIN_INTERVAL": "inf"}
            )
        # An empty boolean env falls back to the secure default instead of
        # silently disabling the control; empty numeric values also fall back.
        cfg_empty = load_security_config(
            {
                "CRAWLER_DB_BACKEND": "sqlite",
                "RATE_LIMITS_ENABLED": "",
                "JOIN_MAX_ATTEMPTS": "",
                "SEND_MESSAGE_MIN_INTERVAL": "",
            }
        )
        self.assertTrue(cfg_empty.rate_limits_enabled)
        self.assertEqual(cfg_empty.join_max_attempts, 5)
        self.assertEqual(cfg_empty.send_message_min_interval, 0.85)


if __name__ == "__main__":
    unittest.main()
