# Development

## Working rules

Read `AGENTS.md` and relevant `.agents/skills/*/SKILL.md`. Use synthetic data;
never access operator databases, secrets, SimpleX groups/servers or private
keys. Do not commit/push/release without owner authorization and never claim
authorship. Respect local changes and keep diffs small.

## Static checks

```bash
validate-shell .
validate-python .
python3 -m py_compile ...
python3 -c 'import i18n; assert not i18n.validate_catalogs()'
python3 scripts/ci/check-compose.py podman-compose.yml
```

The workflow is manual-only (`workflow_dispatch` is the sole trigger; never add
push, pull request, schedule or automatic triggers). CI mirrors the static
checks plus mypy/bandit/ShellCheck/Hadolint/YAML checks, `pip-audit` dependency
auditing, coverage reporting, container image import smoke checks, PostgreSQL
integration,
matrix source builds for SimpleX SQLite/SQLCipher and PostgreSQL clients,
isolated local SimpleX smoke tests for both backends and image
build/isolation checks. Regression tests cover config bounds/NaN, CLI command
builders, source ZIP validation, avatar traversal, transaction rollback and
SQL translation. Do not execute the workflow or test suites locally: all test
execution is delegated to future manual CI runs. Prepare tests and report which
manual CI jobs must validate them.

## Database development

SQLite/SQLCipher is the default backend; optional PostgreSQL must remain
supported and tested by CI alongside SQLite. Add versioned migrations in
`migrations/postgres/` when changing PostgreSQL, keep SQL parameterized and
bounded, avoid ORM additions. Use `migrate_sqlite_to_pg.py --dry-run` for
optional migration work. See `.agents/skills/postgresql/SKILL.md`.

## Localization and upstream

Update all four catalogs with matching placeholders; validate with
`i18n.validate_catalogs()`. Upstream snapshots must be compatible immutable
commits; verify with `scripts/ci/verify-sources.py` and update only through
`update-simplex.sh`. See docs/LOCALIZATION.md, docs/BUILDING.md.
Development-only test/CI tools live in `requirements-dev.txt` (`httpx`,
`coverage`, `pip-audit`) and are not copied into runtime images.

## Git and secrets

Secrets live in gitignored `secrets/` (0600); never commit real credentials.
Use owner's configured Git identity only when authorized; agents never add
themselves as authors/co-authors.
