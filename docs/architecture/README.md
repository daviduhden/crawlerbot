# Architecture

## Components

| Component | Role |
|---|---|
| `postgres` | Optional PostgreSQL 17 behind Compose profile `postgres`; separate databases `crawlerbot`, `simplex_scraper`, `simplex_frontend` and least-privilege roles; internal `db` network only |
| `tor` | Tor SOCKS5 + DNSPort; only container on external `egress`; internal networks `simplex_scraper`/`simplex_frontend` |
| `simplex-cli` | SimpleX Chat CLI scraper profile built from pinned source; default upstream SQLCipher-capable SQLite build, optional `+client_postgres`, WS 5225 |
| `crawler-bot` | `bot.py BOT_ROLE=scraper`; group/channel community metadata, link queue, managed community links/roles, OSINT opt-in |
| `simplex-cli-frontend` | SimpleX Chat CLI frontend profile; default upstream SQLCipher-capable SQLite build, optional PostgreSQL, WS 5226 |
| `crawler-bot-frontend` | `bot.py BOT_ROLE=frontend`; DMs, commands, i18n, permanent address worker, managed link address actions |
| `web-ui` | FastAPI dashboard on `web` + `db` internal networks, published only on `127.0.0.1:8000` |

The two bot containers share the network namespace of their CLI
(`network_mode: service:...`) to reach localhost WebSocket ports. Both bots and
the dashboard mount the shared `bot-data` directory (crawlerbot database,
optional OSINT roster, avatars, media, exports and flags) and access the same
crawlerbot database (default SQLite or optional PostgreSQL). SimpleX identities
and credentials stay isolated in the CLI profiles (SQLCipher-capable SQLite
files, or optional separate PostgreSQL databases and secret files). The web
dashboard has no identity mounts and each CLI mounts only the exports
subdirectory rather than the full bot data directory. Each bot mounts its
profile's `simplex-data*` directory read-only for SQLite compatibility reads
(never writes/checkpoints those files); direct SQLite CLI reads are disabled
when crawlerbot uses PostgreSQL.

Related guides: [PostgreSQL](../administration/postgresql.md),
[managed invitations](../administration/invitations.md),
[database schema](../reference/database-schema.md),
[security](../security/README.md),
[building SimpleX](../development/building-simplex.md),
[configuration](../reference/configuration.md) and the
[dashboard user guide](../user-guide/dashboard.md).

## Tor fail-closed networking

1. SimpleX CLIs attach only to internal networks (`simplex_*`, `db`) with no
   default route to clearnet.
2. CLI DNS is the Tor container's `DNSPort`; optional PostgreSQL uses the fixed
   internal `db` IP `10.89.40.2` so Tor DNS does not break database connectivity
   and no external DNS resolver is used.
3. `entrypoint-cli.sh` waits for Tor before launching `simplex-chat`; in
   optional PostgreSQL mode it also waits for PostgreSQL. It stops the CLI if
   Tor (or enabled PostgreSQL) becomes unreachable and applies exponential
   restart backoff. Tor listens on loopback and the two static internal
   addresses only.
4. SimpleX CLI networking forces `--socks-mode always` and
   `--smp-proxy-fallback no`; `--smp-proxy unprotected` is used intentionally
   with `--socks-mode always` so traffic still goes through Tor SOCKS while
   disabling SMP proxy indirection. The entrypoint also passes
   `--host-mode public`, which selects preferred public SMP relay hostnames;
   all relay connections still traverse Tor SOCKS via `--socks-mode always`.
   The local CLI WebSocket listener is configured separately; because both
   CLIs and the web dashboard share the internal `db` network, runtime
   validation should confirm it remains loopback-bound or isolated. There is
   no clearnet fallback.
5. CLI identity is preserved in the SimpleX CLI's SQLCipher-capable SQLite files or optional PostgreSQL;
   transient DB or Tor failures never create a new user or regenerate an
   address. The entrypoint rejects a runtime database backend that differs from
   the compiled client-store marker and rejects passwords embedded in the DSN.
6. Non-SimpleX directory import and `/source` GitHub archive fetches use
   `net_utils.http_get_via_socks` through Tor. HTTPS requires TLS 1.2 or
   higher, verifies the server certificate and hostname, and closes the
   connection if the handshake fails. Host-side `ntfy` alerts are optional
   and documented separately.

**Guarantees and limits:** the static topology plus runtime checks ensure no
intended clearnet route from the SimpleX CLIs. A compromised host or container
runtime, or an operator modifying the Compose topology, can bypass it. Runtime
packet/traffic checks remain necessary.

## Storage and data flow

- `db.py` defaults to SQLite embedded storage via Python `sqlite3`. crawlerbot
  itself does not inject a SQLCipher key into its own store, so protect the
  crawlerbot database file with host or volume encryption. The SimpleX CLI
  profiles use their SQLCipher-capable SQLite build by default, and crawlerbot
  does not inject a passphrase into argv; protect those identity files and
  backups as secrets and rely on host/volume encryption for at-rest protection.
- Optional PostgreSQL uses psycopg 3 pools (bounded size, statement/lock
  timeouts, autocommit by default, hybrid dict/index rows) plus a SQL
  compatibility translator for legacy SQLite SQL. Multi-statement writes use
  `db.transaction(conn)` (`BEGIN IMMEDIATE` on SQLite, explicit transaction on
  PostgreSQL; critical group-link submission/upsert paths are wrapped).
  Migrations are versioned in `migrations/postgres/`, applied atomically per
  file under a session advisory lock. `executemany` batches omit
  `RETURNING id`. PostgreSQL queries avoid SQLite-only `date()`/`HAVING`
  aliases, double-quoted string literals and rely on parameterized casts only
  where explicitly written; `LIKE` case behavior is handled explicitly via
  `lower(...)` where needed.
- `migrations/postgres/001` defines crawlerbot tables; `002` managed links and
  language preference; `003` SQLite-compatible UTC `datetime()/strftime()`
  functions; `004` managed-link actions and group publication authorization;
  `005` community types/join roles, link provenance/verification/availability,
  per-link contributor consent and non-unique query indexes (the one-active-
  managed-link rule for communities is enforced in application logic, while
  active permanent addresses keep a database partial-unique index); `006`
  additional catalog composite indexes. Shared SQLite compatibility DDL and the required
  schema-column contract live in `schema_contract.py` (validated at bot init
  and PostgreSQL integration tests; web and the migration tool do not call the
  validator directly). `community_search.py`, `link_utils.py` and
  `community_model.py` isolate pure shared logic for bot and web.
- SQLite is the default backend (`CRAWLER_DB_BACKEND=sqlite`); PostgreSQL is
  optional (`CRAWLER_DB_BACKEND=postgres`, Compose profile `postgres`).
- SimpleX Chat/SimpleXMQ manage their own SQLite/SQLCipher files or optional
  PostgreSQL schemas; crawlerbot never modifies those internal stores. Direct
  SQLite reads of CLI databases are disabled when crawlerbot uses PostgreSQL;
  recovery then relies on official CLI APIs/events. CLI commands follow pinned
  snapshot syntax (`/_delete item ... internal`, `/_join #gid`, structured
  `/_send` JSON); worker factories cover frontend catch-up and scraper
  index/captcha/repair backfill without duplicate concurrent writers.
- Source preparation uses strict clean trees with SHA-256 fingerprints and no
  upstream patches currently. Candidate snapshot pairs are validated by the
  reusable CI matrix; the scheduled/manual `update-simplex.yml` workflow updates
  lock files only from its separate publish job after all validation succeeds.
  See [Building SimpleX](../development/building-simplex.md).

## Communities, search and presentation

Communities are groups (`group`), channels (`channel`) or explicit `unknown`.
Detection uses official `GroupInfo`: `publicGroup.groupType == "channel"`
(relay channel when relay flags are consistent) is a channel; a non-relay P2P
group without a public group or `publicGroup.groupType == "group"` is a group;
unknown/new relay types or inconsistent relay/public-type combinations remain
unknown and are never guessed.

Search keeps boolean semantics (`AND`, `OR`, `NOT`, parentheses with
`NOT > AND > OR`, exact phrases, bounded regex and flags) in Python over
bounded candidate rows (`MAX_GROUP_SCAN_ROWS`), plus
`type:group|channel|unknown` (stored normalized `community_type`) and
`role:member|observer|contributor|unknown` (consulting authorized public links
only). Quoted phrases are treated as atomic AND terms, flags are stripped only
outside quotes, and nested parentheses are bounded.
NFKD normalization plus lowercasing matches compatibility forms and case, but
does not strip diacritics or fold all Unicode case variants (for example
`Café` does not match `cafe`). SQLite and PostgreSQL store UTF-8 text.

CJK matching is substring-based; no tokenizer or full-text dictionary is used.
Original group names are never translated. All queries are parameterized and
bounded. Bot search and browse commands, including `/fastview`, scan up to
`MAX_GROUP_SCAN_ROWS` before Python filtering, so very large catalogs can
truncate results and totals. Chunked dashboard `/api/groups` paging has no
global scan cap. The bot saves each contact's page offset, sort, type and
reported-name filter together in `bot_state` for `/next` after restart.
Public catalog paths exclude hidden,
banned/dont_join, deleted and duplicate groups (left/leaving rows may remain
visible), while dead-link filtering differs between keyword search and some
browse commands. Result formatting shows community type, member/subscriber
labels (unknown channel counts as N/A) and only publicly authorized links with
their explicit join role; notifications require a matching authorized public
link and deduplicate per community cluster. Channel contributor links require
both per-link publication authorization and explicit contributor consent before
appearing in any public surface. See [search syntax](../reference/search.md) and
[managed invitations](../administration/invitations.md).

## Invitations and identity

- Address operations use `/_show_address`, `/_address` and `/_delete_address`.
  Existing addresses are recovered unchanged; creation occurs only on an
  explicit no-address response or explicit admin action. Address rows are
  persisted in `managed_links` with audit state.
- Community link operations use `/_get link #gid`, `/_create link #gid [role]`,
  `/_set link role #gid <role>` and `/_delete link #gid`. Creation requires an
  operator `publication_authorized` flag, known community type and bot joined
  admin/owner role; SimpleX CLI enforces role permissions itself. Group links
  use default `member` and allowed `member|observer`; channel links default to
  `observer` and allowed `observer|contributor`, mapping contributor to CLI
  `member`.
- Administrative web requests are persisted in `managed_link_actions` and
  executed by the matching bot worker; action results are redacted and do not
  include full private links (the authenticated operator dashboard still lists
  managed link records). Conflicts with an existing active managed link require
  explicit role-change or rotation actions; rotation deletes and recreates with
  audit revocation of the old row. Revocation marks links revoked and never
  auto-regenerates them. Group deletion or dead-link detection currently updates
  group/queue state but does not automatically revoke an active managed-link
  row; review operator authorization explicitly.
- Public export/API (v2 `crawlerbot-groups-export`) includes community type,
  aggregate member/subscriber count when known, public dates and only active
  managed links explicitly authorized for publication; channel contributor
  requires the additional contributor consent. Discovered, private and revoked
  links, aliases and internal IDs are excluded. See
  [Managed links and invitations](../administration/invitations.md) for the full policy.

## Localization and UI

The bot uses `i18n.t(locale, key, ...)` with catalogs in `locales/`; per-user
language persists in `contacts.language` via `/language`. The web dashboard serves
`/api/i18n/<locale>` catalogs and `i18n.js` provides a shared selector and
contextual text/placeholder application. Each page has one HTML implementation;
there is no CDN, external font or tracking, and charts use local `chart-lite.js`.
See [Localization](../development/localization.md).

## Recovery

`entrypoint-cli.sh` owns CLI process restarts with backoff and validates
numeric/enums before launching; `ws_check.sh` uses `flock`/cooldown and
verifies recovery; `sx_watchdog.sh` keeps bounded logs and atomic state; the bot
reconnects with jittered backoff, bounded DM/event queues and tracked auxiliary
tasks. On initialization failure, the bot cancels and drains its WebSocket
reader and auxiliary tasks before retrying. Managed-link and command workers
recover stale claims. The supervisor restarts failed workers after about one
second and registers the member index worker only when both OSINT and member
indexing are enabled. No recovery script deletes databases, keys, WAL/SHM/journal
files or identity data. Tor and PostgreSQL startup/loss checks are TCP-level,
not full SOCKS/bootstrap or authenticated-query probes; see
[Security](../security/README.md) and
[Operations](../administration/operations.md).
