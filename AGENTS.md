# AGENTS.md — crawlerbot development guide

crawlerbot is a free, self-hosted, MIT-licensed SimpleX Chat group crawler,
bot and web dashboard. Priorities, in order: security, anonymity/privacy,
operational stability, data integrity, abuse resistance, recovery, efficiency,
SimpleX compatibility, maintainability and operator usability. Do not add
telemetry, centralized mandatory services, ads or monetization.

## Start here

- [.agents/README.md](.agents/README.md): skill routing and instruction index.
- Guidelines:
  [security-and-privacy](.agents/guidelines/security-and-privacy.md),
  [validation](.agents/guidelines/validation.md),
  [git-and-change-control](.agents/guidelines/git-and-change-control.md),
  [knowledge-maintenance](.agents/guidelines/knowledge-maintenance.md).
- [docs/README.md](docs/README.md): canonical docs map, starting with
  [architecture](docs/architecture/README.md),
  [development](docs/development/README.md) and
  [security](docs/security/README.md).
- [CONTRIBUTING.md](CONTRIBUTING.md) and [.github/SECURITY.md](.github/SECURITY.md).

## Non-negotiable invariants

- Tor-only, fail-closed SimpleX networking and DNS isolation; no clearnet
  fallback, host networking, weak DNS or exposed internal ports. See
  [security-and-privacy](.agents/guidelines/security-and-privacy.md) and
  [architecture](docs/architecture/README.md).
- Hardened rootless containers: non-root, read-only rootfs, dropped
  capabilities, no-new-privileges, minimal mounts, resource limits and no
  credentials in web or SimpleX containers.
- Never modify/delete SimpleX-managed DB/WAL/SHM/journal files or convert
  identity SQLite stores to PostgreSQL manually; never regenerate an identity
  or address on a transient failure.
- SQLite is crawlerbot's default store (plain Python `sqlite3`; no
  application-level SQLCipher key is injected); SimpleX CLI profiles use the
  upstream SQLCipher-capable SQLite build. PostgreSQL is optional with
  versioned migrations, least-privilege roles, SCRAM-SHA-256 and secret files.
- Treat messages, names, descriptions and links as untrusted. Use parameterized
  SQL, bounded parsing and allowlisted CLI builders; never derive CLI commands
  from raw message text.
- Permanent addresses and reusable links use official SimpleX operations only.
  Membership never implies publication permission; channel contributor
  publication needs explicit per-link consent, and only verified, authorized
  public links appear in search, notifications, rankings, exports or APIs.
- No telemetry, trackers, CDNs, ads or external mandatory services. Never log
  private messages, links, member data, DSNs, passwords or secrets; never commit
  credentials or key material (`secrets/` stays 0600 and gitignored).
- Report vulnerabilities privately through
  [.github/SECURITY.md](.github/SECURITY.md) only. Do not disclose unfixed
  details or publish advisories/CVEs without explicit owner authorization.

## Source map

- `bot.py`: scraper/frontend event processing, commands, join queue, search,
  i18n dispatch, managed-link worker and pinned SimpleX CLI command builders.
- `web_ui.py`: FastAPI dashboard; never reads SimpleX credentials or CLI DBs.
- `db.py`, `schema_contract.py`, `migrations/postgres/`: SQLite default,
  optional PostgreSQL translation, schema contract and migrations `001`–`006`.
- `community_model.py`, `community_search.py`, `link_utils.py`: community
  type/role model, publication policy, search parsing and link normalization.
- `managed_links.py`, `simplex_link_parser.py`: managed links, actions,
  consent, conflicts and untrusted link parsing.
- `i18n.py`, `locales/`: four catalogs (`en-US`, `es-ES`, `ru-RU`, `zh-Hans`).
- `Dockerfile*`, `podman-compose.yml`, `entrypoint-cli.sh`, `torrc`,
  `postgres/init/`: rootless Tor-only container topology.
- `sources/*.lock`, `patches/`, `update-simplex.sh`, `scripts/ci/`: immutable
  pins, optional patches, strict source prep/build verification and checks.
- `.github/workflows/`: manual `ci.yml` (also `workflow_call`), sole scheduled
  `update-simplex.yml`, and manual-only security/knowledge workflows.
- Details: [architecture](docs/architecture/README.md),
  [administration](docs/administration/README.md),
  [reference](docs/reference/README.md) and
  [development](docs/development/README.md).

## Working rules

- Use synthetic fixtures only; never access real operator databases,
  credentials, SimpleX groups/servers or private keys.
- Do not run unit, integration, regression, smoke or container tests locally,
  and do not dispatch workflows during static work. Run only the static checks
  in [validation](.agents/guidelines/validation.md), report what actually ran,
  and name the CI jobs that must validate the change.
- Use Python 3.12+, explicit types, `pathlib`, parameterized SQL and
  `db.transaction(conn)` for multi-statement writes. Docs and comments use
  US English.
- Respect pre-existing local changes; keep diffs small and focused. Do not
  commit, push, release or publish without explicit owner authorization; if
  authorized, use the owner's Git identity and never add agent authors or
  co-authors. Preserve MIT licensing and attributions.
- Never add automatic workflow triggers beyond `update-simplex.yml`'s weekly
  schedule and `ci.yml`'s `workflow_call`, and never force-push or weaken
  `protect-main`, SHA pinning, secret scanning or remote security settings
  without owner authorization.
- Keep `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md`, `.github/SECURITY.md`, GitHub
  security configuration and all docs synchronized with behavior and
  procedures. See
  [git-and-change-control](.agents/guidelines/git-and-change-control.md).

## Continuous Agent & Skills Maintenance

Agent instructions and skills are living repository artifacts. Every
repository modification—code, configuration, dependencies, tests, workflows,
documentation or architecture—must include an agent/skills synchronization
step. Never claim completion when this review was skipped or failed.

Before finishing a task:

1. Inventory `AGENTS.md`, `.agents/README.md`, `.agents/guidelines/*.md` and
   `.agents/skills/**/SKILL.md` (plus any tool-specific instruction files).
2. Map changed paths and behavior to affected skills; read those skills and the
   canonical docs they cite.
3. Update applicable skills/instructions when procedures, commands, paths,
   assumptions, validations or reusable knowledge changed. Remove stale or
   contradictory guidance and keep this root file concise.
4. Validate structure with `perl scripts/validate-agent-knowledge.pl --scope
   worktree` for local changes or `--scope range --base <base-ref> --head
   HEAD` for committed ranges. The manual
   `.github/workflows/agent-knowledge-validation.yml` workflow runs canonical
   contract tests and validation; structural checks do not replace semantic
   review, and contract tests are not run locally.
5. Report reviewed/updated instruction files, knowledge incorporated or
   corrected, validations actually run and `PASS`/`FAIL` in the final
   **Agent & Skills Synchronization** summary.
6. Keep `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md` and
   [docs/development/README.md](docs/development/README.md) aligned with actual
   behavior and CI procedures, including shared links and contributor-facing
   commands. Do not copy agent-only restrictions (such as the local-test
   prohibition) into human contributor docs.
7. Keep [.github/SECURITY.md](.github/SECURITY.md),
   [docs/security/README.md](docs/security/README.md),
   [.github/ISSUE_TEMPLATE/config.yml](.github/ISSUE_TEMPLATE/config.yml),
   [.github/dependabot.yml](.github/dependabot.yml) and GitHub security
   workflows synchronized; run `python3 scripts/ci/check-github-security.py`
   before proposing changes.

For validator output changes, check both the human and machine formats.
Keep control characters in file names escaped in terminal output and
preserve the original paths in decoded JSON. Neither rendering mode changes
the status or exit code. Include Unicode separators as well as ASCII
controls when checking this distinction.

See the [Agent Knowledge Validation Contract](.agents/agent-knowledge-validation.md)
for rules, JSON output, configuration and extension details, and
[knowledge-maintenance](.agents/guidelines/knowledge-maintenance.md) for the
detailed procedure. Keep the canonical validator and black-box contract test
byte-identical across adopting repositories unless the shared contract is
updated everywhere; do not modify them during ordinary repository changes.
