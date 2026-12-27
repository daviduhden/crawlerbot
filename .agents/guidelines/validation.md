# Validation rules

Use only synthetic fixtures: never access real operator databases,
credentials, SimpleX groups or servers, or private keys. Do not run unit,
integration, regression, smoke or container tests locally, and do not dispatch
GitHub Actions workflows during static tasks. Prepare coverage and name the CI
jobs that must validate the change.

## Static checks actually available

Run only the checks relevant to your change, from the repository root:

```sh
ruff check --no-cache .
ruff format --no-cache --check .
shellcheck -x ./*.sh postgres/init/*.sh scripts/ci/*.sh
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

Parse YAML configuration (`podman-compose.yml`, `.hadolint.yaml` and every
`.github/**/*.yml`/`.yaml`) with `yaml.safe_load` as in
[docs/development/README.md](../../docs/development/README.md);
`check-compose.py`, `check-github-security.py` and YAML parsing require the
`PyYAML` package pinned in `requirements-dev.txt` (if unavailable in the
current interpreter, report the check as not run instead of claiming success).
Run `actionlint .github/workflows/*.yml` when installed (CI YAML-parses but
does not currently run actionlint). The old `validate-shell`/`validate-python`
helpers are not repository binaries; use the actual tools above. `mypy`,
`bandit` and `pip-audit` run in the CI `quality` job; `pip-audit` needs network
access and stays in CI.

For `scripts/ci/verify-sources.py`, use the three positional arguments
(`sources/simplex-chat.lock`, a fetched `cabal.project`, and the expected
simplexmq commit) for pin mode, or supply all four integrity flags
(`--mq-lock`, `--chat-cabal`, `--mq-project`, `--mq-cabal`) together with
fetched upstream metadata for full integrity verification. Keep temporary
upstream checkouts in `mktemp -d` and remove them.

## Boundaries and reporting

- Do not write runtime artifacts into tracked paths; remove temporary caches,
  reports or upstream checkouts you create.
- Review warnings and errors and fix root causes. Do not add blanket ignores or
  silence security findings without documenting why.
- Report only static validations you actually ran, their outcome and any
  residual risks. List the required manual CI jobs (`quality`, `unit-tests`,
  `postgres-integration`, `build-simplex`, `simplex-integration`,
  `simplex-integration-postgres`, `containers`) instead of claiming dynamic
  validation that was not performed.
- Use only synthetic fixtures for any test data you prepare; never point local
  commands at operator state or live SimpleX services.

See the [static-analysis skill](../skills/static-analysis/SKILL.md) for
conservative parsing checks and residual-risk reporting.
