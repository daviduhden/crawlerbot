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
   Use `db.transaction(conn)` for multi-statement writes; migrations apply each
   versioned file and its schema_migrations record atomically under an advisory
   lock; never use `SELECT` aliases in `HAVING` or SQLite-only `date()` functions.
   `executemany` batches omit `RETURNING id`. Kill unused SQLite-only helpers
   only when parity is preserved.
2. Keep SQLite/SQLCipher as the default and test both bot backends in manual CI; add non-destructive versioned SQL under `migrations/postgres/`; never edit an
   applied migration. Use `BIGSERIAL` ids, explicit constraints/indexes and UTC
   text timestamps matching existing semantics. Migration `005` adds
   `community_type`/`member_count_known` to `groups`, link role/provenance/
   verification/availability/contributor columns to `managed_links`, action
   `join_role`/contributor consent, replaces the single-active-link unique
   index with non-unique query indexes (singleton enforced in application
   logic) and extends the action check constraint; `006` adds catalog
   composite indexes. Shared SQLite compatibility statements and required
   columns live in `schema_contract.py` and are validated at bot init and in PG
   integration tests; mirror any new SQLite startup `ALTER TABLE` statements in
   a new versioned migration. Critical multi-statement bot/web writes use
   `db_layer.transaction(conn)`.
3. Keep queries parameterized and bounded; avoid ORM additions, unbounded
   result sets, `SELECT *` in new APIs and long transactions. Never use
   double-quoted SQL string literals (SQLite accepts them; PostgreSQL treats
   them as identifiers; use single quotes). `LIKE` is case-sensitive on
   PostgreSQL; use `lower(...)` where SQLite-insensitive behavior is expected.
   Normalize `chat_item_id`/`my_member_id` values consistently at read/write
   boundaries (schemas use TEXT) and convert values explicitly in migration
   tooling. Read-modify-write invariants need explicit transactions/locks or
   upserts; wrap multi-statement writes (including notify sent/outbox and link
   queue/stat updates) in `db_layer.transaction(conn)`. Migration tooling must
   preserve the seeded `stats` row values (ON CONFLICT DO UPDATE), cast
   `setval(%s::regclass, ...)`, report failures in JSON, and treat count
   verification as count-only (not content/type proof). Bounded timeouts/pools
   must clamp both lower and upper bounds, and cleanup must handle psycopg/pool
   errors without leaking connections.
4. Use separate databases/roles for crawlerbot, simplex_scraper and
   simplex_frontend; SCRAM-SHA-256 passwords from secret files; no public port.
5. For SQLite migration use `migrate_sqlite_to_pg.py --dry-run` first; keep
   source read-only and verify idempotent row counts. Reject empty table
   plans before importing the target backend, including in verify-only mode.
   Check every table for shared column names before copying any rows and report
   target type/nullability incompatibilities before committing batches where
   feasible. Preserve source `stats` values despite the seeded row. Verify-only
   checks counts, so it cannot establish schema/content compatibility. Keep
   zero-row crawlerbot tables valid and cover both cases in MigrationPlanTests.

## Relevant files
`db.py`, `schema_contract.py`, `migrations/postgres/*.sql`,
`migrate_sqlite_to_pg.py`, `postgres/init/01-databases.sh`,
`podman-compose.yml`, `docs/POSTGRESQL.md`, `docs/MIGRATION.md`.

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

## Maintenance & Continuous Learning

Before completing a change in this scope, re-read this skill, the root
`AGENTS.md` and any affected sibling skills. When SQL translation, migrations, roles, pools or optional PostgreSQL SimpleX flags change, update this skill and `docs/POSTGRESQL.md`/`docs/MIGRATION.md`. Remove stale guidance and
avoid duplicating rules owned by another skill. Report the reviewed and updated
instruction files in the final **Agent & Skills Synchronization** summary.

Run `perl scripts/validate-agent-knowledge.pl --scope worktree` for local
changes or `--scope range --base <base-ref> --head HEAD` for committed ranges.
The structural validator and its contract tests are shared across repositories;
semantic relevance still requires review. See
`docs/agent-knowledge-validation.md`.
