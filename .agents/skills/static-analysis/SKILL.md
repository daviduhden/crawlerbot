---
name: static-analysis
description: Run and triage project validators and static checks without accessing live data or running tests locally.
---
# Static analysis

## When to use
Before completing any code change, auditing dependencies/architecture or
preparing validation for reviewers.

## Procedure
1. Inspect repository state and existing local changes first; do not overwrite
   unrelated work.
2. Run `validate-shell .` and `validate-python .` (or Ruff/ShellCheck
   equivalents including `ruff format --check`), `python -m py_compile`, YAML
   parsing, `i18n.validate_catalogs()`, `scripts/ci/check-compose.py`,
   `scripts/ci/check-github-security.py`,
   `scripts/ci/simplex_sources.py validate` and `scripts/ci/verify-sources.py`
   (three positional args for pin mode; all four integrity flags together for
   full mode) against fetched metadata where lock manifests apply. Do not execute test
   suites locally; static tools must not write runtime artifacts into tracked
   paths.
3. Review WARNING/ERROR output; fix root causes; do not add blanket ignores
   without documenting why.
4. For upstream checks use `mktemp -d`; never compile locally unless authorized,
   never connect to real SimpleX servers/groups or inspect real DB/secrets.
5. Report only verified static results; explicitly list runtime validations
   left to CI.

Security-sensitive parsing changes must preserve conservative bounds and avoid
injectable or ambiguous regular expressions. Link cleanup should use bounded
manual suffix handling or narrowly constrained regexes, user regexes must remain
behind `_analyze_regex`/`compile_safe_regex`, filesystem paths must stay inside
resolved allowlisted roots, and outbound HTTPS contexts must require TLS 1.2 or
higher.

## Relevant files
`ruff.toml`, `.hadolint.yaml`, `scripts/ci/`, `.github/workflows/*.yml`,
`.github/`, `tests/`, `docs/DEVELOPMENT.md`, `docs/SECURITY.md`.

## Mandatory requirements and common errors
All test execution (unit, integration, regression, smoke and container tests)
is delegated to manually dispatched CI runs or the scheduled/manual
update-simplex validation matrix. Do not run test suites locally or execute
dynamic migrations during a static-audit task; do not claim test execution
results. Static validators may be run locally as described
above. Avoid silencing real security findings, `except: pass` in new code, or
disabling fail-closed checks.

## Checks and acceptance
Validators return exit 0, no syntax errors, catalogs valid, compose assertions
pass. Acceptance: clean static report with residual risks documented.

## Limitations
Static analysis cannot prove SimpleX runtime/API compatibility, PostgreSQL
semantics or container isolation; CI runs (manual or scheduled update-simplex)
must perform test and runtime validation.

## Maintenance & Continuous Learning

Before completing a change in this scope, re-read this skill, the root
`AGENTS.md` and any affected sibling skills. When validators, static-check commands, CI jobs or residual-risk reporting change, update this skill and `docs/DEVELOPMENT.md`; never substitute static checks for dynamic CI evidence. Remove stale guidance and
avoid duplicating rules owned by another skill. Report the reviewed and updated
instruction files in the final **Agent & Skills Synchronization** summary.

Run `perl scripts/validate-agent-knowledge.pl --scope worktree` for local
changes or `--scope range --base <base-ref> --head HEAD` for committed ranges.
The structural validator and its contract tests are shared across repositories;
semantic relevance still requires review. See
`docs/agent-knowledge-validation.md`.
