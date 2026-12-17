"""Localization catalog and preference tests (synthetic data, no network)."""

import os
import sqlite3
import tempfile
import unittest

import i18n


class I18nTests(unittest.TestCase):
    def test_catalogs_complete_and_placeholders_match(self):
        """All supported catalogs share en-US keys and placeholder sets."""
        self.assertEqual(i18n.validate_catalogs(), [])
        self.assertEqual(
            i18n.available_locales(), ("en-US", "es-ES", "ru-RU", "zh-Hans")
        )

    def test_fallback_and_interpolation(self):
        """Locale fallback, plural selection and safe interpolation behave safely."""
        self.assertEqual(i18n.normalize_locale("unknown"), "en-US")
        self.assertEqual(i18n.resolve_locale("es_ES"), "es-ES")
        self.assertEqual(i18n.resolve_locale("zh_CN"), "zh-Hans")
        self.assertIsNone(i18n.resolve_locale("unknown"))
        self.assertEqual(
            i18n.t("es-ES", "bot.language_set", locale="es-ES"),
            "✅ Idioma cambiado a es-ES.",
        )
        self.assertEqual(
            i18n.t("zh-Hans", "bot.contributions", count=3), "📊 你的总贡献：3 个链接"
        )
        # Unknown locale falls back to en-US.
        self.assertIn(
            "Language changed", i18n.t("pt-BR", "bot.language_set", locale="pt-BR")
        )
        # Missing interpolation variable does not raise.
        self.assertIn("{link}", i18n.t("en-US", "bot.requestlink", wrong="x"))

    def test_user_language_persists(self):
        """A contact's normalized language preference round-trips via SQLite."""
        with tempfile.TemporaryDirectory() as d:
            conn = sqlite3.connect(
                f"file:{os.path.join(d, 'test.db')}?mode=rwc", uri=True
            )
            conn.row_factory = sqlite3.Row
            conn.execute(
                "CREATE TABLE contacts (contact_id INTEGER PRIMARY KEY, language TEXT DEFAULT '')"
            )
            conn.commit()
            self.assertEqual(i18n.get_user_locale(conn, 42), "en-US")
            self.assertEqual(i18n.set_user_locale(conn, 42, "ru-RU"), "ru-RU")
            self.assertEqual(i18n.get_user_locale(conn, 42), "ru-RU")
            conn.close()


if __name__ == "__main__":
    unittest.main()
