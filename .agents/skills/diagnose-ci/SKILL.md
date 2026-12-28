---
name: diagnose-ci
description: Maintain and troubleshoot GitHub Actions validation workflows, candidate artifact propagation, permissions and job failures.
---
# Diagnose and maintain CI workflows

## When to use
Editing `.github/workflows/ci.yml`, `.github/workflows/update-simplex.yml`,
`.github/workflows/agent-knowledge-validation.yml`,
`.github/workflows/dependency-review.yml` or
`.github/workflows/security-analysis.yml`; adding jobs; or diagnosing a
reported CI failure during static review.

## Procedure
1. Preserve the trigger policy: `ci.yml` is `workflow_dispatch` plus
   `workflow_call`; `update-simplex.yml` is the sole scheduled workflow
   (weekly `schedule` plus `workflow_dispatch`);
   `agent-knowledge-validation.yml`, `dependency-review.yml` and
   `security-analysis.yml` remain `workflow_dispatch` only. Never add `push`,
   `pull_request`, `pull_request_target`, `workflow_run` or other automatic
   triggers.
2. Keep the SQLite unit matrix on the Python minimum and runtime image
   version (currently 3.12 and 3.15) when reviewing Docker bumps.
   Keep CI jobs independent: `quality`, `unit-tests`, `postgres-integration`,
   `build-simplex` (matrix `sqlite` and `postgres`), `simplex-integration`,
   `simplex-integration-postgres` and `containers`. When invoked with
   `simplex_candidate_artifact`, every job downloads that exact candidate
   manifests artifact after checkout and runs
   `python3 scripts/ci/simplex_sources.py verify-candidate` before tests,
   builds, cache restore or container checks so the whole matrix validates one
   pair. Use `if-no-files-found: error` on artifacts and verify `SHA256SUMS`
   and executable bits in integration jobs.
3. Permissions and supply chain: top-level `permissions: contents: read`;
   grant `security-events: write` only on manual SARIF-upload jobs and
   `contents: write` only to the `publish` job in `update-simplex.yml` after
   all validation jobs succeed. Disable checkout credential persistence
   (`persist-credentials: false`), pin external actions to full commit SHAs
   with version comments (peeled commit for annotated tags), prefer
   Node 24-compatible releases already in use, and declare concurrency and
   timeouts. Never embed production secrets; use ephemeral test-only passwords
   and runner-local PostgreSQL without registry-dependent service pulls.
4. Cache and toolchain: keep SimpleX source builds on exact GHC 9.14.2 /
   Cabal 3.16.1.0 from the pinned GHCUP metadata commit URL and checksum-
   verified GHCUP binary (the metadata YAML itself is pinned by commit URL,
   not separately checksummed). Include lock manifests, patches,
   preparation/verification/build scripts and toolchain versions in cache
   keys, restore the Cabal cache before toolchain installation, and never
   replace source builds with prebuilt binaries.
5. Triage failures by job and stage from logs: check YAML/actionlint first,
   then dependency install and `quality` static checks; candidate artifact
   download/commit mismatch/`verify-candidate`; cache key/restore ordering and
   toolchain versions; checksum/digest errors; missing artifacts; local/dummy
   SMP smoke setup and ephemeral PostgreSQL; container build/isolation checks;
   and permissions or runner tool availability. Fix root causes without
   blanket ignores or loosening checks. Do not dispatch workflows or run tests
   locally during static audits; report the jobs that must be rerun manually.
6. Update workflow publish flow behavior only with owner authorization:
   `resolve` -> `prepare-sources` -> reusable `ci.yml` validation -> separate
   `publish` applying verified manifests and pushing without force. Failed
   validation must leave previous locks untouched.

## Relevant files and canonical docs
`.github/workflows/ci.yml`, `.github/workflows/update-simplex.yml`,
`.github/workflows/agent-knowledge-validation.yml`,
`.github/workflows/dependency-review.yml`,
`.github/workflows/security-analysis.yml`, `.github/dependabot.yml`,
`.github/SECURITY.md`, `.github/ISSUE_TEMPLATE/config.yml`, `scripts/ci/`,
`tests/agent_knowledge_validator/`, `sources/*.lock`, `patches/`, `tests/`,
`.hadolint.yaml`.

Read [development guide](../../../docs/development/README.md),
[building SimpleX](../../../docs/development/building-simplex.md) and
[repository security](../../../docs/development/repository-security.md). See
[github-security](../github-security/SKILL.md) for policy/security settings.

## Mandatory requirements and common errors
No automatic triggers beyond the reviewed `update-simplex.yml` schedule and
`ci.yml` `workflow_call`; no `pull_request_target`, `workflow_run`,
`write-all`, unpinned actions, persisted checkout credentials or write tokens
on validation jobs. Do not interpolate untrusted event fields into shell
commands, publish releases/images, add an advanced CodeQL workflow while
default setup is active, or change remote GitHub security settings without
explicit owner authorization. Keep every job/stage deterministic and
diagnosable.

## Checks and acceptance
Static checks per [validation](../../guidelines/validation.md): YAML parsing,
`python3 scripts/ci/check-github-security.py`,
`python3 scripts/ci/check-compose.py podman-compose.yml`,
ShellCheck, `actionlint .github/workflows/*.yml` when available, and an
inspection of pinned SHAs/version comments. Acceptance for CI changes (run in
manual CI, not locally): workflows cover `quality`, SQLite and optional
PostgreSQL bot integration, source builds for both backends, isolated SimpleX
smoke tests, and container build/isolation; the update workflow publish remains
gated and non-force.

## Limitations
Static review cannot execute actions, reproduce runner cache state, validate
remote repository settings or prove runtime behavior; use manual CI logs and
owner-authorized reruns for dynamic confirmation. Never dispatch workflows
during static work. Check each downloaded lock against both resolver outputs
(commit and SHA-256). Compare SHA-256 over the concatenated Chat then MQ
source JSON in both build legs, the CLI image and publication. Keep the
standalone image imports ahead of the long CLI build. PostgreSQL jobs use
`scripts/ci/start-test-postgres.sh` on separate fresh runners with a generated
password and non-superuser database owner. The quality job does not run
`actionlint`. Runtime marker checks do not prove absence of all credentials.

## Maintenance & Continuous Learning
When jobs, triggers, permissions, pinned actions, toolchain versions, cache
keys, candidate artifact propagation or failure diagnostics change, update this
skill and
[development README](../../../docs/development/README.md)/
[building-simplex.md](../../../docs/development/building-simplex.md)/
[repository-security.md](../../../docs/development/repository-security.md),
and cross-check [github-security](../github-security/SKILL.md). Re-read
[AGENTS.md](../../../AGENTS.md) and sibling skills first. Validate with
`perl scripts/validate-agent-knowledge.pl --scope worktree`, follow
[knowledge maintenance](../../guidelines/knowledge-maintenance.md), and report
the **Agent & Skills Synchronization** summary.
