# Security

For vulnerability reporting, coordinated disclosure, supported versions, and
GitHub Security Advisory procedures, see [.github/SECURITY.md](../.github/SECURITY.md).
Do not include sensitive vulnerability details in public issues or logs.

## Threat model and guarantees

Protected assets: SimpleX cryptographic identities/keys, contacts, group
metadata, user DMs/privacy, bot identity/address, default SQLite/SQLCipher
stores, optional PostgreSQL data and credentials. Adversaries include untrusted SimpleX messages/group metadata,
malicious links/avatars, abusive users, remote dashboard attackers and
credential leakage through logs/images.

Guarantees by construction/static review:
- SimpleX CLIs have no external network route; only Tor has `egress`, DNS
  resolves through Tor DNSPort, and entrypoint stops CLI when Tor (or enabled
  PostgreSQL) is lost. No clearnet fallback is configured (`--socks-mode always`,
  `--smp-proxy-fallback no`; `--host-mode public` only selects preferred SMP
  server hosts, while all connections still go through the Tor SOCKS proxy).
  The entrypoint also rejects a runtime DB backend that differs from the
  compiled client-store marker and rejects passwords embedded in the DSN (use
  `SIMPLEX_DB_PASSWORD_FILE`). The scraper CLI mounts only `bot-data/exports`
  for handoff/zombie flags, not full bot-data.
- CLI command syntax matches the pinned SimpleX 7.2 snapshots recorded in
  `sources/*.lock` (structured `/_delete item`, `/_join #<gid>`, `/_create
  user` NewUser JSON, `/_send ... json`). Unknown events/malformed payloads are
  ignored defensively; role changes only apply when the event member matches
  the bot's stored member id. Locks carry SHA-256 fingerprints of upstream build
  metadata and are updated only after the reusable CI matrix validates one
  candidate pair. The pinned upstream line builds with GHC 9.14.2/Cabal
  3.16.1.0 and keeps every SimpleX connection behind Tor; `--smp-proxy
  unprotected` is used intentionally with `--socks-mode always` so traffic
  still uses Tor SOCKS (it only disables SMP proxy indirection). Remote-control
  commands are never exposed through crawlerbot's allowlisted CLI commands;
  the internal-network topology remains the final boundary.
- Web dashboard binds host loopback only, validates the `Host` header against
  explicit allowed hostnames (`WEBUI_ALLOWED_HOSTS`, default loopback) to block
  DNS rebinding, denies non-loopback without password (fail-closed), and
  enforces a configured password for loopback/proxied clients too (with an
  explicit development-only opt-out). It uses constant-time comparison, CSRF
  header/origin checks, CSP and security headers, request/query/body limits
  (including chunked request body counting), bounded rate-limit buckets,
  no-store API responses, safe avatar/captcha path resolution and no external
  assets.
- Containers use non-root UID/keep-id, `cap_drop: ALL`, no-new-privileges,
  read-only rootfs, tmpfs, resource limits, no host network/socket or
  unminimized mount; optional PostgreSQL has no published port and separate roles.
- Input is untrusted: link parser validates group links, regex has static
  ReDoS guards/limits, SQL is parameterized (including parameterized LIKE
  escaping), managed links use official SimpleX operations, exports use
  explicit allowlists, `/source` ZIPs are bounded and reject VCS/env/secret/
  database/key paths. Ignored contacts are not answered; member endpoints are
  gated on OSINT opt-in.

Limits: guarantees depend on unmodified compose topology, trusted host/runtime
and verified secrets/source manifests; they do not replace runtime testing.
SQLite is the default crawlerbot store (Python `sqlite3`, not application-level
SQLCipher-encrypted); SimpleX CLI uses its SQLCipher-capable SQLite build, but
crawlerbot does not inject a passphrase into argv, so at-rest encryption of the
default files depends on host/volume encryption. Optional PostgreSQL data at
rest is not application-encrypted; use host disk encryption and encrypted
backups. Raw logs/files backups must be protected as secrets. Member hashes and
profile hashes are not anonymity; OSINT remains opt-in and subject to consent
and retention policy.

## Secrets and configuration

Use `secrets/` files mode 0600 (gitignored) mounted read-only; prefer
`WEBUI_PASSWORD_FILE` over environment password. Never put credentials in
images/args/logs. Config validation fails closed for invalid DB/Tor/role/url
configuration. Logs redact messages/private links/DSN/passwords.

## Invitation permissions

Tor listens on loopback and the two static internal addresses only (no
`0.0.0.0` bind on egress). `entrypoint-cli.sh` fails closed if the compiled
backend marker is missing/empty or mismatched. PostgreSQL init secrets are
passed via environment variables read with `psql \getenv`, not argv.
Address/community link operations require explicit admin actions; link
creation requires publication authorization, verified community type/role and
joined admin/owner role plus CLI permission enforcement. Channel contributor
links (CLI role `member`) require explicit per-link contributor publication
consent in addition to publication authorization and are excluded from all
public surfaces without it. Discovered links stay unpublished/unknown-role,
link conflicts require explicit role-change/rotation actions, consent never
transfers across links/community type changes, and revocation never
auto-regenerates. Private invitations are never exported or logged.

## GitHub security integration

Private vulnerability reporting and GitHub Security Advisories are enabled for
this public repository. Reports must use
<https://github.com/daviduhden/crawlerbot/security/advisories/new>; issue
templates link to that private form and never request public disclosure.
Maintainers triage reports privately in a draft advisory, prepare and validate
fixes before publication, publish advisories only with explicit owner
authorization, and request a CVE through GitHub only when justified and
authorized. See `.github/SECURITY.md` for the complete procedure.

Repository security features verified through the GitHub API:

- Dependabot alerts, Dependabot security updates, dependency graph/SBOM,
  secret scanning, push protection, and private vulnerability reporting are
  enabled.
- GitHub Actions requires full-length commit SHA action pins
  (`sha_pinning_required: true`), and the active `protect-main` ruleset blocks
  default-branch deletion and non-fast-forward (force) pushes while allowing
  normal owner fast-forward pushes.
- GitHub CodeQL default setup is configured for GitHub Actions,
  JavaScript/TypeScript, and Python (weekly schedule plus repository events);
  do not add an advanced CodeQL workflow alongside active default setup.
- Default `GITHUB_TOKEN` permissions are read-only, and workflow approvals for
  pull request reviews are disabled. Repository workflow policy has two narrow
  exceptions: `update-simplex.yml` is scheduled weekly plus manual and its
  `publish` job alone receives job-scoped `contents: write` after all read-only
  validation jobs succeed; `ci.yml` may be called via `workflow_call`. All
  other workflows remain `workflow_dispatch` only; no push or pull_request
  triggers are used.
- Dependabot version updates live in `.github/dependabot.yml` for `pip`,
  `github-actions`, and `docker`: minor/patch updates are grouped, major
  updates stay separate, and no license policy is imposed. Python dependencies
  are pinned directly without a lockfile, so the GitHub dependency graph/SBOM
  covers direct Python pins and workflow actions while the manual CI
  `pip-audit` step resolves and audits the Python tree including transitive
  dependencies. SimpleX source commits are custom immutable pins with SHA-256
  build-file fingerprints managed by `update-simplex.sh` and the
  `update-simplex` workflow; the PostgreSQL image digest in `podman-compose.yml`
  is not matched by Dependabot's Docker Compose detector and is reviewed
  manually.
- Manual-only security workflows: `.github/workflows/dependency-review.yml`
  reviews dependency changes between supplied refs, and
  `.github/workflows/security-analysis.yml` uploads ShellCheck and Hadolint
  SARIF to code scanning with distinct categories (with `security-events:
  write` granted only to those SARIF upload jobs). Neither workflow blocks
  development or adds automatic triggers; dispatch them only with owner
  authorization:
  `gh workflow run dependency-review.yml --ref main -f base-ref=<ref> -f head-ref=<ref>`
  and `gh workflow run security-analysis.yml --ref main`.
- `scripts/ci/check-github-security.py` statically validates workflow triggers,
  least-privilege permissions, SHA-pinned actions with version comments,
  checkout credential persistence, Dependabot coverage, security policy/issue
  template links, and secret ignore patterns.

Secret scanning non-provider patterns and validity checks remain disabled:
the repository update API left them disabled for this personal public
repository, and validity checks require an organization-owned repository with
GitHub Secret Protection. Re-check these settings under repository Settings >
Advanced Security and enable them only if the repository's plan supports them.

Read-only verification commands for the remote security settings:

```sh
gh api repos/daviduhden/crawlerbot --jq '.security_and_analysis'
gh api repos/daviduhden/crawlerbot/actions/permissions
gh api repos/daviduhden/crawlerbot/rulesets
```

Build provenance/artifact attestations and SBOM attestations are not configured
because the workflows do not publish releases, packages, or container images;
CI artifacts are short-lived internal handoffs. If publishing is added later,
use `actions/attest` with scoped `id-token: write` and `attestations: write`
plus an SBOM/checksum workflow, subject to owner authorization. OIDC cloud
deployment is not used by this project. OpenSSF Scorecard is not added because
its typical automatic triggers conflict with the repository's reviewed
workflow-trigger policy and it would add an external service/workflow
dependency; the purpose-built checks in `check-github-security.py` enforce the
local policy.

## Observations and residual risks

Static checks cannot prove SQLite/SQLCipher, optional PostgreSQL, SimpleX or
container runtime behavior; CI runs (manually dispatched or the scheduled/manual
update-simplex validation matrix) must perform integration and smoke tests for
both bot backends and both SimpleX client builds (`sqlite` and `postgres`). Do not run test suites locally. Review
`docs/PRIVACY.md`,
`.agents/skills/tor-network-security/SKILL.md` and `AGENTS.md` before changes.
