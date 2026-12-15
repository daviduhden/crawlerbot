# Security

## Threat model and guarantees

Protected assets: SimpleX cryptographic identities/keys, contacts, group
metadata, user DMs/privacy, bot identity/address, default SQLite/SQLCipher
stores, optional PostgreSQL data and credentials. Adversaries include untrusted SimpleX messages/group metadata,
malicious links/avatars, abusive users, remote dashboard attackers and
credential leakage through logs/images.

Guarantees by construction/static review:
- SimpleX CLIs have no external network route; only Tor has `egress`, DNS
  resolves through Tor DNSPort, and entrypoint stops CLI when Tor (or enabled
  PostgreSQL) is lost. No clearnet fallback is configured.
- Web dashboard binds host loopback only, denies non-loopback without password
  (fail-closed), uses constant-time comparison, CSRF header/origin checks, CSP
  and security headers, request/query/body limits and no external assets.
- Containers use non-root UID/keep-id, `cap_drop: ALL`, no-new-privileges,
  read-only rootfs, tmpfs, resource limits, no host network/socket or
  unminimized mount; optional PostgreSQL has no published port and separate roles.
- Input is untrusted: link parser validates group links, regex has static
  ReDoS guards/limits, SQL is parameterized, managed links use official
  SimpleX operations, exports use explicit allowlists.

Limits: guarantees depend on unmodified compose topology, trusted host/runtime
and verified secrets/source manifests; they do not replace runtime testing.
SQLite is the default crawlerbot store; SimpleX CLI uses its SQLCipher-capable
SQLite build (a passphrase is not injected into argv by crawlerbot). Optional
PostgreSQL data at rest is not application-encrypted; use host disk encryption
and encrypted backups. Member hashes are not anonymity.

## Secrets and configuration

Use `secrets/` files mode 0600 (gitignored) mounted read-only; prefer
`WEBUI_PASSWORD_FILE` over environment password. Never put credentials in
images/args/logs. Config validation fails closed for invalid DB/Tor/role/url
configuration. Logs redact messages/private links/DSN/passwords.

## Invitation permissions

Address/group link operations require explicit admin actions; group link
creation requires publication authorization and joined admin/owner role plus
CLI permission enforcement. Revocation never auto-regenerates; private
invitations never exported/logged.

## Observations and residual risks

Static checks cannot prove SQLite/SQLCipher, optional PostgreSQL, SimpleX or
container runtime behavior; future manually dispatched CI runs must perform
integration and smoke tests for both bot backends. Do not run test suites
locally. Review `docs/PRIVACY.md`,
`.agents/skills/tor-network-security/SKILL.md` and `AGENTS.md` before changes.
