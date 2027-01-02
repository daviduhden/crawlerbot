# Privacy

crawlerbot collects public community metadata and minimizes personal data by
default. For operator procedures see [Operations](../administration/operations.md);
for invitation and publication policy see
[managed invitations](../administration/invitations.md); for settings see
[Configuration](../reference/configuration.md); for system context see
[Architecture](../architecture/README.md).

Startup link recovery skips ignored contacts, outgoing bot messages and
slash commands other than `/add` and `/searchlink`.

## Data categories and minimization

- **Public community metadata:** group/channel type, names, descriptions,
  member/subscriber counts when known, activity counts and authorized public
  links with explicit join role are indexed for catalog search. Hidden,
  banned/dont_join, deleted and duplicate groups are excluded from public
  search/browse, `/searchlink`, notifications and exports (administrators can
  still inspect them with explicit dashboard filters). Discovered and
  unpublished links stay internal; channel contributor links additionally need
  explicit contributor publication consent before any public surface.
- **Private information:** private group information, one-time invite links, DMs
  and member rosters are not treated as public authorization. DMs are retained
  for `DM_RETENTION_DAYS` (default 30; `0` keeps them indefinitely), and group
  message bodies are stored with a global 1000-row cap except that
  pending/captcha groups keep all messages until knocking ends. Full member
  indexing is opt-in OSINT only. Contact profile image data URIs are not stored
  in `contacts.image` (only bounded avatar files); member endpoints and OSINT
  temporary image routes require both `OSINT_ENABLED` and `MEMBER_INDEX_ENABLED`.
  Legacy `contacts.image` data URIs are cleared on startup/contact update.
- **Retention:** received media copies follow `MEDIA_RETENTION_DAYS` and captcha
  image files follow `CAPTCHA_RETENTION_DAYS`; cached member avatars and OSINT
  rows follow `OSINT_RETENTION_DAYS` (pruning still runs when OSINT collection
  is later disabled). `/source` validation rejects VCS, env/secret, database and
  key files from the public ZIP. See **Known data-retention gaps** below for
  paths and tables that are not yet covered by those timers.
- **Identifiers:** internal identifiers are used only for operations; avoid
  logging or exporting unnecessary IDs. Some operational tables (broadcasts,
  commands, captcha rows, contacts/avatars, pending outbox/notify queues and
  import history) have no general expiry; see the retention gaps below.

## OSINT and user protection

Ignoring a contact blocks DM command processing and automatic pagination
requests to that contact, including external crawlers and the Directory.
The normal DM retention period still applies. If the bot cannot read the
ignore setting, it skips processing before recording the item as handled.

`OSINT_ENABLED=0` by default disables roster indexing, `/osint`, and web member
APIs (including group member listing); endpoints and worker paths require the
effective opt-in (`OSINT_ENABLED` and `MEMBER_INDEX_ENABLED`). Enabling it
requires explicit policy/consent; operator opt-in does not replace the consent
of the people affected. Retention pruning for previously collected member rows and avatars
still runs when OSINT is disabled so old data does not remain indefinitely.
Profile/PFP hashes are heuristic correlation, not anonymity.

**Known limitation:** member display names, full names and bios are still
scanned for group/channel links in incoming group messages and member profile
events even when OSINT/member indexing is disabled. That link-extraction path is
separate from member roster persistence, does not publish member identities,
and should be considered when assessing consent.

Retention defaults are controlled by `OSINT_RETENTION_DAYS` (default 90),
`DM_RETENTION_DAYS` (default 30), `MEDIA_RETENTION_DAYS` (default 30),
`CAPTCHA_RETENTION_DAYS` (default 7) and `EXPORT_MAX_AGE_HOURS` (default 24).
`/notify off all` removes subscriptions, sent records and the outbox;
`/declinerank` clears the ranking name and opt-in. The leaderboard counts only
non-failed submissions to discourage spam. Sent/failed outbox and notify
outbox rows are removed after 7 days and `notify_sent`/`group_activity` rows
after 90 days as fixed code constants, not environment settings.

## Exports

`/exportdatabase` and dashboard `/api/exportdatabase` return versioned JSON
(`format` `crawlerbot-groups-export`, `version` 2; the legacy `groups` key is
kept for compatibility even though entries include channels). Entries use
explicit allowlisted fields: `community_type`, name/full_name/bio/description,
`member_count` only when known, public discovery/update dates, an always-empty
legacy `welcome_message` field, and links with URL/community type/join role.
Exports exclude DMs, member identifiers, internal numeric IDs, credentials,
aliases and SimpleX CLI databases. They include only visible communities and
active policy-compatible links explicitly authorized for publication
(`managed_links`); channel contributor links additionally require
`contributor_publication_authorized`. Discovered, private and revoked links and
unauthorized contributor links never appear in exports, search results,
notifications, rankings or public APIs/QR; notifications require a matching
authorized public link. The bot export respects `EXPORT_MAX_GROUPS` (default
5000); dashboard `/api/exportdatabase` currently hardcodes a 5000-row limit
and has no per-user cooldown. Bot-generated export/source files are `0600`;
per-user `/exportdatabase` cooldowns apply only when `RATE_LIMITS_ENABLED=1`
and `EXPORT_RATE_LIMIT_DAYS>0`. Temporary export files are intended to follow
`EXPORT_MAX_AGE_HOURS`, but see the known retention gap below.

## Logging and notifications

Do not log private message text, invite links, passwords, tokens or keys; link
hashes are used for many error paths and `send_cmd` errors are redacted, but
redaction is pattern-based and operational logs can still include contact/group
IDs, names, member IDs and action IDs. Restrict log access and rotate files
(`BOT_LOG_MAX_BYTES`, `BOT_LOG_BACKUP_COUNT`). Watchdog `ntfy` notifications
are optional and aggregate-only; `NTFY_TOPIC` acts as a bearer secret, URL is
validated as HTTPS, and without `NTFY_PROXY` host-side `ntfy` traffic leaves the
host via clearnet. Use a random topic, self-hosted server or proxy if that
matters for your deployment.

## Deletion and removal

Group ban/delete and hide controls and export filters support operator
exclusion. Dashboard ban/delete and dashboard hide both purge member-presence/
name-history and OSINT roster rows best-effort while retaining stored messages
and avatar files; contact hiding only sets `contacts.hidden`. Creator-side
`groupDeleted` and `leftMemberUser`/`deletedMemberUser` events do not purge
member/OSINT rows. Search/link indexes exclude hidden and banned groups. The
manual OSINT purge procedure is documented in
[Operations](../administration/operations.md). Never claim hashes anonymize
people, and do not expand tracking or correlation without consent.

## Known data-retention gaps

These are current implementation limitations, not intended policy:

- `EXPORT_MAX_AGE_HOURS` cleanup runs only in the scraper's prune worker, while
  export/source/OSINT-send files are written by the frontend into the shared
  exports directory. In default Compose the scraper does not mount
  `bot-data/exports` at `/app/shared-exports` (its `EXPORT_DIR`), so frontend
  temporary export, source archive, cache and OSINT-send avatar files are not
  pruned unless the mount/path is fixed and cleanup aligned.
- `CAPTCHA_RETENTION_DAYS` prunes captcha image files only;
  `captcha_pending` rows/`text_hint` answers and `captcha_answers` flag files
  have no automatic expiry.
- `broadcasts` message/contact lists, `commands`, `captcha_pending`, contact and
  group avatar files, pending `outbox`/`notify_outbox` rows,
  `directory_import_runs`, `submitted_links`, managed-link/action audit rows and
  read/bot state have no general automatic expiry.
- Contact-linked rows in `notify_subscriptions` (query terms until `/notify
  off`), `export_rate_limits`, `group_votes`, `user_reports`,
  `scrape_contacts` and `osint_index_state` also have no general expiry;
  `/notify off all` and `/declinerank` clear only their specific rows, so a
  manual per-contact purge/retention audit is required until code-side pruning
  exists.
- A group with a pending/captcha knock can retain all its messages beyond the
  global 1000-row cap until knocking ends.
- Some operational tables and contact/group avatars should be reviewed manually
  during cleanup or retention audits until code-side pruning is added.

## Public profiles and group identity

Bot search, notifications and both public exports redact URL and invitation
tokens from profile text. An ellipsis replaces each matching token, including
ordinary HTTP links. The authorized managed-link list is rendered separately.
The dashboard retains raw fields for administration.

A local `profile:` hash is a hint only. Automatic deduplication uses protocol
IDs, exact known links and existing alias records. Similar names or identical
descriptions can belong to distinct groups. Review historical aliases before
making changes to them. Existing associations are preserved on upgrade.

## Incoming files

Only the frontend accepts direct incoming files from known, visible,
non-ignored contacts. The rolling 24-hour limits are four files and 16 MiB
per contact, and 32 files and 64 MiB overall. Pending and failed requests
count toward both limits. The frontend checks free space on both mounts,
reserving 256 MiB plus space for two copies of the charged bytes. Missing
mounts or unavailable policy data prevent acceptance. A completion must match
an unexpired reservation and can be copied only once. Monitor disk usage and
apply filesystem quotas as needed. The limits govern incoming transfers and
do not reclaim existing files from SimpleX storage.
