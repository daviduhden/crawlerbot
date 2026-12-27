---
name: tor-network-security
description: Audit and preserve Tor-only SimpleX networking, DNS isolation, fail-closed behavior and internal container topology.
---
# Tor network security

## When to use
Any change to compose networks, DNS, proxy flags, entrypoint recovery, external
fetches/notifications or healthchecks.

## Procedure
1. Verify only `tor` attaches to `egress`; SimpleX CLIs attach only internal
   networks; bots share CLI netns; optional PostgreSQL/web networks are internal.
   `torrc` must bind Socks/DNS only to loopback + static internal addresses
   (not `0.0.0.0` on egress). The scraper CLI mounts only `bot-data/exports`
   (handoff/zombie flags), never the full `bot-data` directory; entrypoint
   passes explicit `--socks-mode always`, `--socks-proxy` and
   `--smp-proxy-fallback no`, fails closed on missing/invalid compiled backend
   marker, and uses fail-closed Tor/PostgreSQL gates. `--smp-proxy unprotected`
   is intentional: with `--socks-mode always` all traffic still uses Tor SOCKS,
   but SMP proxy indirection is disabled; document any change to proxy flags.
   All non-Tor services must have no egress attachment/ports; CLI DNS must
   point only at Tor DNSPort; `check-compose.py` also asserts entrypoint proxy
   flags and torrc loopback/internal-only bindings/ClientOnly/no ControlPort.
2. Ensure CLI DNS points to Tor DNSPort and Postgres uses internal IP/static
   mapping; verify no leak via local resolver.
3. Entrypoint waits for Tor (and optional PostgreSQL when enabled) and stops
   the CLI when either is lost; no direct fallback path and no identity
   regeneration on DB failure. Default store is SQLite/SQLCipher files. Keep
   CLI commands strictly allowlisted (never expose arbitrary/remote-control
   commands from chat input) because upstream remote control uses direct/UDP
   transport outside SOCKS; the internal-network topology remains the final
   boundary. Incoming file descriptors require a positive bounded size,
   numeric fileId validation and bounded auto-accept; OSINT temporary media
   routes are gated on OSINT enabled.
4. Route non-SimpleX crawler fetches through `net_utils.http_get_via_socks`;
   document host-side ntfy/proxy and update provenance.

## Relevant files
`podman-compose.yml`, `entrypoint-cli.sh`, `torrc`, `Dockerfile.tor`,
`net_utils.py`, `scripts/ci/check-compose.py`, `docs/SECURITY.md`.

## Mandatory requirements and common errors
No `network_mode: host`, no published CLI/Postgres ports, no hardcoded clearnet
fallback, no `--smp-proxy-fallback yes`, do not disable Tor health checks. Avoid
logging private links/addresses.

## Checks and acceptance
Static compose assertions, ShellCheck, CI container checks, network
observability test in disposable CI. Acceptance: no direct SimpleX route when
Tor is down; DNS resolver is Tor; all services reach only intended networks.

## Limitations
Actual runtime routing and Tor startup need integration validation. See
`docs/ARCHITECTURE.md`, `docs/SECURITY.md`.

## Maintenance & Continuous Learning

Before completing a change in this scope, re-read this skill, the root
`AGENTS.md` and any affected sibling skills. When compose networks, DNS/proxy flags, entrypoint Tor checks or external fetch/notification paths change, update this skill and `docs/ARCHITECTURE.md`/`docs/SECURITY.md`. Remove stale guidance and
avoid duplicating rules owned by another skill. Report the reviewed and updated
instruction files in the final **Agent & Skills Synchronization** summary.

Run `perl scripts/validate-agent-knowledge.pl --scope worktree` for local
changes or `--scope range --base <base-ref> --head HEAD` for committed ranges.
The structural validator and its contract tests are shared across repositories;
semantic relevance still requires review. See
`docs/agent-knowledge-validation.md`.
