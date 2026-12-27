---
name: repository-maintenance
description: Keep crawlerbot documentation, licensing, tests, scripts and change review coherent and conservative.
---
# Repository maintenance

## When to use
General cleanup, documentation updates, dependency pinning, script reliability
or final diff review.

## Procedure
1. Prefer small focused changes; preserve legitimate existing behavior and
   MIT license/attributions.
2. Update English docs (`README.md`, `docs/*.md`) alongside behavior changes;
   avoid stale claims and document limitations/validation needs.
3. Keep scripts POSIX/bash-lint clean, idempotent, quoted, temp-file safe,
   non-destructive to persistent identities and cron-friendly.
4. Keep dependencies pinned/justified; update manifests explicitly, never claim
   a version is latest without checking.
5. Review the complete diff (use whitespace-ignoring diff to separate formatting
   from behavior), run static validators (including
   `scripts/ci/check-github-security.py` for GitHub configuration changes),
   ensure no secrets/debug placeholders/telemetry/TODO stubs remain. Keep
   `sources/backups/` ignored and never commit generated runtime/secret files.
   New Python modules must be added to Dockerfiles, Compose bind mounts,
   non-runtime `requirements-dev.txt` where applicable, and covered by
   `tests/test_packaging.py`/schema contract tests; keep backup/privacy docs
   aligned with OSINT roster/secrets files. Keep source lock/preparation
   scripts, `patches/*/README.md`, `docs/BUILDING.md`, `tests/test_source_manifests.py`
   and workflow security checks synchronized. Keep `.github/SECURITY.md`,
   `dependabot.yml`, issue templates and manual-only workflows aligned with
   repository reporting/dependency procedures.

## Relevant files
All repository files; especially `docs/`, `README.md`, `CONTRIBUTING.md`,
`AGENTS.md`, `.agents/skills/`, `.github/`, scripts, `tests/`,
`requirements*.txt`.

## Mandatory requirements and common errors
No commits/pushes/publications without authorization; no authorship claims;
no deleting data files or weakening Tor/privacy/security guarantees; no
cosmetic rewrites hiding functional changes. Do not run tests locally; leave
unit, integration, smoke and container tests to CI (manually dispatched runs
or the scheduled/manual update-simplex validation matrix) and report which
jobs must validate the change.

## Checks and acceptance
`validate-shell`, `validate-python`, `py_compile`, YAML/catalog checks,
`python3 scripts/ci/check-github-security.py`, `actionlint` when available,
`perl scripts/validate-agent-knowledge.pl --scope worktree` with
`docs/agent-knowledge-validation.md`, documentation consistency with
implementation, clean diff review.

## Limitations
Documentation cannot substitute for dynamic/CI validation; mark unverified
runtime behavior clearly. See `docs/DEVELOPMENT.md`, `docs/SECURITY.md`.

## Maintenance & Continuous Learning

Before completing a change in this scope, re-read this skill, the root
`AGENTS.md` and any affected sibling skills. When repository layout, licensing, source-update tooling or validation commands change, update this skill and the relevant docs; keep changes small and review the full diff. Remove stale guidance and
avoid duplicating rules owned by another skill. Report the reviewed and updated
instruction files in the final **Agent & Skills Synchronization** summary.

Run `perl scripts/validate-agent-knowledge.pl --scope worktree` for local
changes or `--scope range --base <base-ref> --head HEAD` for committed ranges.
The structural validator and its contract tests are shared across repositories;
semantic relevance still requires review. See
`docs/agent-knowledge-validation.md`.
