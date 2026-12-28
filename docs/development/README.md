# Development guide

This guide is for contributors and developers working on crawlerbot. For
operator setup, configuration, and recovery, see
[Administration](../administration/README.md) and the
[User guide](../user-guide/README.md). For the system design, start with
[Architecture](../architecture/README.md).

## Project architecture pointers

- [Architecture](../architecture/README.md): components, Tor-only networking,
  storage and data flow, community catalog, invitations, localization and
  recovery.
- [Operations](../administration/operations.md): start/stop, backups,
  diagnostics, snapshot updates and privacy operations.
- [Configuration](../reference/configuration.md): environment variables,
  database backends and dashboard security settings.
- [PostgreSQL (optional)](../administration/postgresql.md) and
  [migration](../administration/migration.md): optional backend, roles,
  migrations and SQLite-to-PostgreSQL migration tooling.
- [Database schema](../reference/database-schema.md): tables, migrations and
  the shared schema contract.
- [Security overview](../security/README.md) and
  [privacy](../security/privacy.md): threat model, guarantees, limits and
  data-handling defaults.
- [Building SimpleX](building-simplex.md), [localization](localization.md) and
  [repository security](repository-security.md): source builds and snapshots,
  translation catalogs, and maintainer-facing GitHub security settings.

## Local environment

The application targets Python 3.12 or newer on Linux. Rootless Podman and
`podman-compose` (or `podman compose`) are needed for local container testing
and source builds.

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt -r requirements-web.txt -r requirements-dev.txt
```

Runtime dependencies are pinned in `requirements.txt` (bot) and
`requirements-web.txt` (dashboard). `requirements-dev.txt` contains
development and CI tooling only; those tools are not copied into runtime
images. Keep new dependency versions pinned so Dependabot and the dependency
graph can track them.

## Local static checks

Run the checks relevant to your change from the repository root:

```bash
ruff check --no-cache .
ruff format --no-cache --check .
python3 -m py_compile bot.py web_ui.py db.py i18n.py managed_links.py \
  community_model.py community_search.py link_utils.py schema_contract.py \
  simplex_link_parser.py scrape_external_crawler.py security_utils.py \
  net_utils.py config.py migrate_sqlite_to_pg.py \
  scripts/ci/*.py tests/*.py
python3 -c 'import i18n; errors = i18n.validate_catalogs(); assert not errors, errors'
python3 scripts/ci/check-compose.py podman-compose.yml
python3 scripts/ci/check-github-security.py
python3 scripts/ci/simplex_sources.py validate
```

`check-compose.py`, `check-github-security.py` and the YAML validation step
require the `PyYAML` package pinned in `requirements-dev.txt`. The CI
`quality` job currently runs a shorter `py_compile` list and recommends
`actionlint` only locally (YAML parsing is always run).

Validate YAML configuration without starting containers:

```bash
python3 - <<'PY'
from pathlib import Path
import yaml

paths = [Path("podman-compose.yml"), Path(".hadolint.yaml")]
paths += sorted(Path(".github").rglob("*.yml"))
paths += sorted(Path(".github").rglob("*.yaml"))
for path in paths:
    with path.open(encoding="utf-8") as fh:
        yaml.safe_load(fh)
print("YAML configuration OK")
PY
```

When fetched upstream metadata is available, check the SimpleX pair and
fingerprints (`verify-sources.py` accepts a three-positional-argument pin-only
check, or full-integrity flags when all four build files are available):

```bash
python3 scripts/ci/verify-sources.py sources/simplex-chat.lock \
  <fetched-cabal.project> <simplexmq-commit> \
  --mq-lock sources/simplexmq.lock \
  --chat-cabal <fetched-simplex-chat.cabal> \
  --mq-project <fetched-mq-cabal.project> \
  --mq-cabal <fetched-simplexmq.cabal>
```

ShellCheck and workflow linting (run `actionlint` locally when available):

```bash
shellcheck -x ./*.sh postgres/init/*.sh scripts/ci/*.sh
actionlint .github/workflows/*.yml
```

The CI `quality` job additionally runs Hadolint for each Dockerfile, typed
module checks (`mypy`), security static analysis (`bandit`), and a dependency
audit (`pip-audit`). CI does not run `simplex_sources.py validate` or full
`verify-sources.py` in `quality` (lock validation is covered by `unit-tests`
manifest tests; candidate artifacts run `verify-candidate` only from the update
workflow). The `containers` job installs distro `python3-yaml` rather than the
pinned dev PyYAML. Matching local commands are:

```bash
mypy --ignore-missing-imports --follow-imports=skip --allow-untyped-defs \
  config.py security_utils.py net_utils.py i18n.py managed_links.py \
  simplex_link_parser.py db.py
bandit -q -ll -ii -r config.py security_utils.py net_utils.py i18n.py \
  managed_links.py simplex_link_parser.py db.py community_model.py \
  link_utils.py schema_contract.py
pip-audit -r requirements.txt -r requirements-web.txt -r requirements-dev.txt
```

## Local unit tests and coverage

Unit tests use synthetic fixtures and the default SQLite backend:

```bash
python -m unittest discover -s tests -p 'test_*.py' -v
python -m coverage run --branch -m unittest discover -s tests -p 'test_*.py' -v
python -m coverage report --skip-covered
```

Use only synthetic data. Never point tests or tools at real operator
databases, credentials, environment files, SimpleX groups or servers, or
private keys. PostgreSQL integration suites (`tests.test_postgres_integration`
and `tests.test_bot_postgres`) are normally run by the `postgres-integration`
CI job against a disposable local test database on an ephemeral runner with
synthetic test-only credentials; if you run them locally, use a fresh
test-only database and never an operator instance.

## Continuous integration workflows

GitHub Actions workflows are dispatched manually by maintainers
(`workflow_dispatch`); there are no automatic `push` or `pull_request`
triggers. The only scheduled workflow is `update-simplex.yml`, which also runs
weekly on `schedule` (Monday 04:23 UTC) and manually, and calls the reusable
`ci.yml` via `workflow_call` to validate one candidate SimpleX snapshot pair
before its separate least-privilege `publish` job updates the lock files.

The validation matrix in `.github/workflows/ci.yml` provides these jobs:

- `quality`: static checks, linting, catalog validation, YAML and topology
  checks, ShellCheck, Hadolint, dependency audit.
- `unit-tests`: SQLite unit tests with coverage on Python 3.12 and 3.15.
  Keep the minimum supported version and the runtime image version covered.
- `postgres-integration`: optional PostgreSQL migrations and bot integration
  tests against a local test database.
- `build-simplex` (`sqlite` and `postgres` matrix legs): source builds of the
  pinned SimpleX Chat/SimpleXMQ commits with GHC 9.14.2 and Cabal 3.16.1.0.
- `simplex-integration`: isolated smoke test of the SQLite/SQLCipher build.
- `simplex-integration-postgres`: isolated smoke test of the optional
  PostgreSQL client build.
- `containers` checks Compose, builds images and checks standalone Python
  imports without networking before building Tor and the CLI. It verifies
  runtime CLI markers and compiler exclusion.

Describe the validation you need in your issue or pull request so a maintainer
can dispatch the relevant workflow manually.

## Coding conventions

- Use Python 3.12+ syntax and add explicit types on new code.
- Prefer `pathlib`, structured logging and context managers.
- Keep business logic out of SQL strings and presentation layers.
- Use parameterized SQL and bounded queries; avoid ORM additions.
- Use `db.transaction(conn)` for multi-statement writes so SQLite
  (`BEGIN IMMEDIATE`) and PostgreSQL (explicit transaction) behave atomically.
  The legacy `commit()` compatibility path is not a substitute for
  transactions on multi-statement writes.
- Keep changes small and reviewable, and document behavior changes in the
  relevant guide.
- Developer documentation, code comments and commit messages use US English.
  User-facing bot and dashboard strings belong in all four `locales/` catalogs
  with matching placeholders.

## Database development

SQLite is the default crawlerbot store via Python's `sqlite3` module (the
SimpleX CLI profiles use their SQLCipher-capable SQLite build by default).
Optional PostgreSQL remains supported and tested; see
[PostgreSQL](../administration/postgresql.md) and
[migration](../administration/migration.md).

- Versioned PostgreSQL migrations live in `migrations/postgres/`. Never edit
  an applied migration file; add a new numbered migration instead.
- Keep SQLite startup migrations in `db.py`, `schema_contract.py` and the
  PostgreSQL migrations aligned. `schema_contract.py` defines the shared
  required-column contract validated at SQLite initialization and after
  PostgreSQL migrations.
- Migrations apply per file atomically under a PostgreSQL advisory lock.
- Keep SQL parameterized and bounded, and use `db.transaction(conn)` where
  multiple statements must succeed or roll back together.
- Use `migrate_sqlite_to_pg.py --dry-run` when working on optional migration
  tooling; never migrate SimpleX identity SQLite stores without an official
  upstream procedure.

## Localization

All four catalogs (`en-US`, `es-ES`, `ru-RU`, `zh-Hans`) must contain the same
keys and matching placeholders. Add the English key first, then translations,
and validate with `i18n.validate_catalogs()`. See
[Localization](localization.md) for bot/web usage, fallback behavior and known
limitations.

## Source builds and updates

SimpleX Chat and SimpleXMQ are built from pinned immutable commits with
GHC 9.14.2 and Cabal 3.16.1.0 from the pinned GHCup metadata snapshot.
`./update-simplex.sh` manages local snapshot updates and rebuilds; the
`update-simplex.yml` workflow validates candidate pairs through the reusable
CI matrix before publishing lock changes. No upstream patches are currently
required. See [Building SimpleX](building-simplex.md) for manifests,
integrity checks, patch procedure and CI details.

## Repository security and secrets

Keep secrets in the gitignored `secrets/` directory with mode `0600` and never
commit credentials, environment files, private keys, databases, logs or
generated artifacts. GitHub secret scanning and push protection are enabled.
See [Repository security](repository-security.md) for maintainer-facing GitHub
security configuration and [.github/SECURITY.md](../../.github/SECURITY.md)
for private vulnerability reporting.

## Contribution flow

1. Read the [README](../../README.md), [contributing guide](../../CONTRIBUTING.md),
   [architecture overview](../architecture/README.md) and the guides relevant
   to your change before editing.
2. Describe the current behavior, the intended result, and any compatibility,
   privacy, security, migration or recovery impact.
3. Keep changes small and reviewable. Add or update documentation and
   localization catalogs when behavior or user-facing text changes.
4. Run the relevant local static checks and unit tests using synthetic
   fixtures. Report any CI jobs that still need a manually dispatched run.
5. Never use real operator data, credentials, SimpleX groups/servers or
   keys in fixtures, tests or reports.
6. Report suspected vulnerabilities privately as described in
   [.github/SECURITY.md](../../.github/SECURITY.md); never include unfixed
   vulnerability details in public issues, discussions or pull requests, and
   do not publish advisories or request CVE identifiers without explicit
   repository-owner authorization.
