---
name: maintain-documentation
description: Keep crawlerbot documentation, licensing, scripts, dependencies, packaging and change review coherent and conservative.
---
# Documentation and repository maintenance

## When to use
Documentation updates, general cleanup, dependency pin review, script
reliability, packaging synchronization or final diff review.

## Procedure
1. Keep changes small and focused; preserve legitimate existing behavior and
   the MIT license/attributions. Do not rewrite unrelated files or hide
   functional changes in cosmetic edits.
2. Keep documentation synchronized across the map: `README.md`, `INSTALL.md`,
   `docs/README.md`, guides under `docs/user-guide/`, `docs/administration/`,
   `docs/architecture/`, `docs/development/`, `docs/security/` and
   `docs/reference/`, plus `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md`,
   `.github/SECURITY.md` and `.github/` security files. Use US English, review
   stale claims/commands/links, and document limitations and validation needs.
   Keep canonical policy/configuration steps in one owning page and link to it
   rather than duplicating them; keep agent-only instructions out of human
   docs; escape literal pipes in Markdown tables; standardize product naming
   (crawlerbot, web dashboard, SQLite via Python `sqlite3` vs the SimpleX CLI's
   SQLCipher-capable SQLite build, GHCup) and keep Markdown lists/fences valid.
   For reference docs, verify API defaults, status codes, component-specific
   action allowlists, fixed-vs-configurable limits, and schema/migration/trigger
   claims against the implementation rather than copying older summaries.
3. Keep scripts POSIX/ShellCheck clean, idempotent, quoted, temp-file safe,
   non-destructive to persistent identities and cron-friendly. Use
   `mktemp -d` for upstream checkouts and clean them up; never commit runtime
   state, logs, backups (`sources/backups/`), reports or secret files.
4. Review dependency pins in `requirements.txt`, `requirements-web.txt` and
   `requirements-dev.txt`; update manifests explicitly and never claim a
   version is latest without evidence. Review Dockerfile base image pins and
   action SHA pins, and keep Dependabot ecosystems/grouping aligned.
5. Packaging and module sync: new local Python modules must be added to
   Dockerfiles, Compose bind mounts and `tests/test_packaging.py` coverage, and
   to `requirements-dev.txt` if non-runtime tooling. Keep `schema_contract.py`,
   SQLite startup migrations and PostgreSQL migration parity aligned.
6. Source lock/patch docs sync: keep source lock/preparation scripts,
   `patches/*/README.md`,
   [building-simplex.md](../../../docs/development/building-simplex.md),
   `tests/test_source_manifests.py` and GitHub workflow security checks
   consistent. Do not invent a tool or check that is not present in the
   repository.
7. Final review: inspect the complete diff (use a whitespace-ignoring diff to
   separate formatting from behavior), run `git diff --check`, verify no
   secrets, debug placeholders, telemetry or TODO stubs remain, and ensure
   docs and agent knowledge match behavior.

## Relevant files and canonical docs
All repository files; especially `README.md`, `INSTALL.md`, `docs/`,
`CONTRIBUTING.md`, `CODE_OF_CONDUCT.md`, `AGENTS.md`, `.agents/`,
`.github/`, scripts, Dockerfiles, `podman-compose.yml`, `requirements*.txt`,
`tests/test_packaging.py`, `tests/test_source_manifests.py`.

Read [docs/README.md](../../../docs/README.md),
[development guide](../../../docs/development/README.md) and
[repository security](../../../docs/development/repository-security.md).

## Mandatory requirements and common errors
No commits, pushes, releases or publications without explicit authorization;
no agent authorship claims. Never delete data files or weaken Tor, privacy or
security guarantees. Do not run unit, integration, regression, smoke or
container tests locally; leave those to manual CI and report which jobs must
validate the change. Do not add blanket linters/ignores or duplicate generated
docs; never claim verification that did not occur.

## Checks and acceptance
Run only relevant static checks from [validation](../../guidelines/validation.md):
Ruff check/format, ShellCheck, `python3 -m py_compile`,
`i18n.validate_catalogs()`, YAML parsing,
`python3 scripts/ci/check-compose.py podman-compose.yml`,
`python3 scripts/ci/check-github-security.py`,
`python3 scripts/ci/simplex_sources.py validate`,
`python3 scripts/ci/verify-sources.py` with required flags against fetched
metadata, `actionlint` when available, `git diff --check`, and
`perl scripts/validate-agent-knowledge.pl --scope worktree`. Report only what
actually ran plus required CI jobs. Acceptance: documentation consistent with
implementation, pins justified, packaging/schema tests updated, clean diff.

## Limitations
Documentation and static checks cannot substitute for CI runtime or container
validation; mark unverified behavior clearly. Local review cannot verify
remote GitHub settings or live SimpleX behavior.

## Maintenance & Continuous Learning
Update this skill when repository layout, documentation structure, licensing,
scripts, source-update tooling, packaging or validation commands change; keep
[AGENTS.md](../../../AGENTS.md) concise and let canonical docs own detail.
Cross-check [diagnose-ci](../diagnose-ci/SKILL.md) and
[github-security](../github-security/SKILL.md) on GitHub changes. Run
`perl scripts/validate-agent-knowledge.pl --scope worktree`, follow
[knowledge maintenance](../../guidelines/knowledge-maintenance.md), and report
the **Agent & Skills Synchronization** summary.
