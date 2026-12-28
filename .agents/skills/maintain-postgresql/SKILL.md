---
name: maintain-postgresql
description: Design and review optional crawlerbot PostgreSQL schemas, migrations, SQL translation, search and least-privilege operation without changing the SQLite default.
---
# PostgreSQL maintenance

## When to use
Schema/index changes, new queries, migration tooling, search adaptation, or
connection/secret/role configuration for the optional PostgreSQL backend.

## Procedure
1. Check `db.py` translation rules (`?` placeholders, `INSERT OR IGNORE/REPLACE`,
   compatibility `datetime`/`strftime` functions in
   `003_sqlite_compat_functions.sql`). Use `db.transaction(conn)` for
   multi-statement writes; migrations apply each versioned file and its
   `schema_migrations` record atomically under an advisory lock. Never use
   `SELECT` aliases in `HAVING` or SQLite-only `date()` functions, and
   `executemany` batches omit `RETURNING id`. Remove unused SQLite-only
   helpers only when parity is preserved.
2. Keep SQLite as crawlerbot's default store (plain Python `sqlite3`;
   SimpleX CLI profiles use the upstream SQLCipher-capable SQLite build) and
   keep both backends covered by manual CI. Add non-destructive versioned SQL
   under `migrations/postgres/`
   (`001`–`006` currently); never edit an applied migration. Use `BIGSERIAL`
   ids, explicit constraints/indexes and UTC text timestamps matching existing
   semantics. Migration `005` adds `community_type`/`member_count_known` to
   `groups`, link role/provenance/verification/availability/contributor
   columns to `managed_links`, action `join_role`/contributor consent,
   replaces the single-active-link unique index with non-unique query indexes
   (singleton enforced in application logic) and extends the action check
   constraint; `006` adds catalog composite indexes. Shared SQLite
   compatibility statements and required columns live in `schema_contract.py`
   and are validated at bot init and in PostgreSQL integration tests; mirror
   any new SQLite startup `ALTER TABLE` statements in a new versioned
   migration. Wrap new multi-statement writes in `db_layer.transaction(conn)`
   and review existing legacy multi-statement paths for partial-state risk
   (not every historical write is wrapped).
3. Keep queries parameterized and bounded; avoid ORM additions, unbounded
   result sets, `SELECT *` in new APIs and long transactions. Never use
   double-quoted SQL string literals (SQLite accepts them; PostgreSQL treats
   them as identifiers; use single quotes). `LIKE` is case-sensitive on
   PostgreSQL; use `lower(...)` where SQLite-insensitive behavior is expected.
   Normalize `chat_item_id`/`my_member_id` values consistently at read/write
   boundaries (schemas use TEXT) and convert values explicitly in migration
   tooling. Read-modify-write invariants need explicit transactions/locks or
   upserts; wrap multi-statement writes (including notify sent/outbox and link
   queue/stat updates) in `db_layer.transaction(conn)`. Keep PostgreSQL search
   parity with `community_search.py`/bot/web behavior: search runs in Python
   over bounded rows with NFKD normalization and lowercasing, not PostgreSQL
   full-text dictionaries, `pg_trgm` or CJK segmentation; preserve substring
   semantics and bounded parameterized queries.
4. Migration tooling and dry-run/verify-only/count-only limitations: preserve
   the seeded `stats` row values (`ON CONFLICT DO UPDATE`), cast
   `setval(%s::regclass, ...)`, report failures in JSON, and treat count
   verification as count-only (not content/type proof). Bounded timeouts/pools
   must clamp both lower and upper bounds, and cleanup must handle psycopg/pool
   errors without leaking connections. For SQLite migration use
   `migrate_sqlite_to_pg.py --dry-run` first; keep the source read-only and
   verify idempotent row counts. Reject empty table plans before importing the
   target backend, including in verify-only mode. Check every table for shared
   column names before copying any rows; the current tool records target
   types/nullability and aborts before copy only on no-common-columns tables,
   so type/nullability failures can occur after earlier batches commit and
   conflicts are skipped silently. Preserve source table values despite seeded
   rows, verify-only checks counts only (and can error on missing target
   tables), keep zero-row crawlerbot tables valid, and cover both cases in
   `MigrationPlanTests`.
5. Use separate databases/roles for `crawlerbot`, `simplex_scraper` and
   `simplex_frontend`; SCRAM-SHA-256 passwords from secret files; no public
   port. PostgreSQL init reads secret files and passes values through exported
   environment variables for `psql \getenv`, never argv. Do not use a
   superuser for services or share credentials.

## Relevant files and canonical docs
`db.py`, `schema_contract.py`, `migrations/postgres/*.sql`,
`migrate_sqlite_to_pg.py`, `postgres/init/01-databases.sh`,
`podman-compose.yml`, `tests/test_db_translation.py`,
`tests/test_postgres_integration.py`, `tests/test_bot_postgres.py`.

Read [PostgreSQL](../../../docs/administration/postgresql.md),
[migration](../../../docs/administration/migration.md) and
[database schema](../../../docs/reference/database-schema.md). See
[maintain-search](../maintain-search/SKILL.md) for search policy and
[invitation-management](../invitation-management/SKILL.md) for link schema.

## Mandatory requirements and common errors
Do not disable fsync/full_page_writes, use superuser for services, share
credentials, expose port 5432, or migrate SimpleX internal DBs manually. Avoid
SQLite-only functions not covered by migrations; update OSINT queries for
PostgreSQL compatibility. Always bound pools/statements, clamp timeout bounds
and close connections without leaks. Never edit an applied migration or rely
on count verification as content proof. Known caveats to check when touching
this area: direct CLI SQLite reads are disabled by crawlerbot's own
`CRAWLER_DB_BACKEND=postgres` even in mixed modes, address-action dedupe has a
PostgreSQL race without a unique backend constraint. Reject missing or empty
migration directories and require a positive
`pg_advisory_unlock` result before reusing a migration session. Close an
uncertain session before returning it to the pool for replacement. Keep
connection timeouts bounded and driver text out of pool/migration diagnostics.

## Checks and acceptance
Run static checks per [validation](../../guidelines/validation.md), including
`python3 scripts/ci/check-compose.py podman-compose.yml`, Python syntax/Ruff
checks and catalog validation when strings change. Do not run tests locally;
manual CI jobs `postgres-integration` (including `test_bot_postgres`) and
`simplex-integration`/`simplex-integration-postgres` validate migrations and
bot behavior. Acceptance: SQLite tests pass and optional migrations apply
under the advisory lock with schema/search/managed-link/bot tests passing on a
disposable PostgreSQL instance.

## Limitations
Compatibility functions emulate UTC text timestamps; CJK/Unicode substring
behavior and any future full-text feature need explicit PostgreSQL validation.
Local static inspection cannot prove migration semantics, role permissions or
pool behavior; leave those to CI and never touch operator databases.

## Maintenance & Continuous Learning
Re-read this skill, [AGENTS.md](../../../AGENTS.md) and related search/link
skills before changing translation rules, migrations, roles, pools or optional
PostgreSQL SimpleX flags. Update this skill together with
[postgresql.md](../../../docs/administration/postgresql.md),
[migration.md](../../../docs/administration/migration.md) and
[database-schema.md](../../../docs/reference/database-schema.md). Run
`perl scripts/validate-agent-knowledge.pl --scope worktree`, follow
[knowledge maintenance](../../guidelines/knowledge-maintenance.md), and report
the **Agent & Skills Synchronization** outcome.
