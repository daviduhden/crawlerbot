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
  entrypoint's `--host-mode public` selects preferred public SMP relay
  hostnames; all relay connections still traverse Tor SOCKS via
  `--socks-mode always`. The entrypoint rejects a runtime database backend that
  differs from the compiled client-store marker and rejects passwords embedded
  in the DSN (use `SIMPLEX_DB_PASSWORD_FILE`). The scraper CLI mounts only
  `bot-data/exports` for handoff/zombie flags, not the full bot data directory.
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
- **Web dashboard hardening:** the host port is published only on
  `127.0.0.1:8000`; inside the container the dashboard listens on `0.0.0.0` on
  internal `web`/`db` networks. It validates the `Host` header against explicit
  allowed hostnames (`WEBUI_ALLOWED_HOSTS`, default loopback) to block DNS
  rebinding and denies direct non-loopback TCP clients without a password.
  A configured password is enforced for loopback/proxied clients too (with an
  explicit development-only opt-out). **Important:** without a configured
  password, a local reverse proxy or forwarded SSH tunnel connects from
  loopback and is therefore treated as passwordless; configure
  `WEBUI_PASSWORD_FILE` before exposing the dashboard through any proxy, tunnel
  or remote route. It uses constant-time comparison, CSRF header/origin checks,
  CSP and security headers, request/query/body limits (including chunked
  request body counting), opportunistically pruned in-memory rate-limit buckets,
  no-store headers on API/HTML responses, safe avatar/captcha path resolution
  and no external assets. Review the CSP `'unsafe-inline'` allowance, the
  Origin port/scheme comparison limitation, and shared client-IP keys behind a
  local reverse proxy before relying on the dashboard for hostile multi-user
  exposure. The Compose file currently leaves dashboard password environment
  variables commented out and does not mount `secrets/webui_password`; follow
  [INSTALL.md](../../INSTALL.md) to wire authentication explicitly.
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
  database and key paths. Ignored contacts are not answered on normal DM paths
  (automatic external-crawler/Directory pagination is a known exception
  described in [privacy](privacy.md)); member endpoints are gated on the
  OSINT/member-indexing opt-in (`OSINT_ENABLED` and `MEMBER_INDEX_ENABLED`).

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
- The local SimpleX CLI WebSocket listener bind is configured separately from
  `--host-mode`; because both CLIs and the web dashboard share the internal
  `db` network, runtime validation should confirm the listener remains
  loopback-bound or otherwise isolated.
- Dashboard limits are process-local, opportunistically pruned in-memory
  buckets, and reset on restart; all clients behind a local reverse proxy may
  share one rate-limit key. Without a configured password, proxied/tunneled
  clients are treated as loopback; the Host allowlist is not authentication.
  CSP permits inline scripts/styles, and the Origin check does not compare
  scheme or normalize all port forms (the `X-Requested-With` requirement
  mitigates ordinary form CSRF). Browser/dashboard hardening still requires a
  configured password, TLS, and careful reverse-proxy configuration.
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

Address and community link operations require explicit admin actions;
publication requires verified type/role, a joined admin/owner role, operator
authorization and, for channel contributor links, explicit per-link
contributor consent. Discovered links stay unpublished, role/type changes clear
consent, private invitations are never exported/logged, and revocation never
auto-regenerates. Group deletion/dead-link events do not automatically revoke
active managed-link rows. See
[Managed links and invitations](../administration/invitations.md) for the full
policy and operator workflow.
