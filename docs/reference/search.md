# Search syntax reference

This reference describes the search grammar shared by the chat bot and the
dashboard catalog (`community_search.py`, `community_model.py`,
`security_utils.py`, `bot.py`, `web_ui.py`). For a task-oriented overview, see
[Using the chat bot](../user-guide/bot.md). For commands and limits, see the
[chat command reference](commands.md).

## Query length and normalization

The [`/add` command](commands.md#add-link-and-bare-links) and link submissions
use separate cleanup rules. The search parser does not strip `Added` or
`Crawlersimplex` suffixes from search terms.

- Queries are sanitized by removing NUL bytes and truncating to
  `MAX_QUERY_LEN = 200` characters (`security_utils.py`).
- Search text is Unicode-normalized with **NFKD** and lowercased for
  case-insensitive matching. This also maps styled Unicode letters (for example
  mathematical alphanumeric symbols) to their plain equivalents. NFKD
  decomposes accents rather than stripping them: an unaccented query (`cafe`)
  matches `Café` by substring, but an accented query (`café`) does not match
  unaccented `Cafe`; matching is not symmetrically diacritic-insensitive, and
  `ß` is not folded to `ss`.
- Plain search is **substring matching** over the concatenated `name`,
  `full_name`, `description` and `short_descr` fields (the dashboard
  `/api/groups` match also includes link/link ID/last-error fields for its
  display search). There is no stemming, word-boundary requirement or fuzzy
  matching.
- **Dashboard grammar scope:** the web `/api/groups?q=...` endpoint uses the
  shared boolean/NFKD/substring/exact-phrase/`-regex` parser with
  `support_flags=False`, but does **not** call `extract_search_filters()`.
  `type:...`, `role:...` and `-hidedead` in `q` are literal query text there;
  dashboard type/role filters are separate API parameters
  (`community_type`, `join_role`) with permissive invalid-value fallback.

## Keywords, phrases and boolean operators

- Simple keywords match as substrings. Adjacent unquoted words are merged into
  one substring term, preserving the legacy behavior that `linux arch` searches
  for the phrase "linux arch" rather than requiring both words separately.
- Double-quoted phrases (`"exact phrase"`) stay together as **atomic terms**,
  including spaces and parentheses inside the quotes. Quotes themselves are
  stripped for matching.
- A query that consists of exactly one fully quoted phrase (starts and ends
  with `"`, contains only two quote characters and no boolean operators) uses
  the legacy exact-phrase fast path: NFKD-normalized substring comparison of
  the phrase.
- Boolean operators are **uppercase only**: `AND`, `OR`, `NOT`. Lowercase
  `and`/`or`/`not` are ordinary terms.
- Precedence is **`NOT` > `AND` > `OR`**. Parentheses group subexpressions.
  `NOT` is unary. Adjacent terms/groups (or a term after `NOT`) imply `AND`,
  so `linux NOT arch` means `linux AND (NOT arch)`.
- Parenthesis nesting depth is limited to **32**; deeper nesting fails the
  parse and matches nothing. Malformed expressions (unbalanced parentheses,
  dangling/leading operators, `NOT` followed by `AND`/`OR`/`)`, or more than
  **256** tokens) evaluate to no match (the parser returns false rather than
  raising).
- In chat keyword search (`search_groups`), if a boolean expression containing
  `AND`/`OR`/`NOT` yields no matches, it retries the whole cleaned query as a
  literal substring (unless the query was exact-quoted or `-regex`). This
  fallback is intended for group titles that contain operator words. The
  fallback does not apply to notification matching or dashboard display search.
- A completely empty query matches all visible rows (for example `/all` and
  the dashboard catalog list); for notifications, an empty query without
  type/role filters is rejected at subscription time.

Examples:

```text
privacy
"exact phrase"
linux AND (monero OR bitcoin)
linux NOT arch
monero OR bitcoin AND privacy
```

Because operators are uppercase-only, `monero and bitcoin` is a literal term;
`monero OR (bitcoin AND NOT privacy)` groups correctly.

## Flags

Flags are recognized only **outside quoted phrases**, as standalone
whitespace-separated tokens. Flag parsing in `parse_search_query` is generally
case-insensitive and collapses surrounding spacing; in command handlers some
flags are detected with simple checks (see caveats below).

| Flag | Effect | Where applied |
|---|---|---|
| `-regex` (also accepts extra leading hyphens in the shared parser) | Treat term(s) as safe regular expressions | Keyword search, `/groups`, `/channels`, `/notify` validation/matching, dashboard `/api/groups` query (its parser still strips `-regex` even with flags disabled) |
| `-hidedead` | Require at least one submitted link with status `connected` | Keyword search and `/groups`/`/channels` through `search_groups`; ignored by `/notify` matching; not a standalone option for `/all`/`/new`/`/hot`/`/fastview` |
| `-members` | Sort by member count descending | Keyword search/`search_groups`; accepted by `/all`; parsed but ignored by `/notify` |
| `-popular` | Sort by 42-hour activity then member count | Keyword search/`search_groups` and `/all`. Parsed but ignored by `/notify` |
| `-name` | Sort by name (case-insensitive ascending) | Keyword search/`search_groups`; accepted by `/all`; parsed but ignored by `/notify` |
| `-filterresults` | Hide names reported by this contact via `/report` | Keyword search, `/all`, `/next`, `/fastview`, `/hot`, `/new` (detected outside quotes in keyword search; simple occurrence checks in list commands). Not part of notification matching |
| `groups` / `channels` words (and singular `group`/`channel`) | Community type convenience tokens for list commands | `/new`, `/all`, `/fastview`, `/hot` (not a search flag in keyword text); `/next` inherits stored type/sort state and does not parse new type words |

If multiple sort flags appear, the shared parser applies them in the order
`-members`, `-popular`, `-name`, so the last matching flag in that sequence
wins in practice; avoid combining sort flags. `-filterresults` is not stripped
by the shared search parser; the bot handlers remove/skip it separately using
simple occurrence checks in list commands, so it can match inside quoted text or
substrings there. Shared parser flags (`-regex`, `-hidedead`, sort flags) respect
quotes; flag placement inside quotes is literal text for those flags.

## Type and role filters

`type:` and `role:` filters are parsed by `extract_search_filters()` **outside
double quotes** as standalone tokens (preceded by start/whitespace/`(` and
followed by end/whitespace/`)`). Keys and values are case-insensitive.

- `type:group`, `type:channel`, `type:unknown`
- `role:member`, `role:observer`, `role:contributor`, `role:unknown`

Multiple filters accumulate into a set: `type:group type:channel` matches both
types; `role:member role:observer` matches either role. Filter tokens are
removed from the text query, and empty parentheses/dangling `AND`/`OR` left
behind are cleaned up safely.

- **Invalid filter yields no matches.** An unknown type or role value (for
  example `type:server`, `role:admin`) sets `invalid=True`; `search_groups`
  returns `([], 0)`, notifications return no match, and the dashboard/API
  filter behavior is per endpoint (the bot's type/role parser treats it as
  invalid/no match rather than ignoring the filter). A token with empty value
  such as `type:` is not recognized as a filter and remains query text.
- **Visibility:** type filtering compares the stored `community_type`
  normalized to `group`/`channel`/`unknown`. Role filtering consults
  **authorized public links only** — active managed group links with
  publication authorization, verified type/role and, for channel
  `contributor`, explicit contributor publication consent. Roles are matched
  within the community's type. Private, discovered-only, revoked, unpublished
  and unauthorized contributor links never contribute a role match.

Examples:

```text
privacy type:channel
(monero OR bitcoin) AND type:channel
role:observer linux
type:group role:observer openbsd
"type:channel"          # literal text inside quotes, not a filter
```

## Regular expressions (`-regex`)

With `-regex`, terms are treated as case-insensitive RE2 expressions and
matched against the NFKD-normalized, lowercased haystack
(the pattern is NFKD-normalized too). If the query has no explicit uppercase
boolean operators or quotes, the whole query is compiled as one regex (or the
exact phrase when one quoted phrase is used); with boolean operators/quotes,
each term is compiled separately and the boolean expression is evaluated. An
invalid or unsafe regex matches nothing and never raises a user-visible error
during search; a query containing only `-regex` falls back to `.*` and matches
all visible rows. `/notify` validates every regex term at subscription time and
returns the specific invalid term error.

Safety bounds (`security_utils.py`):

- Maximum pattern length **128 characters** (`MAX_REGEX_LEN`).
- Maximum **16 regex terms** per query (`MAX_REGEX_TERMS`).
- Maximum **8 quantifiers** (`*`, `+`, `?`, `{m,n}`) (`MAX_REGEX_QUANTIFIERS`);
  lazy `?` following `*`, `+` or `?` is not counted, while `?` following a
  bounded `{m,n}` repeat currently counts toward the limit; bounded repeats
  allow 1–3 digit bounds.
- Not allowed: empty patterns, trailing backslash, **backreferences**
  (`\1`, `\g`, `\k`), **lookarounds** (`(?=`, `(?!`, `(?<=`, `(?<`),
  atomic groups `(?>`, conditionals `(?(` and named backreferences `(?P=`,
  unbalanced parentheses, unterminated character classes, and a quantified
  group whose contents already contain a quantifier or alternation (classic
  catastrophic-backtracking shapes). Nested complexity flags propagate to
  enclosing groups.
- Compiled patterns are cached in a bounded LRU cache (256 pattern/flag pairs).
  RE2 bounds matching time linearly in the input size and has a 256 KiB
  memory budget per pattern. Unsupported Python syntax fails closed. RE2
  uses ASCII shorthand classes such as `\w` and supports Unicode properties
  such as `\p{L}`. Omitted lower bounds such as `{,3}` become `{0,3}`.
- Regex terms are still counted as boolean tokens (max 256 tokens) and the
  overall query length cap (200) applies.

## Limits and result bounds

- Maximum query length: **200** characters (`MAX_QUERY_LEN`).
- Maximum boolean tokens: **256**; over that, boolean evaluation returns no
  match.
- Maximum visible rows scanned from SQL: **`MAX_GROUP_SCAN_ROWS`** (default
  **20,000**, configurable 100–200,000) applies to bot `search_groups`,
  `get_all_groups`, `get_recent_groups` and `/fastview`. These fetch up to this
  many rows before filtering, so larger catalogs can yield incomplete results
  and counts. The dashboard
  `/api/groups` uses bounded per-query chunks up to `offset + limit` matches
  without a global `MAX_GROUP_SCAN_ROWS` cap, so it can scan the whole table.
- Result caps: `search_groups` returns at most `min(requested_limit, 50)`
  results (default `SEARCH_RESULTS_MAX=10` if no limit is passed; chat keyword
  search requests `DM_PAGE_SIZE` default 50). `/groups`/`/channels` explicitly
  request `min(DM_PAGE_SIZE, SEARCH_RESULTS_MAX)`, which is 10 by default.
- The dashboard `/api/groups` endpoint searches in bounded SQL chunks and
  supports pagination (`limit` 1–10,000, default 2,000; `offset` up to
  1,000,000), with `q` truncated to 200 chars; it does not use
  `/api/groups`'s own sort-flag parsing (`support_flags=False`, though `-regex`
  is still honored).

## Visibility and publication policy

Public catalog queries (`search_groups`, `get_all_groups`, `get_recent_groups`,
`/fastview`'s base query) use the shared visible-community predicate:

- Excludes `status` values `deleted`, `deleted_by_creator`, `dont_join`.
- Excludes `banned=1` and `hidden=1`.
- Excludes duplicate rows (`duplicate_of_group_id IS NOT NULL`).
- `get_all_groups` (`/all`/`/next`/`/hot`) and `get_recent_groups` (`/new`)
  additionally hide communities whose known links are **all permanently dead**
  (`_group_has_only_dead_links`), regardless of `-hidedead`; keyword
  `search_groups` and `/fastview` do not apply that all-dead check. `-hidedead`
  adds a stricter SQL pre-filter requiring at least one `connected` submitted
  link. `left` and `leaving` status rows are not excluded by the visibility
  predicate.
- Public links displayed in result cards and exports come only from
  `managed_links.search_authorized_group_links` / `public_links_for_group`:
  active, publication-authorized, policy-compatible links with verified type
  and role; channel `contributor` links additionally require explicit
  contributor publication consent. Discovered links are unpublished by default
  and never auto-published.
- Member/OSINT data is outside search results and is gated separately by the
  OSINT opt-in settings.

## Sort orders

- `recent` (default): first discovery of the community, using the minimum row
  `id` of the duplicate cluster descending (`MIN(c.id)`), so rejoins do not
  bump old communities to the top.
- `hot` / `popular`: 42-hour `group_activity` count descending, then
  `member_count` descending.
- `members`: `member_count` descending.
- `name`: case-insensitive name ascending (`COLLATE NOCASE` in SQLite;
  approximated with `LOWER` in PostgreSQL translation). `/fastview` uses a
  separate SQLite binary name order, so its listing can differ from `-name`.

Bot browse queries break ties by descending row ID (`g.id DESC`). This keeps
the order stable across pages when the underlying catalog is unchanged.

## Command-specific caveats

- **`/groups` starts with `type:group` and `/channels` starts with
  `type:channel`** appended to the query. Because type filters are sets,
  adding an explicit opposite `type:` in the query widens the search to include
  both types rather than overriding the command's type. Sort flags and
  `-hidedead` still apply through `search_groups`; `-filterresults` is not
  handled by `/groups`/`/channels` and is treated as query text.
- **`/new`** accepts only optional `groups|channels` and `-filterresults`;
  sort is always `recent`, and it does not establish `/next` pagination.
- **`/all`** accepts `groups|channels` (and singular aliases), a sort flag
  (`-members`, `-popular` or `-name`) and `-filterresults`. A later bare `/all`
  inherits the stored sort and type preferences. There is no `-recent` reset.
- **`/hot`** uses 42-hour activity and ignores unrecognized arguments.
- **`/next`** continues the previous `/all` or `/hot` page with the same sort,
  type and `-filterresults` setting, even after a restart.
- **`/search <query>`** runs a rate-limited keyword search. An empty argument
  displays usage. Query text never queues a link.
- **Keyword search** does not apply the all-links-dead filter used by `/all`,
  `/new` and `/hot`; `-hidedead` independently requires a `connected` link.
  Very large catalogs are truncated by `MAX_GROUP_SCAN_ROWS` before Python
  filtering, so totals and reachable rows can be incomplete.
- **`/fastview`** requires `HEAVY_DM_COMMANDS_ENABLED`, sorts by name and
  ignores unknown arguments. The list is unpaged and bounded by the scan
  limit. It can include communities whose links are all permanently dead.
- **`/notify`** parses and validates search syntax including `-regex` and
  type/role filters, but notification matching ignores `-hidedead` and sort
  flags and requires an authorized public link consistent with the filters.

## Examples

```text
linux                         # substring match
"privacy tools"               # atomic phrase
linux AND arch                # both terms
linux NOT arch                # linux without arch
(monero OR bitcoin) AND privacy
privacy type:channel          # channels only
role:observer openbsd         # communities with an authorized observer link
linu.* -regex                 # safe regex (pattern length <= 128)
type:group -hidedead          # groups with a connected submitted link
bitcoin -filterresults        # hide names you reported
privacy -members              # keyword search sorted by member count
privacy -popular              # keyword search sorted by 42h activity
privacy -name                 # keyword search sorted by name
```

In the chat bot, plain keyword text invokes this search. On the dashboard the
Groups tab search box calls `/api/groups?q=...`, which uses the boolean/NFKD/
substring/exact-phrase/`-regex` parser without `type:`/`role:` filter extraction
or list-command flags; type and role are separate API parameters, and invalid
values there fall back permissively rather than producing "no matches".
