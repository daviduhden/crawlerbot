---
name: container-hardening
description: Review Dockerfiles and Podman Compose for rootless least-privilege isolation, read-only filesystems, limits and secrets.
---
# Container hardening

## When to use
Dockerfile/compose edits, new services, volumes, ports, capabilities,
healthchecks or resource limits.

## Procedure
1. Keep rootless Podman primary with non-root UID/keep-id where compatible;
   preserve Docker Compose compatibility notes.
2. Require `cap_drop: ALL` (minimal justified additions), `no-new-privileges`,
   read-only rootfs with isolated tmpfs, memory/CPU/PID/nofile limits.
3. Minimize mounts: no host root, no container sockets, no SimpleX data in web
   UI; use secrets files mode 0600, never credentials in image/args/logs.
4. Keep PostgreSQL/CLI ports internal; web binds 127.0.0.1; healthchecks cover
   real dependencies (Tor/Postgres/WS).
5. Pin base/dependency versions where verifiable; verify downloaded binaries
   or build from pinned commits.

## Relevant files
`Dockerfile*`, `podman-compose.yml`, `postgres/init/01-databases.sh`, `setup.sh`,
`scripts/ci/check-compose.py`, `docs/SECURITY.md`, `docs/ARCHITECTURE.md`.

## Mandatory requirements and common errors
No privileged/host-network containers, no Podman/Docker socket, no mutable
unverified binary downloads, no shared DB credentials. Avoid `root` where
avoidable; validate keep-id/volume permissions in integration.

## Checks and acceptance
Hadolint + ShellCheck + `check-compose.py`, CI image builds and isolation
checks. Acceptance: builds succeed without compilers in runtime CLI, static
isolation assertions pass, secrets absent from images.

## Limitations
Rootless userns/tmpfs/Postgres UID behavior needs runtime validation on the
target Podman version. See `docs/SECURITY.md`.
