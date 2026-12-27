# Migrating crawlerbot data to PostgreSQL

## crawlerbot data (SQLite to PostgreSQL)

SQLite is the default backend; migration to PostgreSQL is optional.
`migrate_sqlite_to_pg.py` migrates only crawlerbot's own SQLite database. It
opens the source read-only (`mode=ro` through a percent-encoded URI), never
modifies or deletes it, and refuses paths under `simplex-data*`.

Every mode requires at least one table from the tool's `MIGRATE_TABLES` list
to exist in the source, even if it has no rows; otherwise the command exits
with status 2 before contacting PostgreSQL and can record `invalid_source` in
the requested JSON report. Choose a report path separate from the SQLite
source. The dry-run mode performs a SQLite-only plan and exits before importing
the PostgreSQL driver or connecting to PostgreSQL, but it **still requires a
`--postgres` argument syntactically**.

### Workflow

1. **Stop writes and create a protected backup outside the repository.** Stop
   the scraper/frontend/web dashboard services or copy `bot-data/crawler.db`
   while they are stopped. Create an owner-only backup directory outside Git
   history and back up the original SQLite file, matching sidecar files,
   `secrets/` and (when OSINT was enabled) the sibling
   `bot-data/osint_roster.db`. The migration tool does not automatically read
   the separate roster file; either run it separately for OSINT data
   (`--sqlite bot-data/osint_roster.db ...`, because it includes
   `osint_members`/`osint_index_state` in `MIGRATE_TABLES`) or plan to
   re-index/rebuild OSINT data in PostgreSQL (otherwise those tables start
   empty).

   ```bash
   umask 077
   BACKUP_DIR="$HOME/crawlerbot-backups/$(date -u +%Y%m%dT%H%M%SZ)"
   install -d -m 700 "$BACKUP_DIR"
   ```

   Do not store backup archives or migration reports in the repository root;
   they can contain identity keys or personal data.

2. **Run a dry run first.**

   ```bash
   ./migrate_sqlite_to_pg.py \
     --sqlite bot-data/crawler.db \
     --postgres postgresql://crawlerbot@10.89.40.2:5432/crawlerbot \
     --dry-run \
     --report "$BACKUP_DIR/migration-plan.json"
   ```

   Inspect the reported source tables, column names and row counts. The dry
   run does not connect to PostgreSQL, so it cannot identify columns that will
   be skipped on the target. The `--postgres` value is still syntactically
   required even though it is not contacted.

3. **Apply to an empty or new PostgreSQL `crawlerbot` database from a
   reachable environment.** Use the `crawlerbot` role and database, not the
   PostgreSQL superuser. Compose PostgreSQL is internal-only at
   `10.89.40.2:5432` (no published port), so the host `127.0.0.1` example cannot
   reach it. Run the tool where `psycopg`/`psycopg-pool` from
   `requirements.txt` are installed and the internal `db` network is reachable:
   for example, a temporary Python container attached to the Compose `db`
   network with the repository/source and password secret mounted read-only and
   the backup directory mounted writable:

   ```bash
   export CRAWLER_DB_PASSWORD_FILE="$PWD/secrets/crawlerbot_db_password"
   # Inside a temporary Python container attached to the Compose db network:
   python3 migrate_sqlite_to_pg.py \
     --sqlite /work/bot-data/crawler.db \
     --postgres postgresql://crawlerbot@10.89.40.2:5432/crawlerbot \
     --batch-size 500 \
     --report /backups/migration-report.json
   ```

   Mount `$PWD` at `/work` read-only, `$BACKUP_DIR` at `/backups` writable, and
   the secret file read-only (with the same `CRAWLER_DB_PASSWORD_FILE` path
   visible inside). Host execution also needs the Python dependencies and an
   internal network route. Never publish port 5432 publicly. The password is
   read from `CRAWLER_DB_PASSWORD_FILE` when set, keeping it out of command
   arguments.

   Copy mode first applies schema migrations under
   `crawlerbot_migrations`, then:

   - Acquires a session advisory lock (`crawlerbot_sqlite_migration`) for the
     whole copy so concurrent runs do not overlap.
   - Maps only columns common to source and target, records
     `columns_skipped`, coerces values for PostgreSQL text target columns and
     records target column types/nullability in the report.
   - Verifies mappings before inserting any source rows. If a planned table has
     no common columns, it exits with status 1, reports `incompatible_schema`
     and the affected tables, and inserts no source rows; schema migrations
     may already have taken effect. Partial column matches remain valid.
   - Inserts rows per batch with individual transactions and
     `ON CONFLICT DO NOTHING`, except the seeded `stats` row whose source
     values update the target row. Existing conflicting keys are skipped
     silently by the database; the tool does not separately count or flag them,
     so compare `source_rows`, `migrated_rows` and target counts in the report.
   - Advances integer serial sequences and verifies target row counts against
     source counts. It records target column types/nullability but does not
     pre-validate all type/nullability compatibility before batches commit;
     an error can occur after earlier batches/tables were committed.

4. **Repeat safely or verify counts.** The same command can be rerun for
   resumption/idempotence. `--verify-only` compares counts only and does not
   apply migrations or modify the target schema:

   ```bash
   export CRAWLER_DB_PASSWORD_FILE="$PWD/secrets/crawlerbot_db_password"
   ./migrate_sqlite_to_pg.py \
     --sqlite bot-data/crawler.db \
     --postgres postgresql://crawlerbot@10.89.40.2:5432/crawlerbot \
     --verify-only
   ```

   Keep `CRAWLER_DB_PASSWORD_FILE` exported and run from the same reachable
   container/network context as copy mode.

   Verification fails only when a target count is lower than the source count;
   row contents and checksums are not compared. `--verify-only` still requires a
   supported source table, does not inspect target columns or apply migrations,
   and can error if a target table is missing; successful rows may retain
   planned status in the report. Always review the report; counts are not a
   content or type-compatibility proof. An unreadable `CRAWLER_DB_PASSWORD_FILE`
   fails before structured reporting in both modes: copy mode fails inside
   pool/migration setup (`sqlite3.OperationalError`), while `--verify-only`
   returns status 2 without a JSON report. A `--postgres` DSN supplied on the
   command line can contain a password; prefer the password file and review
   errors.

5. **Switch and validate.** Keep the original SQLite backup until PostgreSQL
   operation is validated. Start or recreate the optional PostgreSQL-backed
   services with `COMPOSE_PROFILES=postgres` and
   `CRAWLER_DB_BACKEND=postgres` (plus `SIMPLEX_DB_BACKEND=postgres` /
   `SIMPLEX_CLIENT_BACKEND=postgres` only for new PostgreSQL-backed SimpleX
   profiles; this tool does not migrate SimpleX identities). Changing these
   variables does not affect existing containers via `manager.sh 1`/`3`: rerun
   `./setup.sh` with the variables exported or stop attached bots and
   force-recreate the affected services with Compose as shown in
   [operations](operations.md), then verify logs/health. See
   [PostgreSQL](postgresql.md) and the
   [configuration reference](../reference/configuration.md).

## SimpleX Chat/SimpleXMQ internal databases

The pinned upstream snapshots provide `pg2sqlite.py` (PostgreSQL to SQLite)
but no supported SQLite-to-PostgreSQL identity migration. Therefore
crawlerbot **does not automatically convert** `simplex-data*/chat_chat.db` or
`chat_agent.db` to PostgreSQL: converting internal cryptographic stores risks
losing identity keys, contacts and connection state.

Options:

- Keep the default SQLCipher-capable SQLite CLI profiles
  (`SIMPLEX_DB_BACKEND=sqlite`) — the standard deployment and the only
  supported way to preserve existing SimpleX identities without an upstream
  migration.
- Create fresh optional PostgreSQL-backed SimpleX profiles (new identities and
  addresses) while preserving the old data directories as backups stored
  encrypted. Never delete the old data and never run both profiles with the
  same identity.

## Rollback and backups

Back up optional PostgreSQL databases with `pg_dump -Fc`, plus `secrets/` and
encrypted media; default crawlerbot SQLite files and SimpleX Chat
SQLCipher-capable SQLite files need their own secret backups (see
[operations](operations.md#backup-and-restore)).

To roll back a crawlerbot SQLite-to-PostgreSQL migration, point back to the
untouched SQLite file with `CRAWLER_DB_BACKEND=sqlite` and the SQLite
`SIMPLEX_*` backend settings; no source changes were made. Keep the original
SQLite file until the PostgreSQL deployment is validated.

For SimpleX snapshot updates, restore old manifests from `sources/backups/`
(or Git history) and rebuild/recreate the CLI containers while preserving
SQLCipher-capable SQLite stores or optional PostgreSQL data; never regenerate
identities to roll back. See
[building SimpleX from pinned sources](../development/building-simplex.md).
