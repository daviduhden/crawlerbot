# Migration to optional PostgreSQL

## Crawlerbot data (SQLite -> PostgreSQL)

SQLite/SQLCipher is the default; migration to PostgreSQL is optional.
`migrate_sqlite_to_pg.py` migrates only crawlerbot's own SQLite database. It
opens the source read-only (`mode=ro`), never deletes/overwrites it, and refuses
paths under `simplex-data*`.

Workflow:
1. Stop writes (stop scraper/frontend/web) or use a consistent SQLite backup.
2. Test first:
   `./migrate_sqlite_to_pg.py --sqlite bot-data/crawler.db --postgres <DSN> --dry-run --report /tmp/migration-plan.json`
   Inspect tables, row counts, skipped columns and warnings.
3. Apply to an empty/new PostgreSQL crawlerbot database (migrations run under
   advisory lock; rows inserted transactionally per batch with
   `ON CONFLICT DO NOTHING`; serial sequences advanced; target counts verified).
4. Repeat the same command safely for resumption/idempotence; only counts lower
   than source fail verification. Original SQLite file remains untouched.
5. Keep the original SQLite backup until PostgreSQL operation is validated.

The target role should own the optional crawlerbot PostgreSQL database. Do not
use the PostgreSQL superuser for normal crawlerbot operation. After migrating,
run the optional PostgreSQL stack with `COMPOSE_PROFILES=postgres` and
`CRAWLER_DB_BACKEND=postgres` (and `SIMPLEX_DB_BACKEND=postgres` /
`SIMPLEX_CLIENT_BACKEND=postgres` only if migrating SimpleX separately; that
is not supported by this tool).

## SimpleX Chat / SimpleXMQ internal databases

The pinned upstream snapshots provide `pg2sqlite.py` (PostgreSQL -> SQLite) but
no supported SQLite -> PostgreSQL identity migration. Therefore crawlerbot
**does not automatically convert** `simplex-data*/chat_chat.db` or
`chat_agent.db` to PostgreSQL: doing so could lose cryptographic identity
keys/contacts/connection state. Options:
- Keep the default SQLite/SQLCipher profiles (`SIMPLEX_DB_BACKEND=sqlite`) —
  the standard deployment and the only supported way to preserve existing
  SimpleX identities without an upstream migration; or
- Create fresh optional PostgreSQL-backed SimpleX profiles (new
  identities/addresses) while preserving the old data directories as encrypted
  backups; never delete them and never run both profiles with the same identity.

## Rollback and backups

Back up optional PostgreSQL databases with `pg_dump -Fc` and secrets/encrypted
media (default SQLite/SQLCipher files need their own secret backups). To roll
back a crawlerbot SQLite->PostgreSQL migration, point back to the untouched
SQLite file with `CRAWLER_DB_BACKEND=sqlite`; no source changes were made. For
SimpleX snapshot updates, restore old manifests from `sources/backups/` and
rebuild/recreate CLI containers while preserving SQLite/SQLCipher files or
optional PostgreSQL data; never regenerate identities to roll back.
