---
name: update-simplex
description: Manage pinned SimpleX Chat/SimpleXMQ lock manifests, snapshot updates, candidate validation, rollback and source builds.
---
# Update SimpleX snapshots and source builds

## When to use
Editing `sources/*.lock`, `update-simplex.sh`, `.github/workflows/update-simplex.yml`,
`Dockerfile.simplex-cli`, `scripts/ci/simplex_sources.py`,
`scripts/ci/prepare-simplex-source.sh`, `scripts/ci/verify-sources.py`,
`scripts/ci/build-simplex-source.sh`, or investigating upstream CLI,
WebSocket, schema or build changes.

## Procedure
1. Inspect both lock manifests with `./update-simplex.sh --show` and the
   pinned simplex-chat `cabal.project`. Each lock records the full 40-hex
   commit, branch, version, snapshot date, dependency pin and `upstream_sha256`
   fingerprints for `cabal.project` and the `.cabal` file. Do not hardcode
   mutable pins or versions in docs; reference the manifests. Update snapshots
   only through the validated workflow or `./update-simplex.sh --update`
   (explicit, compatibility-checked, immutable commits); never use floating
   `master` references in builds.
2. Candidate validation and artifact propagation: `update-simplex.yml` resolves
   both upstream heads once in `resolve`, derives simplexmq exclusively from
   simplex-chat's `cabal.project` pin, uploads the `simplex-candidate-manifests`
   artifact, and calls reusable `ci.yml` in `validate`. Every CI job downloads
   that exact artifact after checkout and runs
   `python3 scripts/ci/simplex_sources.py verify-candidate` before tests,
   builds, caches or container checks. Only the separate `publish` job has
   job-scoped `contents: write`, runs after all validation jobs succeed, and
   applies locks after rechecking base-lock hashes; failed validation leaves
   the previous validated pair untouched.
3. Keep source preparation clean, deterministic, idempotent and strict:
   `scripts/ci/prepare-simplex-source.sh` fetch exact commits into a fresh
   `mktemp -d`, initializes pinned recursive submodules, verifies HEADs, clean
   status and absence of `.rej`/`.orig`, and applies existing lock-declared
   patches in deterministic order with `git apply --check` then `git apply
   --index` (no fuzz, no reverse/partial application, no `|| true`). It
   records the Git `tree` object hash, `index_sha256`, per-patch/
   `patch_series_sha256` and submodule commit/path entries, with rollback for
   normal failures (not fully crash-atomic tree+metadata installation).
   `scripts/ci/verify-sources.py` validates lock agreement, the cabal pin and
   upstream digests; `simplex_sources.py validate` checks lock syntax/patch
   list only, not patch files or upstream digests. Patch details belong to the
   [regenerate-patches skill](../regenerate-patches/SKILL.md).
4. Keep toolchain pins exact: the currently pinned SimpleXMQ snapshot requires
   GHC 9.14.2 and Cabal 3.16.1.0 from the pinned GHCUP metadata snapshot.
   Dockerfile/CI verify a freshly downloaded GHCUP binary; the local build
   script trusts an existing matching GHC/Cabal and pre-existing `ghcup`
   binary by version/provenance, and the metadata commit URL is not separately
   checksum-verified. Keep `Dockerfile.simplex-cli`, manual CI and docs
   aligned; never substitute system/Homebrew versions such as GHC 9.14.1 or
   Cabal 3.18. Build the default SQLite/SQLCipher client from source
   (`SIMPLEX_CLIENT_BACKEND=sqlite`, `direct-sqlcipher +openssl`), optional
   `+client_postgres` builds, and verify `+server_postgres` smp-server
   compilation in CI; never replace source builds with prebuilt binaries.
   `scripts/ci/build-simplex-source.sh` stages outputs, writes `SHA256SUMS`
   and actual commit markers, and replaces `OUT_DIR` with rollback on normal
   failure.
5. Backups and rollback: keep local `sources/backups/` ignored and
   uncommitted. Local `--update` checks manifest structure/pin compatibility
   only and bypasses the full CI matrix; do not treat it as CI-validated, do
   not run concurrent local updates (rollback can race), and prepare to
   restore both lock files if a crash leaves a mismatched pair (replacement is
   restore-on-exception, not crash-atomic). `--build` stops bots before CLI
   recreation and can leave them stopped if recreation fails; preserve
   `SIMPLEX_CLIENT_BACKEND`/profile envs for PostgreSQL rebuilds. Preserve the
   last validated lock pair and previous built outputs on failures; restore a
   known-good pair rather than editing locks by hand. For operator deployment
   recovery see [operations](../../../docs/administration/operations.md).
6. CLI command and event compatibility: before changing a CLI command or event
   parser, inspect the pinned and candidate upstream Haskell/TypeScript API
   sources and confirm exact syntax and JSON fields (structured `/_send ...
   json`, `/_delete item <ref> <id> internal`, `/_join #<gid>`, `/_create user
   <NewUser JSON>`, `/_create link`/`/_get link`/`/_delete link`,
   `chatItemUpdate` nested event shape, `memberProfile` nested fields,
   `groupProfile.publicGroup.publicGroupId`). Treat unknown events as harmless
   no-ops and never expose arbitrary CLI or remote-control commands to chat
   input.

## Relevant files and canonical docs
`sources/simplex-chat.lock`, `sources/simplexmq.lock`, `patches/`,
`update-simplex.sh`, `Dockerfile.simplex-cli`, `entrypoint-cli.sh`,
`scripts/ci/simplex_sources.py`, `scripts/ci/prepare-simplex-source.sh`,
`scripts/ci/verify-sources.py`, `scripts/ci/build-simplex-source.sh`,
`scripts/ci/test-simplex-local.sh`, `.github/workflows/update-simplex.yml`,
`.github/workflows/ci.yml`, `tests/test_source_manifests.py`,
`tests/test_simplex_sources.py`.

Read [building SimpleX](../../../docs/development/building-simplex.md),
[operations](../../../docs/administration/operations.md) and
[PostgreSQL](../../../docs/administration/postgresql.md). The
[regenerate-patches skill](../regenerate-patches/SKILL.md) owns patch
authoring and lock patch arrays.

## Mandatory requirements and common errors
Only immutable full commits; never download prebuilt release binaries, never
blindly pair latest simplexmq `master` when simplex-chat pins another commit,
and never alter SimpleX internal schemas or convert identity DBs without an
official upstream migration. Do not log private addresses, links, secrets or
file names. Do not update lock files with unvalidated candidates, do not
auto-regenerate patches in the scheduled workflow, and keep
`update-simplex.yml` the sole scheduled workflow with read-only validation jobs
and a least-privilege `publish` job.

## Checks and acceptance
Static checks (only when relevant, per
[validation](../../guidelines/validation.md)):
`python3 scripts/ci/simplex_sources.py validate` (syntax, dependency and
patch-list checks only; it does not inspect patch files or upstream digests),
`python3 scripts/ci/verify-sources.py sources/simplex-chat.lock
<fetched-cabal.project> <expected-simplexmq-commit> --mq-lock
sources/simplexmq.lock --chat-cabal <fetched-simplex-chat.cabal>
--mq-project <fetched-mq-cabal.project> --mq-cabal <fetched-simplexmq.cabal>`,
`python3 scripts/ci/check-github-security.py`,
`python3 scripts/ci/check-compose.py podman-compose.yml`, ShellCheck, Hadolint,
YAML parsing and `actionlint` when available. Never run tests or builds locally;
manual CI must run the full matrix (`quality`, `unit-tests`,
`postgres-integration`, `build-simplex` sqlite/postgres, `simplex-integration`,
`simplex-integration-postgres`, `containers`) and
`tests/test_source_manifests.py`/`tests/test_simplex_sources.py`. Acceptance:
matching digests and compatible pins, strict source preparation, source build
success with exact GHC/Cabal versions, checksum verification and identity
persistence across CLI restart.

## Limitations
SQLite/SQLCipher and PostgreSQL client support depend on upstream
compile-time flags, and runtime protocol/CLI behavior and legacy peer
compatibility (such as removed SMP client versions) require CI/integration
evidence, not static inspection. Builds are not fully hermetic (unpinned
apt/apk packages and Cabal/Hackage resolution) and ordinary interruptions can require a fresh preparation.
Candidate builds and publication compare the complete prepared metadata
digest (Chat then MQ). Keep the observed MQ head separate from the Chat pin.
Prepared `simplexmq` patches currently feed `smp-server` but not the
`simplex-chat` Cabal client build. Backup/rollback of real deployments is an
operator procedure and must not be rehearsed against operator data.

## Maintenance & Continuous Learning
Re-read this skill, [AGENTS.md](../../../AGENTS.md) and sibling
[diagnose-ci](../diagnose-ci/SKILL.md)/[tor-network-security](../tor-network-security/SKILL.md)
skills before changing locks, update workflow behavior, toolchain pins or CLI
syntax. Update this skill together with
[building-simplex.md](../../../docs/development/building-simplex.md),
[operations.md](../../../docs/administration/operations.md) and, when backend
flags change, [postgresql.md](../../../docs/administration/postgresql.md).
Validate with `perl scripts/validate-agent-knowledge.pl --scope worktree`;
follow [knowledge maintenance](../../guidelines/knowledge-maintenance.md) and
report the **Agent & Skills Synchronization** summary.
