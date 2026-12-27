---
name: simplex-upstream
description: Manage pinned SimpleX Chat/SimpleXMQ source snapshots, strict source preparation, optional patches, compatibility checks and source builds with SQLite/SQLCipher default and optional PostgreSQL support.
---
# SimpleX upstream snapshots and source builds

## When to use
When updating `sources/simplex-chat.lock` / `sources/simplexmq.lock`, changing
`Dockerfile.simplex-cli`, `.github/workflows/update-simplex.yml`,
`scripts/ci/simplex_sources.py`, `scripts/ci/prepare-simplex-source.sh`,
`scripts/ci/verify-sources.py`, `scripts/ci/build-simplex-source.sh`,
`patches/`, or investigating upstream CLI/WebSocket/schema changes.

## Procedure
1. Inspect both lock manifests (`./update-simplex.sh --show`) and
   simplex-chat's pinned `cabal.project`; each lock records full 40-hex commit,
   branch, version, snapshot date, dependency pin and `upstream_sha256`
   fingerprints for `cabal.project` and the `.cabal` file. Do not hardcode
   mutable pins in docs; reference the manifests.
2. Clone/fetch official upstream into a fresh `mktemp -d` directory; never
   modify an operator deployment or compile local images unless explicitly
   authorized. Use `scripts/ci/simplex_sources.py resolve/validate/apply` or
   `./update-simplex.sh --update`; the scheduled/manual `update-simplex.yml`
   workflow resolves both heads once, derives simplexmq exclusively from
   simplex-chat's `cabal.project` pin, validates candidate manifests through the
   reusable `ci.yml` matrix, and publishes locks only from its separate
   read-only-to-write `publish` job after all validation succeeds.
3. Compare the simplexmq `source-repository-package` tag with the requested
   simplexmq commit. Reject incompatible or independently advanced pairs: never
   pair simplexmq `master` with a simplex-chat commit that pins another SHA.
   Keep GHC/Cabal aligned (current line requires GHC 9.14.2 and Cabal 3.16.1.0
   from the pinned GHCUP metadata commit and checksummed GHCUP binary).
4. Keep source preparation strict and reproducible:
   `scripts/ci/prepare-simplex-source.sh` fetches exact commits into fresh
   trees, initializes recursive submodules, verifies HEADs, rejects dirty trees
   and `.rej`/`.orig`, applies any patch series with `git apply --check` then
   `git apply --index` (no fuzz, no `|| true`, no partial/reverse application),
   emits tree/index/submodule/patch SHA-256 metadata and installs atomically.
   `scripts/ci/verify-sources.py` validates lock agreement, the cabal pin and
   upstream file digests. `scripts/ci/build-simplex-source.sh` stages outputs,
   checksums them in `SHA256SUMS`, writes actual commit markers, and replaces
   `OUT_DIR` atomically.
5. No SimpleX Chat or SimpleXMQ patches are currently required; `patches/*/`
   contain policy READMEs only. If a future upstream change requires a minimal
   patch, prefer official API/CLI behavior, crawlerbot adapters, official
   configuration, then only a narrowly scoped unified diff with documented
   purpose, affected files, internal dependencies, removal condition and risks
   in the README, synchronized `patches` lock entries (`file` + `sha256`) in
   `sources/<name>.lock`, SHA-256 provenance in build metadata, and tests
   proving clean application against pinned and candidate revisions. Never patch protocols,
   cryptography, permission/authorization checks or access controls.
6. Verify the default SQLite/SQLCipher client build
   (`SIMPLEX_CLIENT_BACKEND=sqlite`, `direct-sqlcipher +openssl`), optional
   `+client_postgres` builds, and `+server_postgres` smp-server compilation in
   CI. Before changing any CLI command/event parser, inspect the pinned and
   candidate Haskell/TypeScript API sources and confirm exact syntax and JSON
   fields (structured `/_send ... json`, `/_delete item <ref> <id> internal`,
   `/_join #<gid>`, `/_create user <NewUser JSON>`, `/_create link`/`/_get
   link`/`/_delete link`, `chatItemUpdate` nested event shape, `memberProfile`
   nested fields, `groupProfile.publicGroup.publicGroupId`). Treat unknown
   events as harmless no-ops and never expose arbitrary CLI commands (for
   example remote-control) to chat input.

## Relevant files
`sources/*.lock`, `patches/*/README.md`, `Dockerfile.simplex-cli`,
`entrypoint-cli.sh`, `update-simplex.sh`, `scripts/ci/simplex_sources.py`,
`scripts/ci/prepare-simplex-source.sh`, `scripts/ci/verify-sources.py`,
`scripts/ci/build-simplex-source.sh`, `scripts/ci/test-simplex-local.sh`,
`.github/workflows/ci.yml`, `.github/workflows/update-simplex.yml`,
`tests/test_source_manifests.py`, `tests/test_simplex_sources.py`.

## Mandatory requirements and common errors
- Only immutable full commits; never download prebuilt release binaries. Never
  use floating `master` references in builds.
- Do not blindly pair latest master snapshots when simplex-chat pins another
  simplexmq commit.
- Never alter SimpleX internal schemas or convert identity DBs without an
  official upstream migration.
- Do not log private addresses/links, secrets or file names.
- Do not update lock files with unvalidated candidates; preserve the last
  validated pair on any resolve/prepare/build/test/publish failure.
- Keep `update-simplex.yml` the sole scheduled workflow; its validation jobs
  stay read-only and only `publish` receives `contents: write`.

## Checks and acceptance
`python3 scripts/ci/simplex_sources.py validate`,
`python3 scripts/ci/verify-sources.py` with full-integrity flags,
`python3 scripts/ci/check-github-security.py`,
`python3 scripts/ci/check-compose.py`, ShellCheck, Hadolint, YAML/actionlint and
`tests/test_source_manifests.py`/`tests/test_simplex_sources.py` in manual CI.
Acceptance: compatible manifests with matching SHA-256 fingerprints, strict
clean source preparation, source build success with GHC 9.14.2/Cabal 3.16.1.0,
artifact checksum verification and identity preserved across CLI restart.

## Limitations
SQLite/SQLCipher and PostgreSQL support are upstream compile-time-flag
dependent; runtime protocol/CLI behavior and legacy-peer protocol compatibility
(such as removed SMP client versions/KEY handshake) require CI/integration
validation, not static inspection. See `docs/BUILDING.md` and
`docs/ARCHITECTURE.md`.

## Maintenance & Continuous Learning

Before completing a change in this scope, re-read this skill, the root
`AGENTS.md` and any affected sibling skills. When source locks, upstream build
requirements, GHC/Cabal toolchain pins, CLI command/event syntax, patch policy
or update workflow behavior change, update this skill and `docs/BUILDING.md`;
verify lock-pair compatibility and digest verification before building. Remove
stale guidance and avoid duplicating rules owned by another skill. Report the
reviewed and updated instruction files in the final **Agent & Skills
Synchronization** summary.

Run `perl scripts/validate-agent-knowledge.pl --scope worktree` for local
changes or `--scope range --base <base-ref> --head HEAD` for committed ranges.
The structural validator and its contract tests are shared across repositories;
semantic relevance still requires review. See
`docs/agent-knowledge-validation.md`.
