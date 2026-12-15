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
5. Review the complete diff, run static validators, ensure no secrets/debug
   placeholders/telemetry/TODO stubs remain.

## Relevant files
All repository files; especially `docs/`, `README.md`, `AGENTS.md`,
`.agents/skills/`, scripts, `tests/`, `requirements*.txt`.

## Mandatory requirements and common errors
No commits/pushes/publications without authorization; no authorship claims;
no deleting data files or weakening Tor/privacy/security guarantees; no
cosmetic rewrites hiding functional changes. Do not run tests locally; leave
unit, integration, smoke and container tests to future manual CI runs and
report which jobs must validate the change.

## Checks and acceptance
`validate-shell`, `validate-python`, `py_compile`, YAML/catalog checks,
documentation consistency with implementation, clean diff review.

## Limitations
Documentation cannot substitute for dynamic/CI validation; mark unverified
runtime behavior clearly. See `docs/DEVELOPMENT.md`, `docs/SECURITY.md`.
