# Operations

Day-to-day operation of the rootless Podman Compose stack: start/stop, logs,
backups, recovery, optional PostgreSQL, SimpleX snapshot updates and
diagnostics. See [configuration](../reference/configuration.md) for environment
variables and [installation](../../INSTALL.md) for initial setup.

## Starting, stopping and status

`manager.sh` is the primary operator interface for the stack. It never removes
containers to stop them and preserves volumes and bind-mounted data.

```bash
./manager.sh              # interactive menu
./manager.sh status       # print container status and exit
./manager.sh versions     # running CLI versions, pinned manifests, upstream check
./manager.sh 1 4          # run menu selections non-interactively
```

| Selection | Action |
|---|---|
| `1` | Start all services in dependency order (Tor, optional PostgreSQL, CLIs, bots, web dashboard) |
| `2` | Graceful stop of all services (bots first, then CLIs, web, PostgreSQL, Tor); containers are preserved |
| `3` | Restart all services |
| `4` | Status table with container state; the health/WS column depends on the current Podman health format and is often blank (known script issue), so use `ws_check.sh` for a functional probe |
| `5` | Follow logs for a selected container (scraper bot, frontend bot, CLIs, web dashboard or PostgreSQL) |
| `6` | Restart the scraper CLI and scraper bot together (network-namespace safe) |
| `7` | Restart the frontend CLI and frontend bot together (network-namespace safe) |
| `U` | Rebuild SimpleX CLI images from pinned sources and recreate both CLI containers, then start both bots. Known limitation: the manager ignores the exit status of `update-simplex.sh --build` and still attempts to start bots, so check CLI/bot state and logs after `U` |
| `R` | Rebuild all Compose service images from source (`build --no-cache`, after confirmation); **known limitation:** this path does not recreate existing containers, so rebuilt images are not deployed until containers are recreated explicitly (`podman-compose up -d --force-recreate ...`) |
| `V` | Print running CLI versions, pinned source manifests (`--show`) and upstream comparison (`--check`, non-fatal) |
| `Q` | Quit |

Stop timeouts are calibrated per container: bots receive up to 35 seconds for
graceful SIGTERM shutdown, CLIs 20 seconds (PostgreSQL 30 seconds), web
dashboard 15 seconds, Tor 10 seconds. The CLI entrypoint allows up to 25 seconds
for `simplex-chat` to close its store gracefully, but manager options `6`/`7`
use `podman restart` without an explicit `-t` (Podman default 10 seconds),
`ws_check.sh` uses the default restart timeout, and `update-simplex.sh --build`
force-recreates CLIs without an explicit stop grace period. Those paths can
force-kill the CLI before its graceful shutdown window ends; where data
integrity matters, stop the container explicitly with at least 30–35 seconds
before recreating/restarting it. Start creates a missing container via Compose
when needed and otherwise uses `podman start`, keeping container-local network
namespaces and mounted data stable.

Compose only interpolates a subset of host environment variables (database
backends, profile, DSNs, `OSINT_ENABLED`, `REVIEW_INTRO_AUTO`). Other documented
settings must be added to the relevant Compose service environment and the
container recreated; see [configuration](../reference/configuration.md).
`manager.sh` selections `1`/`3` start/restart existing containers with their
existing environment; they do not apply changed Compose/`.env` settings. Recreate
the affected services explicitly after stopping the attached bots, for example:

```bash
podman stop crawlerbot-scraper crawlerbot-frontend
COMPOSE_PROFILES=postgres \
CRAWLER_DB_BACKEND=postgres \
SIMPLEX_DB_BACKEND=postgres \
SIMPLEX_CLIENT_BACKEND=postgres \
podman-compose up -d --force-recreate --no-deps postgres simplex-cli simplex-cli-frontend crawler-bot crawler-bot-frontend web-ui
podman start crawlerbot-scraper crawlerbot-frontend  # only after CLI ports are ready
```

Adjust the service list and backend variables for the change; preserve the
CLI-before-bot network-namespace order and never remove data volumes. Rebuilding
CLI images after changing `SIMPLEX_CLIENT_BACKEND` still requires
`./setup.sh`, `./update-simplex.sh --build`, or an explicit Compose build plus
recreate.

### Network namespace rule

Each bot shares its CLI container's network namespace (`network_mode:
service:simplex-cli` / `service:simplex-cli-frontend`) and reaches the CLI over
loopback. Whenever a CLI container is restarted or recreated, its bot must be
restarted too, in order:

1. Stop the bot.
2. Restart/recreate the CLI and wait for its WebSocket port (5225 scraper or
   5226 frontend).
3. Start the bot so it joins the CLI's fresh network namespace.

Restarting only the CLI leaves the bot attached to a dead namespace
("connection refused" indefinitely). Use menu selections `6`/`7`,
`update-simplex.sh --build`, or manager selection `U` to preserve this rule.

## Logs

```bash
podman logs --tail=200 -f crawlerbot-scraper
podman logs --tail=200 -f crawlerbot-frontend
podman logs --tail=200 -f crawlerbot-cli
podman logs --tail=200 -f crawlerbot-cli-frontend
podman logs --tail=200 -f crawlerbot-web-ui
podman logs --tail=200 -f crawlerbot-postgres
podman logs --tail=200 -f crawlerbot-tor
```

CLI containers log supervisor events for readiness, dependency loss, exit and
restart. The entrypoint discards raw CLI output because it can contain
WebSocket command payloads. Use health checks and the supervisor events for
diagnostics.

Bot logs also go to bounded rotating files: `logs/crawler.log` (scraper) and
`logs-frontend/crawler.log` (frontend), controlled by `BOT_LOG_LEVEL`,
`BOT_LOG_MAX_BYTES` and `BOT_LOG_BACKUP_COUNT`. Monitor scripts keep bounded
logs/state under `watchdog/` (`watchdog.log`, `ws_check.log`, `ws_state`).
Redaction is pattern-based: message bodies, invite links and common secrets
are avoided/redacted, but logs still contain operational identifiers such as
contact/group IDs, names and action IDs; restrict access accordingly.

## Backup and restore

Backups contain identity keys, database contents and secrets. Treat every
backup file as a secret: create files owner-only (`umask 077`, mode `0600`),
store them encrypted and never commit or log them.

Storage notes:

- crawlerbot's default `bot-data/crawler.db` is plain SQLite via Python's
  standard `sqlite3` module; it is **not** application-level SQLCipher-encrypted.
  Protect it with host disk encryption and strict file permissions.
- The SimpleX CLI profiles use the upstream SQLCipher-capable SQLite build by
  default; their database files under `simplex-data/` and
  `simplex-data-frontend/` are still secrets and must be backed up and
  protected.
- Optional PostgreSQL has no application-level encryption at rest by default.
  Use host or volume encryption, encrypted backups and strict network/role
  isolation.

### What to back up

- `secrets/` — PostgreSQL and optional dashboard secrets (mode `0600`).
- Default SQLite data: `bot-data/crawler.db` (plus `-wal`/`-shm`/`-journal`
  if present) and, only when OSINT was enabled, `bot-data/osint_roster.db`
  (with `-wal`/`-shm` if present). The OSINT roster is absent on a standard
  default deployment.
- SimpleX identities/files: `simplex-data/` and `simplex-data-frontend/`.
- Optional PostgreSQL databases when the `postgres` profile is enabled:
  `crawlerbot`, `simplex_scraper`, `simplex_frontend` (and the
  `postgres-data` volume if doing stopped volume/image backups). `pg_dump -Fc`
  per database does not contain PostgreSQL roles/passwords; keep `secrets/`
  (or a separately protected globals dump) with the backups.
- Named Tor state volume `tor-data` and optional media/exports:
  `bot-data/exports`, `bot-data/avatars`, `bot-data/media-host`,
  `bot-data/captcha_captures`, `bot-data/captcha_answers`,
  `simplex-data*/files`. Back up runtime/media files separately from identity
  secrets when needed.
- Write backups outside tracked repository paths (or to verified ignored
  encrypted storage); archive/dump files are not covered by all `.gitignore`
  rules. Verify archive/dump integrity before relying on them.

Retention settings are incomplete in the current implementation: media
copies, captcha images, DMs and OSINT rows follow their configured timers,
but `CAPTCHA_RETENTION_DAYS` does not clean `captcha_pending` rows/answers or
flag files. `EXPORT_MAX_AGE_HOURS` cleanup runs only in the scraper role's
prune worker, while export/source/OSINT-send files are written by the frontend;
in default Compose the scraper does not mount `bot-data/exports` at
`/app/shared-exports` (its `EXPORT_DIR` defaults there), so it cannot see or
prune those frontend files at all. Operational tables such as `broadcasts`,
`commands`, pending outbox/notify rows and import history also have no general
expiry. See [privacy known gaps](../security/privacy.md#known-data-retention-gaps).

Write every backup or migration report to an owner-only directory outside the
repository; do not rely on `.gitignore` for secret archives, dumps, reports or
identity keys. For a consistent SQLite backup, stop the stack first and include
conditional OSINT/WAL files without failing when they do not exist:

```bash
umask 077
BACKUP_DIR="$HOME/crawlerbot-backups/$(date -u +%Y%m%dT%H%M%SZ)"
install -d -m 700 "$BACKUP_DIR"
./manager.sh 2
files=(bot-data/crawler.db simplex-data simplex-data-frontend secrets)
for extra in bot-data/crawler.db-wal bot-data/crawler.db-shm \
  bot-data/crawler.db-journal bot-data/osint_roster.db \
  bot-data/osint_roster.db-wal bot-data/osint_roster.db-shm; do
  [ -e "$extra" ] && files+=("$extra")
done
tar -C . -czf "$BACKUP_DIR/sqlite-secrets.tgz" "${files[@]}"
chmod 600 "$BACKUP_DIR/sqlite-secrets.tgz"
./manager.sh 1
```

Optional PostgreSQL databases can be dumped while PostgreSQL is running with
`pg_dump` (stop the application/CLI containers first if you need a quiesced
snapshot; separate database dumps are not cross-database atomic):

```bash
umask 077
BACKUP_DIR="$HOME/crawlerbot-backups/$(date -u +%Y%m%dT%H%M%SZ)"
install -d -m 700 "$BACKUP_DIR"
podman exec crawlerbot-postgres pg_dump -U postgres -Fc crawlerbot > "$BACKUP_DIR/crawlerbot.dump"
podman exec crawlerbot-postgres pg_dump -U postgres -Fc simplex_scraper > "$BACKUP_DIR/simplex_scraper.dump"
podman exec crawlerbot-postgres pg_dump -U postgres -Fc simplex_frontend > "$BACKUP_DIR/simplex_frontend.dump"
chmod 600 "$BACKUP_DIR"/*.dump
```

### Restore

Restore only into a stopped or new deployment, never over a running SimpleX
identity database to "fix" a lock:

- Restore `secrets/` with mode `0600`; PostgreSQL roles and the dashboard
  depend on the same secret values that were used to initialize the
  deployment.
- Stop the bots, CLIs and web dashboard before restoring SQLite files; restore
  `bot-data/crawler.db` together with only the matching backup sidecar files
  (`crawler.db-wal`/`crawler.db-shm`/`crawler.db-journal`). Remove stale newer
  `bot-data/crawler.db-*` sidecar files left by the current deployment before
  starting (never touch `simplex-data*` sidecars). Verify with a read-only check
  such as `sqlite3 bot-data/crawler.db 'PRAGMA integrity_check;'` when
  `sqlite3` is available, then start the stack. Restore `simplex-data*`
  directories with owner-only permissions. Never delete SimpleX database files,
  WAL/SHM/journal files or `secrets/` to force recovery, and never regenerate
  an identity/address on a transient failure.
- For optional PostgreSQL, initialize a fresh empty `postgres-data` volume so
  the init scripts create the three databases/roles with matching secrets,
  then restore dumps while PostgreSQL stays running (the whole stack cannot be
  stopped while using `podman exec`). Do not delete or overwrite the original
  volume until the restored deployment is verified. For example, after starting
  only the database service with the profile, restore each database with:

  ```bash
  COMPOSE_PROFILES=postgres podman-compose up -d postgres
  podman exec -i crawlerbot-postgres pg_restore -U postgres --exit-on-error --dbname=crawlerbot < "$BACKUP_DIR/crawlerbot.dump"
  podman exec -i crawlerbot-postgres pg_restore -U postgres --exit-on-error --dbname=simplex_scraper < "$BACKUP_DIR/simplex_scraper.dump"
  podman exec -i crawlerbot-postgres pg_restore -U postgres --exit-on-error --dbname=simplex_frontend < "$BACKUP_DIR/simplex_frontend.dump"
  ```

  Keep clients quiesced until restores finish; `pg_dump -Fc` does not include
  roles/passwords, so keep `secrets/` (or a protected globals dump) synchronized
  with the fresh volume before starting the application containers.

SimpleX Chat SQLite/SQLCipher identity stores are not auto-converted to PostgreSQL; see
[migration](migration.md). Never overwrite or manually convert SimpleX
identity stores.

## Optional PostgreSQL operations

When the `postgres` profile is enabled:

- Data lives in the named `postgres-data` volume. Never delete it to force
  recovery; restore from backups instead. See
  [PostgreSQL](postgresql.md).
- Health check:
  `podman exec crawlerbot-postgres pg_isready -U postgres -d postgres`.
- Startup failure: check PostgreSQL health first, then CLI and bot logs. The
  CLI entrypoint waits for both Tor and PostgreSQL and refuses to start
  SimpleX without them; it never creates a new user/address on database
  failure.
- Migrations run under an advisory lock at bot initialization and lazily on
  the dashboard's first database use when PostgreSQL is enabled (not
  necessarily at web process startup). Never edit an applied migration file;
  add a new versioned SQL file.
- The migration tool does not convert SimpleX SQLite identities. See
  [migration](migration.md).

## Updating SimpleX snapshots

Source snapshots are pinned in `sources/simplex-chat.lock` and
`sources/simplexmq.lock`. Inspect and update them with `update-simplex.sh`:

```bash
./update-simplex.sh --show      # pinned commits, versions, dates and SHA-256 fingerprints
./update-simplex.sh --check     # query recorded upstream branches (network) and report compatibility
./update-simplex.sh --update    # select latest compatible pair; backup to sources/backups/
./update-simplex.sh --build     # rebuild CLI images and recreate both CLI containers
```

`--update` pairs SimpleXMQ exactly with the commit pinned by simplex-chat's
`cabal.project`, refuses incompatible pairs, and is a no-op for an unchanged
validated pair. It validates manifest structure/pin compatibility only and
does not run the full CI matrix; do not treat a local update as CI-validated.
Do not run concurrent local updates (they are not serialized and rollback can
race). `--build` preserves SQLite/PostgreSQL/identity data; it stops both bots,
recreates only the CLI containers, waits for their ports and then restarts the
bots. If CLI recreation fails after bots are stopped, the bots can remain
stopped until restarted manually. For PostgreSQL-compiled CLI deployments,
export the matching `SIMPLEX_CLIENT_BACKEND=postgres` and profile/backend
variables before rebuilding. Roll back by restoring both manifests from
`sources/backups/` or Git history and rebuilding. The build requires GHC 9.14.2
and Cabal 3.16.1.0 from the pinned GHCup metadata. See
[building SimpleX from pinned sources](../development/building-simplex.md) for
build details and snapshot policy.

## Diagnostics and recovery

- **`ws_check.sh`** — functional WebSocket probe with guarded auto-heal.
  Intended for cron every 5 minutes as the same rootless Podman user with
  `XDG_RUNTIME_DIR`/rootless session environment available. It opens a
  WebSocket inside each bot container, sends `/user`, and treats `dBException`
  / `cannot start a transaction` as a CLI zombie: it stops the bot, restarts
  the CLI, waits for the port, restarts the bot and verifies with a second
  probe. Unreachable WebSocket ports trigger an alert only (often a
  network-namespace split; fix with manager option `6` or `7`). It uses an
  exclusive lock when `flock` is available, a 30-minute per-stack cooldown and
  logs to `watchdog/ws_check.log`; notification delivery failures are ignored.
  It does not currently set `umask 077`, so `watchdog/` and its files may be
  group/world-readable if this script creates the directory first; restrict
  permissions manually or run `sx_watchdog.sh` first.
- **`sx_watchdog.sh`** — alert-only monitor; it never restarts anything.
  Intended for cron every 5 minutes as the same rootless Podman user with
  `XDG_RUNTIME_DIR`/rootless environment available. It checks the six core
  containers, CLI health, freshness of scraper/frontend bot logs (30-minute
  threshold), dashboard `WEBUI_URL` (default `http://127.0.0.1:8000/api/stats`),
  and project-filesystem usage (alerts at 95%). It writes state/logs under
  `watchdog/`. Known limitations: `/api/stats` requires Basic auth when a
  dashboard password is configured, so the default probe receives 401 and can
  report a false web-UI outage; configure an authenticated check or account for
  the alert. Optional PostgreSQL is not directly monitored; log freshness can
  false-alarm if file logging is disabled or `BOT_LOG_LEVEL` is raised; the
  heartbeat reads stats best-effort with the `sqlite3` CLI from default
  `bot-data/crawler.db` (PostgreSQL shows "stats unavailable"). The `sqlite3`
  CLI and `flock` (util-linux) are optional monitoring prerequisites; without
  `sqlite3` heartbeat stats are unavailable.
- **ntfy alerts** — both scripts accept `NTFY_TOPIC` (empty means log-only;
  treat a non-empty topic as a bearer secret), `NTFY_URL` (must be `https://`,
  default `https://ntfy.sh`) and optional `NTFY_PROXY` (for example
  `socks5h://127.0.0.1:9050` if a proxy is reachable from the host). Host-side
  ntfy traffic is clearnet unless proxied. Payloads contain aggregate
  status/counts only, never private content or links. `ws_check.sh` does not
  currently tighten its `watchdog/` files with `umask 077` and restarts its
  CLI with default Podman stop timing, so protect/check the state directory and
  allow graceful shutdown where possible.
- **CLI entrypoint** — validates options before use, waits fail-closed for Tor
  (and PostgreSQL when enabled), starts `simplex-chat` with
  `--socks-mode always` and `--smp-proxy-fallback no`, forwards TERM/INT for
  graceful shutdown, and applies bounded backoff restarts (2 s doubling to
  300 s, reset after 300 s healthy). It stops the CLI on Tor loss or enabled
  PostgreSQL loss. The Tor and PostgreSQL readiness checks are TCP probes, not
  full SOCKS/bootstrap or authenticated database queries, and Tor-loss
  detection can take roughly 20 seconds (consecutive checks); topology still
  prevents a direct clearnet route. It never directly edits, deletes or
  checkpoints SQLite databases or WAL/journal/SHM files; in PostgreSQL mode it
  passes `--create-schema` so `simplex-chat` creates/owns its schema. The
  scraper CLI shares only `bot-data/exports` for handoff/zombie flags, not
  `crawler.db`, avatars or media.
- **CLI command compatibility** — the pinned snapshots in `sources/*.lock`
  use `/_delete item <ref> <id> internal` (not legacy `_delete_chat_item`),
  `/_join #<gid>`, structured `/_send ... json` payloads and
  `/_create user <NewUser JSON>`. Verify command syntax against the pinned
  snapshot when upgrading; `ws_check.sh` probes `/user`.
- **Dashboard health** — `/api/health` reports database health only and is
  subject to the dashboard's Host/auth middleware; `/api/stats` is the more
  expensive dashboard stats endpoint used by the watchdog. Container
  introspection is intentionally disabled (no Podman socket is exposed).

## Maintenance mode

Maintenance controls are ordinary files under `bot-data/` (mapped to
`/app/data` in the bots) and are read without restarting the bot:

- **Global maintenance notice**: create
  `bot-data/maintenance_mode.enabled` containing `1` to show a notice about
  maintenance; remove the file or write `0`/`off`/`false`/`disabled`/`no` to
  disable it. Override text with `MAINTENANCE_NOTICE_TEXT`.
- **DM maintenance mode**: create `bot-data/dm_maintenance_mode.enabled`
  containing `1` so all user DMs receive only the maintenance message instead
  of normal responses. The message text lives in
  `bot-data/dm_maintenance_message.txt`, which can be edited from the web
  dashboard without restarting the bot; a built-in default is used if the file
  is absent. Environment overrides: `MAINTENANCE_MODE_FILE`,
  `MAINTENANCE_NOTICE_TEXT`, `DM_MAINTENANCE_MODE_FILE`,
  `DM_MAINTENANCE_MESSAGE_FILE`.

## Privacy operations and retention

- **OSINT member search is disabled by default.** Enable only under an
  explicit privacy policy with `OSINT_ENABLED=1` (and
  `MEMBER_INDEX_ENABLED=1`, the default secondary gate). See
  [security and privacy](../security/README.md).
- **Manual OSINT purge**: stop the stack, create an encrypted/protected backup
  outside the repository (remember that backup still contains OSINT data until
  rotated/destroyed), then deliberately delete data. In SQLite mode,
  `osint_members` and `osint_index_state` live in the separate
  `bot-data/osint_roster.db` (`OSINT_DB_PATH`) while `member_presence` and
  `member_name_history` live in `bot-data/crawler.db`. Delete the relevant rows
  or tables from each database in a transaction, checkpoint/VACUUM only after
  stopping the stack, and remove cached member files under
  `bot-data/avatars/member_*` plus temporary `osint-send` files under
  `bot-data/exports`/`bot-data/avatars` (check both locations). In PostgreSQL
  mode delete the four tables' rows from the `crawlerbot` database and remove
  the same cached/temporary files. Backups and filesystem remnants continue to
  retain data unless managed under your retention/destruction policy. Member
  profile names/bios are still scanned for links even when roster indexing is
  disabled; see [privacy](../security/privacy.md).
- **Retention controls**: `DM_RETENTION_DAYS` (0 keeps DMs indefinitely),
  `OSINT_RETENTION_DAYS`, `MEDIA_RETENTION_DAYS`, `CAPTCHA_RETENTION_DAYS`
  and `EXPORT_MAX_AGE_HOURS` are implemented with known gaps: captcha DB rows/
  answers/flags, several operational tables and default-Compose frontend
  export/source temp cleanup are not covered; group messages keep the newest
  1000 rows globally except pending/captcha knocks. See
  [privacy known gaps](../security/privacy.md#known-data-retention-gaps).
- **Notifications**: `/notify off all` deletes the contact's subscriptions,
  sent records and outbox rows. Subscribe/notify bounds are configured by
  `NOTIFY_MAX_SUBSCRIPTIONS` and `NOTIFY_MAX_PER_CONTACT_PER_HOUR` (defaults
  10 and 20). `/notify off N` leaves related `notify_sent` rows.
- **Managed community links**: use dashboard authorization plus explicit
  actions (`check_group_link`, `create_group_link`, `set_group_link_role`,
  `rotate_group_link`, `revoke_group_link`). Channels default to `observer`,
  and contributor links require explicit additional contributor consent.
  Rotating revokes the old link immediately after confirmation. Never publish
  private one-time invitations or discovered links; see
  [managed links and invitations](invitations.md).

## Operational verification checklist

Suggested runtime checks after deployment, configuration changes or upgrades.
Use synthetic data or a lab deployment rather than production identities and
real operator secrets:

1. Build images from the pinned source snapshots and verify CLI
   versions/commits/backend markers against `./update-simplex.sh --show`.
2. Verify Tor fail-closed behavior, DNS/Tor isolation and optional PostgreSQL
   profile startup (and that PostgreSQL has no published port).
3. Verify SimpleX CLI SQLite/SQLCipher and optional PostgreSQL schema creation,
   migrations, identity/address persistence across container recreation,
   WebSocket events/commands and `/_delete item ... internal` against the
   pinned CLI.
4. Exercise managed address/community link actions, including channel
   observer/contributor role mapping, conflict and role errors, explicit
   rotation and revocation, and confirm no automatic link regeneration.
5. Test SQLite-to-PostgreSQL migration on synthetic data: dry-run, copy,
   idempotent rerun, verification report and backups. Do not attempt to convert
   SimpleX SQLite identities.
6. Verify dashboard Host allowlist, Basic auth (including loopback/proxied
   clients when configured), loopback binding, CSRF/CSP/security headers, QR
   generation, localization and that the UI makes no external requests.
7. Verify backup and restore procedures, log redaction, retention pruning and
   diagnostics (`ws_check.sh`, `sx_watchdog.sh`, `manager.sh status`).
