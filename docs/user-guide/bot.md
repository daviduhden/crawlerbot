# Using the chat bot

crawlerbot's frontend bot answers **direct messages only**. In a group chat it
never responds to commands: the separate scraper profile indexes group profiles
and messages. The bot is completely free; there is no paid tier, subscription
gate or operator advertising.

This guide is a practical overview. For every command, alias, gate, limit and
error, see the [chat command reference](../reference/commands.md). For full
query grammar, see the [search syntax reference](../reference/search.md).

## Quick start

1. Get the frontend bot's permanent contact link from the dashboard's **Bot
   Contact Link** / **Managed permanent links** panel, or send `/requestlink`
   to the bot if you already have a chat with it. `/help` also lists the main
   commands and the current public catalog count.
2. Start a new direct message with the bot. Auto-accept is enabled on the
   frontend profile, so contact requests are accepted automatically.
3. Try `/help`, `/new`, `/hot`, `/all`, `/groups <query>` or a keyword search.
4. Send a SimpleX group (`/g#`) or channel (`/c#`) invite link — with `/add`
   or simply as a bare link — to queue it for indexing.

The bot displays community cards with the community type (Group, Channel or
Community (unknown type)), name, optional full name and descriptions, discovery date,
internal community tag `|#<id>|`, activity in the last 42 hours, member or
subscriber count when known, and up to 10 operator-authorized public links with
their join role. Pending or unknown-count communities show `N/A` for
member/subscriber counts. Only authorized public links are shown; private,
revoked, discovered-only and unauthorized channel contributor links are never
disclosed.

## Searching

Send a plain keyword message (not starting with `/`) to search names, full
names, short descriptions and descriptions.

- Matching is case-insensitive and Unicode-normalized (NFKD plus lowercasing,
  so styled Unicode letters match plain ASCII). NFKD decomposes accents rather
  than stripping them: an unaccented query (`cafe`) matches `Café` by substring,
  but an accented query (`café`) does not match unaccented `Cafe`; matching is
  not symmetrically diacritic-insensitive or language-aware stemming. Plain
  keywords use substring matching; adjacent unquoted words are treated as one
  phrase.
- Boolean operators are **uppercase only**: `AND`, `OR`, `NOT`, with
  precedence `NOT` > `AND` > `OR` and parentheses for grouping. Lowercase
  `and`/`or`/`not` are ordinary text.
- Double-quoted phrases are kept together as atomic terms. A query that is
  exactly one quoted phrase uses an exact-phrase fast path.
- Filters: `type:group`, `type:channel` or `type:unknown`; `role:member`,
  `role:observer`, `role:contributor` or `role:unknown`. Filters must be
  outside quotes. An invalid filter value returns no matches rather than
  silently ignoring the filter. Role filters consult authorized public links
  only.
- Flags outside quotes: `-regex` (safe bounded regular expression),
  `-hidedead` (only communities with a connected submitted link),
  `-filterresults` (hide names you reported with `/report`), and sort flags
  `-members`, `-popular`, `-name` for keyword search.
- Queries are capped at 200 characters; at most 256 tokens are evaluated, and
  search scans at most 20,000 visible rows. Safe regex bounds are described in
  the [search reference](../reference/search.md).
- Hidden, banned, deleted and `dont_join` communities and duplicate rows are
  excluded from public results; `left`/`leaving` rows can remain visible.
  `/all`, `/new` and `/hot` additionally hide communities whose links are all
  permanently dead; keyword search does not apply that all-dead filter (use
  `-hidedead` for a stricter connected-link filter), and `/fastview` omits it
  too.

### Browsing and list commands

- `/new` shows up to `DM_PAGE_SIZE` (default 50) recently discovered visible
  communities, sorted by first discovery. It accepts optional `groups` or
  `channels` and `-filterresults`, but **does not establish `/next`
  pagination**.
- `/all` shows a page of visible communities. Default when no preference is
  stored is recent (first discovery). It accepts `groups`/`channels` (and
  singular `group`/`channel`) and `-members` or `-name` sort options; these
  choices persist per contact across later `/all` pages/calls and restarts.
  A later bare `/all` inherits the stored sort/type (including `hot` stored by
  `/hot`), and there is no `/all -recent` reset. It also accepts
  `-filterresults`. `-popular` is **not** accepted by `/all` even though the
  localized error text advertises it.
- `/next` shows the next page after `/all` (and, as implemented, after `/hot`).
  After `/new`, `/next` asks you to start browsing first because `/new` does
  not set a pagination offset.
- `/hot` shows communities ordered by 42-hour activity, with optional
  `groups`/`channels` and `-filterresults`. Its header and empty-result text
  say "48h"/"48 hours", but the implementation actually uses a **42-hour**
  window.
- `/fastview` returns a compact numbered list of **all** visible communities
  sorted by name, split into 1,800-character messages, with like/dislike counts
  and green/red coloring for vote margins. It accepts `groups`/`channels` and
  `-filterresults`. Unlike the other browse commands, it is **not gated by
  `HEAVY_DM_COMMANDS_ENABLED`**, has no pagination/scan cap and can emit the
  whole catalog (subject to message rate limits). It also does **not** apply the
  all-links-dead filter used by `/all`, `/new` and `/hot`, so a community whose
  links are all permanently dead can still appear in `/fastview`. It shows
  names only, not links.
- `/groups [query]` and `/channels [query]` search only the requested
  community type. They append `type:group` or `type:channel` to your query, but
  an explicit opposite `type:` filter in your query is combined with it
  (filters are ORed within the type set), so `/groups linux type:channel` can
  widen results to both types instead of narrowing them. The default result
  cap is `min(DM_PAGE_SIZE, SEARCH_RESULTS_MAX)` — **10** with stock settings —
  while keyword search returns up to `DM_PAGE_SIZE` (50, capped at 50 by the
  search function).
- `-filterresults` removes names you personally reported via `/report` from the
  current result list. It is per-contact, not a global catalog change.

## Submitting links

- Send a bare group or channel invite link, or use `/add <link>`. The bot
  extracts and validates group/channel links, queues new links for the scraper
  to join, and replies with the contribution count for your contact. The
  leaderboard opt-in tip is appended only to the explicit `/add` reply, not to
  bare-link submissions. If the pending queue is full or a link is rejected,
  the reply can still say "already indexed"/"known" because those cases share
  the same return value as a known link.
- Personal contact links (`/a#`) are not group links. Sending only a personal
  contact link in a DM gets a clear explanation instead of being treated as a
  keyword search.
- `/searchlink <link>` searches for an already-known community by exact link.
  If found and visible, it reports the name under a hardcoded `Group:` label
  (even for channels/unknown communities), status and raw member count (`0`
  when unknown; it does not display the community type), plus up to 15
  authorized public links with join roles. If the link is not known, it queues
  the link as a new submission; invalid input gets a usage or no-valid-link
  error. Rejections/full queue can share the "known pending" reply.
- Input bounds: incoming message text is truncated to `MAX_TEXT_LEN` (4,096
  characters) before command parsing and link extraction; the shared parser
  additionally caps 50 links per message and 4,096 characters per link (its
  65,536-character internal cap is not reachable through chat). New pending
  joins are refused when the active queue has reached `MAX_PENDING_LINKS`
  (default 5,000 active `pending`/`processing`/`requested`/`connecting` rows).
- Newly discovered links are recorded with provenance `discovered`,
  unpublished, with unknown role. They are never auto-published. Re-sending an
  already-known link/token family does not automatically re-queue a join;
  explicit rejoin is an operator dashboard action. Link submission never
  derives SimpleX CLI commands from message text.

## Saved-search notifications (`/notify`)

- `/notify <query>` saves a search using the same keywords, boolean syntax,
  quoted phrases, type/role filters and safe `-regex` as search. `/notify`
  without arguments shows syntax help. `/notify list` lists saved searches;
  `/notify off N` removes saved search number `N`; `/notify off all` removes all
  saved searches, dedupe marks and pending notification rows for you.
- Query text is capped at 200 characters and must contain search text or a
  type/role filter. Invalid filters or invalid regex terms are rejected.
- Defaults: at most 10 saved searches per contact; duplicate saved queries are
  reported as already saved; at most 20 notifications per contact per rolling
  hour (outbox rows created in the last hour).
- Notifications are event-driven when a new visible community is discovered or
  a profile update changes match status. A community must have an active,
  operator-authorized public link consistent with the query/type/role filters
  to notify. Each contact is notified at most once per community cluster while
  the `notify_sent` row exists; rows older than 90 days are pruned by retention,
  after which a later matching event can notify that cluster again. Ignored,
  hidden or closed contacts are skipped (see ignored-contact pagination caveat
  below).
- `-hidedead` and sort flags such as `-members`/`-popular`/`-name` are parsed
  but **ignored** by notification matching; only the query text and
  type/role filters are applied. `-filterresults` personal reports are not
  applied to notifications.

## Leaderboard

- `/rank` shows the top 10 opted-in contributors by count of eligible submitted
  links. Failed/error-like submissions, hidden/banned/deleted communities and
  unauthorized channel contributor links are excluded.
- `/acceptrank` opts you in (uses your rank name or contact display name).
  `/declinerank` opts you out and clears your rank name; `/refuserank` and
  `/rejectrank` are aliases.
- `/setnamerank <name>` sets a custom leaderboard name (control characters
  stripped, maximum 50 characters) and automatically opts you in/re-enrolls
  you.

## Reporting

- `/reportlisting` sends a numbered list (up to 1,000 visible communities,
  sorted by name) and stores that list per contact (it persists across restarts
  in bot state).
- `/report <n> [n ...]` records those numbers for your contact. Reported names
  are hidden only from your own results when you add `-filterresults` to
  search or browse commands. Reports do not remove communities from the public
  catalog or affect other users, and the current dashboard has no separate
  report-moderation queue.

## Language

`/language` shows your current locale and the supported set:
`en-US`, `es-ES`, `ru-RU`, `zh-Hans`. `/language <locale>` persists your
choice on the contact record. Case-insensitive matching, underscores instead of
hyphens and bare aliases (`en`, `es`, `ru`, `zh`, `zh-cn`) are accepted; unknown
values return the usage message. English is the source/fallback catalog.

## OSINT member search (opt-in)

Member search is **opt-in** and disabled by default (`OSINT_ENABLED=0`). It only
works when the operator explicitly enables member indexing (`MEMBER_INDEX_ENABLED`
is also required and defaults on only when `OSINT_ENABLED=1`). Only enable and
use this feature where you have the consent or legal basis required to retain
and query member identities. Member roster retention defaults to 90 days
(`OSINT_RETENTION_DAYS`).

- `/osint <username>` searches member presence and the optional OSINT roster for
  an **exact, case-sensitive** base name (a trailing `_N` disambiguation suffix
  is stripped) and groups results into profiles by base name, bio and
  profile-picture content hash/no-picture marker. Known caveat: roster-only rows
  are prefiltered by exact lowercased `name_base` or exact `display_name`, so
  mixed-case or suffixed roster-only names can be missed even though
  `member_presence` handles base-name matching.
- Results show profile blocks with bio, picture availability (the picture is
  sent as an image when available) and groups the member appeared in; groups
  are deduplicated by name and hidden/banned/deleted groups are excluded.
- Input is limited to 100 characters and control characters are rejected.
  `/osint` without a name shows help. When disabled, the bot replies that member
  search is disabled.
- The dashboard OSINT tab and member API endpoints share the same opt-in gate.

## Export and source download

- `/exportdatabase` sends a privacy-minimal public catalog export JSON
  (`crawlerbot-groups-export`, version 2) as a file. It contains only
  allowlisted community metadata and active, operator-authorized public links
  (including join role); private invitations, aliases, DMs, contacts, member
  data and internal IDs are excluded. Groups limited to hidden/banned/deleted/
  duplicate entries are excluded; the file is bounded by `EXPORT_MAX_GROUPS`
  (default 5,000). With rate limits enabled, each contact has a **7-day
  cooldown** by default (`EXPORT_RATE_LIMIT_DAYS`, checked only when
  `RATE_LIMITS_ENABLED` is on); the cooldown is recorded only after a
  confirmed send.
- `/source` downloads the public crawlerbot source ZIP from GitHub through the
  Tor SOCKS proxy (`SOURCE_ARCHIVE_URL`), validates it as a public-source
  archive (entry/size bounds, no path traversal, no `.git`, `secrets`, `.env`,
  databases or key files), caches it for 1 hour by default and sends it as a
  file. Each contact has a **1-hour cooldown** by default
  (`SOURCE_COOLDOWN_SECONDS`). Download or validation failures send an error
  message and do not start the cooldown.

## Result voting with reactions

On the frontend bot, you can react with 👍 or 👎 to a bot result message in
your direct chat. The bot reads the community tag `|#<gid>|` from that message
and stores one vote per contact per community (changing the reaction replaces
your vote). It replies with the updated like/dislike counts. Votes are shown
on result cards and drive the like/dislike markers and coloring in `/fastview`;
they do not alter search ranking, visibility or leaderboard ordering. Reactions
in group chats are not processed.

## Rate limits, gates and delivery

- Per-user rate limits are enabled by default (`RATE_LIMITS_ENABLED=1`). The
  pre-dispatch check for the heavy/expensive command set allows 250 messages
  per 300-second window for normal users and 150 for contacts heuristically
  detected as incognito (display name matching `^[A-Z][a-z]+[A-Z][a-z]+$`
  with no profile image). Pre-dispatch and the per-send limiter in
  `send_message()` share the same per-contact counter/budget; each
  `send_message()` call records one outbound message, and the incognito
  heuristic applies only at pre-dispatch while the per-send limiter always uses
  the normal 250-message window for direct-message targets. If a command emits
  many replies and hits the cap mid-stream, further `send_message()` output is
  silently dropped; the rate-limit notice is sent only by the pre-dispatch path
  for guarded commands (non-guarded commands such as keyword search get no
  notice).
- The guarded command set is `/all`, `/new`, `/next`, `/hot`, `/groups`,
  `/channels`, `/search`, `/searchlink`, `/osint`, `/reportlisting`, `/rank`,
  `/fastview`, `/source`. `/search` is listed but **not implemented**; it falls
  through to the unknown-command reply. `/exportdatabase` is not in this set
  and uses its own cooldown.
- Contacts marked `rate_limit_exempt` by the operator bypass the per-user
  limit. Rate-limited commands send one notice (then stay silent during the
  same window) and stop processing. Notification delivery, broadcast/outbox
  sends and captcha answers bypass the per-send limiter.
- All **text** sends made through `send_message()` are serialized with a
  global minimum interval of 0.85 seconds (`SEND_MESSAGE_MIN_INTERVAL`) to keep
  the CLI receiver healthy, and outgoing text is chunked into at most
  1,800-character messages. File/image sends (`/exportdatabase`, `/source`,
  `/osint` PFP images) use a separate path and do not use this throttle. The bot
  waits for client confirmation before archiving a normal bot message, but
  file-send helper timeout (30 seconds) is treated as queued/success, so export/
  source cooldowns can be recorded without confirmed delivery; `/source`
  cooldown is in-memory and resets on restart, while `/exportdatabase` cooldown
  is persisted.
- `HEAVY_DM_COMMANDS_ENABLED=0` disables `/all`, `/new`, `/next` and `/hot`
  with explanatory replies. It does not disable `/fastview`, keyword search,
  `/groups`, `/channels`, `/searchlink` or `/osint`.

## What is not available

- There are no chat commands for group administration or operator actions:
  `/leave` and `/admin` are not implemented and get the unknown-command reply.
  Leaving, banning/unbanning, hiding/unhiding, rejoining, editing managed
  links, captcha answers, broadcasts and maintenance mode are dashboard/API
  actions (see [Using the web dashboard](dashboard.md)).
- `/search` is not a command; use a plain keyword message, `/groups`,
  `/channels`, `/all`, `/new`, `/hot` or `/fastview`.
- The frontend bot does not answer in group chats; group chat messages are
  ingested by the scraper profile only.
- Contacts the operator marked ignored are skipped for normal replies and
  processing; known caveat: some automatic external-crawler pagination paths
  run before the ignore check, so an ignored matching contact may still
  receive an automated command. Contacts configured as scrape-only (or with
  display name exactly `crawler`) are treated as external scrapers/bots: the
  bot scrapes links and may auto-paginate them but never sends command
  replies. SimpleX system notices are ignored.

## Known implementation limitations

- `/search` appears in the rate-limit command set but is unimplemented.
- `/all`'s localized invalid-argument error advertises `-popular`, but the
  `/all` parser rejects `-popular`; use `-members`/`-name` with `/all`, or
  `-popular` with keyword search.
- `/hot` labels say 48 hours, while the query uses a 42-hour window.
- `/new` does not set pagination state, so `/next` does not continue it.
- `/fastview` is not gated by `HEAVY_DM_COMMANDS_ENABLED`, is not capped to one
  page and omits the all-links-dead filter used by `/all`, `/new` and `/hot`.
- `/notify` ignores `-hidedead` and sort flags during matching.
- `/groups`/`/channels` can be widened by an explicit opposite `type:` filter.
- `/add` uses the same "Invalid or missing link" reply for a missing argument
  and a rejected/non-group link (including `/a#` personal links), whereas a
  bare `/a#` link gets the specific personal-contact notice and `/searchlink`
  distinguishes usage from no-valid-link errors.
- Bot `/osint` uses exact case-sensitive base-name matching while the dashboard
  `/api/members` search uses case-insensitive substring matching over display
  name, full name and bio; results can differ between the two surfaces.
- Bot-side explicit rejoin paths cannot reset an already-known group link
  because of an early return; use the dashboard's force-rejoin action.
- The crawler scans member names/bios for links even when OSINT indexing is
  disabled; this is a documented privacy limitation rather than a feature.
- See [chat command reference](../reference/commands.md) for the exact behavior
  of every command.
