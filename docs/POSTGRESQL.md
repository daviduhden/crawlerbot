# PostgreSQL (optional backend)

## Architecture

SQLite/SQLCipher is the default crawlerbot and SimpleX CLI store. PostgreSQL
17 is optional and remains fully supported for deployments that need it.
`podman-compose.yml` defines it behind Compose profile `postgres`; enabling
the profile starts a single internal-only PostgreSQL container on `10.89.40.2`
(network `db`, `internal: true`, no published port) with three least-privilege
roles and databases:

- `crawlerbot` / role `crawlerbot` — crawlerbot bot/web tables, managed links,
  optional OSINT tables.
- `simplex_scraper` / role `simplex_scraper` — SimpleX Chat scraper profile
  (`simplex_v1_chat_schema`, `simplex_v1_agent_schema` created by upstream CLI
  with `--create-schema`).
- `simplex_frontend` / role `simplex_frontend` — SimpleX Chat frontend profile.

Enable it with explicit backend selection and a CLI rebuild, for example:

```bash
COMPOSE_PROFILES=postgres \
CRAWLER_DB_BACKEND=postgres \
SIMPLEX_DB_BACKEND=postgres \
SIMPLEX_CLIENT_BACKEND=postgres \
./setup.sh
```

The web dashboard has access only to the crawlerbot role/database; SimpleX
identities/keys are never mounted or queried directly by web-ui. Passwords are
read from `secrets/*` files (mode 0600), supplied to Postgres initdb and to
clients via password files (never logged/args). `POSTGRES_INITDB_ARGS` and
`password_encryption=scram-sha-256` enforce SCRAM-SHA-256. `fsync=on`,
`full_page_writes=on`, UTC timezone and conservative buffers/connections are
set explicitly for a ~2 GB host; tune `shared_buffers`/`max_connections` for
larger hosts.

## Python access layer

When optional PostgreSQL is selected, `db.py` uses psycopg 3 + psycopg-pool
with bounded pools (`CRAWLER_DB_POOL_MAX`, default 4),
connection/statement/lock/idle-in-transaction timeouts, autocommit connections
by default (the SQLite-compatible `commit()`/`rollback()` methods are no-ops
for single statements), parameterized queries, hybrid rows (name and integer
indexing), and SQL compatibility translation for legacy SQLite forms (`?`
placeholders, `INSERT OR IGNORE`, `INSERT OR REPLACE`, `RETURNING id` for serial
tables; `executemany` omits `RETURNING id`). Multi-statement writes use
`db.transaction(conn)` which opens an explicit psycopg transaction (`BEGIN`/
`COMMIT`/rollback on error) while keeping ordinary reads autocommit. Migration
003 defines UTC `datetime()`/`strftime()` compatibility functions. Migrations
are versioned, non-destructive, applied per file atomically (file statements
plus schema_migrations record) under `pg_advisory_lock(hashtext('crawlerbot_migrations'))`.
Queries avoid SQLite-only `date()`/HAVING aliases, double-quoted string
literals and unsafe string-to-int CASTs; `LIKE` comparisons needing SQLite
case-insensitivity use `lower(...)`, and explicit casts are limited to
validated numeric/identifier paths. Group-graph and rank queries use
backend-neutral subqueries. Migration `005`
adds community type and member-count-known columns to `groups`, join role/
provenance/verification/availability/contributor consent to `managed_links`,
role/consent columns to `managed_link_actions`, and replaces the single-active-
link unique index with non-unique query indexes (the one-active-managed-link
rule is enforced in application logic, allowing multiple discovered links).
`006` adds catalog composite indexes; `schema_contract.py` defines the shared
required-column contract validated after migrations and at SQLite init.
SQLite applies equivalent non-destructive columns/index changes.

## Search and multilingual text

Community search preserves AND/OR/NOT/parentheses/exact phrase/type:/role:/
bounded regex semantics and Unicode NFKD normalization; type/role filters only
consult authorized public links (channel contributor requires explicit extra
consent). PostgreSQL stores original UTF-8 group names
and descriptions. CJK/non-Latin segmentation is not assumed from standard
dictionaries; if FTS/`pg_trgm` is introduced later it must preserve substring
semantics and remain bounded/parameterized.

## Upstream SimpleX support

At the pinned snapshots (GHC 9.14.2 / Cabal 3.16.1.0 line; inspect
`sources/*.lock` or `./update-simplex.sh --show` for exact commits):
- SimpleX Chat (branch `master`) has compile-time flag `client_postgres`.
  Default builds select SQLite/SQLCipher (no flag); optional PostgreSQL builds
  use `SIMPLEX_CLIENT_BACKEND=postgres` with
  `--constraint 'simplexmq +client_postgres' --constraint 'simplex-chat +client_postgres'`,
  CLI `-d postgresql://...`, `--schema-prefix`, `--pool-size`,
  `--create-schema`.
- SimpleXMQ (GHC 9.14.2-only build) has `client_postgres` (used by Chat) and
  `server_postgres` (smp-server/xftp). Its `cabal.project` pins
  simplex-chat/postgresql-simple `b82b7742b052d6a8588e03552f35e6d32a6e6d5d`
  so `postgresql-simple ==0.7.*` resolves with GHC 9.14 base 4.22 bounds.
  crawlerbot does not deploy SMP/XFTP; CI builds smp-server with
  `+server_postgres` to verify upstream support. CI builds both
  SQLite/SQLCipher and optional PostgreSQL client stores and smoke-tests
  identity persistence for each (`simplex-integration` and
  `simplex-integration-postgres`).
- SimpleX Chat's `cabal.project` pins that exact simplexmq commit; do not
  replace independently. Source builds require GHC 9.14.2 and Cabal 3.16.1.0
  from the pinned GHCUP metadata commit; see `docs/BUILDING.md`.

## Migration and limits

Use `migrate_sqlite_to_pg.py` for optional migration of crawlerbot's own
SQLite DB (dry-run first; percent-encoded read-only source URI; session
advisory lock for the whole copy; idempotent ON CONFLICT DO NOTHING except the
seeded `stats` row which is updated from source values; per-batch
transactions; sequence advancement; count verification; optional password from
`CRAWLER_DB_PASSWORD_FILE`; `--verify-only` is read-only). Count verification is
not a content/checksum or type-compatibility proof; check reports carefully.
SQLite double-quoted string literals are invalid PostgreSQL identifiers;
always use single-quoted SQL literals. `LIKE` is case-sensitive on PostgreSQL
(use `lower(...)` where SQLite case-insensitive behavior is required), and
read-modify-write invariants need explicit transactions/locks.
No official SQLite->PostgreSQL migration exists upstream for SimpleX Chat
identity SQLite stores (upstream only provides pg2sqlite); do not convert them
manually. PostgreSQL does not provide SQLCipher-equivalent application-level
encryption at rest by default; protect data with host disk encryption,
encrypted backups and strict network/role isolation. See `docs/MIGRATION.md`.

## Runtime limitation (PG mode)

Direct SQLite CLI-DB reads for leaving reconciliation and missed-DM catch-up
are disabled because PostgreSQL-backed SimpleX stores are owned by the CLI.
Leaving status is reconciled through the official `/_groups` API; DM recovery
relies on WebSocket events (SimpleX does not replay events on reconnect).
This limitation should be validated/improved if upstream exposes a structured
catch-up API.
