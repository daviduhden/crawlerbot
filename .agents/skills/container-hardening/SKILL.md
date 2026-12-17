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
3. Minimize mounts: no host root, no container sockets, no full bot-data in
   SimpleX CLIs (exports subdirectory only), no SimpleX credentials/DBs in web
   UI; use secrets files mode 0600, never credentials in image/args/logs.
4. Keep PostgreSQL/CLI ports internal; web binds 127.0.0.1; healthchecks cover
   real dependencies (Tor/Postgres/WS).
5. Pin base/dependency versions where verifiable; verify downloaded binaries
   or build from pinned commits. Every local Python module imported by runtime
   code must be copied in Dockerfiles and bind-mounted in Compose; keep
   `tests/test_packaging.py` and the CI image import smoke step passing.
   PostgreSQL init secrets must be read from secret files/environment and never
   passed in `psql` argv. Tor must not bind `0.0.0.0` on egress; listen only on
   loopback plus static internal addresses.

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

## Maintenance & Continuous Learning

Before completing a change in this scope, re-read this skill, the root
`AGENTS.md` and any affected sibling skills. Re-review container isolation, read-only rootfs, UID and secret-mount guidance when Dockerfiles or compose topology change; update this skill before reporting completion. Remove stale guidance and
avoid duplicating rules owned by another skill. Report the reviewed and updated
instruction files in the final **Agent & Skills Synchronization** summary.

Run `perl scripts/validate-agent-knowledge.pl --scope worktree` for local
changes or `--scope range --base <base-ref> --head HEAD` for committed ranges.
The structural validator and its contract tests are shared across repositories;
semantic relevance still requires review. See
`docs/agent-knowledge-validation.md`.
