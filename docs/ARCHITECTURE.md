# Architecture

## Components

| Component | Role |
|---|---|
| `postgres` | Optional PostgreSQL 17 behind Compose profile `postgres`; separate databases `crawlerbot`, `simplex_scraper`, `simplex_frontend` and least-privilege roles; internal `db` network only |
| `tor` | Tor SOCKS5 + DNSPort; only container on external `egress`; internal networks `simplex_scraper`/`simplex_frontend` |
| `simplex-cli` | SimpleX Chat CLI scraper profile built from pinned source; default SQLite/SQLCipher store, optional `+client_postgres`, WS 5225 |
| `crawler-bot` | `bot.py BOT_ROLE=scraper`; group/channel community metadata, link queue, managed community links/roles, OSINT opt-in |
| `simplex-cli-frontend` | SimpleX Chat CLI frontend profile; default SQLite/SQLCipher store, optional PostgreSQL, WS 5226 |
| `crawler-bot-frontend` | `bot.py BOT_ROLE=frontend`; DMs, commands, i18n, permanent address worker, managed link address actions |
| `web-ui` | FastAPI dashboard on `web` + `db` internal networks, published only `127.0.0.1:8000` |

The two bot containers share the network namespace of their CLI
(`network_mode: service:...`) to reach localhost WS ports. They share only
`crawler.db` access (default SQLite or optional PostgreSQL); SimpleX identities
and credentials are isolated in the CLI profiles (default SQLite/SQLCipher
files, or optional separate PostgreSQL databases and secret files).

## Tor fail-closed networking

1. SimpleX CLIs attach only to internal networks (`simplex_*`, `db`) with no
   default route to clearnet.
2. CLI DNS is the Tor container's `DNSPort`; optional PostgreSQL uses the
   fixed internal `db` IP `10.89.40.2` so Tor DNS does not break database
   connectivity and no external DNS resolver is used.
3. `entrypoint-cli.sh` waits for Tor before launching `simplex-chat`; in
   optional PostgreSQL mode it also waits for PostgreSQL. It stops the CLI if
   Tor (or enabled PostgreSQL) becomes unreachable and applies exponential
   restart backoff.
4. CLI identity is preserved in SQLite/SQLCipher files or optional PostgreSQL;
   transient DB/Tor failures never create a new user or regenerate an address.
5. Non-SimpleX directory import and `/source` GitHub archive fetches use
   `net_utils.http_get_via_socks` through Tor and fail closed. Host-side
   `ntfy` alerts are optional and documented separately.

**Guarantees/limits:** static topology plus runtime checks ensure no intended
clearnet route from SimpleX CLIs; a compromised host/container runtime or
operator modifying compose can bypass it. Runtime packet/traffic checks remain
required.

## Storage and data flow

- `db.py` defaults to SQLite embedded storage via Python `sqlite3` (the
  SimpleX CLI profiles use their SQLCipher-capable SQLite build by default;
  crawlerbot itself does not inject a SQLCipher key, so protect its DB file via
  host/volume encryption). Optional PostgreSQL uses psycopg 3 pools (bounded size,
  statement/lock timeouts, autocommit by default, hybrid dict/index rows) plus
  a SQL compatibility translator for legacy SQLite SQL. Multi-statement writes
  use `db.transaction(conn)` (`BEGIN IMMEDIATE` on SQLite, explicit transaction
  on PostgreSQL; critical group-link submission/upsert paths are wrapped);
  migrations are versioned in `migrations/postgres/`, applied
  atomically per file under a session advisory lock. `executemany` batches omit
  `RETURNING id`. PostgreSQL queries avoid SQLite-only `date()`/`HAVING` aliases,
  double-quoted string literals and rely on parameterized casts only where
  explicitly written (avoid casting nonnumeric values); `LIKE` case behavior is
  handled explicitly via `lower(...)` where needed.
- `migrations/postgres/001` defines crawlerbot tables; `002` managed links and
  language preference; `003` SQLite-compatible UTC `datetime()/strftime()`
  functions; `004` managed-link actions and group publication authorization;
  `005` community types/join roles, link provenance/verification/availability,
  per-link contributor consent and multi-link indexes; `006` additional
  catalog composite indexes. Shared SQLite compatibility DDL and the required
  schema-column contract live in `schema_contract.py` (validated at bot init
  and PostgreSQL integration tests); `community_search.py` and `link_utils.py`
  isolate pure search/link logic shared by bot/web. Search treats quoted
  phrases as atomic AND terms, strips flags only outside quotes, bounds nested
  parentheses and applies NFKD normalization; public catalog paths exclude
  hidden, banned/dont_join, deleted and duplicate groups.
- SQLite/SQLCipher is the default (`CRAWLER_DB_BACKEND=sqlite`); PostgreSQL is
  optional (`CRAWLER_DB_BACKEND=postgres`, Compose profile `postgres`).
- SimpleX Chat/SimpleXMQ manage their own SQLite/SQLCipher files or optional
  PostgreSQL schemas; crawlerbot never modifies those internal stores. Direct
  SQLite reads of CLI databases are disabled when crawlerbot uses PostgreSQL;
  recovery then relies on official CLI APIs/events. CLI commands follow pinned
  snapshot syntax (`/_delete item ... internal`, `/_join #gid`, structured
  `/_send` JSON); worker factories cover frontend catch-up and scraper
  index/captcha/repair backfill without duplicate concurrent writers. Source
  preparation uses strict clean trees with SHA-256 fingerprints and no upstream
  patches currently; `update-simplex.yml` validates candidate pairs through the
  reusable CI workflow before its separate publish job updates lock files.

## Communities, search and presentation

Communities are groups (`group`), channels (`channel`) or explicit `unknown`.
Channel detection uses official `GroupInfo` (`groupProfile.publicGroup.groupType
== "channel"`), non-relay groups or `groupType == "group"`; unknown/new relay
types remain unknown. Search keeps boolean semantics (`AND`, `OR`, `NOT`,
parentheses with `NOT > AND > OR`, exact phrases, bounded regex and flags) in
Python over bounded candidate rows (`MAX_GROUP_SCAN_ROWS`), plus
`type:group|channel|unknown` and `role:member|observer|contributor|unknown`
filters evaluated against authorized public links only. `/groups`, `/channels`,
`/new groups|channels`, `/hot groups|channels` and `/all`/`/fastview` scope
expose the same matrix. SQLite and PostgreSQL store UTF-8 text; Unicode NFKD
normalization is used for matching Latin/accented and case variants. CJK
tokenization is intentionally substring-based unless a future FTS dictionary
is justified and verified; original group names are never translated. All
queries are parameterized and bounded. Result formatting shows community
type, member/subscriber labels (unknown channel counts as N/A) and only
publicly authorized links with their explicit join role; notifications require
a matching authorized public link and deduplicate per community cluster.
Channel contributor links require both per-link publication authorization and
explicit contributor consent before appearing in any public surface.

## Invitations and identity

- Address operations: `/_show_address`, `/_address`, `/_delete_address`.
  Existing addresses are recovered unchanged; creation occurs only on explicit
  no-address response or explicit admin action. Address rows are persisted in
  `managed_links` with audit state.
- Community link operations: `/_get link #gid`, `/_create link #gid [role]`,
  `/_set link role #gid <role>`, `/_delete link #gid`. Creation requires an
  operator `publication_authorized` flag, known community type and bot joined
  admin/owner role; SimpleX CLI enforces role permissions itself. Group links
  use default `member`/allowed `member|observer`; channel links default to
  `observer`/allowed `observer|contributor`, mapping contributor to CLI
  `member`.
- Administrative web requests are persisted in `managed_link_actions` and
  executed by the matching bot worker; results never include full private
  links. Conflicts with an existing active managed link require explicit
  role-change or rotation actions; rotation deletes and recreates with audit
  revocation of the old row. Revocation marks links revoked and never
  auto-regenerates them.
- Public export/API (v2 `crawlerbot-groups-export`) includes community type,
  aggregate member/subscriber count when known, public dates and only active
  managed links explicitly authorized for publication; channel contributor
  requires the additional contributor consent. Discovered/private/revoked
  links, aliases and internal IDs are excluded.

## Localization and UI

Bot uses `i18n.t(locale, key, ...)` with catalogs in `locales/`; per-user
language persists in `contacts.language` via `/language`. Web UI serves
`/api/i18n/<locale>` catalogs and `i18n.js` provides a shared selector and
contextual text/placeholder application; one HTML implementation per page, no
CDN/fonts/tracking, local `chart-lite.js` for charts.

## Recovery

`entrypoint-cli.sh` owns CLI process restarts with backoff and validates
numeric/enums before launching; `ws_check.sh` uses flock/cooldown and verifies
recovery; `sx_watchdog.sh` keeps bounded logs/atomic state; bot reconnects with
jittered backoff, bounded DM/event queues and tracked auxiliary tasks;
managed-link/command workers recover stale claims; supervisor restarts slow
down briefly to avoid hot crash loops. No recovery script deletes databases,
keys, WAL/SHM/journals or identity data.
