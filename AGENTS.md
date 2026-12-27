# AGENTS.md — crawlerbot development guide

## Project goals and philosophy

crawlerbot is a free, self-hosted, MIT-licensed SimpleX Chat group crawler,
bot and web dashboard. Priorities, in order: security, anonymity/privacy,
operational stability, data integrity, abuse resistance, recovery, efficiency,
SimpleX compatibility, maintainability and operator usability. Do not add
telemetry, centralized mandatory services, ads or monetization.

## Architecture and layout

- `bot.py`: scraper/frontend bot (event processing, commands, join queue,
  search, i18n dispatch, managed-link worker, pinned SimpleX CLI command
  builders).
- `web_ui.py`: FastAPI dashboard; never accesses SimpleX credentials or CLI
  databases.
- `db.py`: SQLite/SQLCipher default backend and optional PostgreSQL backend;
  SQL translation and optional versioned migrations in `migrations/postgres/`.
- `community_model.py`: shared group/channel/unknown model, join-role matrix
  (`member`/`observer`/`contributor`), CLI role mapping, search filters and
  publication policy (authorized public links only; channel `contributor`
  requires an extra explicit contributor consent).
- `community_search.py`, `link_utils.py`, `schema_contract.py`: pure search
  parsing/boolean matching, shared link normalization for bot/web, and shared
  SQLite compatibility DDL plus required-column schema contract; keep Docker
  COPY lists and Compose bind mounts in sync (validated by packaging tests).
- `managed_links.py`: permanent address and reusable community (group or
  channel) link persistence, discovery provenance, multi-link relation,
  conflict-safe rotation/role actions and publication policy using only
  official SimpleX CLI commands.
- `i18n.py`, `locales/`: centralized localization (`en-US`, `es-ES`,
  `ru-RU`, `zh-Hans`).
- `simplex_link_parser.py`: untrusted link extraction/validation.
- `podman-compose.yml`, `Dockerfile*`, `postgres/init/`, `secrets/`:
  rootless Podman topology, SQLite/SQLCipher default with optional PostgreSQL
  profile, SimpleX isolation and Tor-only network.
- `migrations/postgres/`: versioned schema including `005` community types,
  join roles, link provenance/verification/availability and multi-link
  constraints and `006` catalog composite indexes; keep SQLite startup
  migrations, `schema_contract.py` and PostgreSQL parity aligned. Wrap
  multi-statement critical writes in `db_layer.transaction(conn)` (not just
  legacy `commit()` calls). Web dashboard enforces explicit Host allowlist and
  applies configured Basic auth to loopback/proxied clients too.
- `sources/simplex-chat.lock`, `sources/simplexmq.lock`: immutable source pins
  with SHA-256 fingerprints of upstream `cabal.project`/`.cabal` build files.
- `patches/simplex-chat/`, `patches/simplexmq/`: strict optional upstream patch
  series; no patches are currently required. Each `sources/<name>.lock` carries
  the authoritative `patches` array (`file` + `sha256`) that must match the
  patch directory exactly; READMEs document rationale/removal conditions only.
- `scripts/ci/simplex_sources.py`, `scripts/ci/prepare-simplex-source.sh`,
  `scripts/ci/verify-sources.py`, `scripts/ci/build-simplex-source.sh`:
  candidate resolution, strict clean source preparation, integrity verification
  and staged source builds. `scripts/`, `entrypoint-cli.sh`,
  `update-simplex.sh`, `setup.sh`: administration and recovery.
- `.github/workflows/ci.yml` is the reusable validation workflow
  (`workflow_dispatch` + `workflow_call`); `.github/workflows/update-simplex.yml`
  is the sole scheduled workflow (weekly `schedule` + `workflow_dispatch`).
  Resolve/prepare/validation jobs are read-only; only the separate `publish`
  job in `update-simplex.yml` has job-scoped `contents: write` and runs after
  all validation jobs succeed. All other workflows remain `workflow_dispatch`
  only. `tests/`, `.github/workflows/ci.yml`: validation.
- `.github/SECURITY.md`, `.github/ISSUE_TEMPLATE/config.yml`,
  `.github/dependabot.yml`, `.github/workflows/dependency-review.yml`,
  `.github/workflows/security-analysis.yml`, `scripts/ci/check-github-security.py`:
  GitHub security policy/private reporting, dependency updates, manual-only
  dependency review, supplemental SARIF analysis and static configuration checks.

## Coding conventions

- Use Python 3.12+ syntax, explicit types on new code, `pathlib`, structured
  logging, parameterized SQL and context managers.
- Keep business logic out of SQL strings and presentation layers; use explicit
  internal interfaces and small, reviewable changes.
- Use `db.transaction(conn)` for multi-statement writes so SQLite
  (`BEGIN IMMEDIATE`) and PostgreSQL (explicit transaction) behave atomically;
  do not rely on the legacy autocommit `commit()` compatibility no-op alone.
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
- Keep CLI command syntax aligned with the pinned SimpleX snapshots (for
  example `/_delete item <ref> <id> internal`, `/_join #<gid>`, structured
  `/_send ... json` payloads). Prefer structured API responses over parsing
  human-facing text, validate every token interpolated into a CLI command,
  and treat unknown events as harmless no-ops.
- Validate and bound `/source` archives as public source only (no VCS/env/
  secret/database/key paths, bounded entries and uncompressed size). Ignore
  operator-ignored contacts and never expand member correlation without
  explicit opt-in policy and consent.
- Never mount the full bot data directory into SimpleX CLI containers; share
  only the exports subdirectory needed for explicit file handoff and zombie
  flags.
- Member search (`/osint`) is opt-in (`OSINT_ENABLED=0` default). Do not expand
  tracking/correlation of people without consent. A profile hash is not
  anonymity.
- No telemetry, no external trackers/CDNs, no secrets in images/logs/args.
- Never disclose unfixed vulnerabilities in public issues, discussions, pull
  requests, comments, CI logs, commits, or documentation. Route reports through
  GitHub Private Vulnerability Reporting/Security Advisories
  (`.github/SECURITY.md`). Do not publish security advisories or request CVE
  identifiers without explicit repository-owner authorization.
- Keep secret scanning/push protection compatible: never commit real
  credentials or key material (including `.env*`, `*.pem`, `*.key`); keep
  gitignored `secrets/` (0600) and ephemeral synthetic CI credentials only.

## Invitations and i18n

- Managed links live in `managed_links`; explicit operator authorization lives
  in `managed_group_publications` and per-link publication/contributor flags;
  CLI operations are asynchronous requests in `managed_link_actions`. Keep
  operations idempotent and audit-friendly.
- Channels are supported communities: channel links use `/c#` and join roles
  `observer` (default) or `contributor` (CLI role `member`; requires explicit
  per-link contributor publication consent in addition to publication
  authorization). Groups use `member` (default) or `observer`; unknown
  communities never auto-publish. Discovered links are stored unpublished with
  unknown role. One active managed link per identity/community is enforced in
  application logic with conflict errors and explicit `set_group_link_role` /
  `rotate_group_link` actions (never silent replacement/revocation or consent
  transfer across links/type changes).
- Bot search accepts `type:group|channel|unknown` and
  `role:member|observer|contributor|unknown` filters over authorized public
  links only, including grouped boolean queries; `/groups`, `/channels`,
  `/new groups|channels` and `/hot groups|channels` expose the same policy.
  Public exports (`crawlerbot-groups-export` v2), notifications, rankings and
  dashboard/public APIs exclude private, revoked and unauthorized contributor
  links; channel subscriber counts use `publicMemberCount` when available.
- Add user-facing strings to all four catalogs with matching placeholders.
  Never store translated command names; keep `/language` and command names
  language-independent. Validate catalogs via `i18n.validate_catalogs()`.

## Upstream snapshots and builds

- Update snapshots with the scheduled/manual `update-simplex.yml` workflow or
  locally with `./update-simplex.sh --update` (explicit, compatibility-checked,
  immutable commits). Never use floating `master` references in builds. The
  workflow resolves both upstream heads once, derives simplexmq exclusively
  from simplex-chat's `cabal.project` pin, uploads candidate lock manifests,
  runs the complete reusable CI matrix against that exact candidate pair, and
  only then publishes the two lock files from a least-privilege publish job.
  Failed validation must leave the previous validated pair untouched. Keep each
  lock's recorded branch accurate for `--check`/`--update`.
- Source preparation must stay clean, deterministic, idempotent and strict:
  fetch exact commits into a fresh tree, initialize pinned submodules, verify
  HEADs, clean status and SHA-256 fingerprints, and apply any patches with
  `git apply --check` then `git apply --index` (no fuzz, no reverse/partial
  application, no `|| true`). Keep the authoritative `patches` entries
  (`file` + `sha256`) in `sources/<name>.lock` synchronized with
  `patches/<name>/`, and rationale/removal conditions in `patches/*/README.md`;
  currently no upstream patches are necessary. Never patch SimpleX protocols,
  cryptography or authorization checks.
- Preserve the simplexmq commit pinned by simplex-chat's `cabal.project`.
  Build the default SQLite/SQLCipher client from source; optional PostgreSQL
  client builds use `+client_postgres`. Upstream supports `+server_postgres`
  for SMP/XFTP, but those services are not deployed here.
- The pinned SimpleXMQ 7.2 commit is GHC 9.14.2-only and requires Cabal
  3.16.1.0. Keep `Dockerfile.simplex-cli`, manual CI, and docs on GHC 9.14.2 /
  Cabal 3.16.1.0 with the pinned GHCUP metadata snapshot; do not downgrade the
  toolchain while the locks follow the upstream GHC 9.14 line. Always use those
  exact versions (prefer already active matching binaries, otherwise
  GHCup-managed versions); do not substitute system/Homebrew versions such as
  GHC 9.14.1 or Cabal 3.18.
- Do not replace source builds with prebuilt binaries in CI. The manual CI
  matrix builds both SQLite/SQLCipher and optional PostgreSQL client stores
  and smoke-tests identity persistence for each; never trigger workflows
  during static audits.

## Testing, Git and secrets

- Use synthetic fixtures only; never access real databases, credentials,
  SimpleX groups/servers or private keys.
- Do not run tests locally (unit, integration, regression, smoke or container
  tests). Delegate test execution to GitHub Actions: manually dispatched CI
  runs or the scheduled/manual `update-simplex.yml` workflow, which invokes
  the same reusable CI validation matrix; prepare tests and report the CI jobs
  that must validate them.
- GitHub Actions policy has exactly two narrow, validated exceptions to
  manual-only workflows: `update-simplex.yml` may use weekly `schedule` plus
  `workflow_dispatch`, and `ci.yml` may expose `workflow_call` so the update
  workflow can run the full validation matrix. Never add `push`,
  `pull_request`, `pull_request_target` or other automatic triggers.
  `agent-knowledge-validation.yml`, `dependency-review.yml` and
  `security-analysis.yml` remain `workflow_dispatch` only. Pin external actions
  to full commit SHAs with version comments, keep top-level permissions
  read-only (`contents: read`), disable checkout credential persistence,
  grant `security-events: write` only on manual SARIF-upload jobs, and grant
  `contents: write` only to the `publish` job in `update-simplex.yml` after all
  validation jobs succeed. Run `scripts/ci/check-github-security.py` when
  editing GitHub configuration.
- GitHub Code Scanning default setup is configured remotely for Python,
  JavaScript/TypeScript and GitHub Actions. Do not add an advanced CodeQL
  workflow while default setup is active; changing/removing default setup or
  any other remote repository security setting (rulesets, branch protection,
  secret scanning options, Actions permissions) requires explicit owner
  authorization and verified admin instructions.
- Dependabot version updates cover pip, github-actions and docker in
  `.github/dependabot.yml`; Dependabot alerts/security updates, dependency
  graph/SBOM, secret scanning/push protection and private vulnerability reporting
  are repository features. GitHub Actions requires full-length SHA pins
  (`sha_pinning_required: true`) and the active `protect-main` ruleset blocks
  default-branch deletion and force pushes; do not weaken or remove these
  protections without explicit owner authorization. Do not add further
  automatic/scheduled workflows beyond the reviewed `update-simplex.yml`
  snapshot updater or introduce publishing/attestation machinery without a real
  release artifact requirement and explicit authorization.
- Do not run destructive migrations or container tests against operator data.
- Do not make commits, pushes, releases or publications unless explicitly
  authorized by the repository owner. If authorized, use the owner's configured
  Git identity; agents must never add themselves as author/co-author.
- Keep temporary upstream checkouts in `mktemp -d` directories and clean them up.
- Respect pre-existing local changes; do not rewrite unrelated code.

## Continuous Agent & Skills Maintenance

Agent instructions and skills are living repository artifacts. Every
repository modification—code, configuration, dependencies, tests, workflows,
documentation or architecture—must include an agent/skills synchronization
step. A code change without corresponding agent knowledge maintenance is
incomplete; never claim completion when that review was skipped or failed.

Before finishing a task:

1. Inventory `AGENTS.md`, `.agents/skills/**/SKILL.md` and any tool-specific
   instruction files present.
2. Map changed paths and behavior to the affected skills; read them and the
   canonical docs they cite.
3. Update applicable skills/instructions when procedures, commands, paths,
   assumptions, validations or reusable knowledge changed. Remove stale or
   contradictory guidance and keep root guidance aligned.
4. Validate structural consistency with `perl scripts/validate-agent-knowledge.pl
   --scope worktree` for local changes or `--scope range --base <base-ref>
   --head HEAD` for committed ranges. The manual
   `.github/workflows/agent-knowledge-validation.yml` workflow runs the
   canonical contract tests and validation; structural checks do not replace
   semantic review.
5. Report reviewed/updated instruction files, knowledge incorporated or
   corrected, validations actually run, and `PASS`/`FAIL` in the final
   **Agent & Skills Synchronization** summary.
6. Keep [CONTRIBUTING.md](CONTRIBUTING.md) and
   [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md) aligned with this file,
   [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md), and the manually dispatched CI
   workflow; verify that contribution links and validation commands remain
   current when repository procedures change.
7. Keep [.github/SECURITY.md](.github/SECURITY.md),
   [docs/SECURITY.md](docs/SECURITY.md),
   [.github/ISSUE_TEMPLATE/config.yml](.github/ISSUE_TEMPLATE/config.yml),
   [.github/dependabot.yml](.github/dependabot.yml) and the GitHub security
   workflows synchronized with repository reporting, dependency and validation
   procedures; run `python3 scripts/ci/check-github-security.py` before
   proposing changes.

See the [Agent Knowledge Validation Contract](docs/agent-knowledge-validation.md)
for rules, JSON output, configuration and extension details. Keep the
canonical validator and black-box contract test byte-identical across adopting
repositories unless the shared contract is updated everywhere.
