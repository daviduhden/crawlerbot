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
   build-simplex, simplex-integration, containers). Keep the separate manual
   workflows (`agent-knowledge-validation.yml`, `dependency-review.yml`,
   `security-analysis.yml`) independent and manual-only too.
2. Keep every workflow manual-only: the only allowed trigger is
   `workflow_dispatch`. Never add `push`, `pull_request`, `schedule` or other
   automatic triggers. Pin every external action to a full commit SHA with a
   version comment; verify annotated tags are pinned to the peeled commit
   object (`refs/tags/<tag>^{}`), not the tag object SHA; prefer Node
   24-compatible pinned releases (for example checkout v7, setup-python v7,
   cache v6, upload-artifact v7,
   download-artifact v8) to avoid runner deprecation warnings; set top-level
   `permissions: contents: read` (grant `security-events: write` only on manual
   SARIF-upload jobs), `persist-credentials: false` on checkouts, concurrency
   cancellation and timeouts. Install `requirements-dev.txt` where test/lint
   tooling is needed (`httpx2` for Starlette TestClient, coverage, pip-audit,
   ruff, mypy, bandit, pyyaml); run `pip-audit`, coverage reporting, GitHub
   security configuration validation and container image import smoke checks for
   bot/web without changing the manual-only trigger contract.
3. Never embed production secrets or echo secrets; use ephemeral test-only
   passwords and either disposable service containers or the runner's
   preinstalled PostgreSQL service with local-only credentials. Avoid
   unnecessary external image pulls that can fail on registry authentication.
4. Build SimpleX from pinned source manifests; install the required GHC/Cabal
   versions (currently GHC 9.14.2 / Cabal 3.16.1.0) from pinned, checksummed
   GHCUP metadata in a controlled step and include toolchain versions in the
   Cabal cache key; do not replace source builds with prebuilt binaries.
5. Ensure integration tests use only local/dummy SMP addresses and never public
   SimpleX groups, contacts or servers.

## Relevant files
`.github/workflows/ci.yml`, `.github/workflows/agent-knowledge-validation.yml`,
`.github/workflows/dependency-review.yml`,
`.github/workflows/security-analysis.yml`, `.github/dependabot.yml`,
`.github/SECURITY.md`, `.github/ISSUE_TEMPLATE/config.yml`, `scripts/ci/`,
`scripts/validate-agent-knowledge.pl`, `tests/agent_knowledge_validator/`,
`sources/*.lock`, `tests/`, `.hadolint.yaml`, `docs/DEVELOPMENT.md`,
`docs/SECURITY.md`.

## Mandatory requirements and common errors
All test execution is delegated to manual CI runs; agents must not run test
suites locally or dispatch workflows without owner authorization. Do not
publish releases/images, use pull_request_target, add automatic, scheduled or
pull-request triggers, interpolate untrusted event fields into shell commands,
or run manual workflows without authorization. Do not add an advanced CodeQL
workflow while GitHub Code Scanning default setup is active, and do not change
remote GitHub security settings without explicit owner authorization.
Keep caches keyed by lockfiles/toolchain, and ensure every workflow has
`workflow_dispatch` as its sole trigger.

## Checks and acceptance
YAML parses, `python3 scripts/ci/check-github-security.py` passes, `actionlint`
passes when available, actions pinned with version comments (static scan),
workflow jobs cover static checks, SQLite and optional PostgreSQL bot
integration, source build with default SQLite/SQLCipher, isolated SimpleX smoke
and image build/isolation, plus the separate manual Agent Knowledge Validation,
dependency review and SARIF security workflows; artifacts contain no sensitive
data.

## Limitations
Do not execute workflows during static-audit tasks. See `docs/DEVELOPMENT.md`.

## Maintenance & Continuous Learning

Before completing a change in this scope, re-read this skill, the root
`AGENTS.md` and any affected sibling skills. When workflows, pinned actions, toolchain versions, cache keys or manual dispatch inputs change, update this skill and `docs/DEVELOPMENT.md`; keep every workflow `workflow_dispatch`-only and run only the agent knowledge and requested CI checks after authorization. Remove stale guidance and
avoid duplicating rules owned by another skill. Report the reviewed and updated
instruction files in the final **Agent & Skills Synchronization** summary.

Run `perl scripts/validate-agent-knowledge.pl --scope worktree` for local
changes or `--scope range --base <base-ref> --head HEAD` for committed ranges.
The structural validator and its contract tests are shared across repositories;
semantic relevance still requires review. See
`docs/agent-knowledge-validation.md`.
