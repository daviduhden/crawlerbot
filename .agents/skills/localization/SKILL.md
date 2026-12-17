---
name: localization
description: Maintain centralized en-US, es-ES, ru-RU and zh-Hans catalogs, bot language preference and web locale selector.
---
# Localization

## When to use
Adding/changing user-facing bot strings, web labels, errors, notifications or
placeholder interpolation.

## Procedure
1. Add the English key to `locales/en-US.json`; add matching keys and exact
   placeholder multiplicities to all other catalogs (CI validates format strings,
   and bot/web startup call `i18n.validate_or_raise()` to fail fast). Use
   `i18n.resolve_locale()` for user locale inputs including underscore aliases;
   transient non-default catalog read errors fall back to en-US without caching
   that fallback permanently.
2. Use `i18n.t(locale, key, **params)` in bot code; persist per-user locale in
   `contacts.language` via `/language`.
3. For web use `/api/i18n/<locale>` and `i18n.js`/`data-i18n` attributes; keep
   one HTML implementation per page. Dynamic JS labels use `window.crawlerbotT`
   with an English fallback; keep community type/role/publication filter and
   managed-link consent labels in all four catalogs with matching placeholders.
4. Preserve command names (`/help`, `/language`, etc.) in English; translate
   only displayed labels. Use safe interpolation and plural keys when needed.

## Relevant files
`i18n.py`, `locales/*.json`, bot command handlers/search/result formatting,
`i18n.js`, HTML pages (`index.html` community filters and managed-link forms),
`web_ui.py` locale routes, `docs/LOCALIZATION.md`.

## Mandatory requirements and common errors
Do not send private data to external translators, duplicate HTML per language,
break placeholders, or translate stored group names/descriptions automatically.
Chinese/Unicode must remain UTF-8.

## Checks and acceptance
`i18n.validate_catalogs()` in CI, future manual-CI tests for locale selection/fallback/
placeholders, UI locale selector persistence. Acceptance: all catalogs valid,
no missing keys, `/language` persists across restart.

## Limitations
PostgreSQL text-search dictionaries are language-aware only where available;
verify CJK/Unicode behavior in integration. See `docs/LOCALIZATION.md`.

## Maintenance & Continuous Learning

Before completing a change in this scope, re-read this skill, the root
`AGENTS.md` and any affected sibling skills. When catalogs, placeholder rules, locale selection or web language persistence change, update this skill and `docs/LOCALIZATION.md`; validate all four catalogs. Remove stale guidance and
avoid duplicating rules owned by another skill. Report the reviewed and updated
instruction files in the final **Agent & Skills Synchronization** summary.

Run `perl scripts/validate-agent-knowledge.pl --scope worktree` for local
changes or `--scope range --base <base-ref> --head HEAD` for committed ranges.
The structural validator and its contract tests are shared across repositories;
semantic relevance still requires review. See
`docs/agent-knowledge-validation.md`.
