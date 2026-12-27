# Chat command reference

This reference describes the crawlerbot **frontend** bot's direct-message
commands as implemented in `bot.py`, `community_search.py`,
`community_model.py` and the localization catalogs. For a task-oriented guide,
see [Using the chat bot](../user-guide/bot.md); for query grammar, see the
[search syntax reference](search.md).

## Scope and gates

- **Direct messages only.** The frontend role ignores group chat items; the
  scraper role ignores direct messages. Group chats are indexed, not answered.
- **Free for everyone.** There is no paid tier, subscription gate or operator
  advertising. Every command, including `/exportdatabase` and `/osint`, is free
  and bounded only by the generic per-user rate limits and per-feature
  cooldowns/caps.
- **Ignored contacts** (`contacts.ignored=1`) are skipped for normal command
  replies and processing. Known caveat: automatic external-crawler pagination
  runs before the ignore check, so an ignored contact matching those
  heuristics may still receive an automated command.
- **Scrape-only contacts** (configured via `SCRAPE_ONLY_CONTACT_IDS`,
  registered in `scrape_contacts`, or a contact display name exactly
  `crawler`) have links scraped and may be auto-paginated by the bot, but never
  receive command replies. External crawler `Next page:` replies are handled
  separately. SimpleX system notices are ignored.
- **Unknown slash commands** get `Unknown command. Try /help` (translated).
  This includes `/search`, `/leave` and `/admin`, which are not implemented.
- **No group administration commands.** Leave, ban/unban, hide/unhide, rejoin,
  managed links, captcha answers, broadcasts and maintenance are dashboard/API
  actions; see [Using the web dashboard](../user-guide/dashboard.md).
- `HEAVY_DM_COMMANDS_ENABLED=0` disables `/all`, `/new`, `/next` and `/hot`
  with explanatory replies. It does not gate `/fastview`, keyword search,
  `/groups`, `/channels`, `/searchlink` or `/osint`.

## Command list

| Command | Aliases | Purpose | Gated by `HEAVY_DM_COMMANDS_ENABLED` |
|---|---|---|---|
| `/help` | — | Show help and visible community count | No |
| `/language [locale]` | — | Show or change bot language | No |
| `/requestlink` | — | Show the frontend bot's short/full address | No |
| `/add <link>` | bare link | Queue a group/channel invite link | No |
| `/searchlink <link>` | — | Find a known community by exact link, or queue it | No |
| keyword text | — | Search the public catalog | No |
| `/groups [query]` | — | Search only groups (with type-filter caveat) | No |
| `/channels [query]` | — | Search only channels (with type-filter caveat) | No |
| `/new [groups\|channels] [-filterresults]` | — | Newest visible communities | Yes |
| `/all [groups\|channels] [-members\|-name] [-filterresults]` | — | Paged catalog browse | Yes |
| `/next [-filterresults]` | — | Next `/all` (or `/hot`) page | Yes |
| `/fastview [groups\|channels] [-filterresults]` | — | Compact all-communities name list | **No** |
| `/hot [groups\|channels] [-filterresults]` | — | Activity-sorted browse (42h window) | Yes |
| `/notify list` / `/notify off N` / `/notify off all` | — | Saved-search notifications | No |
| `/notify <query>` | — | Save a search for notifications | No |
| `/rank` | — | Top-10 leaderboard | No |
| `/acceptrank` | — | Opt in to leaderboard | No |
| `/declinerank` | `/refuserank`, `/rejectrank` | Opt out and clear rank name | No |
| `/setnamerank <name>` | — | Set rank name and opt in | No |
| `/osint [username]` | — | Opt-in member search | No |
| `/exportdatabase` | — | Send public catalog export JSON | No |
| `/source` | — | Send public source ZIP | No |
| `/reportlisting` | — | Send numbered list for reporting | No |
| `/report <n> [n ...]` | — | Report listed names for `-filterresults` | No |
| 👍 / 👎 reaction | — | Vote on a bot result message in a DM | No |

`/search` is not implemented. `/leave` and `/admin` are not implemented.

## Commands in detail

### `/help`

Replies with a localized help message showing the current public visible
community count (same visibility predicate as search: non-deleted,
non-`dont_join`, not banned, not hidden, not a duplicate) and the main
syntax/command overview.

### `/language [locale]`

- No argument: shows the current locale and available locales.
- With no argument: shows the current locale and available catalogs.
- With an argument: resolves the locale case-insensitively, accepting
  underscores and common aliases (`en`, `es`, `ru`, `zh`, `zh-cn`,
  `zh-hans`); supported catalogs are `en-US`, `es-ES`, `ru-RU`, `zh-Hans`.
- Stores the normalized locale on the contact row (`contacts.language`) and
  replies in the new language. An unrecognized non-empty argument returns the
  usage message. English is the fallback for missing/unreadable catalogs.

### `/requestlink`

Returns the frontend bot's short permanent address if stored, otherwise the
full address, otherwise "Bot address is not available yet." It is registered in
the SimpleX bot command menu and listed by `/help` in all four bundled catalogs.

### `/add <link>` and bare links

- Commands are checked before bare-link extraction. With `/add`, links are
  extracted from the message and each valid unique group/channel link is
  validated and queued through `save_submitted_link()` with submitter
  `contact:<id>`.
- A bare group/channel invite link in a DM is accepted without `/add` and
  queued the same way. A personal contact link (`/a#`) sent alone gets a clear
  "personal contact link, not a group/channel link" reply. A `/a#` link inside
  `/add` yields the generic invalid/missing-link reply.
- Reply for each link: "Link received! Joining soon..." for new links or "Link
  already indexed!" for known links, followed by the contact's total
  contributions count (excluding failed/error/channel-ignored statuses). The
  leaderboard opt-in tip is appended only to explicit `/add` replies, not bare
  links. Queue-cap refusal and other `save_submitted_link` rejections currently
  share the "known" reply because they return the same false value.
- Invalid/missing input returns `Invalid or missing link. Usage: /add
  simplex:...` (same message for missing argument and rejected/non-group
  links).
- Parsing/link bounds: incoming message text is truncated to `MAX_TEXT_LEN`
  (4,096 characters) before command/link parsing; the shared parser caps 50
  links per message and 4,096 characters per link (its 65,536-character
  internal cap is not reachable through chat). Link tokens are
  validated/canonicalized; only joinable SimpleX group (`/g#`) and channel
  (`/c#`/public-group) links are accepted.
- Queue behavior: a new link becomes a `pending` row and records a discovered
  `managed_links` entry (provenance `discovered`, unpublished, unknown role).
  Active queue cap is `MAX_PENDING_LINKS` (default 5,000 rows in
  `pending`/`processing`/`requested`/`connecting`); at the cap new links are
  refused. Known token families/links are aliased/deduplicated and are **not**
  re-queued automatically; explicit rejoin/rotate actions are operator-only.

### `/searchlink <link>`

- Extracts the first valid group/channel link from the argument. Empty
  argument returns `Usage: /searchlink simplex_link`; an argument with no valid
  group/channel link returns a no-valid-link error.
- Searches exact stored links across `submitted_links`, `group_alias_links`,
  `groups` (canonicalized) and managed group links. It does not search by
  `group_link_id`.
- If found, follows `duplicate_of_group_id` hops to the canonical row. If the
  canonical row is hidden, banned or deleted/deleted-by-creator/dont_join, it
  replies that the link exists in the DB but the group record is missing/
  unavailable. Otherwise it reports the name under a hardcoded `Group:` label
  (even for channels/unknown communities), status and raw member count (`0`
  when unknown; it does not display community type), and up to 15 authorized
  public links with join roles (short links preferred). If no public links are
  authorized it says no alternative links are known.
- If not found, queues the link as a new submission with submitter
  `searchlink:<id>` and replies that it was saved or is already known/pending.

### Keyword search (message not starting with `/`)

- Bot-output prefixes are ignored to avoid reply loops. SimpleX system notices
  and `/a#`-only messages are handled separately.
- Search covers name, full name, short description and description with
  Unicode NFKD normalization and substring matching; boolean syntax, quoted
  phrases, flags, type/role filters and regex bounds are defined in the
  [search syntax reference](search.md).
- Default result limit is `DM_PAGE_SIZE` (default 50; the search function caps
  results at 50). The reply shows the total match count and the first results,
  with a "use more specific keywords or /all" hint when more matches exist.
- `-filterresults` removes the contact's reported names from results.
- `-hidedead` restricts to communities with at least one `connected`
  submitted link. Keyword search does **not** apply the all-links-dead
  exclusion that `/all`, `/new` and `/hot` apply; `left`/`leaving` status rows
  can also remain visible. Scans are capped by `MAX_GROUP_SCAN_ROWS` before
  Python filtering.

### `/groups [query]` and `/channels [query]`

- Appends `type:group` or `type:channel` to the supplied query and searches
  with the shared search parser, returning up to
  `min(DM_PAGE_SIZE, SEARCH_RESULTS_MAX)` results (defaults: 50 and 10, so
  **10** results by default).
- If results exist, sends a localized header with total match count and query
  (the handler's `shown` value is unused; locale templates currently lack a
  separator before the query), each result card, and a "more results" hint if
  `total > shown`. Otherwise sends a no-groups message.
- `-hidedead`, sort flags (`-members`, `-popular`, `-name`), type/role
  filters, boolean syntax and `-regex` work through the search parser.
  `-filterresults` is **not** stripped or applied by `/groups`/`/channels`
  (it is treated as query text); use keyword search or the other list commands
  for personal report filtering. **Caveat:** an explicit opposite `type:`
  filter in the query is combined with the appended type rather than
  overriding it, so `/groups foo type:channel` can return both groups and
  channels.

### `/new [groups|channels] [-filterresults]`

- Gated; when disabled sends a localized disabled message.
- Returns up to `DM_PAGE_SIZE` (default 50) most recently discovered visible
  communities, sorted by first discovery (`MIN(id)` of the duplicate cluster).
  It accepts optional `groups`/`channels` type scope and `-filterresults`;
  any other argument (including sort flags) returns `new_no_filters` with a
  pointer to `/all`.
- Excludes hidden/banned/deleted/dont_join/duplicate communities, applies the
  all-links-dead exclusion and excludes the contact's reported names when
  `-filterresults` is given.
- **Does not set pagination state** for `/next`; other non-`/next`/`/all`
  commands reset the contact's stored offset to 0.

### `/all [...]`

- Gated; when disabled sends a localized disabled message.
- Arguments accepted: `-filterresults`, `-members` or `-name` (persisted sort
  preference per contact in `bot_state`), and `groups`/`group` or
  `channels`/`channel` (persisted type preference). Any other token triggers
  `invalid_sort_argument`. Default when no preference is stored is `recent`
  (first discovery); later bare `/all` calls inherit stored sort/type
  (including `hot` stored by `/hot`), and there is no `-recent` reset.
  **`-popular` is rejected**, even though the localized error text advertises
  `[-popular|-members|-name]`.
- Resets/stores the pagination offset and sends a page of `DM_PAGE_SIZE`
  (default 50) results with a header including page/pages, total and optional
  `[filtered]` tag, followed by result cards and either a `/next` prompt or
  end-of-list message. Empty results return the no-groups message.
- Applies public visibility, all-links-dead exclusion and, with
  `-filterresults`, per-contact reported-name filtering.

### `/next`

- Gated; when disabled sends a localized disabled message.
- Uses the stored offset, sort and type preferences from `/all` or `/hot`.
  If the offset is 0, replies `Use /all, /new, or /hot first to start browsing
  groups.` (so `/next` after `/new` does not continue it).
- `-filterresults` is detected in the message text and applies the contact's
  report blacklist. Sends the next page with a header (current page/total
  pages), result cards, and either a further `/next` prompt or end/no-more
  message.

### `/fastview [groups|channels] [-filterresults]`

- **Not gated by `HEAVY_DM_COMMANDS_ENABLED`.**
- Reads all visible communities matching public visibility directly (no
  pagination or `MAX_GROUP_SCAN_ROWS` cap), optionally filters by type
  (`groups`/`group` or `channels`/`channel`; other tokens are ignored), and
  applies `-filterresults` reported names if present. It does **not** call the
  dead-link exclusion used by `/all`, `/new` and `/hot`, so communities whose
  links are all permanently dead can remain listed.
- Sends a header with count and `[filtered]` tag, then a numbered name list
  ordered by name, split into messages of at most 1,800 characters. Each line
  shows the name (colored with SimpleX markup `!2 ...!` when likes exceed
  dislikes, `!1 ...!` when dislikes exceed likes) and `👍N 👎M` when any votes
  exist, followed by a tip to search by name or use `/all`.
- Because it can emit the whole catalog, it can generate many outbound messages
  and is subject to per-user send rate limits and the global 0.85-second send
  throttle.

### `/hot [groups|channels] [-filterresults]`

- Gated; when disabled sends a localized disabled message.
- Always uses the `hot` sort (42-hour `group_activity` count descending, then
  member count) and stores that sort for `/next`; optional `groups`/`channels`
  narrows community type (and is stored); no type argument clears the stored
  type filter. Other tokens are ignored.
- Resets/stores pagination offset and sends a page of `DM_PAGE_SIZE` (default
  50) with a header and `/next`/end prompts. With `-filterresults` applies the
  contact's report blacklist.
- **Label mismatch:** the localized header, empty-result message and one
  profile-preferences command label mention 48 hours, while the SQL activity
  window is 42 hours (`datetime('now','-42 hours')`). Localized `/help` does
  not mention 48 hours.

### `/notify`

Saved-search syntax: `/notify <query>`, `/notify list`, `/notify off N`,
`/notify off all`. Zero-width characters (such as the ZWSP in the SimpleX menu
command) are stripped from the argument before parsing.

- No argument: shows syntax help/examples.
- `/notify list`: shows saved searches numbered in ascending `id` order, or
  "no saved searches".
- `/notify off N`: removes the Nth saved search (1-based, ordered by `id`) and
  replies with the removed query or a missing-number error. `/notify off all`
  deletes the contact's subscriptions, dedupe marks (`notify_sent`) and pending
  notifications (`notify_outbox`), then confirms. Other `off` arguments return
  usage.
- Saving a search: query length is limited to `MAX_QUERY_LEN` (200); it must
  parse to non-empty text/exact phrase or at least one type/role filter, and
  invalid `type:`/`role:` values return syntax help. With `-regex`, every term
  is validated with the safe regex compiler and at most `MAX_REGEX_TERMS` (16)
  terms are allowed; an invalid/unsafe term returns the regex error. Duplicate
  queries are reported as already saved. At most
  `NOTIFY_MAX_SUBSCRIPTIONS` (default 10) unique saved searches per contact;
  adding beyond the limit returns the max-saved message.
- Matching/limits: notifications are emitted event-driven on new visible
  community discovery or profile updates that newly match; the community must
  have at least one active, operator-authorized public link consistent with
  the query's type/role filters (private/revoked/unauthorized contributor links
  do not count). A contact is notified at most once per community cluster while
  the `notify_sent` row exists (keyed by the cluster's first-discovery
  `MIN(id)`); `notify_sent` rows older than 90 days are pruned, after which a
  later matching event can notify again. At most
  `NOTIFY_MAX_PER_CONTACT_PER_HOUR` (default 20) notifications per rolling hour
  are sent based on `notify_outbox` rows created in the last hour. Ignored,
  hidden or closed contacts are skipped (normal ignore/notification paths).
- **Ignored flags:** `-hidedead` and sort flags (`-members`, `-popular`,
  `-name`) are parsed by the shared parser but not applied to notification
  matching; `-filterresults` personal reports are not applied either.

### `/rank`, `/acceptrank`, `/declinerank`, `/setnamerank`

- `/acceptrank` sets `accept_rank=1` and confirms with the rank name or
  contact display name. `/declinerank` (aliases `/refuserank`, `/rejectrank`)
  sets `accept_rank=0`, clears `rank_name`, and confirms opt-out.
- `/setnamerank <name>` strips control characters; empty input returns usage,
  length over 50 returns a too-long error, otherwise sets `rank_name` and
  `accept_rank=1` and confirms. Spaces are allowed.
- `/rank` computes the top 10 opted-in contacts (`accept_rank=1`, non-empty
  `COALESCE(NULLIF(rank_name,''), display_name)`) by count of eligible
  submitted links (`submitted_by` matching `contact:<id>` or
  `scrape_contact:<id>`), excluding failed/failed_server/failed_quota/
  failed_channel/channel_ignored/error rows, hidden/banned/deleted/dont_join
  groups, and channel contributor links lacking contributor publication
  consent. Sorted by count descending then name; if empty, replies no
  participants yet.

### `/osint [username]`

- Requires `MEMBER_INDEX_ENABLED`, which is only enabled when the operator sets
  `OSINT_ENABLED=1` (default off). When disabled, replies that member search is
  disabled on this instance. Only enable this feature where data-collection
  consent/privacy requirements are met.
- No query: shows OSINT help including the case-sensitivity note.
- Query validation: maximum 100 characters and no control characters
  (`ord(ch) < 0x20`); otherwise returns invalid-name error.
- Matching is exact and case-sensitive on the stripped base name (trailing
  `_N` disambiguation suffix removed) against `member_presence` and the OSINT
  roster (`osint_roster.db` sidecar in SQLite mode, or `osint_members` in the
  shared PostgreSQL database), with hidden/banned/deleted/dont_join groups
  excluded.
- Results are grouped by `(base name lowercased, bio, profile-picture content
  hash or no-PFP marker)`; same-name members with different bios or pictures
  remain separate profiles. Profile blocks show bio, picture presence, group
  count and groups (deduplicated by group name, newest seen first); available
  profile pictures are sent as images before the text block. Results are sorted
  by group count descending then primary name. If no profile matches, returns
  the no-profile message. Known caveats: roster-only rows are prefiltered by
  exact lowercased `name_base` or exact `display_name`, so mixed-case/suffixed
  roster-only names can be missed; dashboard `/api/members` uses
  case-insensitive substring matching over display name/full name/bio, so bot
  and dashboard results can differ.

### `/exportdatabase`

- Builds a privacy-minimal public catalog export JSON (`format:
  "crawlerbot-groups-export"`, `version: 2`) as a 0600 file in the export
  directory and sends it as a SimpleX file.
- Includes only non-hidden, non-banned, non-deleted/dont_join, non-duplicate
  communities up to `EXPORT_MAX_GROUPS` (default 5,000), with allowlisted
  fields: `community_type`, `name`, `full_name`, `bio` (from short
  description), `description`, `welcome_message` (currently empty),
  `member_count` (null when unknown/zero), `discovered_at`, `last_updated` and
  `links` (only active, operator-authorized public links, with `url`,
  `community_type`, `join_role`). Private invitations, aliases, DMs, contacts,
  member data, internal IDs and SimpleX data are excluded.
- Cooldown: when `RATE_LIMITS_ENABLED=1` and `EXPORT_RATE_LIMIT_DAYS>0`
  (default 7 days), each contact may export once per window. The cooldown is
  recorded when the file-send helper reports success, including its 30-second
  timeout-assumed-success path, so it can be recorded without confirmed
  delivery. `/exportdatabase` is not in the pre-dispatch rate-limited command
  set. Failures return an export-failed reply.

### `/source`

- Downloads the public crawlerbot source ZIP from `SOURCE_ARCHIVE_URL`
  (default GitHub codeload `main` branch ZIP) through the Tor SOCKS proxy,
  validates it as a public-source archive and sends it as a file. Validation
  rejects empty/oversized archives, more than 20,000 entries, more than 64 MiB
  uncompressed, absolute/`..` paths, `.git/`/`secrets/` paths, `.env` (except
  `.env.example`-style), database/SQLite/key extensions/names and `id_rsa*`.
- Bounds/defaults: archive size limit `SOURCE_ARCHIVE_MAX_BYTES` (default
  8 MiB, range 1–16 MiB), cache for `SOURCE_ARCHIVE_CACHE_SECONDS` (default
  3,600 s), and per-contact cooldown `SOURCE_COOLDOWN_SECONDS` (default
  3,600 s, enforced whenever > 0 regardless of `RATE_LIMITS_ENABLED`). A
  successful send (including the 30-second timeout-assumed-success path)
  starts the cooldown; download/validation/send failures reply with a failure
  message and do not start it. The `/source` cooldown map is in-memory and
  resets on restart. `/source` is also in the pre-dispatch rate-limited command
  set.

### `/reportlisting` and `/report`

- `/reportlisting` sends a numbered list of up to 1,000 visible public
  communities sorted by name (same visibility predicate), stores that list for
  the contact in `bot_state` (`report_lists`, bounded to 500 contacts) so
  `/report` can reference the numbers, and appends usage tip. Empty catalog
  returns no-groups.
- `/report <n...>` requires a prior listing (otherwise tells you to use
  `/reportlisting`). With no numeric arguments it shows usage. For each valid
  in-range number it inserts `(contact_id, group_name_low)` into
  `user_reports` with `ON CONFLICT DO NOTHING` and confirms the names; if no
  valid numbers were supplied it returns an invalid-numbers error.
- Reports are per-contact filter entries only. They hide matching names from
  that user's results when `-filterresults` is used; they do not globally hide
  or remove communities and are not a public moderation action.

### Result reactions (👍/👎)

In the frontend role, on a direct-chat reaction add event with emoji 👍 or 👎,
the bot resolves the bot message (from the reaction item text or latest bot
message to that contact), finds `|#<gid>|` in it, and upserts one row per
`(group_id, contact_id)` in `group_votes` (sending the opposite reaction
replaces your stored vote; removing a reaction is not processed). It replies with the localized liked/disliked message and updated counts.
Votes appear on result cards when nonzero and in `/fastview`; they do not
otherwise change ranking, search or visibility. Group-chat reactions are not
processed.

## Rate limits and delivery

- **Enabled by default** (`RATE_LIMITS_ENABLED=1`, validated boolean from
  config). `RATE_LIMITS_ENABLED=0` disables both pre-dispatch checks and the
  per-send limiter, and also disables `/exportdatabase`'s cooldown check.
- **Per-user pre-dispatch limit** for `RATE_LIMITED_COMMANDS`:
  `/all`, `/new`, `/next`, `/hot`, `/groups`, `/channels`, `/search` (not
  implemented), `/searchlink`, `/osint`, `/reportlisting`, `/rank`,
  `/fastview`, `/source`. Defaults: **250 messages per 300-second window**
  (`RATE_LIMIT_MAX_MESSAGES`, `RATE_LIMIT_WINDOW_SEC`) for normal users, and
  **150 per 300 seconds** (`RATE_LIMIT_INCOGNITO_MAX`) for contacts
  heuristically classified as incognito (display name matches
  `^[A-Z][a-z]+[A-Z][a-z]+$` and `image_file` is empty). On block, the bot
  sends one localized notice per window and silently ignores subsequent
  blocked commands until reset.
- **Shared per-contact counter:** pre-dispatch and the per-send limiter share
  the same per-contact sliding window. `send_message()` applies the normal
  250/300-second limit to direct-message sends (`@<id>` targets), records each
  outgoing bot message per contact, and does not use the 150 incognito value.
  Hitting the cap mid-command silently drops further replies; the notice is
  sent only by the pre-dispatch path for guarded commands (non-guarded commands
  such as keyword search get no notice). Maintenance notices, rate-limit
  notices, personal-contact warnings, notification delivery, broadcast/outbox
  sends and captcha answers can bypass the per-send limiter.
- **Exempt contacts:** contacts with `rate_limit_exempt=1` (dashboard toggle)
  bypass per-user checks.
- **Global text-send throttle:** text sends made through `send_message()` are
  serialized with a minimum interval of `SEND_MESSAGE_MIN_INTERVAL` (default
  **0.85 s**), and text is chunked to **1,800 characters** per message (simple
  `send_message` chunks; commands like `/all`, `/fastview`, `/osint` also send
  individual cards with short sleeps). File/image sends use a separate path and
  do not use this throttle. A normal bot message is archived as sent only after
  the SimpleX client confirms (`CRNewChatItems`/non-error); file-send helper
  timeouts (30 seconds) are treated as queued/success.

## Notifications summary

- Storage tables: `notify_subscriptions` (unique per contact+query),
  `notify_sent` (contact+cluster idempotency), `notify_outbox` (pending
  deliveries; delivered by the frontend notification worker). Old sent/dead
  outbox rows are pruned after 7 days and `notify_sent` rows after 90 days
  (after which a later matching event can notify a cluster again).
- Defaults: 10 saved searches/contact, 20 notifications/contact/hour, query
  length 200, regex terms max 16. Event-driven matching requires visibility and
  an active, operator-authorized public link consistent with the community
  type/role filters.
- `-hidedead` and sort flags do not affect matching; `-filterresults` does not
  affect matching.

## Operator/admin surface note

There are no chat commands for operator administration. The following are
dashboard/API actions, not bot commands: leaving/banning/hiding communities,
rejoining, clearing messages, sending replies/broadcasts, ignoring contacts,
rate-limit exemptions, DM maintenance mode, managed permanent address/group
link creation/rotation/revocation, publication authorization and contributor
consent, captcha answers/skips, read-state sync, dashboard public export
download (`/api/exportdatabase`) and diagnostics. `/exportdatabase` in chat is
the public bot command. See [Using the web dashboard](../user-guide/dashboard.md)
and the [web API reference](web-api.md).

## Known implementation caveats

1. **`/search` is unimplemented** but remains in `RATE_LIMITED_COMMANDS`; a
   user sending it passes through the rate-limit gate and then gets the
   unknown-command reply.
2. **`/all -popular` is advertised but rejected:** the localized invalid-sort
   error says `Usage: /all [-filterresults] [-popular|-members|-name]`, but the
   parser only accepts `-members` and `-name` (plus `groups`/`channels`);
   `-popular` is available as a keyword search sort flag.
3. **`/hot` says 48h but uses 42h:** localized header, empty-result text and
   one legacy profile-preferences command label say 48 hours; SQL and result
   cards use 42 hours. Localized `/help` does not mention 48 hours.
4. **`/new` does not establish `/next` pagination:** it neither sets nor
   advances the stored offset; dispatch resets offsets for non-`/next`/`/all`
   commands, and `/next` then asks to start with `/all`, `/new` or `/hot`.
5. **`/fastview` is ungated and inconsistent:** it ignores
   `HEAVY_DM_COMMANDS_ENABLED`, has no pagination/scan limit and can emit the
   whole catalog as 1,800-character chunks; it also omits the all-links-dead
   exclusion used by other search/browse paths, so dead-link communities can
   appear.
6. **`/notify` ignores `-hidedead` and sort flags** during matching (and does
   not apply `-filterresults` personal reports).
7. **`/groups`/`/channels` type override can widen:** appending `type:group`/
   `type:channel` combines with an explicit opposite `type:` filter in the
   query (filters are a set), returning both types.
8. **`/add` rejection message conflation:** missing argument and invalid/
   non-group input (including `/a#` personal links passed to `/add`) all yield
   the same "Invalid or missing link" reply; bare `/a#` links get the specific
   personal-contact notice, and `/searchlink` distinguishes missing-argument
   usage from no-valid-link errors.
9. **`/groups`/`/channels` result cap is 10 by default** (`min(DM_PAGE_SIZE,
   SEARCH_RESULTS_MAX)` with stock 50/10), not 50; keyword search returns up to
   50.
10. **`/exportdatabase` cooldown check is skipped when `RATE_LIMITS_ENABLED=0`**;
    `/source`'s cooldown is independent of that switch.
11. **Incognito detection is heuristic and pre-dispatch only**, and the
    per-send limiter always applies the normal 250-message window.
12. **`/requestlink` is implemented and registered** and listed by `/help` in
    all four bundled catalogs.
13. **Ignored-contact auto-pagination edge:** the ignore check runs after some
    external-crawler pagination branches, so an ignored contact matching those
    patterns may still receive an automated outbound command.
14. **Bot-side manual/auto rejoin reset is unreachable for known groups** in
    `save_submitted_link` because the known-group early return happens before
    the manual-reset update; use the dashboard force-rejoin endpoints for
    explicit rejoin. Short-link joins can also leave `group_link_id` empty
    because the backfill SQL uses `COALESCE` on an empty-string default.
15. **Automatic group deletion/dead-link detection does not revoke active
    managed links**, and revoking a group link currently updates active rows
    without filtering provenance; review publication authorization explicitly.
16. **Scheme-less short links and some parser/cleaner edge cases are broken**
    (for example scheme-less domain links and `simplex/` normalization);
    validate links with tests or fix code before relying on those forms.
17. **Locale text drift:** bundled catalogs omit `type:unknown`/`role:unknown`
    in `/help` and `/notify` syntax, `source_failed` mentions only download
    failure, `/groups`/`/channels` headers lack a separator before the query,
    and notification syntax still says "once per matching community" although
    dedupe rows expire after 90 days. Keep these caveats in mind until catalogs
    are updated together.
