# Contributing

All contributions are welcome, including those created or assisted by
artificial intelligence (AI).

**The use of AI is explicitly permitted**, without any requirement to disclose
its use.

All changes must be appropriately tested and verified before submission,
regardless of whether they were produced manually or with AI assistance.
Contributors are responsible for ensuring that their changes work as intended
and do not introduce regressions.

Please follow the [Code of Conduct](CODE_OF_CONDUCT.md) in all project spaces.

## Plan the change

Read the [README](README.md), [installation guide](INSTALL.md), and the relevant
guides under [docs/](docs/README.md):

- [Development guide](docs/development/README.md): local environment, static
  checks, unit tests with synthetic fixtures, CI expectations, database and
  localization workflow, and secret handling.
- [Architecture](docs/architecture/README.md) and
  [configuration reference](docs/reference/configuration.md): component
  boundaries, data flow, settings and database backends.
- [Security overview](docs/security/README.md) and
  [privacy](docs/security/privacy.md): threat model, guarantees, limits,
  privacy defaults and data-handling constraints.
- [.github/SECURITY.md](.github/SECURITY.md): security policy, supported
  versions, and private vulnerability reporting through GitHub Security
  Advisories.
- [Operations](docs/administration/operations.md) and the administration guides
  for optional [PostgreSQL](docs/administration/postgresql.md),
  [migration](docs/administration/migration.md) and
  [managed invitations](docs/administration/invitations.md).
- [Localization](docs/development/localization.md), [building SimpleX from
  source](docs/development/building-simplex.md), and
  [repository security](docs/development/repository-security.md).

Describe the existing behavior, the intended result, and any compatibility,
privacy, security, migration or recovery implications. Keep changes small and
reviewable. Preserve Tor-only SimpleX networking, SQLite as crawlerbot's default
store (the SimpleX CLI profiles use the upstream SQLCipher-capable SQLite build),
the optional PostgreSQL path, and the explicit managed-link and public-export
policies. Keep GitHub security workflows least-privilege and manual unless the
repository's documented workflow policy is updated deliberately.

## Develop and validate

Use synthetic fixtures only. Never access real operator databases,
credentials, SimpleX groups or servers, or private keys.

Run the relevant local static checks and unit tests described in the
[development guide](docs/development/README.md), including Ruff, Python
bytecode compilation, localization catalog validation, YAML parsing, Compose
topology checks, `scripts/ci/check-github-security.py`,
`scripts/ci/simplex_sources.py validate`, ShellCheck, and `actionlint` when
installed. Unit tests and coverage use synthetic fixtures and the default
SQLite backend:

```bash
python -m unittest discover -s tests -p 'test_*.py' -v
python -m coverage run --branch -m unittest discover -s tests -p 'test_*.py' -v
python -m coverage report --skip-covered
```

PostgreSQL integration suites require a disposable test-only database; never
run them against an operator instance.

GitHub Actions workflows are manually dispatched by maintainers
(`workflow_dispatch`); there are no automatic `push` or `pull_request`
triggers. The scheduled/manual `update-simplex.yml` workflow is the only
automatic schedule. Describe in your issue or pull request which CI jobs you
need run (for example `quality`, `unit-tests`, `postgres-integration`,
`build-simplex`, `simplex-integration`, `simplex-integration-postgres` or
`containers`) so a maintainer can dispatch the reusable validation workflow
manually.

Review the full diff and run `git diff --check` before committing. Do not claim
a check or workflow passed unless it was actually run.

## Coding and documentation expectations

- Use Python 3.12+ syntax, explicit types on new code, `pathlib`, structured
  logging, parameterized SQL and context managers.
- Use `db.transaction(conn)` for multi-statement writes so SQLite and
  PostgreSQL behavior stays atomic.
- Add migrations for schema changes and keep SQLite startup DDL,
  `schema_contract.py` and `migrations/postgres/` aligned.
- Add new user-facing strings to all four localization catalogs with matching
  placeholders.
- Update the relevant documentation whenever behavior, procedures, paths or
  settings change, and keep documentation links current.
- Developer documentation, code comments and commit messages use US English.
  User-facing bot and dashboard strings are localized through the four
  catalogs under `locales/` with matching placeholders.

## Git, secrets, and artifacts

Keep secrets in the gitignored `secrets/` directory with mode `0600` and never
commit credentials, environment files, private keys, databases, logs, runtime
state, caches, backups or other generated artifacts. Keep the
[Code of Conduct](CODE_OF_CONDUCT.md) expectations consistent with this guide.

Report suspected vulnerabilities privately via GitHub Private Vulnerability
Reporting as described in [.github/SECURITY.md](.github/SECURITY.md). Do not
open public issues, comments or pull requests containing unfixed vulnerability
details, and do not publish security advisories or request CVE identifiers
without explicit repository-owner authorization.
