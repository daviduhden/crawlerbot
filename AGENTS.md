# AGENTS.md — crawlerbot development guide

## Project goals and philosophy

crawlerbot is a free, self-hosted, MIT-licensed SimpleX Chat group crawler,
bot and web dashboard. Priorities, in order: security, anonymity/privacy,
operational stability, data integrity, abuse resistance, recovery, efficiency,
SimpleX compatibility, maintainability and operator usability. Do not add
telemetry, centralized mandatory services, ads or monetization.

## Architecture and layout

- `bot.py`: scraper/frontend bot (event processing, commands, join queue,
  search, i18n dispatch, managed-link worker).
- `web_ui.py`: FastAPI dashboard; never accesses SimpleX credentials or CLI
  databases.
- `db.py`: SQLite/SQLCipher default backend and optional PostgreSQL backend;
  SQL translation and optional versioned migrations in `migrations/postgres/`.
- `managed_links.py`: permanent address and reusable group link persistence
  and action orchestration using only official SimpleX CLI commands.
- `i18n.py`, `locales/`: centralized localization (`en-US`, `es-ES`,
  `ru-RU`, `zh-Hans`).
- `simplex_link_parser.py`: untrusted link extraction/validation.
- `podman-compose.yml`, `Dockerfile*`, `postgres/init/`, `secrets/`:
  rootless Podman topology, SQLite/SQLCipher default with optional PostgreSQL
  profile, SimpleX isolation and Tor-only network.
- `sources/simplex-chat.lock`, `sources/simplexmq.lock`: immutable source pins.
- `scripts/`, `entrypoint-cli.sh`, `update-simplex.sh`, `setup.sh`:
  administration and recovery. `tests/`, `.github/workflows/ci.yml`: validation.

## Coding conventions

- Use Python 3.12+ syntax, explicit types on new code, `pathlib`, structured
  logging, parameterized SQL and context managers.
- Keep business logic out of SQL strings and presentation layers; use explicit
  internal interfaces and small, reviewable changes.
- Run `validate-python`/`validate-shell` or the equivalent Ruff/ShellCheck
  checks before proposing a change. Do not claim dynamic validation that was
  not performed.
- Documentation and code comments are in US English. Keep commands stable.

## Mandatory security, privacy and anonymity rules

- **Tor-only SimpleX traffic**: never attach SimpleX CLI containers to an
  external network, never add clearnet fallbacks, never weaken fail-closed Tor
  or DNS isolation. If Tor is down, SimpleX must stop.
- Never use host networking or expose PostgreSQL/public CLI ports. Keep
  internal networks, read-only rootfs, non-root UIDs, capability dropping,
  no-new-privileges and resource limits.
- Never modify or delete SimpleX Chat/SimpleXMQ-managed databases, WAL/SHM or
  journal files, and never convert SimpleX identity SQLite stores to
  PostgreSQL without an official upstream migration mechanism. Do not
  regenerate a valid address or create a new user on a transient failure.
- SQLite/SQLCipher is the default crawlerbot and SimpleX CLI store;
  PostgreSQL is optional (Compose profile `postgres`, explicit backend envs
  and rebuild of the CLI with `SIMPLEX_CLIENT_BACKEND=postgres`). When
  PostgreSQL is used, keep migrations, least-privilege roles, SCRAM-SHA-256,
  separate databases and bounded pools. Never log DSNs or passwords. Prefer
  secret files over environment credentials.
- Treat messages, names, descriptions and links as untrusted. Validate before
  queueing; never derive CLI commands from raw message text. Respect admin
  decisions, bans and explicit rejections.
- Permanent addresses and reusable group links are created/revoked only via
  official SimpleX operations. Membership never implies permission to publish.
  Never export private one-time invitations, DMs, member identities or
  SimpleX CLI data.
- Member search (`/osint`) is opt-in (`OSINT_ENABLED=0` default). Do not expand
  tracking/correlation of people without consent. A profile hash is not
  anonymity.
- No telemetry, no external trackers/CDNs, no secrets in images/logs/args.

## Invitations and i18n

- Managed links live in `managed_links`; explicit operator authorization lives
  in `managed_group_publications`; CLI operations are asynchronous requests in
  `managed_link_actions`. Keep operations idempotent and audit-friendly.
- Add user-facing strings to all four catalogs with matching placeholders.
  Never store translated command names; keep `/language` and command names
  language-independent. Validate catalogs via `i18n.validate_catalogs()`.

## Upstream snapshots and builds

- Update snapshots only with `./update-simplex.sh --update` (explicit,
  compatibility-checked, immutable commits). Never use floating `master`
  references in builds.
- Preserve the simplexmq commit pinned by simplex-chat's `cabal.project`.
  Build the default SQLite/SQLCipher client from source; optional PostgreSQL
  client builds use `+client_postgres`. Upstream supports `+server_postgres`
  for SMP/XFTP, but those services are not deployed here.
- Do not replace source builds with prebuilt binaries in CI.

## Testing, Git and secrets

- Use synthetic fixtures only; never access real databases, credentials,
  SimpleX groups/servers or private keys.
- Do not run tests locally (unit, integration, regression, smoke or container
  tests). Delegate all test execution to future manually dispatched GitHub
  Actions runs; prepare tests and report the CI jobs that must validate them.
- GitHub Actions workflows are manual-only: `workflow_dispatch` must be the
  sole trigger. Never add `push`, `pull_request`, `schedule` or automatic
  workflow triggers.
- Do not run destructive migrations or container tests against operator data.
- Do not make commits, pushes, releases or publications unless explicitly
  authorized by the repository owner. If authorized, use the owner's configured
  Git identity; agents must never add themselves as author/co-author.
- Keep temporary upstream checkouts in `mktemp -d` directories and clean them up.
- Respect pre-existing local changes; do not rewrite unrelated code.
