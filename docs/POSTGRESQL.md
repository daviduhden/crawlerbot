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
with bounded pools (`CRAWLER_DB_POOL_MAX`,
default 4), connection/statement/lock/idle-in-transaction timeouts,
autocommit connections (the SQLite-compatible `commit()`/`rollback()` methods
are no-ops), parameterized queries, hybrid rows (name and integer indexing),
and SQL compatibility translation for legacy SQLite forms (`?` placeholders,
`INSERT OR IGNORE`, `INSERT OR REPLACE`, `RETURNING id` for serial tables). Compatibility `datetime()`/`strftime()`
functions are defined in migration 003 and store UTC text timestamps matching
legacy semantics. Migrations are versioned, non-destructive and run under
`pg_advisory_lock(hashtext('crawlerbot_migrations'))`.

## Search and multilingual text

Group search preserves AND/OR/NOT/exact phrase/filter/ bounded regex semantics
and Unicode NFKD normalization. PostgreSQL stores original UTF-8 group names
and descriptions. CJK/non-Latin segmentation is not assumed from standard
dictionaries; if FTS/`pg_trgm` is introduced later it must preserve substring
semantics and remain bounded/parameterized.

## Upstream SimpleX support

At pinned snapshots:
- SimpleX Chat commit `93d90fa1555a1a34fab40f4bd12aacbfe7a3a714` (v7.2.0.0) has
  compile-time flag `client_postgres`. Default builds select SQLite/SQLCipher
  (no flag); optional PostgreSQL builds use
  `SIMPLEX_CLIENT_BACKEND=postgres` with
  `--constraint 'simplexmq +client_postgres' --constraint 'simplex-chat +client_postgres'`,
  CLI `-d postgresql://...`, `--schema-prefix`, `--pool-size`,
  `--create-schema`.
- SimpleXMQ commit `81da81c90c2c6889937968bcce7d90b324b7d2f8` has
  `client_postgres` (used by Chat) and `server_postgres` (smp-server/xftp).
  crawlerbot does not deploy SMP/XFTP; CI builds smp-server with
  `+server_postgres` to verify upstream support. Default SimpleX builds use
  the upstream SQLite/SQLCipher client store instead of `client_postgres`.
- SimpleX Chat's `cabal.project` pins that exact simplexmq commit; do not
  replace independently.

## Migration and limits

Use `migrate_sqlite_to_pg.py` for optional migration of crawlerbot's own
SQLite DB (dry-run first; read-only source; idempotent ON CONFLICT DO NOTHING;
verification; sequences).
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
