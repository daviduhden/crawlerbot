---
name: container-hardening
description: Review Dockerfiles and Podman Compose for rootless least-privilege isolation, read-only filesystems, limits, secrets and packaging sync.
---
# Container hardening

## When to use
Dockerfile or Compose edits, new services, volumes, ports, capabilities,
healthchecks, resource limits, container secrets or packaging changes that
affect image contents.

## Procedure
1. Keep rootless Podman primary with non-root UID/`keep-id` where compatible;
   preserve Docker Compose compatibility notes. No privileged or host-network
   containers, no Podman/Docker socket and no host root mounts.
2. Require `cap_drop: ALL` (minimal justified additions),
   `no-new-privileges:true`, read-only rootfs with isolated tmpfs and
   memory/CPU/PID/nofile limits.
3. Minimize mounts: no full bot-data directory in SimpleX CLIs (share only the
   exports subdirectory for explicit handoff/zombie flags), and no SimpleX
   credentials, identity stores or CLI databases in the web UI. Mount secrets
   files read-only at mode 0600 and never put credentials in images, argv or
   logs. PostgreSQL init scripts read password files and export values for
   `psql \getenv`, never passing passwords as arguments.
4. Keep PostgreSQL and CLI ports internal; bind the web dashboard to
   `127.0.0.1`. Healthchecks must cover real dependencies (Tor, PostgreSQL, WS
   sockets). Tor must not bind `0.0.0.0` on egress; bind only loopback plus
   the static internal addresses.
5. Pin base images/dependencies by digest or immutable version where
   verifiable; verify downloaded binaries or build from pinned commits. Every
   local Python module imported by runtime code must be copied in Dockerfiles
   and bind-mounted in Compose; keep `tests/test_packaging.py` and the CI
   image import smoke step passing. Known packaging defect to account for:
   `Dockerfile.web` currently omits `community_search.py` even though
   `web_ui.py` imports it; the Compose bind mount masks this, but a standalone
   web image fails to import until the Dockerfile copy list is fixed.

## Relevant files and canonical docs
`Dockerfile`, `Dockerfile.simplex-cli`, `Dockerfile.tor`, `Dockerfile.web`,
`podman-compose.yml`, `postgres/init/01-databases.sh`, `setup.sh`,
`scripts/ci/check-compose.py`, `.hadolint.yaml`, `tests/test_packaging.py`.

Read [architecture](../../../docs/architecture/README.md),
[security overview](../../../docs/security/README.md) and
[configuration reference](../../../docs/reference/configuration.md). See
[tor-network-security](../tor-network-security/SKILL.md) for network topology.

## Mandatory requirements and common errors
No privileged/host-network containers, container sockets, mutable unverified
binary downloads or shared database credentials. Avoid root where avoidable,
do not publish CLI/PostgreSQL ports, do not remove required healthchecks or
weaken read-only/capability/limit settings, and keep secrets out of image
layers and process arguments. Validate keep-id/volume permissions in CI rather
than assuming behavior.

## Checks and acceptance
Static checks per [validation](../../guidelines/validation.md):
`python3 scripts/ci/check-compose.py podman-compose.yml`,
`shellcheck -x ./*.sh postgres/init/*.sh scripts/ci/*.sh`, YAML parsing and
Hadolint where available; CI runs image builds, isolation assertions, secret
checks and module import smoke tests. Acceptance (verified in CI, not locally):
builds succeed without compilers in the runtime CLI, static isolation
assertions pass and no secrets appear in images.

## Limitations
Rootless userns, tmpfs, `keep-id` and PostgreSQL UID behavior need runtime
validation on the target Podman version. Static checks cannot prove runtime
isolation or image contents fully; leave container tests to manual CI.
`check-compose.py` does not assert every hardening detail (userns/tmpfs/cpus/
restricted cap_add, long-form volumes, web isolation, or the CLI WebSocket
listener bind), so review Compose and Dockerfiles manually as well.

## Maintenance & Continuous Learning
Update this skill when Dockerfiles, Compose services/networks/mounts/limits,
secret mounting, healthchecks or packaging module lists change; re-read
[AGENTS.md](../../../AGENTS.md), the
[tor-network-security](../tor-network-security/SKILL.md) and
[maintain-crawler](../maintain-crawler/SKILL.md) skills, and sync
[architecture](../../../docs/architecture/README.md),
[security overview](../../../docs/security/README.md) and
[configuration](../../../docs/reference/configuration.md). Run
`perl scripts/validate-agent-knowledge.pl --scope worktree`, follow
[knowledge maintenance](../../guidelines/knowledge-maintenance.md), and report
the **Agent & Skills Synchronization** summary.
