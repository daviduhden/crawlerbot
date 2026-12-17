# Localization

Supported locales: `en-US` (default/source), `es-ES`, `ru-RU`, `zh-Hans`.
All files are UTF-8 JSON catalogs in `locales/`; no external translation
service is used and no user data is sent for translation.

## Bot

- `i18n.t(locale, key, **params)` loads catalogs, falls back to en-US then
  the key/default, validates interpolation fields and supports plural keys
  (`key_one`/`key_other` with `count`).
- `/language` (no argument shows current/available) and
  `/language en-US|es-ES|ru-RU|zh-Hans` persist `contacts.language`.
- Commands remain language-independent. Stored group names/descriptions are
  never automatically translated.
- Key responses (welcome, help, links, language, notifications, exports,
  leaderboard, errors) use catalog keys; add new user-facing strings to all
  catalogs.

## Web

- `web_ui.py` serves `/api/i18n/locales`, `/api/i18n/<locale>` and `/i18n.js`.
- `i18n.js` injects an accessible language selector, stores operator choice in
  `localStorage`, applies `data-i18n`/`data-i18n-placeholder` and translates
  main navigation/tabs/placeholders; dynamic JS can use `window.crawlerbotT`.
- One HTML implementation per page; no per-language HTML duplicates.

## Validation and adding keys

`i18n.validate_catalogs()` checks JSON validity, key parity, exact placeholder
multiplicities and format-string validity (without executing interpolation);
CI runs it and both bot/web startup call `i18n.validate_or_raise()` so broken
catalogs fail fast. Locale aliases (including underscore forms such as
`es_ES`) resolve through `i18n.resolve_locale()` consistently in `/language`
and web routes; transient non-default catalog read failures fall back to en-US
without permanently caching the fallback. Add the English key first, then translations with identical
placeholder names and counts; never put HTML/untrusted templating in catalog
strings. Bot command, search/browse, notification, OSINT and result-formatting
responses use the per-contact locale; errors, logs and the WebUI's own
dynamic labels remain English (static UI labels use `locales/*.json`).
Result formatting, `/help`, `/notify` syntax, `/groups` and `/channels`
headers, community type labels (`bot.fmt_group_header`,
`bot.fmt_channel_header`, `bot.fmt_community_header`), subscriber labels and
explicit join roles (`bot.fmt_join_as`, `bot.join_role_*`) use all four
catalogs. Web community type/role/publication filters and managed-link consent
labels use `web.*` keys and dynamic JS falls back via `window.crawlerbotT`.
Search normalization uses Unicode NFKD and bounded substring/regex matching;
CJK segmentation is not assumed from PostgreSQL dictionaries. Date/number
formatting should use locale-aware client/API formatting when added; database
timestamps remain UTC text for query compatibility.

Limitations: some legacy less-common bot responses may still be English; new
strings must be added to all four catalogs and ideally centralize remaining
hard-coded messages over time.
