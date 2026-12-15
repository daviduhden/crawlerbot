# Operations

## Start, stop and status

```bash
./setup.sh                    # first run: creates secrets/dirs, builds, starts
./manager.sh status
./manager.sh 1                # start stack
./manager.sh 2                # graceful stop
./manager.sh 4                # status of all containers
```

`./manager.sh 6` / `7` restart a CLI and its bot together (network namespace
rule). `./manager.sh U` delegates to `./update-simplex.sh --build`.

By default the stack uses SQLite/SQLCipher files (`bot-data/crawler.db`,
`simplex-data/*.db`, `simplex-data-frontend/*.db`) and does not start the
optional PostgreSQL service. To enable optional PostgreSQL in Compose, set
`COMPOSE_PROFILES=postgres`, `CRAWLER_DB_BACKEND=postgres`,
`SIMPLEX_DB_BACKEND=postgres` and `SIMPLEX_CLIENT_BACKEND=postgres` before
building/starting; existing SQLite identities are not converted automatically.

## Optional PostgreSQL operations

- When enabled, data lives in named volume `postgres-data`; never delete it to
  force recovery. Backup with `pg_dump` while running or stop stack for
  image/volume backups. See `docs/POSTGRESQL.md`.
- Health: `podman exec crawlerbot-postgres pg_isready -U postgres -d postgres`.
- Startup failure: check PostgreSQL health first, then CLI logs. In optional
  PostgreSQL mode the entrypoint waits for PostgreSQL and Tor; it will not
  start SimpleX without them and will never create a new user/address on
  database failure.
- Migrations run under an advisory lock on bot/web startup when PostgreSQL is
  enabled. Never edit applied migration files; add a new versioned SQL file.

## Updating SimpleX snapshots

```bash
./update-simplex.sh --show
./update-simplex.sh --check      # queries official master branches
./update-simplex.sh --update     # refuses incompatible commit pairs
./update-simplex.sh --build      # rebuild images + recreate CLI pair safely
```

`--update` preserves backups in `sources/backups/`. `--build` stops bots,
recreates only CLI containers, waits for ports and restarts bots; SQLite files,
optional PostgreSQL data and identity data are never removed. Roll back by
restoring manifests from `sources/backups/` and rebuilding.

## Backup and restore

Treat as secrets:
- Default SQLite/SQLCipher files: `bot-data/crawler.db` (plus `-wal`/`-shm`),
  `simplex-data/*.db` and `simplex-data-frontend/*.db`; keep them owner-only
  and back them up with the stack stopped for consistency.
- Optional PostgreSQL databases (`crawlerbot`, `simplex_scraper`,
  `simplex_frontend`) — PostgreSQL is not SQLCipher-encrypted at rest by
  default; use encrypted storage/backups and host disk encryption.
- `secrets/` — optional PostgreSQL and dashboard passwords.
- `bot-data/exports`, `bot-data/avatars`, `simplex-data*/files` — files.

```bash
# Default SQLite/SQLCipher backup (stop stack first)
tar -C . -czf backup-sqlite-secrets.tgz bot-data/crawler.db   simplex-data simplex-data-frontend
# Optional PostgreSQL backup when the postgres profile is enabled
podman exec crawlerbot-postgres pg_dump -U postgres -Fc crawlerbot > backup-crawlerbot.dump
podman exec crawlerbot-postgres pg_dump -U postgres -Fc simplex_scraper > backup-simplex-scraper.dump
podman exec crawlerbot-postgres pg_dump -U postgres -Fc simplex_frontend > backup-simplex-frontend.dump
```

Restore only into a stopped/new deployment; never overwrite a running SimpleX
identity database to "fix" a lock. SQLite/SQLCipher files must remain secret
and are not auto-converted to PostgreSQL (see `docs/MIGRATION.md`).

## Diagnostics and recovery

- `ws_check.sh`: locked/cooldown WebSocket functional probe; restarts CLI+bot
  pair only if unhealthy after checks and verifies recovery.
- `sx_watchdog.sh`: alert-only container/health/log/disk monitor with optional
  ntfy topic/URL/proxy; no destructive action.
- CLI entrypoint: Tor readiness (and optional PostgreSQL readiness when
  enabled), graceful TERM, backoff restarts, and stops the CLI on Tor loss or
  enabled PostgreSQL loss. No journal/WAL deletion or SQL DB edits.
- Dashboard `/api/health` reports DB health only; container introspection is
  intentionally disabled (no Podman socket).
- Logs are bounded/rotated; private message content and links are redacted.

## Privacy operations

- OSINT disabled by default; enable with `OSINT_ENABLED=1` only under explicit
  policy. Manual purge: stop stack, back up, delete `osint_members`/
  `osint_index_state`/`member_presence`/`member_name_history` rows (or drop DB
  tables) deliberately.
- Retention env vars prune DMs/OSINT/activity/notifications; `/notify off all`
  deletes subscriptions/sent/outbox for that contact.
- Managed group links: use dashboard authorization + explicit actions; never
  publish private one-time invitations.

## Validation checklist (not performed by static audit)

1. Build images from pinned sources in CI; verify versions/commit manifests.
2. Verify Tor fail-closed behavior, DNS/Tor isolation and optional PostgreSQL
   profile startup in a lab.
3. Verify SimpleX CLI SQLite/SQLCipher and optional PostgreSQL schema
   creation/migrations, identity/address persistence across container recreate,
   WS events/commands and `_delete_chat_item` against the pinned snapshot.
4. Verify managed address/group link actions against CLI JSON responses and
   permission errors; confirm no automatic regeneration after revocation.
5. Verify SQLite->PostgreSQL migration on synthetic data, idempotence,
   verification and backups; never migrate SimpleX SQLite identities without
   an upstream-supported procedure.
6. Verify dashboard auth/loopback binding/CSRF/CSP/QR/i18n and no external
   requests; when PostgreSQL is enabled verify it has no public port and SCRAM
   roles are isolated.
7. Verify SQLite and PostgreSQL bot tests, integration/E2E suites and recovery
   scenarios in CI.
