# Database schema and migrations

crawlerbot stores its own catalog, queue, message and control data in a
database separate from SimpleX Chat/SimpleXMQ. For backend setup and migration
procedures, see [Optional PostgreSQL](../administration/postgresql.md) and
[Migrating crawlerbot data to PostgreSQL](../administration/migration.md);
for environment variables, see the [configuration reference](configuration.md).

## Storage backends and files

- **Default: SQLite** via Python's standard `sqlite3` module. The default path
  in the Compose stack is `/app/data/crawler.db`, bind-mounted from
  `./bot-data/crawler.db` (`BOT_DB_PATH` override). The application uses plain
  SQLite connections with WAL/busy-timeout pragmas and does **not** apply
  application-level SQLCipher encryption to `crawler.db`; protect the file/host
  volume with filesystem/volume encryption if needed.
- **OSINT roster sidecar:** in SQLite mode, member-roster tables are stored in
  a sibling database `bot-data/osint_roster.db` (`OSINT_DB_PATH` override) so
  large roster writes do not block `crawler.db`. Member presence/name history
  also exists in the main database. The feature is opt-in and disabled by
  default.
- **Optional PostgreSQL:** selected with `CRAWLER_DB_BACKEND=postgres` and a
  DSN (`CRAWLER_DATABASE_URL` or `DATABASE_URL`, optional password file
  `CRAWLER_DB_PASSWORD_FILE`). In PostgreSQL mode OSINT tables live in the same
  crawlerbot database, not a separate roster DB. Connection pool and timeout
  limits are conservative (`CRAWLER_DB_POOL_MAX` max 20, statement/lock/pool
  timeouts).
- **SimpleX stores are separate and off-limits:** crawlerbot never creates,
  migrates, modifies or deletes SimpleX Chat/SimpleXMQ databases, WAL/SHM or
  journal files. There are no foreign keys into SimpleX data and no
  SQLite-to-PostgreSQL conversion of SimpleX identity stores.

## SQLite schema lifecycle

The legacy SQLite schema is initialized non-destructively in `bot.py` during
startup (with retry on startup lock contention) and partially mirrored by
`web_ui.py`'s one-time web schema setup. Both share compatibility DDL in
`schema_contract.py`:

- `SQLITE_COMPAT_STATEMENTS` adds shared columns such as
  `groups.community_type`, `groups.member_count_known`,
  `managed_links.community_type/join_role/provenance/is_managed/
  verification_state/availability_state/contributor_publication_authorized/
  public_evidence`, `managed_link_actions.join_role/contributor_publication_authorized`,
  `contacts.rate_limit_exempt`, drops the old unique active-group index and
  creates the generalized managed-link indexes and `idx_groups_community_type`.
- `SQLITE_PERFORMANCE_INDEXES` creates the five composite indexes mirrored by
  PostgreSQL migration `006`.
- `REQUIRED_COLUMNS` is the startup schema contract for `groups`,
  `submitted_links`, `managed_links`, `managed_link_actions`,
  `managed_group_publications` and `contacts`; `validate_required_schema()`
  raises if required tables/columns are missing.

`web_ui.py` in SQLite mode creates `read_state`, web-side indexes and runs the
shared compatibility DDL lazily on first connection; it defers and retries if
the main bot schema has not been created yet. In PostgreSQL mode it runs
`db.ensure_migrations()` instead of legacy DDL and does not call the required-
column validator; the migration tool also does not call it. The validator runs
at bot init (SQLite/PostgreSQL) and in PostgreSQL integration tests.

SQLite `bot.py` also creates the FTS5 virtual table `groups_fts` (`name`,
`full_name`, `description`, `link`, content=`groups`) with `groups_ai`,
`groups_ad` and `groups_au` triggers to keep it synchronized; current search
still scans rows in Python, so this table is maintained legacy schema state
rather than the active search path. PostgreSQL has no corresponding FTS table
or triggers.

### Core legacy SQLite tables

Table purposes (PostgreSQL migration `001` defines the corresponding schema;
SQLite columns match the compatibility contract):

- `groups` — community catalog and membership/profile state: internal join
  identity `group_id`, names/descriptions, primary link, member count and
  `member_count_known`, discovery/update timestamps, status, message/media
  counters, membership state, protocol ID or local `profile:` hint (`public_group_id`), link ID,
  duplicate parent, hidden/banned/captcha flags, image file, review-intro
  fields, bot member role/display name, and `is_channel` (legacy; generalized
  `community_type` is authoritative).
- `submitted_links` — submitted invite links and join processing/retry state
  (unique link, submitter, timestamps, status, associated `group_id`,
  attempts/error, `group_link_id`, backoff `next_attempt_at`/`last_attempt_at`,
  legacy `rewarded`).
- `stats` — singleton row (`id=1`) with search/submission counters, start time,
  legacy bot address fields and `last_ping` heartbeat.
- `messages` — stored group/contact messages (group/contact IDs, sender, text,
  type, file path, captcha flag, timestamp, `chat_item_id`, `deleted_from_cli`).
- `contacts` — known users with profile fields, timestamps, hidden/moderation
  fields, opt-in leaderboard (`accept_rank`, `rank_name`), closed/ignored
  flags, `image_file`, `rate_limit_exempt`, `language`. Unread counts are
  derived in `web_ui.py` from `messages`/`read_state`, not stored here.
- `outbox` — outbound reply/broadcast queue rows (`target_ref`, text, status,
  `created_at`, `last_error`, `broadcast_id`).
- `notify_subscriptions`, `notify_sent`, `notify_outbox` — saved searches,
  per-contact/cluster dedupe marks and pending notification deliveries.
- `group_activity` — lightweight activity/analytics entries (`group_id`,
  event type, timestamp) used for 42-hour activity counts and charts.
- `member_presence`, `member_name_history` — observed member profile presence
  and name/bio change history (OSINT-related; written only when enabled).
- `group_alias_links` — alternate discovered links mapped to canonical groups
  and link IDs.
- `group_review_events` — review/knocking audit event rows.
- `commands` — CLI command queue (unique pending/in-progress partial indexes
  prevent duplicate in-flight commands).
- `group_votes` — per-contact per-group like/dislike vote with optional reaction
  `chat_item_id` and timestamp (`UNIQUE(group_id, contact_id)`).
- `captcha_pending` — pending/solved/skipped captcha image path, answer hint,
  status and timestamps.
- `scrape_contacts` — external scraper/bot contact auto-pagination state.
- `directory_import_runs` — directory import run history/status and counts.
- `export_rate_limits` — per-contact last export timestamp for `/exportdatabase`.
- `user_reports` — per-contact reported group-name filter entries.
- `bot_state` — key/value persisted bot state (offsets, sorts, community
  types, reported-name filters, report lists,
  command signature and the bounded frontend transfer ledger). The ledger
  records local contact and file IDs, timestamps, sizes and completion flags.
  Expired reservations are discarded on the next successful ledger write.
- `read_state` — per-chat (`contact`/`group`) monotonic last-seen message ID
  for unread/read sync.
- `broadcasts` — broadcast job snapshots/counters (`contact_ids`, message,
  total/sent/failed, status, start/finish times). Known layout detail: SQLite
  `broadcasts` and `outbox.broadcast_id` are created lazily by
  `web_ui.py` on the first broadcast endpoint call, not by `bot.py`'s
  `init_db()` or `schema_contract.py` (PostgreSQL migration `001` includes
  them).
- `osint_members`, `osint_index_state` — roster member rows (in the sidecar
  SQLite DB by default) and per-group roster indexing state.

## PostgreSQL schema overview

PostgreSQL uses versioned SQL files in `migrations/postgres/`, applied by
`db.ensure_migrations()` in sorted filename order. Migration application:

- Runs under a session-level PostgreSQL advisory lock
  (`pg_advisory_lock(hashtext('crawlerbot_migrations'))`, released in
  `finally`), serializing concurrent scraper/frontend/web startups.
- Creates `schema_migrations (version TEXT PRIMARY KEY, applied_at TEXT
  DEFAULT UTC text)`, records each applied filename after successful file
  execution, and runs each migration file plus its version record in one
  explicit transaction; a failure rolls the whole file back and leaves it
  unrecorded.
- Migrations are intentionally idempotent/non-destructive (`IF NOT EXISTS`,
  guarded `DROP INDEX IF EXISTS`/constraint replacement). Existing SQLite data
  is never moved automatically; use the explicit migration tool (described
  below).
- Schema conventions: all timestamps are **UTC TEXT** in
  `YYYY-MM-DD HH24:MI:SS` form (not `timestamptz`), matching legacy SQLite
  lexical comparison behavior; surrogate keys use `BIGSERIAL` except natural
  keyed tables (`stats`, `contacts`, etc.); there are **no FOREIGN KEY
  constraints** — referential integrity/privacy is application-enforced. One
  least-privilege crawlerbot role owns the tables used by bots and dashboard.
- `db.py` translates SQLite-flavored DML (`?` placeholders to `%s`,
  `INSERT OR IGNORE`, `INSERT OR REPLACE` only for `bot_state` via
  `ON CONFLICT(key) DO UPDATE`, `COLLATE NOCASE` approximated with targeted
  `LOWER(...)`, `RETURNING id` for known serial tables consumed internally for
  `lastrowid`) and exposes a `sqlite3`-like `PGConnection`/`HybridRow` surface.
  Other tables using `INSERT OR REPLACE` fall back to plain `INSERT`. Legacy
  startup DDL is ignored in PostgreSQL mode because migrations own the schema.

### Migration summary

| Migration | Contents |
|---|---|
| `001_crawlerbot_schema.sql` | Creates core tables: `groups`, `submitted_links`, `stats` (and seeds `id=1`), `messages`, `contacts`, `outbox`, `notify_subscriptions`, `notify_sent`, `notify_outbox`, `group_activity`, `member_presence`, `member_name_history`, `group_alias_links`, `group_review_events`, `commands`, `group_votes`, `captcha_pending`, `scrape_contacts`, `directory_import_runs`, `export_rate_limits`, `user_reports`, `bot_state`, `read_state`, `broadcasts`, `osint_members`, `osint_index_state`. Creates supporting indexes including unique `group_alias_links(link)`, unique review event state, partial unique pending command indexes, and message/group/queue indexes. |
| `002_managed_links_and_preferences.sql` | Creates `managed_links` (`link_type` address/group, `component` scraper/frontend, `owner_id`, `group_id`, `link_id`, `full_link`, `short_link`, `state` active/revoked/invalid, `publication_authorized` default 0, `accept_member_role`, timestamps, `metadata`; unique `(link_type, component, owner_id, link_id)`) with owner/state indexes and partial unique active-address/active-group indexes; adds `contacts.language`. |
| `003_sqlite_compat_functions.sql` | Defines crawlerbot-database-only compatibility functions `crawler_ts_format()`, SQLite-style `datetime(v)`/`datetime(v, modifier)` and `strftime(fmt, v)` (only `'%s'` supported; naive text treated as UTC; malformed input raises cast error rather than NULL). These keep legacy UTC TEXT timestamp queries working on PostgreSQL. |
| `004_managed_link_actions.sql` | Creates `managed_link_actions` (allowlisted action enum initially `refresh_address`, `create_address`, `rotate_address`, `revoke_address`, `check_group_link`, `create_group_link`, `revoke_group_link`, `refresh_group_permissions`; component/status checks; timestamps, attempts, result, last_error; pending index) and `managed_group_publications` (`component`+`group_id` PK, `publication_authorized` default 0, `authorized_at`, `updated_at`) — explicit operator authorization separate from link existence. |
| `005_community_links_and_roles.sql` | Adds generalized community/role/provenance metadata: `groups.community_type` (default `unknown`) and `member_count_known`; `managed_links.community_type`, `join_role`, `provenance` (`managed` default), `is_managed`, `verification_state`, `availability_state`, `contributor_publication_authorized`, `public_evidence`; `managed_link_actions.join_role` and `contributor_publication_authorized`. Drops the old unique active-group index (application logic enforces one active managed link per identity/community while allowing multiple observed/discovered rows), creates `idx_managed_links_group_active`, `idx_managed_links_public` and `idx_groups_community_type`, and extends the action CHECK constraint with `set_group_link_role` and `rotate_group_link`. |
| `006_performance_indexes.sql` | Re-declares the five composite performance indexes mirrored by SQLite `schema_contract.SQLITE_PERFORMANCE_INDEXES` (`idx_messages_group_id_id`, `idx_group_review_events_group_id_id`, `idx_submitted_links_group_id_id`, `idx_group_votes_group_vote`, `idx_group_activity_group_ts`); `idx_messages_group_id_id` and `idx_group_activity_group_ts` already exist from `001`, so `IF NOT EXISTS` only adds the other three on a fresh database. |

### Table groups in PostgreSQL

The versioned schema covers: catalog/queue (`groups`, `submitted_links`,
`stats`, `messages`, `contacts`, `outbox`); notifications (`notify_*`),
activity/member/alias/review history (`group_activity`, `member_presence`,
`member_name_history`, `group_alias_links`, `group_review_events`); CLI/review
and votes (`commands`, `group_votes`); captchas/directory/scrape/export/report
bookkeeping (`captcha_pending`, `scrape_contacts`, `directory_import_runs`,
`export_rate_limits`, `user_reports`); state/read/broadcast (`bot_state`,
`read_state`, `broadcasts`); OSINT (`osint_members`, `osint_index_state`);
managed links (`managed_links`, `managed_link_actions`,
`managed_group_publications`); and migration tracking (`schema_migrations`).
Exact column types/nullability/defaults are defined in
`migrations/postgres/001`–`006`.

## Transactions and compatibility helpers

- Use `db_layer.transaction(conn)` (imported as `db_layer` in
  `bot.py`/`web_ui.py`) for multi-statement critical writes. On SQLite it issues `BEGIN IMMEDIATE`
  (unless already in a transaction, where it reuses the outer transaction) and
  commits/rolls back; on PostgreSQL it uses the pooled connection's explicit
  transaction (nested calls reuse the outer transaction and are not
  savepoints). Legacy `conn.commit()` is a no-op on the PostgreSQL wrapper and
  must not be relied on for atomic multi-statement writes. Known caveat: some
  historical multi-statement bot paths (dedup/merge, leave cascades, some
  event updates) still run outside explicit transactions and can leave partial
  state on a crash/error.
- Compatibility time functions in migration `003` are only for the crawlerbot
  database; never install them into SimpleX Chat/SimpleXMQ databases.
- Reference table definitions and indexes in `schema_contract.py` and
  `migrations/postgres/` are kept aligned; the web dashboard never reads or mutates
  SimpleX internal databases.

## Explicit SQLite-to-PostgreSQL migration tool

`migrate_sqlite_to_pg.py` migrates crawlerbot's own SQLite database only:

- Source is opened read-only (`mode=ro`) and never modified/deleted; paths
  containing `simplex-data` are refused with exit 2. It does not migrate SimpleX
  Chat/SimpleXMQ SQLite files.
- Modes: default copy (first applies migrations under `crawlerbot_migrations`,
  then holds `crawlerbot_sqlite_migration` for copy; copies common columns for
  known crawlerbot tables in deterministic order, idempotent
  `ON CONFLICT DO NOTHING` with conflicts skipped silently except the seeded
  `stats` row which updates the target `stats` row from source values, advances
  serial sequences, verifies target row counts >= source counts), `--dry-run`
  (inspect and report without connecting/writing target; still syntactically
  requires `--postgres`), and `--verify-only` (compare source/target row counts
  only; does not inspect target columns and can error on missing target tables).
  Type/nullability metadata is recorded but not fully prevalidated before
  batches commit; an unreadable password file fails before structured report
  handling in both modes.
- Options: `--sqlite PATH` (required), `--postgres DSN` (required),
  `--batch-size` 1–5,000 default 500, `--report PATH` JSON report. A session
  advisory lock (`crawlerbot_sqlite_migration`) is held for the copy; batches
  commit individually so quiesce the source for a consistent snapshot. Exit
  codes: 0 success, 1 incompatible schema/insufficient target rows/copy failure,
  2 invalid arguments/source. See [administration/migration.md](../administration/migration.md)
  for the operator procedure.
