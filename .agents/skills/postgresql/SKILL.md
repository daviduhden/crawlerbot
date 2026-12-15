---
name: postgresql
description: Design and review optional crawlerbot PostgreSQL schemas, migrations, SQL translation, search and least-privilege operation without changing the SQLite/SQLCipher default.
---
# PostgreSQL

## When to use
Schema/index changes, new queries, migration tooling, search adaptation, or
connection/secret/role configuration.

## Procedure
1. Check `db.py` translation rules (`?` placeholders, `INSERT OR IGNORE/REPLACE`,
   compatibility `datetime`/`strftime` functions in `003_sqlite_compat_functions.sql`).
2. Keep SQLite/SQLCipher as the default and test both bot backends in manual CI; add non-destructive versioned SQL under `migrations/postgres/`; never edit an
   applied migration. Use `BIGSERIAL` ids, explicit constraints/indexes and UTC
   text timestamps matching existing semantics.
3. Keep queries parameterized and bounded; avoid ORM additions, unbounded
   result sets, `SELECT *` in new APIs and long transactions.
4. Use separate databases/roles for crawlerbot, simplex_scraper and
   simplex_frontend; SCRAM-SHA-256 passwords from secret files; no public port.
5. For SQLite migration use `migrate_sqlite_to_pg.py --dry-run` first; keep
   source read-only and verify idempotent row counts.

## Relevant files
`db.py`, `migrations/postgres/*.sql`, `migrate_sqlite_to_pg.py`,
`postgres/init/01-databases.sh`, `podman-compose.yml`, `docs/POSTGRESQL.md`,
`docs/MIGRATION.md`.

## Mandatory requirements and common errors
Do not disable fsync/full_page_writes, use superuser for services, share
credentials, expose port 5432, or migrate SimpleX internal DBs manually. Avoid
SQLite-only functions not covered by migrations; update OSINT queries for
PostgreSQL compatibility. Always bound pools/statements and close connections.

## Checks and acceptance
`validate-python`, PG static assertions, `migrate_sqlite_to_pg.py --dry-run`,
future manual CI jobs `postgres-integration` (including `test_bot_postgres`)
and `simplex-integration` (never run tests locally). Acceptance: SQLite tests
pass and optional migrations apply under advisory lock with
schema/search/managed-link/bot tests passing on disposable PostgreSQL.

## Limitations
Compatibility functions emulate UTC text timestamps; non-ASCII full-text
segmentation needs PostgreSQL/user validation per language. See docs.
