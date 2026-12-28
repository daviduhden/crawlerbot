# Scripts and maintenance tools

This reference covers operator scripts in the repository root and
`scripts/ci/`. For deployment and operational procedures, see
[INSTALL.md](../../INSTALL.md) and the
[administration overview](../administration/README.md). Run scripts from the
repository root; most expect the default rootless Podman Compose layout.

## Root scripts

### `setup.sh`

First-run installer (no command-line options):

- Requires `podman` and either `podman-compose` or `podman compose`; never
  downloads remote installers.
- Creates `simplex-data`, `simplex-data-frontend`, `bot-data`,
  `bot-data/exports`, `bot-data/avatars`, `logs`, `logs-frontend`, `secrets`
  and `postgres/init` with restrictive permissions/umask.
- Generates missing secrets (`postgres_admin_password`,
  `crawlerbot_db_password`, `simplex_scraper_db_password`,
  `simplex_frontend_db_password`) as 48-hex random values in mode `0600`;
  preserves existing non-empty secret files (re-tightening mode) and never
  regenerates them. If `WEBUI_PASSWORD` is set and `secrets/webui_password`
  is not yet non-empty, imports it once with mode `0600`.
- Validates the pinned commit hashes in `sources/*.lock`, fetches upstream
  `simplex-chat` `cabal.project` over HTTPS for the pinned commit, and runs
  `scripts/ci/verify-sources.py` to confirm the SIMPLEXMQ pin compatibility.
- Runs `podman-compose up -d --build` (or `podman compose`). The first build
  compiles SimpleX from source and needs network access and time; runtime
  SimpleX traffic is Tor-only.

### `manager.sh`

Interactive stack manager and non-interactive menu runner. Services managed:
`tor`, optional `postgres` profile, `simplex-cli` (scraper WS 5225),
`crawler-bot` (scraper role), `simplex-cli-frontend` (frontend WS 5226),
`crawler-bot-frontend` (frontend role) and `web-ui` (port 8000).

Usage:

```sh
./manager.sh              # interactive menu
./manager.sh 1 3 5        # run menu selections in order
./manager.sh status       # status and exit
./manager.sh versions     # pinned/upstream version comparison
```

Menu selections: `1` Start all (ensures containers and waits for Tor/CLI
ports; respects optional PostgreSQL profile; starts existing containers with
their old environment), `2` Stop all (graceful `podman stop` with calibrated
timeouts, preserving containers/volumes), `3` Restart all (preserves existing
container configuration), `4` Status (container state; health/WS column is
often blank due current Podman health format, and it is not a functional WS
probe), `5` Logs (follow; choose scraper/frontend bot, CLI, CLI-frontend,
web-ui or PostgreSQL), `6` Restart CLI scraper + bot (netns-safe; uses Podman
default restart timeout), `7` Restart CLI frontend + bot (netns-safe; same),
`U` Update SimpleX CLI binary (runs `./update-simplex.sh --build`, ignoring its
exit status and always attempting to start bots), `R` Rebuild all Compose
service images from source (confirmation; stop, compose build `--no-cache`,
start), `V` Pinned snapshots vs the recorded upstream branches (runs `--show`
and non-fatal `--check`), `Q` Quit. It never removes containers to stop them.
Known limitations: `R` does not recreate existing containers, so rebuilt images
are not deployed until containers are recreated explicitly; `manager.sh 1/3`
do not apply changed Compose/`.env` environment. Stop timeouts are 20 s for
CLIs (35 s bots, 15 s web dashboard, 10 s Tor, 30 s PostgreSQL), while options
`6`/`7`/`ws_check.sh` use the shorter Podman restart default and
`update-simplex.sh --build` recreates CLIs without explicit stop grace, all
shorter than the entrypoint's 25 s graceful shutdown allowance.

### `update-simplex.sh`

Manages pinned upstream SimpleX Chat/SimpleXMQ snapshots and CLI image rebuild.
Usage:

```sh
./update-simplex.sh --show
./update-simplex.sh --check
./update-simplex.sh --update [--chat-commit <40-hex>] [--mq-commit <40-hex>]
                             [--chat-branch <branch>] [--mq-branch <branch>]
./update-simplex.sh --build
./update-simplex.sh --update --build
```

- `--show`: print commits, versions, branches, snapshot dates and recorded
  build-file SHA-256 fingerprints from `sources/simplex-chat.lock` and
  `sources/simplexmq.lock`.
- `--check`: read-only project check that queries the recorded upstream
  branches over GitHub HTTPS and reports newer commits and whether upstream
  `simplex-chat` pins the latest `simplexmq`; does not modify files.
- `--update`: validates 40-hex commits and compatibility (simplexmq derived
  from simplex-chat's `cabal.project`; explicit `--mq-commit` mismatches are
  refused), writes timestamped backups under `sources/backups` and applies
  both locks with restore-on-exception rollback (not fully crash-atomic and
  not safe for concurrent local updates), and does not build/restart. It checks
  manifest structure/pin compatibility only, not full source integrity or the
  CI matrix. Branch overrides are validated Git branch names.
- `--build`: builds CLI images from current pinned locks, stops both bots,
  force-recreates only the CLI containers while preserving PostgreSQL and
  bind-mounted data (accepts `podman-compose` or `podman compose`), waits for
  ports, then starts bots per netns rules. If recreation fails after bots stop,
  bots can remain stopped until manually restarted. Preserve
  `SIMPLEX_CLIENT_BACKEND` and profile/backend envs for PostgreSQL rebuilds.
  `--update --build` combines both.
- `--help`/`-h` prints usage. Never uses floating `master` commits in builds;
  the pinned toolchain line is GHC 9.14.2 / Cabal 3.16.1.0.

### `ws_check.sh`

Functional bot-to-CLI WebSocket check intended for cron (example every 5
minutes) as the same rootless Podman user with `XDG_RUNTIME_DIR`/rootless
session environment available. Runs inside each bot container (sharing the CLI
netns), opens a WebSocket to the local CLI port and sends `/user`. If the
response shows a zombie CLI transaction/sqlite-style failure, it restarts the
CLI container and its bot (netns-safe pair) and verifies with a second probe;
if TCP/WS is unreachable it alerts only. Uses `flock` (util-linux) on
`watchdog/ws_check.lock` when available to avoid overlapping runs and a
30-minute per-stack cooldown marker; logs to `watchdog/ws_check.log`.
Notification delivery failures are ignored; the script does not set `umask 077`
and may create `watchdog/` with default permissions.

Notifications are controlled by environment: `NTFY_TOPIC` (empty = log-only;
URL-safe `A-Za-z0-9_-`, max 64 chars), `NTFY_URL` (default
`https://ntfy.sh`, must be `https://`), and optional `NTFY_PROXY`
(passed to curl as `--proxy`, for example `socks5h://127.0.0.1:9050`).
Without `NTFY_PROXY`, alert delivery goes directly to ntfy over the host's
clearnet connection; use a proxy/Tor if host clearnet metadata exposure is a
concern. HTTPS is enforced; delivery failures are ignored so probing still
completes. Known caveats: `ws_check.sh` does not tighten its `watchdog/` files
with `umask 077`, and its CLI restart uses default Podman stop timing (which
can preempt graceful store shutdown).

### `sx_watchdog.sh`

Alert-only stack health monitor intended for cron (every 5 minutes); it never
restarts anything. Checks that the six core containers (`tor`, both CLIs, both
bots, `web-ui`) are running, both CLIs healthy, scraper/frontend bot logs are
fresh (30-minute staleness threshold), the dashboard `/api/stats` endpoint
answers at `WEBUI_URL` (default `http://127.0.0.1:8000/api/stats`), and the
project filesystem is below 95% usage. Optional `crawlerbot-postgres` is not
required for the default liveness check. State/logs live in `watchdog/`
(`state`, `last_heartbeat`, `watchdog.log`, private permissions). Sends
DOWN/RECOVERY/HEARTBEAT/MONITOR notifications through ntfy with the same
`NTFY_TOPIC`/`NTFY_URL`/`NTFY_PROXY` validation; the default `https://ntfy.sh`
delivery is clearnet unless `NTFY_PROXY` is configured. The daily heartbeat's
best-effort stats read the default SQLite `bot-data/crawler.db`; optional
PostgreSQL deployments show "stats unavailable" there unless a compatible file
exists. Known caveats: default `WEBUI_URL` (`/api/stats`) fails with 401 when
dashboard Basic auth is enabled, causing a false web-UI alert; file-log
freshness alerts false-trigger if logging is disabled or level raised;
optional PostgreSQL is not directly monitored; cron must run as the same
rootless Podman user with proper session/XDG environment.

### `entrypoint-cli.sh`

PID 1 entrypoint/supervisor for the SimpleX CLI containers (`simplex-cli` and
`simplex-cli-frontend`). It validates numeric/environmental options
(`SIMPLEX_PORT`, `SIMPLEX_DB_PORT`, `TOR_PORT`, `TOR_HOST`,
`SIMPLEX_DB_POOL_SIZE` 1–20, `SIMPLEX_SCHEMA_PREFIX`), verifies the baked
client backend marker matches the selected `SIMPLEX_DB_BACKEND` (SQLite default
or PostgreSQL), waits for the Tor SOCKS port before starting `simplex-chat`
(fail-closed; PostgreSQL TCP is also waited on in PostgreSQL mode), supervises
and respawns `simplex-chat`, forwards SIGTERM gracefully, and checks/removes
bot-written zombie restart flags and restarts `simplex-chat` when triggered. It
never creates identities or directly modifies, deletes or checkpoints SimpleX
SQLite databases/WAL/SHM/journal files; the legacy `CLEAN_CLI_SENT_ON_START`
variable is ignored with a warning. In PostgreSQL mode it passes
`--create-schema` so `simplex-chat` (not the shell script) creates/owns its
schema. Known caveats: Tor/PostgreSQL
readiness checks are TCP probes (not SOCKS bootstrap or authenticated DB
queries), Tor-loss detection requires consecutive checks (~20 s), and
`--host-mode public` selects preferred public SMP relay hostnames while all
relay traffic still uses Tor SOCKS; the separately configured local CLI
WebSocket listener bind should be validated as loopback/isolated because the
`db` network is shared.

### `scrape_external_crawler.py`

One-shot helper that connects to the local SimpleX CLI WebSocket, sends `/all`
to an external crawler/directory bot contact, follows `Next page:` pagination
and queues extracted group/channel links through the bot submission path. It
validates loopback WebSocket URLs only, filters items to the requested contact,
and treats remote text as untrusted (only normalized pagination commands and
extracted links affect state). Options: required `--contact-id`, `--ws-url`
(default `ws://127.0.0.1:5225`), `--page-size` 1–50 default 10, `--max-pages`
0–10,000 default 0 (unlimited), `--idle-done-seconds` 5–3,600 default 90 and
`--source` (accepted for compatibility; saved source tag currently uses the
contact id). It is not part of the default Compose stack.

### `migrate_sqlite_to_pg.py`

Explicit crawlerbot SQLite-to-PostgreSQL migration tool (see
[database schema reference](database-schema.md#explicit-sqlite-to-postgresql-migration-tool)
and [migration guide](../administration/migration.md)). Compose PostgreSQL is
internal-only at `10.89.40.2:5432`; run copy/verify from a reachable
host/container context (with `requirements.txt` and password file available),
never by publishing port 5432. Usage:

```sh
BACKUP_DIR="$HOME/crawlerbot-backups/$(date -u +%Y%m%dT%H%M%SZ)"
install -d -m 700 "$BACKUP_DIR"
./migrate_sqlite_to_pg.py --sqlite bot-data/crawler.db \
    --postgres postgresql://crawlerbot@10.89.40.2:5432/crawlerbot \
    --dry-run --report "$BACKUP_DIR/migration-plan.json"

./migrate_sqlite_to_pg.py --sqlite bot-data/crawler.db \
    --postgres postgresql://crawlerbot@10.89.40.2:5432/crawlerbot \
    --batch-size 500 --report "$BACKUP_DIR/migration-report.json"
```

Options: `--sqlite` (required, read-only; refuses paths containing
`simplex-data`), `--postgres` (required even with `--dry-run`), `--dry-run`
(report only, no target connection/writes), `--verify-only` (row-count
comparison only), `--batch-size` 1–5,000 default 500, `--report` JSON report
path. Copy mode applies migrations, copies common columns for known crawlerbot
tables idempotently (conflicting keys are skipped silently), advances serial
sequences and verifies target counts; see the guide for consistency, type/
nullability and verify-only caveats. Known limitations: an unreadable
`CRAWLER_DB_PASSWORD_FILE` in copy mode may fail before the structured report
path, and `--verify-only` can error on missing target tables and reports
counts only. Exit codes 0/1/2 for normal handled outcomes.

## CI and static-check scripts (`scripts/ci/`)

### `simplex_sources.py`

Python helper for pinned SimpleX revision resolution/validation; subcommands:

- `resolve`: resolve candidate revisions and write lock files to an output
  directory. Options: `--chat-lock`, `--mq-lock`, `--chat-branch`,
  `--mq-branch`, `--chat-commit`, `--mq-commit`, `--snapshot-date`,
  `--output-dir` (required), `--github-output`, `--summary`. Checks
  immutable 40-hex commits, resolves branch heads via `git ls-remote` or uses
  supplied 40-hex commits, validates that simplex-chat `cabal.project` pins
  simplexmq, records SHA-256 hashes of upstream build files and writes
  candidate manifests.
- `apply`: apply candidate lock files into `sources/` with restore-on-
  exception rollback (not fully crash-atomic). Options:
  `--candidate-dir` (required), `--chat-lock`, `--mq-lock`,
  `--expected-chat-commit`, `--expected-mq-commit`,
  `--base-chat-lock-sha256`, `--base-mq-lock-sha256` (expected-base guards
  prevent most concurrent-update races).
- `validate`: validate lock manifest structure, mutual dependency compatibility
  and patch-list syntax. Options: `--chat-lock`, `--mq-lock`. It does not
  inspect patch files or upstream file digests; use `verify-sources.py` and
  strict source preparation for those.
- `pin <cabal_project>`: print the simplexmq 40-hex commit pinned in a
  `cabal.project`.
- `verify-candidate` checks both candidate manifests. Supply
  `--expected-chat-commit`, `--expected-mq-commit`, `--expected-chat-sha256`
  and `--expected-mq-sha256` from resolution. Override paths with
  `--chat-lock` and `--mq-lock` when verifying downloaded files in staging.

### `verify-sources.py`

Positional arguments: `chat_lock`, `cabal_project`,
`expected_simplexmq_commit`. Checks that simplex-chat's lock declares the
expected simplexmq commit, that `cabal.project`'s source-repository-package
stanza pins exactly that commit, and always verifies the recorded
`cabal.project` SHA-256 digest against the chat lock. Optional `--mq-lock`
plus `--chat-cabal`, `--mq-project`, `--mq-cabal` (all four together) enable
full integrity verification, adding lock consistency plus the remaining three
upstream build-file digests. Exit codes: `2` usage error, `1`
missing/mismatched/invalid pin or digest, `0` OK.

### `prepare-simplex-source.sh`

```sh
scripts/ci/prepare-simplex-source.sh <name> <url> <40-hex-commit> <target-dir> \
    [--patches <dir>] [--metadata <file>]
```

Supported names are `simplex-chat` and `simplexmq` with their exact official
GitHub URLs. Fetches the exact commit shallowly into a fresh temporary tree,
checks the requested revision and Cabal files against the matching lock,
initializes pinned submodules, checks clean tree/submodule status, validates
and applies the strict optional patch series declared in
`sources/<name>.lock` in deterministic filename order using `git apply
--check` then `git apply --index` (no fuzz/reverse/partial; no `|| true`),
rejects `.rej`/`.orig` artifacts and patched fingerprinted build files
(`cabal.project`/`.cabal`), writes optional provenance metadata (Git `tree`
object hash, `index_sha256`, per-patch/`patch_series_sha256` and submodule
commit/path entries), and installs the prepared tree only after all checks
pass, restoring a previous target on normal failure (tree+metadata
installation is not fully crash-atomic). The normal invocation requires the
four positional arguments; `--help` alone currently prints usage and exits `2`
because the argument-count check runs first.

### `build-simplex-source.sh`

```sh
SIMPLEX_CLIENT_BACKEND=sqlite scripts/ci/build-simplex-source.sh [OUT_DIR]
```

`OUT_DIR` defaults to `$ROOT_DIR/out-simplex` in the repository root (not the
caller's current directory); `SIMPLEX_CLIENT_BACKEND` is `sqlite` (default;
SQLCipher/OpenSSL client store) or `postgres` (`+client_postgres`). Requires or
ensures exact GHC `9.14.2` and Cabal `3.16.1.0`: active matching GHC/Cabal are
checked by exact version; otherwise GHCup 0.2.6.2 is provisioned, but an
existing `ghcup` binary is trusted without version/checksum verification and
only a freshly downloaded GHCup binary is checksum-verified. Prepares verified
source trees via `prepare-simplex-source.sh`, builds `simplex-chat` from source
(never prebuilt release binaries) and builds `smp-server` with
`+server_postgres` for upstream PostgreSQL verification, then installs
binaries, version/backend metadata and `SHA256SUMS` into `OUT_DIR` with
rollback on normal failure. Intended for CI/dev source builds; it contacts
upstream GitHub/Hackage/Cabal/GHCup over the network. Prepared `simplexmq`
patches currently feed `smp-server`, not the `simplex-chat` Cabal client
build.

### `start-test-postgres.sh`

On a fresh GitHub Actions runner, pass `crawlerbot_test` or `simplex_test`.
The script starts local PostgreSQL, creates the unprivileged `crawler_ci`
owner and its disposable database, verifies login and sets a masked random
`PGPASSWORD` for subsequent steps. Each job gets a separate runner.

### `test-simplex-local.sh`

Isolated local smoke test for a built `simplex-chat` binary. Environment
variables include `SIMPLEX_BIN` (default `./simplex-chat`), `SIMPLEX_TEST_BACKEND`
(`sqlite` by default or `postgres`) and `PGPASSWORD` (required for the disposable
`crawler_ci` role in PostgreSQL mode). The test uses dummy loopback SMP,
XFTP and SOCKS endpoints. It checks the structured address response and
never joins groups or contacts public SimpleX servers. SQLite mode uses temporary files and a synthetic
SQLCipher test key to verify encryption capability and identity persistence
across restart. PostgreSQL mode assumes a disposable local PostgreSQL at
`127.0.0.1:5432` database `simplex_test`, creates a unique test schema, and
drops it in cleanup. Temporary directories are cleaned up on exit.

### `check-compose.py`

Static assertion for container topology (uses PyYAML). Argument: optional
compose file path (default `podman-compose.yml`). Validates required services
(`tor`, `postgres`, `simplex-cli`, `simplex-cli-frontend`, `crawler-bot`,
`crawler-bot-frontend`, `web-ui`), internal-only networks, baseline hardening
for every service (no host networking/privileged, read-only rootfs, drop ALL
caps, no-new-privileges, no container socket mounts, memory/PID limits), SimpleX
CLIs not on egress network, PostgreSQL behind optional `postgres` profile with
no published ports and file secrets, no hard dependency on PostgreSQL, and
web-ui loopback-only binding/default SQLite. Exit 0 on pass, 1 with errors on
stderr.

### `check-github-security.py`

No command-line arguments. Statically asserts versioned GitHub configuration:
workflow triggers (manual-only except `update-simplex.yml` schedule/dispatch
and reusable `ci.yml` `workflow_dispatch`/`workflow_call`), least-privilege
top-level/job permissions (write only on SARIF upload or update publish job),
full commit SHA action pins with version comments, disabled checkout credential
persistence, timeouts/concurrency, Dependabot ecosystems, security policy and
private-reporting links, and ignore patterns for local key/env material. Exit
0 on pass, 1 with errors.

## Script/tooling caveats

`check-compose.py`, `check-github-security.py` and YAML parsing require the
`PyYAML` package from `requirements-dev.txt`; `check-compose.py` does not
inspect every hardening detail or long-form volume syntax; CI `quality` does
not run `actionlint`. Its syntax check covers root, CI and test Python files.
