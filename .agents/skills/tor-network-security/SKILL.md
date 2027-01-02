---
name: tor-network-security
description: Audit and preserve Tor-only SimpleX networking, DNS isolation, fail-closed behavior and internal container topology.
---
# Tor network security

## When to use
Any change to compose networks, DNS, proxy flags, entrypoint recovery,
external fetches/notifications, healthchecks or Tor configuration.

## Procedure
1. Verify only `tor` attaches to the `egress` network; SimpleX CLIs attach
   only internal networks; bots share the CLI network namespace as designed;
   optional PostgreSQL and web networks stay internal. `torrc` must bind
   Socks/DNS only to loopback plus static internal addresses (never `0.0.0.0`
   on egress), set `ClientOnly 1`, and configure no `ControlPort`, `ORPort` or
   exit relay. The scraper CLI mounts only `bot-data/exports` for handoff and
   zombie flags, never the full `bot-data` directory.
2. Keep entrypoint fail-closed: pass explicit `--socks-mode always`,
   `--socks-proxy` and `--smp-proxy-fallback no`; verify the compiled backend
   marker and fail closed on missing/invalid marker; require PostgreSQL when
   `SIMPLEX_DB_BACKEND=postgres` with a `postgresql://` DSN and password from
   a secret file; stop the CLI when Tor or PostgreSQL is lost. `--smp-proxy
   unprotected` is intentional: with `--socks-mode always` all traffic still
   uses Tor SOCKS, but SMP proxy indirection is disabled. The entrypoint also
   passes `--host-mode public`, which selects preferred public SMP relay
   hostnames; all relay traffic still traverses Tor SOCKS via `--socks-mode
   always`. The local CLI WebSocket listener is configured separately; validate
   its bind remains loopback/isolated because both CLIs and web-ui share the
   internal `db` network. Tor/PostgreSQL readiness checks are currently TCP
   probes, not full SOCKS/bootstrap or authenticated DB checks, and Tor-loss
   reaction requires consecutive checks (~20 s); do not overstate readiness
   guarantees. Document any proxy flag change;
   `scripts/ci/check-compose.py` asserts the entrypoint flags,
   loopback/internal-only Tor binds, `ClientOnly` and absence of
   `ControlPort`/`ORPort`/`ExitRelay`.
3. Ensure CLI DNS points only to Tor DNSPort and PostgreSQL uses its internal
   static IP mapping; never use a local resolver or host networking. Keep
   PostgreSQL and CLI ports unpublished, and do not disable Tor/PostgreSQL
   healthchecks or add a direct fallback path. Never regenerate identity on
   database failure.
4. Keep CLI commands strictly allowlisted (never expose arbitrary or
   remote-control commands from chat input) because upstream remote control
   uses direct/UDP transport outside SOCKS; the internal-network topology
   remains the final boundary. Incoming file descriptors require positive
   bounded size, numeric `fileId` validation and bounded auto-accept; OSINT
   temporary media routes are gated on OSINT enabled.
5. Route non-SimpleX crawler fetches through
   `net_utils.http_get_via_socks`. Keep the default certificate and hostname
   checks and set a TLS 1.2 or higher minimum before wrapping the SOCKS
   socket. Mock both the proxy connection and the TLS context in regression
   tests, including handshake failures. Host-side ntfy/proxy/notification delivery
   is intentionally outside the container egress path; document that caveat
   and update provenance when notification paths change.

## Relevant files and canonical docs
`podman-compose.yml`, `entrypoint-cli.sh`, `torrc`, `Dockerfile.tor`,
`net_utils.py`, `scripts/ci/check-compose.py`, `tests/test_net_utils.py`.

Read [architecture](../../../docs/architecture/README.md),
[security overview](../../../docs/security/README.md) and
[operations](../../../docs/administration/operations.md). See
[container-hardening](../container-hardening/SKILL.md) for non-network
isolation.

## Mandatory requirements and common errors
No `network_mode: host`, no published CLI/PostgreSQL ports, no hardcoded
clearnet fallback, no `--smp-proxy-fallback yes` or `--socks-mode onion`, no
weak DNS resolver, no disabled Tor healthcheck and no logging of private
links/addresses/secrets. Do not expose remote-control CLI commands to chat
input and do not bypass external-fetch SOCKS routing.

## Checks and acceptance
Static checks per [validation](../../guidelines/validation.md):
`python3 scripts/ci/check-compose.py podman-compose.yml`,
`shellcheck -x ./*.sh postgres/init/*.sh scripts/ci/*.sh`, YAML parsing and
consistency review of `torrc`/entrypoint flags. Manual CI container checks and
network observability/smoke tests must validate actual routing and startup;
name those jobs instead of running containers locally. Acceptance: no direct
SimpleX route when Tor is down, resolver is Tor, and services reach only
intended internal networks.

## Limitations
Actual runtime routing, Tor bootstrap, DNSPort behavior and PostgreSQL
failover need integration validation in CI. The isolated CI smoke test configures dummy loopback SMP,
XFTP and SOCKS endpoints. It checks startup without a working proxy.
Static assertions cannot prove no
kernel-level leak or host-side ntfy exposure; document operational caveats.
The separately configured local CLI WebSocket listener bind, TCP-only
readiness gates and the TCP-only Tor healthcheck remain validation risks.

## Maintenance & Continuous Learning
When compose networks, DNS/proxy flags, entrypoint Tor/PostgreSQL gates,
healthchecks or external fetch/notification paths change, update this skill and
[architecture](../../../docs/architecture/README.md),
[security overview](../../../docs/security/README.md) and
[operations](../../../docs/administration/operations.md); cross-check
[container-hardening](../container-hardening/SKILL.md). Re-read
[AGENTS.md](../../../AGENTS.md) first. Run `perl
scripts/validate-agent-knowledge.pl --scope worktree`, follow
[knowledge maintenance](../../guidelines/knowledge-maintenance.md), and report
the **Agent & Skills Synchronization** result.
