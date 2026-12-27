# Contributing

All contributions are welcome, including those created or assisted by artificial intelligence (AI).

**The use of AI is explicitly permitted**, without any requirement to disclose its use.

All changes must be appropriately tested and verified before submission, regardless of whether they were produced manually or with AI assistance.

Contributors are responsible for ensuring that their changes work as intended and do not introduce regressions.

## Plan the change

Read [AGENTS.md](AGENTS.md), [README.md](README.md), and the relevant guides
under [docs/](docs/):

- [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md): static checks, CI expectations,
  database and localization workflow, and secret handling.
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md),
  [docs/CONFIGURATION.md](docs/CONFIGURATION.md), and
  [docs/OPERATIONS.md](docs/OPERATIONS.md): component boundaries, settings,
  and operator behavior.
- [.github/SECURITY.md](.github/SECURITY.md): security policy, supported
  versions, and private vulnerability reporting through GitHub Security
  Advisories.
- [docs/SECURITY.md](docs/SECURITY.md) and [docs/PRIVACY.md](docs/PRIVACY.md):
  threat model, GitHub security integration, privacy defaults, and
  data-handling constraints.
- [docs/POSTGRESQL.md](docs/POSTGRESQL.md),
  [docs/MIGRATION.md](docs/MIGRATION.md),
  [docs/INVITATIONS.md](docs/INVITATIONS.md), and
  [docs/LOCALIZATION.md](docs/LOCALIZATION.md): backend, migration, managed
  link, and catalog rules.
- [docs/BUILDING.md](docs/BUILDING.md): build requirements and upstream
  source builds.
- [docs/agent-knowledge-validation.md](docs/agent-knowledge-validation.md):
  agent and skill maintenance contract.

Load the narrowest relevant skill under `.agents/skills/*/SKILL.md` before
editing that area.

Describe the existing behavior, the intended result, and any compatibility,
privacy, security, migration, or recovery implications. Keep changes small
and reviewable. Preserve Tor-only SimpleX networking, SQLite/SQLCipher as the
default backend, the optional PostgreSQL path, and the explicit managed-link
and public-export policies. Keep `agent-knowledge-validation`,
`dependency-review` and `security-analysis` manual-only (`workflow_dispatch`
sole trigger), keep `update-simplex.yml`'s scheduled candidate validation
read-only with a separate publish job after all checks pass, pin actions to
immutable commits, and keep top-level CI permissions read-only.

## Validate changes

Use synthetic fixtures only. Never access real operator databases,
credentials, SimpleX groups or servers, or private keys.

Run the relevant static checks from [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md),
including Ruff, Python bytecode compilation, catalog validation, Compose
topology checks, ShellCheck, Hadolint, YAML parsing,
`scripts/ci/check-github-security.py`, and `actionlint` when available. Do not
run unit, integration, regression, smoke, or container tests locally; prepare
the coverage and report which CI job must validate the change (`quality`,
`unit-tests`, `postgres-integration`, `build-simplex`,
`simplex-integration`, `simplex-integration-postgres`, or `containers`) in a
manually dispatched run or the scheduled/manual update-simplex validation
matrix.
Never trigger a workflow from an automated static review. The manual-only
`dependency-review` and `security-analysis` workflows are supplemental GitHub
security checks and must not gain automatic triggers; the scheduled
`update-simplex` workflow is the only authorized automatic workflow.

When behavior, procedures, paths, or validation rules change, update the
applicable `AGENTS.md` or `.agents/skills/*/SKILL.md` knowledge and run:

```sh
perl scripts/validate-agent-knowledge.pl --scope worktree
```

Review the full diff and run `git diff --check` before committing. Do not
claim a check or workflow passed unless it was actually run.

## Git, secrets, and artifacts

Keep secrets in the gitignored `secrets/` directory with mode 0600 and never
commit credentials, environment files, private keys, databases, logs, runtime
state, caches, or other generated artifacts. Report suspected vulnerabilities
privately via GitHub Private Vulnerability Reporting as described in
[.github/SECURITY.md](.github/SECURITY.md); do not open public issues, comments,
or pull requests with vulnerability details, and do not publish advisories or
request CVEs without explicit owner authorization. Do not modify the configured
Git identity or add agent author/co-author attribution. Make commits, pushes,
releases, and publications only when the repository owner explicitly
authorizes them.

Documentation, comments, and user-facing output use US English. Keep the
[Code of Conduct](CODE_OF_CONDUCT.md) expectations consistent with this
guide.
