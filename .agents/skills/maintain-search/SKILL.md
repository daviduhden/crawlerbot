---
name: maintain-search
description: Maintain search grammar, flags, type/role filters, public-link policy and SQLite/PostgreSQL parity across bot and web.
---
# Search maintenance

## When to use
Editing `community_search.py`, `link_utils.py`, search commands or `/api`
search routes, filter labels/help, boolean parsing, ranking/notification/export
queries, or SQLite/PostgreSQL search parity.

## Procedure
1. Keep pure query parsing and boolean matching in `community_search.py` and
   shared link normalization in `link_utils.py`. Bot search uses these
   helpers; the web dashboard's admin `/api/groups` query currently has a
   separate match path and searches extra link/error fields, so keep parity
   deliberate rather than assuming identical behavior. Trim pasted link
   suffixes with a decreasing index and fixed-size comparisons. Strip mixed
   markers before truncating prose, preserving complete fixed-length values.
   Keep query separators unless a glued protocol fragment is confirmed. Cover these
   boundaries for both short link types in `tests/test_link_utils.py`.
2. Preserve the supported boolean grammar: uppercase AND/OR/NOT,
   quotes/phrases, parentheses and grouping combined with
   `type:group|channel|unknown` and `role:member|observer|contributor|unknown`
   filters. Keep parsing bounded: enforce `MAX_QUERY_LEN` (200), token/depth
   limits, RE2-only regex through `_analyze_regex`/`compile_safe_regex`, and
   `MAX_GROUP_SCAN_ROWS`. Malformed boolean expressions and invalid filters
   currently fail closed as no matches rather than translated error messages;
   never allow catastrophic backtracking.
3. Enforce the public-link policy everywhere: only verified, active managed
   links with `publication_authorized` are searchable; channel contributor
   links also require `contributor_publication_authorized`. Discovered,
   unknown-role, unpublished, private and revoked links stay private.
   Use `public_profile_text` for public profile matching and rendering,
   including notifications, compact lists and both JSON exports.
   Banned, `dont_join`, hidden, deleted and duplicate groups are excluded from
   public search/browse, `/searchlink`, notifications and exports; admin
   filters may inspect them only explicitly. `/groups`, `/channels`,
   `/new groups|channels` and `/hot groups|channels` expose the same policy.
4. Be honest about normalization and matching: `NFKD` normalization plus
   lowercasing handles fancy Unicode and case, but does not strip diacritics
   or fold all Unicode case variants, and substring matching is not
   language-aware full-text or stemming; CJK/Unicode segmentation differs from
   word-based expectations. Do not overstate capabilities in help, menus or
   docs. Keep SQLite and PostgreSQL queries equivalent: use parameterized,
   bounded SQL compatible with `db.py` translation and shared schema contract,
   with compatible normalization and safe `LIKE` semantics. Remember scans are
   limited by `MAX_GROUP_SCAN_ROWS` before Python filtering, dead-link handling
   differs by command, and `/groups`/`/channels` can be widened by an explicit
   opposite `type:` filter; document actual behavior.
5. Keep notifications, rankings, exports (`crawlerbot-groups-export` v2) and
   public APIs on the same allowlist and deduplication policy. Update all four
   locale catalogs with matching placeholders for new messages or labels.

## Relevant files and canonical docs
`community_search.py`, `link_utils.py`, `community_model.py`,
`managed_links.py`, `bot.py`, `web_ui.py`, `db.py`, `i18n.py`,
`tests/test_community_search.py`, `tests/test_link_utils.py`,
`tests/test_managed_links.py`.

Read [search reference](../../../docs/reference/search.md),
[commands reference](../../../docs/reference/commands.md) and
[architecture](../../../docs/architecture/README.md). See
[maintain-postgresql](../maintain-postgresql/SKILL.md) for backend translation.

## Mandatory requirements and common errors
Never leak private, revoked, discovered or unauthorized contributor links
through search, suggestions, counts, notifications, rankings or exports. Avoid
duplicating parser/filter logic in web or bot, unbounded regex/scanning,
SQLite-only SQL, translated command names or untranslated new labels. Do not
run tests locally; leave dynamic checks to CI.

## Checks and acceptance
Static checks per [validation](../../guidelines/validation.md): Ruff,
`python3 -m py_compile` relevant modules, `i18n.validate_catalogs()` and
search-policy grep review. Manual CI jobs `unit-tests`, `postgres-integration`,
`quality` and `simplex-integration` must validate boolean grammar/flags,
type/role filters, shared allowlist, and SQLite/PostgreSQL parity; name them in
the report. Acceptance: authorized public links only, consistent bot/web/
notification/export behavior, bounded parsing and passing dual-backend tests.

## Limitations
Search runs in Python over bounded rows with NFKD normalization/lowercasing,
without diacritic folding, PostgreSQL full-text dictionaries, `pg_trgm` or CJK
segmentation; CJK and non-ASCII substring behavior and performance need CI
validation. Static review cannot benchmark `MAX_GROUP_SCAN_ROWS` or prove
query-plan behavior. Menus/help must state only implemented syntax. Keep
`/search` on the keyword parser and out of link submission. Preserve
`/all -popular`, 42-hour activity labels, the `/fastview` heavy-command gate
and scan cap, stable tie ordering and persisted `/next` filters. Reject the
whole boolean query if any regex term fails validation, including under NOT.

## Maintenance & Continuous Learning
Update this skill and
[search.md](../../../docs/reference/search.md)/
[commands.md](../../../docs/reference/commands.md) when grammar, flags,
filters, normalization or policy changes, and cross-check
[maintain-postgresql](../maintain-postgresql/SKILL.md) and
[invitation-management](../invitation-management/SKILL.md). Re-read
[AGENTS.md](../../../AGENTS.md) before editing. Validate with
`perl scripts/validate-agent-knowledge.pl --scope worktree`, follow
[knowledge maintenance](../../guidelines/knowledge-maintenance.md), and include
the **Agent & Skills Synchronization** summary.
