# Configuration and environment variables

crawlerbot is configured through environment variables, primarily in
`podman-compose.yml`, and validated at startup. `config.py` validates
security-critical settings once before bot/web startup and **fails closed** on
invalid or contradictory values: unrecognized booleans, NaN/infinite numbers,
out-of-range limits, non-loopback or non-`ws://` WebSocket URLs, invalid
roles/backends, missing PostgreSQL DSNs, and empty/invalid database paths raise
`ConfigError`. An unset or explicitly empty integer/float falls back to its
default; an empty boolean falls back to its secure default rather than
silently disabling a control.

Bot-side numeric and boolean helpers reject invalid tokens and out-of-range
values the same way. The web dashboard's request/rate/body-size helpers clamp
parseable integers into their allowed ranges and parse unknown booleans as
disabled. `db.py` requires a DSN when PostgreSQL is selected; it clamps
parseable pool/timeout integers to conservative bounds, while malformed
non-integers fail at import. Some values are hardcoded code defaults rather
than environment variables; they are identified below.

**Compose pass-through and recreation:** `podman-compose.yml` interpolates only
a subset of host variables (`COMPOSE_PROFILES`, `CRAWLER_DB_BACKEND`,
`CRAWLER_DATABASE_URL`, `SIMPLEX_DB_BACKEND`, `SIMPLEX_CLIENT_BACKEND`,
`SIMPLEX_SCRAPER_DATABASE_URL`, `SIMPLEX_FRONTEND_DATABASE_URL`,
`OSINT_ENABLED`, `REVIEW_INTRO_AUTO`). Many other documented variables have
image/code defaults and are hardcoded in Compose; setting them in the host
shell has no effect until you add them to the relevant service `environment`
and recreate the container. `manager.sh` selections `1`/`3` only start/restart
existing containers and preserve old configuration; use explicit
`podman-compose up -d --force-recreate --no-deps <services>` after stopping the
attached bots as shown in [operations](../administration/operations.md). The
dashboard password variables are the most important example: see
[installation](../../INSTALL.md#dashboard-authentication) for the required
mount/environment wiring.

## Core database

SQLite is the default embedded store. crawlerbot's default database is plain
SQLite via Python's standard `sqlite3` module and **is not application-level
SQLCipher-encrypted**; the SimpleX CLI profiles use the upstream
SQLCipher-capable SQLite build by default. Optional PostgreSQL has no
application-level encryption at rest by default. Protect database files and
volumes with host/volume encryption and owner-only permissions.

| Variable | Default | Description |
|---|---|---|
| `CRAWLER_DB_BACKEND` | `sqlite` | `sqlite` (default) or optional `postgres`; unknown values fail closed |
| `CRAWLER_DATABASE_URL` / `DATABASE_URL` | required for `postgres` | PostgreSQL DSN for the `crawlerbot` role/database; do not embed secrets in logs/arguments — use `CRAWLER_DB_PASSWORD_FILE` |
| `CRAWLER_DB_PASSWORD_FILE` | unset | Read-only secret file containing the `crawlerbot` role password; a configured but unreadable file fails closed. crawlerbot itself does not reject an embedded DSN password, so prefer this file. |
| `CRAWLER_DB_POOL_MAX` | `4` | Bounded psycopg connection pool size (clamped 1–20) |
| `CRAWLER_DB_STATEMENT_TIMEOUT_MS` | `15000` | PostgreSQL statement timeout (clamped 1000–60000 ms) |
| `CRAWLER_DB_LOCK_TIMEOUT_MS` | `5000` | PostgreSQL lock timeout (clamped 500–60000 ms) |
| `CRAWLER_DB_POOL_TIMEOUT_SECONDS` | `5` | Pool acquisition timeout (clamped 1–60 s) |
| `BOT_DB_PATH` | `/app/data/crawler.db` | Primary SQLite database path; must be non-empty, single-line, without NUL |
| `OSINT_DB_PATH` | sibling of `BOT_DB_PATH` (`/app/data/osint_roster.db`) | SQLite OSINT roster file used by bot and dashboard; in PostgreSQL mode the OSINT tables live in the `crawlerbot` database |

To enable optional PostgreSQL in Compose, set the profile and backend
variables before building and starting:

```bash
COMPOSE_PROFILES=postgres \
CRAWLER_DB_BACKEND=postgres \
SIMPLEX_DB_BACKEND=postgres \
SIMPLEX_CLIENT_BACKEND=postgres
```

`SIMPLEX_CLIENT_BACKEND` is a build argument, so the SimpleX CLI images must be
rebuilt when switching stores. Existing SQLite data is not converted
automatically; see [PostgreSQL](../administration/postgresql.md) and
[migration](../administration/migration.md).

## SimpleX Chat CLI and service settings

| Variable | Default | Description |
|---|---|---|
| `SIMPLEX_CLIENT_BACKEND` | `sqlite` | CLI build arg: `sqlite` compiles upstream SQLite/SQLCipher (`direct-sqlcipher +openssl`); optional `postgres` compiles upstream `+client_postgres` |
| `SIMPLEX_DB_BACKEND` | `sqlite` | Runtime CLI store: `sqlite` (default) or optional `postgres`; must match the backend compiled into the image or the entrypoint exits fail-closed |
| `SIMPLEX_DATABASE_URL` | required for `postgres` | Container-level per-profile PostgreSQL URI without an embedded password (e.g. `postgresql://simplex_scraper@10.89.40.2:5432/simplex_scraper`); entrypoint scheme check accepts `postgresql://` or `postgres://`, but host extraction works reliably with `postgresql://` when `SIMPLEX_DB_HOST` is unset (key-value DSNs rejected) |
| `SIMPLEX_SCRAPER_DATABASE_URL` / `SIMPLEX_FRONTEND_DATABASE_URL` | Compose per-profile defaults | Host-side Compose interpolation values for each CLI profile's `SIMPLEX_DATABASE_URL` |
| `SIMPLEX_DB_PASSWORD_FILE` | unset (Compose sets per-profile secret paths) | PostgreSQL password file read by the entrypoint into `PGPASSWORD` (never logged); effectively required for password-authenticated PostgreSQL and unreadable files fail closed |
| `SIMPLEX_DB_HOST` / `SIMPLEX_DB_PORT` | derived from URL / `5432` | PostgreSQL readiness check target before starting the CLI (Compose sets `10.89.40.2`); port checked 1–65535 |
| `SIMPLEX_SCHEMA_PREFIX` | `simplex_v1` | Upstream CLI PostgreSQL schema prefix (letters, digits, underscores) |
| `SIMPLEX_DB_POOL_SIZE` | `2` | Upstream CLI PostgreSQL pool size (1–20) |
| `SIMPLEX_PORT` | `5225` scraper / `5226` frontend | Local CLI WebSocket port (1–65535) |
| `TOR_HOST` / `TOR_PORT` | Compose static Tor IP; entrypoint default `tor` / `9050` | Tor SOCKS5 endpoint used by the CLI |
| `SIMPLEX_DB_DIR` | `/root/.simplex-bot` | CLI SQLite identity directory inside the container; Compose bind-mounts `simplex-data*` here (read-only to bots) |
| `SIMPLEX_CLIENT_BACKEND_FILE` | `/usr/local/share/simplex-chat.backend` | Image marker recording the compiled backend; entrypoint checks runtime selection against it |
| `SIMPLEX_CHAT_DB_PATH` / `SIMPLEX_CLI_DB` | `/app/simplex-data/chat_chat.db` | Optional path to the CLI SQLite DB for reconciliation/missed-DM catch-up in SQLite mode (both names accepted); direct SQLite CLI DB reads are disabled in PostgreSQL mode |
| `SIMPLEX_LOG_LEVEL` / `SIMPLEX_LOG_AGENT` | Compose sets `warn` / `0` | SimpleX CLI logging settings |
| `BOT_DISPLAY_NAME` | Compose sets `crawlerbot` | Passed to the CLI as `--create-bot-display-name` |
| `SMP_SERVERS` | unset | Optional custom SMP servers passed to the CLI with `-s` |
| `CLEAN_CLI_SENT_ON_START` | unset | Deprecated and ignored; SimpleX databases are never modified |

SimpleX Chat and SimpleXMQ are built from pinned source snapshots; inspect the
current validated pair with `./update-simplex.sh --show` or `sources/*.lock`.
Both require GHC 9.14.2 and Cabal 3.16.1.0 from the pinned GHCup metadata. See
[building SimpleX from pinned sources](../development/building-simplex.md).

## Bot, privacy and resources

| Variable | Default | Description |
|---|---|---|
| `BOT_ROLE` | `scraper` | `scraper` or `frontend` |
| `SIMPLEX_WS_URL` | `ws://127.0.0.1:5225` | Loopback-only CLI WebSocket URL; only `ws://` on `127.0.0.1`/`localhost`/`::1` with explicit valid port is accepted (Compose frontend uses port `5226`) |
| `BOT_PROFILE_IMAGE` | unset | Optional override for the frontend bot profile image; otherwise uses `bot-data/bot_small.jpg` or the packaged fallback |
| `TOR_SOCKS_HOST` / `TOR_SOCKS_PORT` | `tor` / `9050` | Tor SOCKS5 endpoint used by non-SimpleX fetches (Compose sets per-profile static Tor IP); host must not contain whitespace/control characters |
| `SEND_MESSAGE_MIN_INTERVAL` | `0.85` | Global minimum interval in seconds between outbound SimpleX sends (0.05–30.0) |
| `RATE_LIMITS_ENABLED` | `1` | Enable per-user rate limits; per-user limits themselves are fixed in code (250 messages per 5 minutes, 150 for incognito, over the listed high-volume commands) |
| `HEAVY_DM_COMMANDS_ENABLED` | `1` | Gates `/all`, `/new`, `/next`, `/hot` and `/fastview` in DMs. Keyword search, `/search`, `/groups`, `/channels` and `/osint` are independent of this flag. |
| `RECONNECT_DELAY` | `5.0` | WebSocket reconnect delay in seconds (1–300) |
| `REQUESTED_STALE_MINUTES` | `15` | Age in minutes after which requested/connecting links count as stale (1–1440) |
| `DM_PAGE_SIZE` | `50` | Direct-message result page size (1–200) |
| `SEARCH_RESULTS_MAX` | `10` | Default search result limit (1–50; per-request limit is also capped at 50) |
| `MAX_GROUP_SCAN_ROWS` | `20000` | Search/browse database scan bound (100–200000) |
| `MAX_PENDING_LINKS` | `5000` | Join queue bound, shared by bot and dashboard (1–100000) |
| `JOIN_MAX_ATTEMPTS` | `5` | Maximum join retries (1–50) |
| `JOIN_BACKOFF_BASE_SECONDS` / `JOIN_BACKOFF_MAX_SECONDS` | `30` / `3600` | Join retry backoff bounds (1–3600 and 1–86400) |
| `EVENT_QUEUE_MAXSIZE` | `20000` | Bounded WebSocket event queue (100–200000) |
| `LEAVE_COMMAND_INTERVAL_SECONDS` | `1.0` | Minimum interval between leave commands (0–60) |
| `NOTIFY_MAX_SUBSCRIPTIONS` | `10` | Maximum `/notify` subscriptions per contact (1–100) |
| `NOTIFY_MAX_PER_CONTACT_PER_HOUR` | `20` | Maximum notifications per contact per hour (1–1000) |
| `DM_WORKER_CONCURRENCY` | `4` | Bounded direct-message worker concurrency (1–16) |
| `DM_MAX_PENDING_TASKS` | `128` | Bounded pending DM task queue (16–2000) |
| `MAX_MESSAGES_KEEP` | `1000` | **Code default only** (not environment-configurable): newest group messages kept globally in crawlerbot's DB; DM rows are excluded and pruned by `DM_RETENTION_DAYS` |
| `MAX_INCOMING_FILE_BYTES` | `10485760` (10 MiB) | Reject larger incoming files (1024–104857600). The [aggregate transfer limits](../security/privacy.md#incoming-files) also apply. |
| `DM_RETENTION_DAYS` | `30` | Delete stored DMs older than this (0 keeps indefinitely; max 3650) |
| `OSINT_ENABLED` | `0` | Opt-in master switch for member roster indexing, `/osint` and dashboard member APIs |
| `MEMBER_INDEX_ENABLED` | `1` | Secondary gate when OSINT is enabled; only parsed when `OSINT_ENABLED` is true, and disabled otherwise |
| `MEMBER_INDEX_GROUPS_PER_PASS` | `30` | Groups processed per roster indexing batch (1–1000) |
| `MEMBER_INDEX_BATCH_INTERVAL` | `300` | Seconds between roster indexing batches (5–86400) |
| `MEMBER_INDEX_REINDEX_AFTER` | `86400` | Seconds before re-indexing a group (60–7776000) |
| `MEMBER_INDEX_GROUP_SLEEP_SECONDS` | `3.0` | Delay between groups during indexing (0–600 s) |
| `OSINT_RETENTION_DAYS` | `90` | Member-roster retention when enabled (0–3650; 0 disables pruning) |
| `MEDIA_RETENTION_DAYS` | `30` | Retention for received media copies under `media-host` (0–3650; 0 disables pruning) |
| `CAPTCHA_RETENTION_DAYS` | `7` | Retention for saved captcha capture images (0–365; 0 disables pruning). `captcha_pending` rows/answers and `captcha_answers` flag files are not automatically pruned. |
| `REVIEW_INTRO_AUTO` | `0` | Opt-in polite intro to pending groups |
| `REVIEW_INTRO_TEST_GROUP_ID` | `0` | Test group id for review intros (0–2147483647) |
| `REVIEW_INTRO_TEXT` | built-in text | Intro message template; `{bot_link}` is substituted |
| `SCRAPE_ONLY_CONTACT_IDS` | unset | Comma-separated contact IDs always treated as silent external crawlers |
| `EXPORT_RATE_LIMIT_DAYS` | `7` | Per-contact `/exportdatabase` interval in days (0–365; 0 disables the interval; also gated by `RATE_LIMITS_ENABLED`) |
| `EXPORT_MAX_GROUPS` | `5000` | Maximum communities in the bot `/exportdatabase` file (1–100000). The dashboard `GET /api/exportdatabase` endpoint currently hardcodes a 5000 row limit and does not read this variable. |
| `EXPORT_MAX_AGE_HOURS` | `24` | Age after which temporary export/source/OSINT-send files are intended to be pruned (1–8760). Known default-Compose limitation: cleanup runs only in the scraper prune worker, which does not mount the frontend exports path, so frontend temporary files are not pruned unless `EXPORT_DIR`/mounts and cleanup are aligned; see [privacy known gaps](../security/privacy.md#known-data-retention-gaps). |
| `EXPORT_DIR` | `/app/shared-exports` | Export file directory; Compose frontend sets `/app/shared-exports` |
| `AVATAR_DIR` | sibling of DB (`/app/data/avatars`) | Contact avatar storage directory |
| `SOURCE_ARCHIVE_MAX_BYTES` | `8388608` (8 MiB) | Maximum `/source` GitHub archive download size (1048576–16777216) |
| `SOURCE_ARCHIVE_CACHE_SECONDS` | `3600` | Cache lifetime for the fetched `/source` ZIP (0–2592000) |
| `SOURCE_COOLDOWN_SECONDS` | `3600` | Per-contact `/source` cooldown (0–2592000; 0 disables) |
| `CAPTCHA_ANSWER_FLAG_DIR` | sibling of `BOT_DB_PATH` (`/app/data/captcha_answers`) | Directory polled by the bot for captcha answer flag JSON files. Known mismatch: `web_ui.py` hardcodes `<BOT_DB_PATH dir>/captcha_answers` and ignores this variable, so override it only if the web writer path is aligned too. |
| `MAINTENANCE_MODE_FILE` | sibling of DB (`/app/data/maintenance_mode.enabled`) | Runtime flag file for the global maintenance notice |
| `MAINTENANCE_NOTICE_TEXT` | built-in notice | Text shown for global maintenance mode |
| `DM_MAINTENANCE_MODE_FILE` | sibling of DB (`/app/data/dm_maintenance_mode.enabled`) | Runtime flag file for silent DM maintenance mode |
| `DM_MAINTENANCE_MESSAGE_FILE` | sibling of DB (`/app/data/dm_maintenance_message.txt`) | Editable DM maintenance message file (also editable from the dashboard) |
| `ZOMBIE_RESTART_FLAG` | unset | Optional extra path for bot-written CLI zombie restart flag files (internal reliability mechanism) |
| `BOT_LOG_LEVEL` | `INFO` | Bot log level; an unknown level silently falls back to `INFO` |
| `BOT_LOG_DIR` | `/app/logs` | Bot log directory |
| `BOT_LOG_TO_FILE` | `1` | Enable bounded rotating file logging (`crawler.log`) in addition to stdout |
| `BOT_LOG_MAX_BYTES` | `26214400` (25 MiB) | Maximum log file size (1048576–536870912); Compose sets 25 MiB |
| `BOT_LOG_BACKUP_COUNT` | `2` | Rotated log backups kept (0–20) |

In PostgreSQL mode, `OSINT_DB_PATH` is not used for SQL queries; the OSINT
tables are part of the `crawlerbot` PostgreSQL schema. `/source` uses a fixed
GitHub repository archive URL in code and downloads through Tor; the URL
itself is not an environment setting. Environment variables for maintenance
mode files and message text are read at startup; creating/deleting the flag
files and editing the DM message file take effect without a restart. See
[operations](../administration/operations.md#maintenance-mode).

## Web dashboard security and localization

The dashboard can share `BOT_DB_PATH`, the `CRAWLER_DB_BACKEND`/DSN/password
settings, `CRAWLER_DB_POOL_*`, `OSINT_ENABLED`, `OSINT_DB_PATH`,
`MAX_PENDING_LINKS` and the DM maintenance file variables with the bots. It
never accesses SimpleX credentials or CLI databases.

- **Authentication:** no default password. Loopback is allowed only when no
  password is configured; direct non-loopback requests are denied without a
  password. Without a configured password, a local reverse proxy or forwarded
  tunnel connects from loopback and is also passwordless; configure a password
  before any proxy, tunnel or remote exposure because the Host allowlist is not
  authentication. When `WEBUI_PASSWORD_FILE` (preferred secret file; Compose
  mounts host files rather than using Podman secret objects) or
  `WEBUI_PASSWORD` is set, HTTP Basic authentication is required for **all**
  clients, including loopback and reverse-proxy/tunnel connections. If
  `WEBUI_PASSWORD_FILE` is set but unreadable or empty, authentication fails
  closed (no fallback to `WEBUI_PASSWORD`). The application accepts both
  variables, but `podman-compose.yml` currently leaves the environment entries
  commented out and does not mount `secrets/webui_password` into `web-ui`;
  setting a shell variable alone is insufficient. Follow the exact Compose
  edit/recreate steps in
  [installation](../../INSTALL.md#dashboard-authentication).

| Variable | Default | Description |
|---|---|---|
| `WEBUI_PASSWORD_FILE` | unset | Preferred password secret file path; requires a read-only bind mount in Compose; unreadable/empty fails closed |
| `WEBUI_PASSWORD` | unset | Plaintext password alternative; exposed in container configuration, so prefer the secret file |
| `WEBUI_ALLOWED_HOSTS` | `127.0.0.1,localhost,::1` | Comma-separated hostnames accepted in the HTTP `Host` header; unknown hosts are rejected (400) to prevent DNS rebinding. Invalid entries are dropped; a non-empty list with no valid entries rejects all Host headers. Set the public hostname when using a reverse proxy. |
| `WEBUI_ALLOW_LOOPBACK_NO_AUTH` | unset/disabled | Development-only opt-out allowing passwordless loopback even when a password is configured; non-loopback still requires a password |
| `WEBUI_HOST` / `WEBUI_PORT` | `127.0.0.1` / `8000` | In-container listen address/port; Compose sets `0.0.0.0:8000` inside the container while publishing only `127.0.0.1:8000` on the host (port 1–65535) |
| `WEBUI_MAX_BODY_BYTES` | `2097152` (2 MiB) | Maximum request body bytes for both `Content-Length` and chunked bodies (clamped 1024–67108864) |
| `WEBUI_RATE_LIMIT_PER_MINUTE` | `600` | Per-client global request limit per minute (clamped 1–100000) |
| `WEBUI_AUTH_FAILURE_LIMIT` | `20` | Per-client failed Basic authentication limit per minute (clamped 1–100000) |

Additional enforced behavior:

- The server sets `proxy_headers=False`, so `X-Forwarded-*` headers are not
  trusted for the loopback/remote authentication decision; a password
  configured for loopback/proxy access protects proxied requests too.
- Mutating requests (`POST`, `PUT`, `PATCH`, `DELETE`) require
  `X-Requested-With: XMLHttpRequest` and reject foreign `Origin` headers.
- Query strings over 16 KiB get 414; security headers include CSP,
  `X-Content-Type-Options`, frame denial, referrer policy, permissions policy
  and cross-origin policies; API/HTML responses use `Cache-Control: no-store`;
  health and error responses avoid leaking driver details.
- Rate-limit buckets are in-memory per process and keyed by client address.
- Supported locales are `en-US` (default), `es-ES`, `ru-RU` and `zh-Hans`.
  The dashboard preference is stored in browser `localStorage`; the bot
  preference is stored per contact in the database. Localization catalogs are
  validated at dashboard startup.

## Monitoring scripts (host side)

| Variable | Default | Description |
|---|---|---|
| `NTFY_TOPIC` | empty (log-only) | ntfy topic for `ws_check.sh`/`sx_watchdog.sh` alerts (`A-Z a-z 0-9 _ -`, 1–64 chars); keep unguessable |
| `NTFY_URL` | `https://ntfy.sh` | ntfy server base URL; must be `https://` (self-hosted servers supported) |
| `NTFY_PROXY` | unset | Optional proxy passed to curl (`--proxy`), e.g. `socks5h://127.0.0.1:9050` if reachable from the host |
| `WEBUI_URL` | `http://127.0.0.1:8000/api/stats` | Dashboard stats URL polled by `sx_watchdog.sh`. Known issue: `/api/stats` requires Basic auth when a dashboard password is configured, so the default unauthenticated probe gets 401 and can cause a false web-UI outage alert. |

Host-side ntfy traffic is clearnet HTTPS unless `NTFY_PROXY` routes it through
a proxy. Alert payloads contain aggregate status/counts only, never private
message content or links.

## Secrets and files

`secrets/*` files are gitignored and should be mode `0600`. `setup.sh`
generates once and preserves:

- `secrets/postgres_admin_password`
- `secrets/crawlerbot_db_password`
- `secrets/simplex_scraper_db_password`
- `secrets/simplex_frontend_db_password`

It can also import `WEBUI_PASSWORD` into `secrets/webui_password` if that file
is not yet non-empty, but Compose does not mount it until you add the `web-ui`
volume/environment wiring described in
[installation](../../INSTALL.md#dashboard-authentication). Never commit, log
or expose secrets in command arguments. See
[PostgreSQL](../administration/postgresql.md) for role/database layout and
[operations](../administration/operations.md) for backups and recovery.
