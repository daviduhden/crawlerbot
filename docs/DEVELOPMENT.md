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
python3 scripts/ci/check-github-security.py
actionlint .github/workflows/*.yml  # when available locally
```

All workflows are manual-only (`workflow_dispatch` is the sole trigger; never
add push, pull request, schedule or automatic triggers). CI (`ci.yml`) mirrors
the static checks plus mypy/bandit/ShellCheck/Hadolint/YAML checks, `pip-audit`
dependency auditing, coverage reporting, container image import smoke checks,
PostgreSQL integration, matrix source builds for SimpleX SQLite/SQLCipher and
PostgreSQL clients, isolated local SimpleX smoke tests for both backends and
image build/isolation checks. Regression tests cover config bounds/NaN, CLI
command builders, source ZIP validation, avatar traversal, transaction rollback
and SQL translation.

The manual `dependency-review.yml` workflow compares two supplied refs with the
GitHub Dependency Review action (no license policy is imposed), and the manual
`security-analysis.yml` workflow uploads ShellCheck/Hadolint SARIF with
distinct tool categories. Code Scanning uses GitHub CodeQL default setup for
Python, JavaScript/TypeScript and GitHub Actions; do not add an advanced CodeQL
workflow while default setup is active. Dependabot version updates are
configured in `.github/dependabot.yml` for pip, github-actions and docker. See
`.github/SECURITY.md` and `docs/SECURITY.md` for private reporting, advisories
and repository security settings. Do not execute workflows or test suites
locally or dispatch them during static review: all test execution is delegated
to future manual CI runs. Prepare tests and report which manual CI jobs must
validate them.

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
Development-only test/CI tools live in `requirements-dev.txt` (`httpx2`,
`coverage`, `pip-audit`, `ruff`, `mypy`, `bandit`, `pyyaml`) and are not copied
into runtime images; keep the pinned versions there so Dependabot and the
dependency graph cover them.

## Git and secrets

Secrets live in gitignored `secrets/` (0600); never commit real credentials,
environment files, or key material. GitHub secret scanning and push protection
are enabled; report vulnerabilities privately through `.github/SECURITY.md`
and never disclose unfixed issues in public issues, comments, logs, or
documentation. Use owner's configured Git identity only when authorized; agents
never add themselves as authors/co-authors.
