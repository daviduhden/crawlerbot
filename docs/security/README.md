# Security

This overview covers crawlerbot's threat model, security guarantees and
residual risks for operators and developers. For vulnerability reporting,
coordinated disclosure, supported versions and GitHub Security Advisory
procedures, see [.github/SECURITY.md](../../.github/SECURITY.md). Maintainers
looking for GitHub repository security settings should see
[repository security](../development/repository-security.md). Privacy
defaults and data handling are described in [privacy](privacy.md).

Do not include sensitive vulnerability details in public issues, discussions,
logs or pull requests.

## Threat model and protected assets

Protected assets: SimpleX cryptographic identities and keys, contacts, group
metadata, user DMs and privacy, the bot identity/address, crawlerbot's default
SQLite database, optional PostgreSQL data and credentials.

Adversaries include untrusted SimpleX messages and group metadata, malicious
invite links or avatars, abusive users, remote dashboard attackers, a network
peer attempting clearnet exposure, and credential leakage through logs, images
or backups.

## Guarantees by construction

- **Tor-only SimpleX networking:** SimpleX CLIs have no external network route;
  only Tor has `egress`, DNS resolves through Tor's `DNSPort`, and the entrypoint
  stops the CLI when Tor (or enabled PostgreSQL) is lost. No clearnet fallback is
  configured (`--socks-mode always`, `--smp-proxy-fallback no`).
  `--smp-proxy unprotected` is used intentionally with `--socks-mode always` so
  traffic still uses Tor SOCKS while disabling SMP proxy indirection. The
  entrypoint also passes `--host-mode public`; verify against the pinned CLI
  that this does not widen the local WebSocket listener beyond loopback, since
  both CLIs and the web container share the internal `db` network. The
  entrypoint rejects a runtime database backend that differs from the compiled
  client-store marker and rejects passwords embedded in the DSN (use
  `SIMPLEX_DB_PASSWORD_FILE`). The scraper CLI mounts only `bot-data/exports`
  for handoff/zombie flags, not the full bot data directory.
- **Pinned SimpleX compatibility and source integrity:** CLI command syntax
  matches the snapshots pinned in `sources/*.lock` (structured `/_delete item`,
  `/_join #<gid>`, `/_create user` NewUser JSON, `/_send ... json`). Unknown
  events and malformed payloads are ignored defensively; role changes only apply
  when the event member matches the bot's stored member id. Locks carry SHA-256
  fingerprints of upstream build metadata. The automatic update workflow
  updates lock files only after the reusable CI matrix validates one candidate
  pair; local `./update-simplex.sh --update` performs manifest/pin checks only
  and does not run the full CI matrix. The pinned upstream line builds with GHC
  9.14.2/Cabal 3.16.1.0 and keeps every SimpleX connection behind Tor.
  Remote-control commands are never exposed through crawlerbot's allowlisted CLI
  commands; the internal-network topology remains the final boundary.
- **Web dashboard hardening:** the dashboard binds host loopback only, validates
  the `Host` header against explicit allowed hostnames (`WEBUI_ALLOWED_HOSTS`,
  default loopback) to block DNS rebinding, denies non-loopback clients without
  a password (fail-closed), and enforces a configured password for
  loopback/proxied clients too (with an explicit development-only opt-out). It
  uses constant-time comparison, CSRF header/origin checks, CSP and security
  headers, request/query/body limits (including chunked request body counting),
  bounded in-memory rate-limit buckets, no-store headers on API/HTML responses,
  safe avatar/captcha path resolution and no external assets. Review the CSP
  `'unsafe-inline'` allowance, the Origin port/scheme comparison limitation,
  and shared client-IP keys behind a local reverse proxy before relying on the
  dashboard for hostile multi-user exposure. Disabling authentication in front
  of a reverse proxy or exposing the dashboard without a TLS proxy/tunnel is an
  operator deployment risk. The Compose file currently leaves dashboard
  password environment variables commented out and does not mount
  `secrets/webui_password`; follow [INSTALL.md](../../INSTALL.md) to wire
  authentication explicitly.
- **Container hardening:** containers use non-root UID/keep-id,
  `cap_drop: ALL`, no-new-privileges, read-only rootfs, tmpfs, resource limits,
  no host networking/socket or unminimized mounts. Optional PostgreSQL has no
  published port, internal-only networking, SCRAM-SHA-256 for host/TCP
  authentication (the container-local Unix socket is configured as `trust`),
  and separate least-privilege roles/databases; initialization secrets are
  passed through environment variables read with `psql \getenv`, not argv. The
  static Compose checker does not cover every hardening detail, so review
  Compose and Dockerfile changes manually as well.
- **Untrusted input handling:** the link parser validates group links, regex
  has static ReDoS guards/limits, SQL is parameterized (including parameterized
  `LIKE` escaping), managed links use official SimpleX operations, exports use
  explicit allowlists, and `/source` ZIPs are bounded and reject VCS, env/secret,
  database and key paths. Ignored contacts are not answered; member endpoints
  are gated on OSINT opt-in.

## Limits and residual risks

- These guarantees depend on an unmodified Compose topology, a trusted host and
  container runtime, and verified secrets and source manifests. They do not
  replace runtime testing.
- **Default SQLite encryption nuance:** crawlerbot's default store uses Python
  `sqlite3` and is not application-level SQLCipher-encrypted. The SimpleX CLI
  profiles use their SQLCipher-capable SQLite build, but crawlerbot does not
  inject a passphrase into argv, so at-rest encryption of default files depends
  on host or volume encryption. Optional PostgreSQL data at rest is not
  application-encrypted; use host disk encryption and encrypted backups. Raw
  logs and file backups must be protected as secrets.
- Tor and PostgreSQL readiness checks in `entrypoint-cli.sh` are TCP probes,
  not a full SOCKS/bootstrap handshake or authenticated database query. A
  listening-but-unbootstrapped Tor or unusable PostgreSQL can pass startup
  readiness, and Tor-loss detection requires consecutive checks (roughly
  20 seconds); container topology still prevents a direct clearnet route.
- Dashboard limits are process-local and reset on restart; all clients behind a
  local reverse proxy may share one rate-limit key. CSP permits inline
  scripts/styles, and the Origin check does not compare scheme or normalize all
  port forms (the `X-Requested-With` requirement mitigates ordinary form CSRF).
  Browser/dashboard hardening still requires careful reverse-proxy and TLS
  configuration.
- Static analysis and metadata checks cannot prove SQLite/SQLCipher, optional
  PostgreSQL, SimpleX or container runtime behavior. Integration and smoke tests
  for both bot backends and both SimpleX client builds (`sqlite` and `postgres`)
  remain necessary and are performed by the manual CI matrix.
- Build and toolchain reproducibility is partial: apt/apk packages and
  `cabal update`/Hackage resolution are not fully locked, and local
  `build-simplex-source.sh` trusts an already-installed matching GHC/Cabal and
  a pre-existing `ghcup` binary by version/provenance checks that are weaker
  than the Docker/CI download verification.
- Member hashes and profile hashes are heuristic correlation, not anonymity.
  OSINT remains opt-in, subject to consent and retention policy; member profile
  names/bios are still scanned for links even when roster indexing is disabled,
  so treat this as a known privacy limitation and review [privacy](privacy.md).

## Secrets and configuration

Use `secrets/` files with mode `0600` (gitignored) mounted read-only; prefer
`WEBUI_PASSWORD_FILE` over an environment password. Never put credentials in
images, command arguments or logs. Core security settings validated by
`config.py`/`bot.py` fail closed for invalid booleans, numbers, ranges, roles
and WebSocket URLs; some `db.py` pool/timeout values are clamped and
`web_ui.py` defaults/clamps invalid numeric settings instead of aborting, as
documented in the configuration reference. Logs redact message/link patterns
and `send_cmd` errors, but still contain operational identifiers such as
contact/group IDs, names and action IDs; review log access and retention
accordingly. See [Configuration](../reference/configuration.md) and
[Operations](../administration/operations.md).

## Invitation permissions

Tor listens on loopback and the two static internal addresses only (no
`0.0.0.0` bind on egress). `entrypoint-cli.sh` fails closed if the compiled
backend marker is missing/empty or mismatched. PostgreSQL init secrets are
passed via environment variables read with `psql \getenv`, not argv.

Address and community link operations require explicit admin actions; link
creation requires publication authorization, verified community type/role, and
a joined admin/owner role plus CLI permission enforcement. Channel contributor
links (CLI role `member`) require explicit per-link contributor publication
consent in addition to publication authorization and are excluded from all
public surfaces without it. Discovered links stay unpublished/unknown-role, link
conflicts require explicit role-change or rotation actions, role/type changes
clear publication and contributor consent, and revocation never
auto-regenerates. A non-contributor managed link recorded or rotated after
group-level authorization can inherit the group publication flag, but
contributor publication consent requires its own explicit flag and is not
transferred silently. Private one-time invitations are never exported or
logged. Group deletion or dead-link detection does not automatically revoke an
active managed-link row; review publication authorization explicitly after
such events. See [Managed invitations](../administration/invitations.md).
