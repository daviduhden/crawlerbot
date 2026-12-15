---
name: github-ci
description: Maintain and diagnose the ubuntu-latest GitHub Actions workflow without escalating permissions or publishing artifacts.
---
# GitHub Actions CI

## When to use
Changing `.github/workflows/ci.yml`, adding test/build jobs or diagnosing CI
failures.

## Procedure
1. Keep jobs independent (quality, unit-tests, postgres-integration,
   build-simplex, simplex-integration, containers).
2. Keep every workflow manual-only: the only allowed trigger is
   `workflow_dispatch`. Never add `push`, `pull_request`, `schedule` or other
   automatic triggers. Pin every external action to a full commit SHA with a
   version comment; set `permissions: contents: read`, concurrency cancellation
   and timeouts.
3. Never embed production secrets or echo secrets; use disposable service
   containers/ephemeral passwords and permissions only.
4. Build SimpleX from pinned source manifests; install GHC/Cabal in a
   controlled step; do not replace source builds with prebuilt binaries.
5. Ensure integration tests use only local/dummy SMP addresses and never public
   SimpleX groups, contacts or servers.

## Relevant files
`.github/workflows/ci.yml`, `scripts/ci/`, `sources/*.lock`, `tests/`,
`.hadolint.yaml`, `docs/DEVELOPMENT.md`.

## Mandatory requirements and common errors
All test execution is delegated to manual CI runs; agents must not run test
suites locally or dispatch workflows without owner authorization. Do not
publish releases/images, use pull_request_target, add automatic, scheduled or
pull-request triggers, interpolate untrusted event fields into shell commands,
or run manual workflows without authorization.
Keep caches keyed by lockfiles/toolchain, and ensure every workflow has
`workflow_dispatch` as its sole trigger.

## Checks and acceptance
YAML parses, actions pinned (static scan), workflow jobs cover static checks,
SQLite and optional PostgreSQL bot integration, source build with default
SQLite/SQLCipher, isolated SimpleX smoke and image build/isolation; artifacts
contain no sensitive data.

## Limitations
Do not execute workflows during static-audit tasks. See `docs/DEVELOPMENT.md`.
