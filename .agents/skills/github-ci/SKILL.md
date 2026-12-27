---
name: github-ci
description: Maintain and diagnose the ubuntu-latest GitHub Actions workflows without escalating permissions or publishing artifacts.
---
# GitHub Actions CI

## When to use
Changing `.github/workflows/ci.yml` or `.github/workflows/update-simplex.yml`,
adding test/build jobs or diagnosing CI failures.

## Procedure
1. Workflow triggers are narrowly scoped: `ci.yml` is manual
   (`workflow_dispatch`) and reusable (`workflow_call`);
   `update-simplex.yml` is the sole scheduled workflow (weekly `schedule` plus
   `workflow_dispatch`); `agent-knowledge-validation.yml`,
   `dependency-review.yml` and `security-analysis.yml` remain
   `workflow_dispatch` only. Never add `push`, `pull_request`,
   `pull_request_target` or other automatic triggers.
2. Keep CI jobs independent (quality, unit-tests, postgres-integration,
   build-simplex, simplex-integration, simplex-integration-postgres,
   containers). When called with `simplex_candidate_artifact`, every CI job
   downloads that exact candidate lock manifests artifact after checkout before
   tests/build/cache/container checks so the whole matrix validates one pair.
   The update workflow resolves heads once in `resolve`, prepares/verifies
   clean sources in `prepare-sources`, calls reusable `ci.yml` in `validate`,
   and only the separate `publish` job has job-scoped `contents: write` after
   every validation succeeds and base-lock hashes still match. Failed
   validation must leave previous locks untouched.
3. Pin every external action to a full commit SHA with a version comment; use
   the peeled commit object for annotated tags; prefer Node 24-compatible
   releases already in use. Set top-level `permissions: contents: read`
   (grant `security-events: write` only on manual SARIF-upload jobs and
   `contents: write` only on `update-simplex.yml` `publish`), disable checkout
   credential persistence, and declare concurrency and timeouts. Use
   `if-no-files-found: error` on artifacts and verify `SHA256SUMS` in
   integration jobs.
4. Install `requirements-dev.txt` where lint/test tooling is needed (`httpx2`,
   coverage, pip-audit, ruff, mypy, bandit, pyyaml); run `pip-audit`, coverage
   reporting, `check-github-security.py`, `check-compose.py` and container image
   import smoke checks without weakening the trigger contract.
5. Never embed production secrets or echo secrets; use ephemeral test-only
   passwords and runner-local PostgreSQL (no registry-dependent service image
   pulls). Build SimpleX from pinned manifests with the exact GHC/Cabal
   versions (currently GHC 9.14.2 / Cabal 3.16.1.0) from pinned, checksummed
   GHCUP metadata; include lock manifests, patches, preparation/verification
   scripts and toolchain versions in cache keys, and restore the Cabal cache
   before toolchain installation. Do not replace source builds with prebuilt
   binaries.
6. Ensure integration tests use only local/dummy SMP addresses and never public
   SimpleX groups, contacts or servers. Upstream execution jobs are read-only;
   only the designated publish job may commit/push lock files.

## Relevant files
`.github/workflows/ci.yml`, `.github/workflows/update-simplex.yml`,
`.github/workflows/agent-knowledge-validation.yml`,
`.github/workflows/dependency-review.yml`,
`.github/workflows/security-analysis.yml`, `.github/dependabot.yml`,
`.github/SECURITY.md`, `.github/ISSUE_TEMPLATE/config.yml`, `scripts/ci/`,
`scripts/validate-agent-knowledge.pl`, `tests/agent_knowledge_validator/`,
`sources/*.lock`, `patches/`, `tests/`, `.hadolint.yaml`,
`docs/DEVELOPMENT.md`, `docs/SECURITY.md`, `docs/BUILDING.md`.

## Mandatory requirements and common errors
All test execution is delegated to CI; agents must not run test suites locally
or dispatch workflows without owner authorization. Do not publish releases/
images, use `pull_request_target`, add automatic/trigger changes beyond the
reviewed `update-simplex.yml` schedule, interpolate untrusted event fields into
shell commands, or grant write tokens to validation jobs. Do not add an advanced
CodeQL workflow while GitHub Code Scanning default setup is active, and do not
change remote GitHub security settings without explicit owner authorization.
Keep caches keyed by lockfiles/patches/toolchain and ensure every job/stage has
deterministic failure diagnostics.

## Checks and acceptance
YAML parses, `actionlint` passes, `python3 scripts/ci/check-github-security.py`
passes, actions pinned with version comments (static scan), workflow jobs cover
static checks, SQLite and optional PostgreSQL bot integration, source build
with default SQLite/SQLCipher and optional PostgreSQL, isolated SimpleX smoke
and image build/isolation, plus the separate manual Agent Knowledge Validation,
dependency review and SARIF security workflows. Update workflow publish is
gated on all reusable CI jobs and never force-pushes.

## Limitations
Do not execute workflows during static-audit tasks. See `docs/DEVELOPMENT.md`.

## Maintenance & Continuous Learning

Before completing a change in this scope, re-read this skill, the root
`AGENTS.md` and any affected sibling skills. When workflows, pinned actions,
toolchain versions, cache keys, candidate propagation or workflow triggers
change, update this skill and `docs/DEVELOPMENT.md`/`docs/BUILDING.md`; keep
only the reviewed `update-simplex.yml` scheduled workflow and run static
configuration checks. Remove stale guidance and avoid duplicating rules owned
by another skill. Report the reviewed and updated instruction files in the final
**Agent & Skills Synchronization** summary.

Run `perl scripts/validate-agent-knowledge.pl --scope worktree` for local
changes or `--scope range --base <base-ref> --head HEAD` for committed ranges.
The structural validator and its contract tests are shared across repositories;
semantic relevance still requires review. See
`docs/agent-knowledge-validation.md`.
