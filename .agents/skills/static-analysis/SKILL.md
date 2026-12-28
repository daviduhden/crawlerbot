---
name: static-analysis
description: Run and triage project static validators without accessing live data, running tests locally or writing runtime artifacts.
---
# Static analysis

## When to use
Before completing any change, auditing dependencies/architecture, triaging
static validator output, or preparing validation evidence for reviewers.

## Procedure
1. Inspect repository state and pre-existing local changes first; do not
   overwrite unrelated work. Use only synthetic fixtures and static commands.
2. Run only the relevant checks from
   [validation](../../guidelines/validation.md), including `ruff check
   --no-cache .`, `ruff format --no-cache --check .`, `shellcheck -x ./*.sh
   postgres/init/*.sh scripts/ci/*.sh`, `python3 -m py_compile` for entry
   points/modules/tests, `i18n.validate_catalogs()`, YAML parsing,
   `python3 scripts/ci/check-compose.py podman-compose.yml`,
   `python3 scripts/ci/check-github-security.py`,
   `python3 scripts/ci/simplex_sources.py validate`, and
   `python3 scripts/ci/verify-sources.py` with required positional/flag modes
   against fetched metadata. Use `actionlint` when available. The old
   `validate-shell`/`validate-python` wrappers are not repository binaries;
   use the actual tools.
3. Review WARNING/ERROR output and fix root causes; do not add blanket ignores
   or silence findings without documenting why. Keep `except: pass` and
   disabled fail-closed checks out of new code.
4. For upstream checks use a fresh `mktemp -d` directory and clean it up;
   never compile locally unless explicitly authorized, never connect to real
   SimpleX servers/groups or inspect real DB/secrets, and do not execute test
   suites, migrations or services. Do not write runtime artifacts into tracked
   paths; remove temporary caches/reports you generate. `check-compose.py`,
   `check-github-security.py` and YAML parsing require `PyYAML` from
   `requirements-dev.txt`; if it is missing from the current interpreter,
   report those checks as not run rather than claiming success.
5. Report only verified static results and explicitly list runtime validations
   left to CI, naming the required jobs. Never claim dynamic validation that
   was not performed.

## Conservative parsing and security bounds
Security-sensitive parsing changes must preserve conservative bounds and avoid
injectable or ambiguous regular expressions. Link cleanup should use bounded
manual suffix handling or narrowly constrained regexes; user regexes must
use RE2 behind `_analyze_regex`/`compile_safe_regex` with no fallback to
Python backtracking. Keep both runtime requirements aligned. Paths must stay
inside resolved allowlisted roots; outbound HTTPS contexts must require TLS
1.2 or higher.

## Relevant files and canonical docs
`ruff.toml`, `.hadolint.yaml`, `scripts/ci/`, `.github/workflows/*.yml`,
`.github/`, `tests/`, `scripts/validate-agent-knowledge.pl`.

Read [development guide](../../../docs/development/README.md) and
[security overview](../../../docs/security/README.md). The authoritative
static-check policy is
[validation guideline](../../guidelines/validation.md).

## Mandatory requirements and common errors
All test execution (unit, integration, regression, smoke and container tests)
and workflow dispatch are delegated to manual CI runs or the scheduled/manual
`update-simplex` validation matrix. Do not run test suites locally, execute
dynamic migrations during a static-audit task, or claim test results. Do not
point tools at operator data, do not write bytecode/report artifacts into
tracked paths, and do not weaken security findings with blanket suppressions.

## Checks and acceptance
Applicable validators return exit 0, Python syntax compiles, catalogs are
valid, compose/GitHub security assertions pass, and the agent knowledge
validator passes for instruction changes. Acceptance: clean static report with
actually-run commands, observed outcomes and documented residual risks.

## Limitations
Static analysis cannot prove SimpleX runtime/API compatibility, PostgreSQL
semantics, migration data behavior, container isolation or browser behavior;
manual CI must perform test and runtime validation. Some optional tools
(`mypy`, `bandit`, `pip-audit`, Hadolint) run in CI; do not claim them when
not installed or run.

## Maintenance & Continuous Learning
When validators, static-check commands, CI jobs or residual-risk reporting
change, update this skill together with
[validation guideline](../../guidelines/validation.md) and
[development guide](../../../docs/development/README.md); never substitute
static checks for dynamic CI evidence. Re-read
[AGENTS.md](../../../AGENTS.md) and sibling skills before editing. Validate
instructions with `perl scripts/validate-agent-knowledge.pl --scope worktree`,
follow [knowledge maintenance](../../guidelines/knowledge-maintenance.md), and
report the **Agent & Skills Synchronization** summary.
