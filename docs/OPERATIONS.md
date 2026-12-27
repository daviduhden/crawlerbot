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
./update-simplex.sh --check      # queries branches recorded in the lock manifests
./update-simplex.sh --update     # selects latest chat + its pinned simplexmq; refuses explicit mismatches
./update-simplex.sh --build      # rebuild images + recreate CLI pair safely
```

The current manifests track upstream `master` and pair simplexmq exactly with
the commit pinned by simplex-chat's `cabal.project`; use
`./update-simplex.sh --show` for the current commits, versions and SHA-256
fingerprints. Source builds require GHC 9.14.2 and Cabal 3.16.1.0 (GHCUP
metadata is pinned in `Dockerfile.simplex-cli` and CI). `--update` preserves
backups in `sources/backups/`, refuses incompatible pairs, and is a no-op for an
unchanged validated pair. `--build` stops bots, recreates only CLI containers,
waits for ports and restarts bots; SQLite files, optional PostgreSQL data and
identity data are never removed. Roll back by restoring manifests from
`sources/backups/` or Git history and rebuilding. The scheduled/manual
`update-simplex.yml` workflow resolves and validates candidates read-only and
only publishes lock changes after every reusable CI job succeeds; failed runs
leave the last validated pair intact. Audit or regenerate patches per
`patches/*/README.md`; no patches are currently needed.

## Backup and restore

Treat as secrets:
- Default SQLite/SQLCipher files: `bot-data/crawler.db` (plus `-wal`/`-shm`),
  `bot-data/osint_roster.db` (when OSINT was enabled), `simplex-data/*.db` and
  `simplex-data-frontend/*.db`; keep them owner-only and back them up with the
  stack stopped for consistency.
- Optional PostgreSQL databases (`crawlerbot`, `simplex_scraper`,
  `simplex_frontend`) — PostgreSQL is not SQLCipher-encrypted at rest by
  default; use encrypted storage/backups and host disk encryption.
- `secrets/` — optional PostgreSQL and dashboard passwords.
- `bot-data/exports`, `bot-data/avatars`, `bot-data/media-host`,
  `bot-data/captcha_captures`, `simplex-data*/files` — files. `MEDIA_RETENTION_DAYS`
  and `CAPTCHA_RETENTION_DAYS` prune old media/captcha copies; `/source` and
  export temp files follow `EXPORT_MAX_AGE_HOURS`.

```bash
# Backups contain identity keys/secrets: create them owner-only.
umask 077
# Default SQLite/SQLCipher backup (stop stack first)
tar -C . -czf backup-sqlite-secrets.tgz \
  bot-data/crawler.db bot-data/osint_roster.db \
  simplex-data simplex-data-frontend secrets
chmod 600 backup-sqlite-secrets.tgz
# Optional PostgreSQL backup when the postgres profile is enabled
podman exec crawlerbot-postgres pg_dump -U postgres -Fc crawlerbot > backup-crawlerbot.dump
podman exec crawlerbot-postgres pg_dump -U postgres -Fc simplex_scraper > backup-simplex-scraper.dump
podman exec crawlerbot-postgres pg_dump -U postgres -Fc simplex_frontend > backup-simplex-frontend.dump
chmod 600 backup-*.dump
```

Restore only into a stopped/new deployment; never overwrite a running SimpleX
identity database to "fix" a lock. SQLite/SQLCipher files must remain secret
and are not auto-converted to PostgreSQL (see `docs/MIGRATION.md`).

## Diagnostics and recovery

- `ws_check.sh`: locked/cooldown WebSocket functional probe; restarts CLI+bot
  pair only if unhealthy after checks and verifies recovery.
- `sx_watchdog.sh`: alert-only container/health/log/disk monitor with optional
  ntfy topic/URL/proxy; no destructive action.
- CLI entrypoint: validates numeric/backend options, waits for Tor (and
  optional PostgreSQL when enabled), forces `--socks-mode always` and
  `--smp-proxy-fallback no`, handles TERM gracefully, applies backoff restarts,
  and stops the CLI on Tor loss or enabled PostgreSQL loss. No journal/WAL
  deletion or SQL DB edits. The scraper CLI shares only `bot-data/exports`,
  not crawler.db/avatars/media.
- CLI command compatibility: pinned SimpleX 7.2 uses `/_delete item <ref> <id>
  internal` (not legacy `_delete_chat_item`), `/_join #<gid>`, structured
  `/_send ... json` payloads, and `/_create user <NewUser JSON>`. Verify against
  the pinned snapshot before upgrades; `ws_check.sh` probes `/user`.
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
- Managed community links (groups/channels): use dashboard authorization +
  explicit actions (`check_group_link`, `create_group_link`,
  `set_group_link_role`, `rotate_group_link`, `revoke_group_link`); channels
  default to `observer`, and contributor links need explicit contributor
  consent. Rotating revokes the old link immediately (confirmation required);
  never publish private one-time invitations or discovered links.

## Validation checklist (not performed by static audit)

1. Build images from pinned sources in CI; verify versions/commit manifests.
2. Verify Tor fail-closed behavior, DNS/Tor isolation and optional PostgreSQL
   profile startup in a lab.
3. Verify SimpleX CLI SQLite/SQLCipher and optional PostgreSQL schema
   creation/migrations, identity/address persistence across container recreate,
   WS events/commands and `/_delete item ... internal` against the pinned snapshot.
4. Verify managed address/community link actions (including channel
   observer/contributor mapping, conflict/role errors and explicit rotation)
   against CLI JSON responses and permission errors; confirm no automatic
   regeneration after revocation.
5. Verify SQLite->PostgreSQL migration on synthetic data, idempotence,
   verification and backups; never migrate SimpleX SQLite identities without
   an upstream-supported procedure.
6. Verify dashboard Host/auth/loopback binding/CSRF/CSP/QR/i18n and no external
   requests (including proxy mode where configured passwords apply to loopback);
   when PostgreSQL is enabled verify it has no public port and SCRAM roles are
   isolated.
7. Verify SQLite and PostgreSQL bot tests, integration/E2E suites and recovery
   scenarios in CI.
