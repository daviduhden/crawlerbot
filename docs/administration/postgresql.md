# Optional PostgreSQL

## Architecture

SQLite is the default store for crawlerbot and the SimpleX CLI profiles.
PostgreSQL 17 is optional and remains supported for deployments that need it. Enable it only
when your deployment requires it; see [installation](../../INSTALL.md) for
the initial prerequisite steps and [configuration](../reference/configuration.md)
for all backend variables.

`podman-compose.yml` defines the database behind Compose profile `postgres`.
When enabled it starts one internal-only PostgreSQL container:
`postgres:17-alpine` pinned by digest, static address `10.89.40.2` on the
internal `db` network (`10.89.40.0/24`, `internal: true`, no published port),
non-root UID/GID 70 with keep-id mapping, read-only root filesystem, dropped
capabilities, `no-new-privileges`, resource limits, and durable settings
(`fsync=on`, `full_page_writes=on`, UTC timezone, `shared_buffers=128MB`,
`max_connections=60`, slow-statement logging at 1000 ms). Data lives in the
named `postgres-data` volume.

The init script `postgres/init/01-databases.sh` runs only when an empty
`postgres-data` volume is first initialized. It creates three isolated
least-privilege roles and databases:

| Database | Role | Purpose |
|---|---|---|
| `crawlerbot` | `crawlerbot` | crawlerbot bot and dashboard tables, managed links, optional OSINT tables |
| `simplex_scraper` | `simplex_scraper` | SimpleX Chat scraper profile (`simplex_v1_chat_schema`, `simplex_v1_agent_schema` created by upstream CLI with `--create-schema`) |
| `simplex_frontend` | `simplex_frontend` | SimpleX Chat frontend profile |

Each database's `public` schema is owned by its component role, with `PUBLIC`
access revoked. Passwords come from owner-only `secrets/*` files mounted
read-only into the containers that need them (`postgres_admin_password`,
`crawlerbot_db_password`, `simplex_scraper_db_password`,
`simplex_frontend_db_password`), and are passed to PostgreSQL and clients via
password files/environment variables rather than command arguments or logs.
The container enforces `password_encryption=scram-sha-256`,
`--auth-host=scram-sha-256` and `--auth-local=trust` (host/TCP connections use
SCRAM-SHA-256; the container-local Unix socket is trusted), and the init script
verifies that all three application roles store SCRAM-SHA-256 verifiers. The
init script revokes `PUBLIC` access on the three application databases but not
on the `postgres` maintenance database. Never use the PostgreSQL superuser for
normal crawlerbot operation.

The web dashboard has access only to the `crawlerbot` role/database; SimpleX
identities, keys and CLI databases are never mounted or queried directly by
`web-ui`.

## Enabling PostgreSQL

Select the profile, crawlerbot backend and SimpleX runtime/build backends
before building and starting:

```bash
COMPOSE_PROFILES=postgres \
CRAWLER_DB_BACKEND=postgres \
SIMPLEX_DB_BACKEND=postgres \
SIMPLEX_CLIENT_BACKEND=postgres \
./setup.sh
```

- `SIMPLEX_CLIENT_BACKEND=postgres` is a build argument: the SimpleX CLI
  images must be rebuilt when switching between SQLite and PostgreSQL, and the
  runtime `SIMPLEX_DB_BACKEND` must match the backend compiled into the image
  (the entrypoint fails closed on mismatch).
- Keep these variables set for Compose or `manager.sh` operations that
  recreate containers. `manager.sh` selections `1`/`3` preserve existing
  container environment/config; after changing profile/backend variables or
  Compose environment, recreate the affected services with
  `podman-compose up -d --force-recreate --no-deps ...` (stopping attached bots
  first as described in [operations](operations.md)) or rerun `./setup.sh` with
  the variables exported. Most other documented environment variables are not
  interpolated in `podman-compose.yml` by default; add them to the relevant
  service environment and recreate the container to change them.
- Existing SQLite crawlerbot data is not converted automatically; use
  [migration](migration.md). Existing SimpleX SQLite identities cannot be
  converted by crawlerbot (see below).
- `postgres/init` runs once for a new empty volume. Changing `secrets/*` later
  does not update existing roles; rotate passwords with `ALTER ROLE` inside
  PostgreSQL and synchronize the secret files. Do not delete `postgres-data`
  to force recovery; restore from backups.
- Use `postgresql://` URIs for `SIMPLEX_DATABASE_URL` (the entrypoint's host
  extraction accepts `postgresql://` reliably; `postgres://` with an unset
  `SIMPLEX_DB_HOST` can fail host parsing despite passing the scheme check).

## Python access layer

When `CRAWLER_DB_BACKEND=postgres`, `db.py` uses psycopg 3 and psycopg-pool
(installed from `requirements.txt`) with:

- Bounded pools (`CRAWLER_DB_POOL_MAX`, default 4, clamped 1-20), pool
  acquisition timeout (`CRAWLER_DB_POOL_TIMEOUT_SECONDS`, default 5 s, clamped
  1-60 s), libpq connection timeout (the pool timeout with a 2 s minimum),
  statement timeout (`CRAWLER_DB_STATEMENT_TIMEOUT_MS`, default
  15000 ms, clamped 1000-60000 ms), lock timeout
  (`CRAWLER_DB_LOCK_TIMEOUT_MS`, default 5000 ms, clamped 500-60000 ms) and a
  30 s idle-in-transaction timeout. A DSN is required
  (`CRAWLER_DATABASE_URL` or `DATABASE_URL`); passwords can be read from
  `CRAWLER_DB_PASSWORD_FILE` and unreadable files fail closed.
- Autocommit connections by default (the SQLite-compatible `commit()` and
  `rollback()` methods are no-ops for single statements), parameterized
  queries, hybrid rows supporting both name and integer indexing, and SQL
  translation for legacy SQLite forms (`?` placeholders, `INSERT OR IGNORE`,
  `INSERT OR REPLACE` only for `bot_state` via `ON CONFLICT(key) DO UPDATE`,
  `RETURNING id` for serial tables consumed for `lastrowid`;
  `executemany` omits `RETURNING id`). `COLLATE NOCASE` is a targeted
  `LOWER(...)` rewrite; other tables using `INSERT OR REPLACE` fall back to
  plain `INSERT` so duplicates surface.
- `db.transaction(conn)` for multi-statement critical writes, which opens an
  explicit PostgreSQL transaction and rolls back on error while ordinary reads
  stay autocommit.
- Queries that avoid SQLite-only behavior; `LIKE` comparisons needing SQLite
  case-insensitivity use `lower(...)`, and migration 003 defines UTC
  `datetime()`/`strftime()` compatibility functions.

### Schema migrations

Migrations live in `migrations/postgres/` and are versioned, non-destructive
and applied per file atomically (file statements plus the `schema_migrations`
record) under `pg_advisory_lock(hashtext('crawlerbot_migrations'))` at bot
initialization and lazily on the dashboard's first database use when
PostgreSQL is enabled. Startup rejects an empty or missing migration directory.
If PostgreSQL cannot confirm lock release, the process closes the session
before returning it to the pool for replacement. The next initialization
rechecks the migration history. Pool and migration errors include exception
types and, where available, the migration filename. Keep raw driver messages
out of shared logs.

The migrations are listed below.

- `001_crawlerbot_schema.sql` — base crawlerbot tables.
- `002_managed_links_and_preferences.sql` — managed links and preferences.
- `003_sqlite_compat_functions.sql` — UTC compatibility time functions.
- `004_managed_link_actions.sql` — queued managed link actions and group
  publication records.
- `005_community_links_and_roles.sql` — community type and member-count-known
  columns, join role/provenance/verification/availability/contributor consent
  on `managed_links`, role/consent columns on `managed_link_actions`, and
  non-unique query indexes replacing the single-active-link unique index (the
  one-active-managed-link rule is enforced in application logic so multiple
  discovered links may be stored).
- `006_performance_indexes.sql` — catalog composite indexes.

`migrate_sqlite_to_pg.py` applies migrations before copying. Never edit an
applied migration file; add a new versioned SQL file. `schema_contract.py`
defines the shared required-column contract validated at bot initialization
for SQLite/PostgreSQL and in PostgreSQL integration tests; the web dashboard
and migration tool do not call the validator directly. SQLite startup applies
the shared non-destructive compatibility columns/indexes, but some schema
details still differ (for example PostgreSQL CHECK constraints, UTC text
compatibility functions, and SQLite FTS5 triggers). See the schema reference at
[../reference/database-schema.md](../reference/database-schema.md),
`migrations/postgres/` and [`schema_contract.py`](../../schema_contract.py).

## Search and multilingual text

Community search preserves AND/OR/NOT, parentheses, exact phrase,
`type:`/`role:` and bounded regex semantics with Unicode NFKD normalization
and lowercasing (no diacritic stripping). `type:` filters compare stored
normalized `community_type`; `role:` filters consult authorized public links
only, and channel contributor links require explicit additional contributor
consent. PostgreSQL stores original UTF-8 group names and descriptions. Search runs in Python over bounded rows and does not use
PostgreSQL full-text dictionaries, `pg_trgm` or CJK segmentation; if full-text
search is introduced later it must preserve substring semantics and remain
bounded and parameterized.

## Upstream SimpleX support

Inspect the current validated snapshots with `./update-simplex.sh --show` or
`sources/*.lock`; do not hardcode mutable commit hashes in deployment notes.

- SimpleX Chat has the compile-time flag `client_postgres`. Default builds
  select SQLite/SQLCipher (`--constraint 'direct-sqlcipher +openssl'`).
  Optional PostgreSQL builds set `SIMPLEX_CLIENT_BACKEND=postgres`, build with
  `--constraint 'simplexmq +client_postgres' --constraint 'simplex-chat +client_postgres'`,
  and run the CLI with `-d postgresql://...`, `--schema-prefix`, `--pool-size`
  and `--create-schema`.
- SimpleXMQ has `client_postgres` (used by SimpleX Chat) and `server_postgres`
  (for smp-server/xftp). SimpleX Chat's `cabal.project` pins the exact
  simplexmq commit; the pairwise dependency resolves `postgresql-simple ==0.7.*`
  with the GHC 9.14 base 4.22 bounds. crawlerbot does not deploy SMP/XFTP
  servers; the build matrix verifies upstream `+server_postgres` support.
- Both projects require GHC 9.14.2 and Cabal 3.16.1.0 provisioned from the
  pinned GHCup metadata commit documented in
  [building SimpleX from pinned sources](../development/building-simplex.md).
  Do not substitute other GHC/Cabal versions.
- Builds and integration tests cover both SQLite/SQLCipher and optional
  PostgreSQL client stores and smoke-test identity persistence for each.

## Migration and limits

Use [`migrate_sqlite_to_pg.py`](../../migrate_sqlite_to_pg.py) for optional
migration of crawlerbot's own SQLite database (dry-run first; read-only source
URI; schema migrations first under `crawlerbot_migrations`, then session
advisory lock `crawlerbot_sqlite_migration` for the whole copy; idempotent
`ON CONFLICT DO NOTHING` except the seeded `stats` row; per-batch transactions;
sequence advancement; count verification; optional password from
`CRAWLER_DB_PASSWORD_FILE`; `--verify-only` is read-only). A separate
`bot-data/osint_roster.db` sidecar is not migrated automatically; migrate it in
a separate tool run or re-index OSINT data.

Important limits:

- Count verification is not a content/checksum or type-compatibility proof;
  review the JSON report carefully.
- SQLite double-quoted string literals are invalid PostgreSQL identifiers;
  use single-quoted SQL literals. `LIKE` is case-sensitive on PostgreSQL (use
  `lower(...)` where SQLite case-insensitive behavior is required), and
  read-modify-write invariants need explicit transactions/locks.
- There is no official upstream migration for SimpleX Chat identity SQLite
  stores to PostgreSQL (upstream provides only pg2sqlite). Do not convert
  `simplex-data*/chat_chat.db` or `chat_agent.db` manually; keep identities on
  SQLite or create new PostgreSQL-backed profiles (new identities/addresses)
  while retaining the old data as backups stored encrypted.
- PostgreSQL does not provide SQLCipher-equivalent application-level
  encryption at rest by default. Protect data with host disk/volume
  encryption, encrypted backups and strict network/role isolation.

See [migration](migration.md) for the step-by-step workflow, safety rules and
rollback.

## Runtime limitation in PostgreSQL mode

Direct SQLite CLI-database reads used for leaving reconciliation,
missed-DM catch-up, link-token lookup and reconcile dispatch are disabled when
crawlerbot's own `CRAWLER_DB_BACKEND=postgres` (`db_layer.is_postgres()`),
regardless of the separate `SIMPLEX_DB_BACKEND`. This is a mixed-backend
limitation: crawlerbot-only PostgreSQL with SQLite CLI profiles also loses
those read-only SQLite reconciliation paths, while PostgreSQL CLI profiles
with crawlerbot SQLite could attempt to read a stale local CLI SQLite file.
Prefer matching backend modes and validate reconciliation behavior. In
PostgreSQL mode leaving status is reconciled through the official `/_groups`
API; DM recovery relies on WebSocket events (SimpleX does not replay events on
reconnect). This remains an unresolved limitation and should be revisited if
upstream exposes a structured catch-up API.

## Operations

- Health check:
  `podman exec crawlerbot-postgres pg_isready -U postgres -d postgres`.
- Backups: `pg_dump -Fc` for each of the three databases, or a stopped volume
  copy; see [operations](operations.md#backup-and-restore).
- Migrations run at bot initialization and lazily on the dashboard's first
  database use under the advisory lock.
- Backups should include database dumps plus `secrets/` (or protected role/
  globals backup); per-database `pg_dump` does not include roles/passwords.
- Startup failure: check PostgreSQL health before CLI logs; the CLI entrypoint
  waits for Tor and PostgreSQL and stops if PostgreSQL becomes unavailable,
  without creating a new identity. The readiness probe is TCP-level only and
  does not verify credentials, role permissions or schema readiness.
