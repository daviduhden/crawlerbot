# Security and privacy guardrails

These rules apply to every change. They are owned here; skills and human docs
should link to them instead of restating them differently. See
[AGENTS.md](../../AGENTS.md) for priorities and
[security overview](../../docs/security/README.md) and
[architecture](../../docs/architecture/README.md) for system context.

## Network and container boundaries

- SimpleX traffic is Tor-only and fail-closed. Only `tor` may attach to an
  egress network; SimpleX CLIs stay on internal networks, CLI DNS uses Tor
  DNSPort only, and PostgreSQL uses an internal static address. No clearnet
  fallback, weak DNS resolver, host networking, published CLI/PostgreSQL ports
  or disabled health checks. If Tor is down, SimpleX must stop. See the
  [tor-network-security skill](../skills/tor-network-security/SKILL.md).
- Keep containers hardened: rootless Podman, non-root UID/keep-id, dropped
  capabilities, `no-new-privileges`, read-only rootfs, isolated tmpfs,
  resource limits and minimal mounts. Never mount container sockets, the full
  bot data directory into a SimpleX CLI, or SimpleX credentials/CLI databases
  into the web dashboard. PostgreSQL init reads secret files and passes values
  through environment variables for `\getenv`, never argv. See the
  [container-hardening skill](../skills/container-hardening/SKILL.md).

## Database and identity safety

- Never modify or delete SimpleX Chat/SimpleXMQ-managed databases, WAL/SHM or
  journal files. Never convert SimpleX identity SQLite stores to PostgreSQL
  without an official upstream migration mechanism.
- Do not regenerate a valid SimpleX address, identity or user on a transient
  failure, timeout or database outage. Startup recovers an existing identity
  and creates one only on an explicit no-address response. See the
  [invitation-management skill](../skills/invitation-management/SKILL.md).
- SQLite is crawlerbot's default store (plain Python `sqlite3`; no
  application-level SQLCipher key is injected); SimpleX CLI profiles use the
  upstream SQLCipher-capable SQLite build. Optional PostgreSQL uses separate
  least-privilege roles and databases, SCRAM-SHA-256 passwords from secret
  files, bounded pools and timeouts, and versioned migrations. Never log DSNs
  or passwords. Prefer secret files over environment credentials. See the
  [maintain-postgresql skill](../skills/maintain-postgresql/SKILL.md).

## Untrusted input and publication policy

- Treat messages, names, descriptions, links, files and CLI payloads as
  untrusted. Validate and bound input before queueing, use parameterized SQL
  and conservative regex/parsing limits, and never derive CLI commands or
  shell commands from raw message text.
- Use allowlisted official SimpleX CLI builders with validated tokens and
  prefer structured JSON responses over parsing human-facing text. Treat
  unknown events as harmless no-ops and never expose arbitrary CLI or
  remote-control commands to chat input.
- Membership never implies publication consent. Only verified active managed
  links with explicit operator authorization and policy-compatible
  publication flags may appear publicly; channel contributor links also need
  explicit contributor publication consent. Discovered links stay unpublished.
  Never export private one-time invitations, direct messages, member
  identities or SimpleX CLI data. See
  [invitation-management skill](../skills/invitation-management/SKILL.md),
  [maintain-search skill](../skills/maintain-search/SKILL.md) and
  [privacy guide](../../docs/security/privacy.md).

## Privacy, logging and secrets

- Member search (`/osint`) is opt-in with `OSINT_ENABLED=0` by default. Do not
  expand tracking or correlation of people without explicit opt-in policy and
  consent; a profile hash is not anonymity. Retention pruning for OSINT data
  must still run if collection is later disabled. Account for known gaps:
  member display names/bios are still scanned for links even with OSINT
  disabled, and some retention/export temp cleanup paths are incomplete (see
  [privacy guide](../../docs/security/privacy.md)).
- No telemetry, external trackers, CDNs, ads or mandatory centralized
  services.
- Never log private messages, private links, addresses, member data, DSNs,
  passwords, tokens, raw CLI error payloads or remote file names/captions.
  Redact before truncating. See the
  [review-privacy skill](../skills/review-privacy/SKILL.md).
- Never commit real credentials or key material (including `.env*`, `*.pem`,
  `*.key`, databases or runtime state). Keep gitignored `secrets/` at mode
  0600 and use only ephemeral synthetic credentials in CI. Keep changes
  compatible with secret scanning and push protection.

## Vulnerability disclosure and documentation honesty

- Report suspected vulnerabilities privately through
  [.github/SECURITY.md](../../.github/SECURITY.md) using GitHub Private
  Vulnerability Reporting/Security Advisories. Never disclose unfixed
  vulnerabilities in public issues, discussions, pull requests, comments, CI
  logs, commits or documentation.
- Do not publish security advisories or request CVE identifiers without
  explicit repository-owner authorization. Do not make remote GitHub security
  setting changes without owner authorization. See the
  [github-security skill](../skills/github-security/SKILL.md).
- Documentation and reviews must not hide known defects, weak defaults or
  unverified claims. State limitations and residual risks plainly.
