# Localization

Supported locales: `en-US` (default/source), `es-ES`, `ru-RU`, `zh-Hans`.
All catalogs are UTF-8 JSON files in `locales/`; no external translation
service is used and no user data is sent for translation.

## Bot

- `i18n.t(locale, key, **params)` loads catalogs, falls back to `en-US` and
  then the key/default, validates interpolation fields and supports plural
  keys (`key_one`/`key_other` with `count`).
- `/language` (with no argument it shows the current and available locales) and
  `/language en-US|es-ES|ru-RU|zh-Hans` persist `contacts.language`.
- Commands remain language-independent. Stored group names and descriptions
  are never automatically translated.
- Key responses (welcome, help, links, language, notifications, exports,
  leaderboard and errors) use catalog keys; add new user-facing strings to all
  four catalogs.
- Result formatting, `/help`, `/notify` syntax, `/groups` and `/channels`
  headers, community type labels (`bot.fmt_group_header`,
  `bot.fmt_channel_header`, `bot.fmt_community_header`), subscriber labels and
  explicit join roles (`bot.fmt_join_as`, `bot.join_role_*`) use all four
  catalogs.
- Locale aliases (including underscore forms such as `es_ES` and
  language-only aliases) resolve through `i18n.resolve_locale()` in
  `/language`; unknown values are rejected there. Web routes normalize with
  `i18n.normalize_locale()` and return the `en-US` catalog for an unknown
  locale, so unknown-input behavior differs by surface. Transient non-default
  catalog read failures fall back to `en-US` without permanently caching the
  fallback. A failure to load the default catalog raises an error.

## Web

- `web_ui.py` serves `/api/i18n/locales`, `/api/i18n/<locale>` and `/i18n.js`.
- `i18n.js` injects an accessible language selector, stores the operator choice
  in `localStorage`, applies `data-i18n`/`data-i18n-placeholder` and translates
  main navigation, tabs and placeholders; dynamic JavaScript can use
  `window.crawlerbotT`.
- Web community type/role/publication filters and managed-link consent labels
  use `web.*` keys, and dynamic JavaScript falls back via
  `window.crawlerbotT`.
- One HTML implementation per page; do not duplicate HTML files per language.

## Validation and adding keys

`i18n.validate_catalogs()` checks JSON validity, key parity, exact placeholder
multiplicities and format-string validity (without executing interpolation).
CI runs it and both bot and web startup call `i18n.validate_or_raise()` so
broken catalogs fail fast. Run the same check locally with:

```bash
python3 -c 'import i18n; errors = i18n.validate_catalogs(); assert not errors, errors'
```

To add a string:

1. Add the English key to `locales/en-US.json` first.
2. Add translations with identical placeholder names and counts to
   `es-ES.json`, `ru-RU.json` and `zh-Hans.json`.
3. Never put HTML or untrusted templating in catalog strings; keep dynamic
   content in interpolation parameters.
4. Run the catalog validation command and any affected tests.

Search normalization uses Unicode NFKD and bounded Python-side
substring/regex matching; it does not use PostgreSQL full-text dictionaries or
assume CJK segmentation. Date/number formatting should use locale-aware
client/API formatting when added; database timestamps remain UTC text for query
compatibility.

## Limitations

- Some legacy, less-common bot responses may still be English; new strings must
  be added to all four catalogs, and remaining hard-coded messages should be
  centralized over time.
- The maintenance mode notice prefix and SimpleX bot menu command labels
  registered via `/set bot commands` are currently English. Operator-supplied
  maintenance message files are displayed as configured and are not translated
  by the catalogs.
- Many diagnostic logs and dynamic JavaScript labels are hardcoded English;
  some web filters and managed-link controls use `web.*` keys through
  `window.crawlerbotT`, while other dynamic labels still need centralization.
- Some legacy less-common bot responses may remain English; static UI labels
  use `locales/*.json`, and new strings must be added to all four catalogs.
