---
name: maintain-localization
description: Maintain centralized en-US, es-ES, ru-RU and zh-Hans catalogs, bot language preference and web locale selector.
---
# Localization maintenance

## When to use
Adding or changing user-facing bot strings, web labels, errors,
notifications, help text, filter/consent labels or placeholder interpolation.

## Procedure
1. Add the English key to `locales/en-US.json`; add matching keys and exact
   placeholder multiplicities to all other catalogs. Startup calls
   `i18n.validate_or_raise()` to fail fast and CI runs
   `i18n.validate_catalogs()`; keep Chinese/Unicode files UTF-8. Use
   `i18n.t(locale, key, **params)` in bot code with safe interpolation and
   plural keys where needed.
2. Bot language preference: resolve user locale inputs, including underscore
   aliases, with `i18n.resolve_locale()`; persist per-user locale in
   `contacts.language` via `/language`. Keep command names (`/help`,
   `/language`, `/groups`, etc.) and `/language` aliases
   language-independent; never store translated command names. Transient
   non-default catalog read errors fall back to en-US without caching that
   fallback permanently. Known inconsistency: `/language <unknown>` rejects
   with usage, while web `/api/i18n/<unknown>` normalizes to en-US; document
   or align deliberately.
3. Web localization: serve catalogs through `/api/i18n/<locale>`, use
   `i18n.js` with `data-i18n`/`data-i18n-placeholder` attributes, persist the
   chosen locale in `localStorage` (guarded for private modes), and resolve
   initial locale from saved choice, browser language, then default. Use
   `t()`/`window.crawlerbotT` with an English caller fallback; keep one HTML
   implementation per page and never duplicate HTML per language.
4. Keep community type/role/publication filter labels and managed-link consent
   labels in all four catalogs with matching placeholders. Preserve known
   legacy English labels/keys and command names for compatibility; do not
   silently rename keys, auto-translate stored group names/descriptions, or
   leave user-facing strings only in English. Do not send private data to
   external translation services or add external translation scripts/CDNs.

## Relevant files and canonical docs
`i18n.py`, `locales/en-US.json`, `locales/es-ES.json`, `locales/ru-RU.json`,
`locales/zh-Hans.json`, `i18n.js`, `index.html`, `queue.html`, `graph.html`,
bot command/search/result formatting, `web_ui.py` locale routes,
`tests/test_i18n.py`.

Read [localization guide](../../../docs/development/localization.md).

## Mandatory requirements and common errors
Do not break placeholder multiplicities/format strings, translate stored group
names/descriptions automatically, duplicate HTML per language, store
translated command names or use external translation services. Preserve
command syntax and language-independent keys, keep legacy labels compatible,
and validate all four catalogs before proposing changes. Do not run tests
locally.

## Checks and acceptance
Static checks per [validation](../../guidelines/validation.md):
`python3 -c 'import i18n; errors = i18n.validate_catalogs(); assert not errors, errors'`,
`python3 -m py_compile i18n.py web_ui.py bot.py`,
`ruff check --no-cache .` and `ruff format --no-cache --check .`. Manual CI
jobs `quality`, `unit-tests` and `containers` validate catalog startup, locale
selection/fallback, `/language` persistence and web selector behavior.
Acceptance: matching keys/placeholders in all four catalogs, no missing
strings, locale persists across restart and web reload.

## Limitations
Search normalization uses Unicode NFKD and bounded Python substring/regex
matching without diacritic folding, CJK segmentation or PostgreSQL full-text
dictionaries; verify new normalization behavior in CI. Static validation
checks keys/placeholders, not translation quality or browser rendering. Some
legacy bot responses, maintenance notice/menu labels and dynamic dashboard
labels remain hardcoded English. Check `/search` usage, `/fastview` gating,
`/all -popular` and the 42-hour activity window across all catalogs. Help
still omits some report and notification options.

## Maintenance & Continuous Learning
When catalogs, placeholder rules, locale selection, command aliases or web
language persistence change, update this skill and
[localization.md](../../../docs/development/localization.md), and keep the
locale validation command in sync. Re-read [AGENTS.md](../../../AGENTS.md) and
[maintain-search](../maintain-search/SKILL.md)/
[maintain-crawler](../maintain-crawler/SKILL.md) when user-facing flow changes.
Run `perl scripts/validate-agent-knowledge.pl --scope worktree`, follow
[knowledge maintenance](../../guidelines/knowledge-maintenance.md), and report
the **Agent & Skills Synchronization** result.
