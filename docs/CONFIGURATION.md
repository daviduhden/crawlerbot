# Configuration

Configuration is environment-driven in `podman-compose.yml` and validated at
startup by `config.py`/`db.py`. Invalid security-critical values fail closed
(unknown booleans, NaN/infinite numbers, out-of-range limits, non-loopback WS
URLs, contradictory backend selection). An empty integer/float value falls back
to its default; an empty boolean falls back to its secure default rather than
silently disabling a control. Out-of-range retention values are rejected.

## Core database (SQLite/SQLCipher default, PostgreSQL optional)

crawlerbot's default store uses Python `sqlite3` (same SQLite format; not
application-level SQLCipher-encrypted). SimpleX CLI profiles use the upstream
SQLCipher-capable SQLite build by default. Protect database files with host or
volume encryption and owner-only permissions.

| Variable | Default | Description |
|---|---|---|
| `CRAWLER_DB_BACKEND` | `sqlite` | `sqlite` (default embedded store) or optional `postgres` |
| `CRAWLER_DATABASE_URL` / `DATABASE_URL` | required for postgres | DSN without embedding secrets in logs/args; use host/user/db and secret file |
| `CRAWLER_DB_PASSWORD_FILE` | unset | Read-only secret file containing role password for crawlerbot |
| `CRAWLER_DB_POOL_MAX` | `4` | Bounded psycopg connection pool size |
| `CRAWLER_DB_STATEMENT_TIMEOUT_MS` | `15000` | PostgreSQL statement timeout |
| `CRAWLER_DB_LOCK_TIMEOUT_MS` | `5000` | PostgreSQL lock timeout |
| `BOT_DB_PATH` | `/app/data/crawler.db` | Primary SQLite database path |
| `OSINT_DB_PATH` | sibling of `BOT_DB_PATH` | SQLite OSINT roster file; optional PostgreSQL stores tables in crawlerbot DB |

To enable optional PostgreSQL in Compose, set the profile and backend envs
(for example `COMPOSE_PROFILES=postgres CRAWLER_DB_BACKEND=postgres
SIMPLEX_DB_BACKEND=postgres SIMPLEX_CLIENT_BACKEND=postgres`) before building
and starting; the default stack does not require PostgreSQL.

## SimpleX Chat CLI (SQLite/SQLCipher default, PostgreSQL optional)

| Variable | Default | Description |
|---|---|---|
| `SIMPLEX_CLIENT_BACKEND` | `sqlite` | Build arg: `sqlite` (SQLCipher-capable) or optional `postgres` (`+client_postgres`) |
| `SIMPLEX_DB_BACKEND` | `sqlite` | Runtime store: `sqlite` (default) or optional `postgres` |
| `SIMPLEX_DATABASE_URL` | required only for postgres | Per-profile database DSN without an embedded password, e.g. `postgresql://simplex_scraper@10.89.40.2:5432/simplex_scraper`; passwords must use `SIMPLEX_DB_PASSWORD_FILE` |
| `SIMPLEX_DB_PASSWORD_FILE` | unset | Optional PostgreSQL password file read by entrypoint into `PGPASSWORD` (never logged) |
| `SIMPLEX_DB_HOST` / `SIMPLEX_DB_PORT` | from URL | Optional PostgreSQL readiness check target before starting CLI |
| `SIMPLEX_SCHEMA_PREFIX` | `simplex_v1` | Upstream CLI PostgreSQL schema prefix (optional PostgreSQL mode) |
| `SIMPLEX_DB_POOL_SIZE` | `2` | Upstream CLI PostgreSQL pool size (optional PostgreSQL mode) |
| `SIMPLEX_PORT` | `5225`/`5226` | Local WebSocket port |
| `TOR_HOST` / `TOR_PORT` | compose Tor IP / `9050` | Tor SOCKS5 endpoint |
| `SIMPLEX_CHAT_DB_PATH` / `SIMPLEX_CLI_DB` | `/app/simplex-data/chat_chat.db` | Optional CLI SQLite DB path for reconciliation/catchup in SQLite mode (both names accepted) |

SimpleX Chat is compiled from pinned sources with its default SQLite/SQLCipher
store; building with `SIMPLEX_CLIENT_BACKEND=postgres` selects upstream
`+client_postgres`. SimpleXMQ is pinned by its `cabal.project` commit. The
current pinned snapshots follow upstream `master` on the GHC 9.14.2 line
(`simplex-chat` commit `0777fb0...`, `simplexmq` commit `ab2e289...`) and
require GHC 9.14.2 and Cabal 3.16.1.0 installed from pinned GHCUP metadata by
`Dockerfile.simplex-cli`/CI. SimpleXMQ server components support
`+server_postgres` (verified by CI build) but crawlerbot does not deploy
SMP/XFTP servers.

## Bot, privacy and resources

| Variable | Default | Description |
|---|---|---|
| `BOT_ROLE` | `scraper` | `scraper` or `frontend` |
| `SIMPLEX_WS_URL` | `ws://127.0.0.1:5225` | Loopback WebSocket URL only |
| `BOT_PROFILE_IMAGE` | unset | Optional override for the frontend bot profile image; by default uses the tracked `bot-data/bot_small.jpg` or the packaged `/app/bot_small.jpg` fallback |
| `TOR_SOCKS_HOST` / `TOR_SOCKS_PORT` | `tor` / `9050` | Tor SOCKS5 endpoint used by non-SimpleX fetches such as directory import and `/source` (compose sets per-profile static Tor IP) |
| `SOURCE_ARCHIVE_MAX_BYTES` | `8388608` | Optional cap for the `/source` GitHub archive download |
| `SOURCE_ARCHIVE_CACHE_SECONDS` | `3600` | Cache lifetime for the fetched `/source` ZIP |
| `SOURCE_COOLDOWN_SECONDS` | `3600` | Per-contact `/source` cooldown (0 disables) |
| `SCRAPE_ONLY_CONTACT_IDS` | unset | Comma-separated contact IDs always treated as silent external crawlers |
| `OSINT_ENABLED` | `0` | Opt-in member roster indexing and `/osint` + web member APIs |
| `MEMBER_INDEX_ENABLED` | `1` | Secondary gate when OSINT enabled |
| `OSINT_RETENTION_DAYS` | `90` | Retention for member data when enabled |
| `DM_RETENTION_DAYS` | `30` | Retention for stored DMs (0 keeps indefinitely) |
| `MEDIA_RETENTION_DAYS` | `30` | Retention for received media copies in `/app/data/media-host` (0 disables pruning) |
| `CAPTCHA_RETENTION_DAYS` | `7` | Retention for saved captcha capture images (0 disables pruning) |
| `REVIEW_INTRO_AUTO` | `0` | Opt-in polite intro to pending groups |
| `RATE_LIMITS_ENABLED` | `1` | Per-user rate limits |
| `DM_WORKER_CONCURRENCY` / `DM_MAX_PENDING_TASKS` | `4` / `128` | Bounded direct-message processing |
| `MAX_PENDING_LINKS` | `5000` | Join queue bound |
| `JOIN_MAX_ATTEMPTS` / backoff base/max | `5` / `30` / `3600` | Bounded join retries with jitter |
| `EVENT_QUEUE_MAXSIZE` | `20000` | Bounded WS event queue |
| `EXPORT_RATE_LIMIT_DAYS` / `EXPORT_MAX_GROUPS` | `7` / `5000` | Export limits |
| `MAX_INCOMING_FILE_BYTES` | `10485760` | Reject larger incoming files |
| `BOT_LOG_LEVEL` / `BOT_LOG_MAX_BYTES` / `BOT_LOG_BACKUP_COUNT` | `INFO` / 25 MiB / 2 | Bounded rotating logs |
| `BOT_LOG_DIR` / `BOT_LOG_TO_FILE` | `/app/logs` / `1` | Log destination directory and file logging toggle |
| `AVATAR_DIR` / `EXPORT_DIR` | `/app/data/avatars` / `/app/shared-exports` | Avatar/media and export file directories |
| `MAX_GROUP_SCAN_ROWS` / `SEARCH_RESULTS_MAX` / `DM_PAGE_SIZE` | `20000` / `10` / `50` | Search/browse scan and pagination bounds |
| `JOIN_BACKOFF_BASE_SECONDS` / `JOIN_BACKOFF_MAX_SECONDS` | `30` / `3600` | Join retry backoff bounds |
| `NOTIFY_MAX_SUBSCRIPTIONS` / `NOTIFY_MAX_PER_CONTACT_PER_HOUR` | `20` / `10` | `/notify` bounds |
| `HEAVY_DM_COMMANDS_ENABLED` / `REVIEW_INTRO_AUTO` | `1` / `0` | Heavy DM command toggle and review intro opt-in |
| `MAINTENANCE_MODE_FILE` / `MAINTENANCE_NOTICE_TEXT` | unset | Bot maintenance banner configuration |
| `DM_MAINTENANCE_MODE_FILE` / `DM_MAINTENANCE_MESSAGE_FILE` | unset | DM maintenance mode/message files |
| `CAPTCHA_ANSWER_FLAG_DIR` | `/app/data/captcha_answers` | Captcha answer flag directory |
| `CRAWLER_DB_POOL_TIMEOUT_SECONDS` | `5` | Pool acquisition timeout |
| `RECONNECT_DELAY` / `REQUESTED_STALE_MINUTES` | `5.0` / `30` | Reconnect delay and stale-request threshold |

## Web dashboard security and i18n

- No default password. Loopback is allowed only when no password is configured;
  non-loopback is denied without a password. When `WEBUI_PASSWORD_FILE`
  (preferred Podman secret) or `WEBUI_PASSWORD` is set, Basic auth is required
  for all clients including loopback/proxy connections. Unreadable/empty
  password configuration fails closed.
- `WEBUI_ALLOWED_HOSTS`: comma-separated hostnames accepted in the `Host`
  header (default `127.0.0.1,localhost,::1`); unknown Host headers are rejected
  to prevent DNS rebinding. Set the public hostname explicitly when using a
  reverse proxy.
- `WEBUI_ALLOW_LOOPBACK_NO_AUTH=1`: explicit development-only opt-out that
  allows passwordless loopback even when a password is configured.
- `WEBUI_HOST`/`WEBUI_PORT`: in-container listen address (compose `0.0.0.0:8000`,
  host publish only `127.0.0.1:8000`).
- `WEBUI_MAX_BODY_BYTES` (2 MiB), `WEBUI_RATE_LIMIT_PER_MINUTE` (600),
  `WEBUI_AUTH_FAILURE_LIMIT` (20).
- Supported locales: `en-US` default, `es-ES`, `ru-RU`, `zh-Hans`. Web
  preference stored in `localStorage`; bot preference in `contacts.language`.
- CSRF: mutating requests require `X-Requested-With: XMLHttpRequest` and
  cross-origin `Origin` is rejected. CSP/security headers, `Cache-Control:
  no-store` on API/HTML, request query/body limits (including chunked bodies)
  and loopback-only binding are enforced; health/error responses avoid leaking
  driver details.

## Optional PostgreSQL and secrets

- `secrets/*` files are mode 0600 and gitignored: optional PostgreSQL admin,
  crawlerbot, scraper and frontend passwords plus dashboard password; setup
  generates them if absent. Never commit or log secrets. See
  `docs/POSTGRESQL.md` for enabling the optional PostgreSQL profile, roles and
  databases, and `WEBUI_PASSWORD_FILE`.
- Watchdog notifications: `NTFY_TOPIC`, optional `NTFY_URL` (https) and
  `NTFY_PROXY`; empty topic = log-only. Host-side ntfy traffic is clearnet
  unless proxied; aggregate counts only, no private content/links.
