# Building SimpleX from pinned sources

## Source manifests and integrity

`sources/simplex-chat.lock` and `sources/simplexmq.lock` record the official
repository URL, branch, full 40-hex commit, version, snapshot date, dependency
pin and SHA-256 fingerprints (`upstream_sha256`) of the upstream build files
(`cabal.project` and the `.cabal` file). The current validated pair is always
shown by `./update-simplex.sh --show`; do not hardcode mutable commit hashes in
documentation. SimpleX Chat's `cabal.project` pins the exact simplexmq commit,
and crawlerbot never pairs a different simplexmq revision (including a newer
`simplexmq` `master`) independently. The pinned line requires GHC 9.14.2 and
Cabal 3.16.1.0 from the pinned GHCUP metadata commit; upstream `cabal.project`
pins its GHC 9.14-compatible dependency forks and `index-state`.

No SimpleX Chat or SimpleXMQ patches are currently required. `patches/` holds
only policy READMEs; if a minimal patch becomes unavoidable, it must be
justified in the README, stored as a unified diff, applied strictly with
`git apply --check` followed by `git apply --index` (no fuzz or partial/reverse
application), and never modify SimpleX protocols, cryptography or
authorization checks. Prefer upstream APIs/configuration and crawlerbot-side
adapters first.

Patch audit/regeneration procedure:
1. List active patches with `find patches -name '*.patch' -print | sort`; read
   each patch and its README entry (purpose, files, internal dependencies,
   removal condition, risk, privacy impact). The authoritative patch list and
   SHA-256 digests are the `patches` arrays in `sources/<name>.lock`.
2. Mark obsolete/integrated/redundant patches for removal; delete only the
   patch file after confirming no code/build step references it, remove its
   entry from `sources/<name>.lock` `patches`, update the README, and run
   `python3 scripts/ci/simplex_sources.py validate` plus static validation.
3. To regenerate a still-necessary patch, prepare a clean upstream tree in a
   fresh temporary directory at the exact lock commit (for example by running
   `scripts/ci/prepare-simplex-source.sh` against a temp target), make the
   minimal intended edit there, and emit a unified diff with relative paths
   (`git diff --no-ext-diff --binary > patches/<name>/NNNN-purpose.patch`).
4. Remove old patch files before regenerating; do not edit line numbers/hunks
   mechanically. Update the `patches` array in `sources/<name>.lock` with each
   new filename and SHA-256 digest, then verify by running
   `bash scripts/ci/prepare-simplex-source.sh simplex-chat
   https://github.com/simplex-chat/simplex-chat.git <chat-commit>
   <temp-target> --patches patches/simplex-chat --metadata <temp-json>`
   (similarly `simplexmq`), `python3 scripts/ci/simplex_sources.py validate`,
   the full-integrity
   `python3 scripts/ci/verify-sources.py sources/simplex-chat.lock
   <fetched-cabal.project> <mq-commit> --mq-lock sources/simplexmq.lock
   --chat-cabal <fetched-simplex-chat.cabal> --mq-project
   <fetched-mq-cabal.project> --mq-cabal <fetched-simplexmq.cabal>`, and the CI
   matrix before publishing lock updates (pin-only mode takes just the three
   positional arguments). Never auto-apply or auto-regenerate patches inside
   the scheduled update workflow without review of their functional meaning.

`scripts/ci/simplex_sources.py` provides shared manifest validation (`validate`),
candidate resolution (`resolve`) and atomic candidate application (`apply`).
`scripts/ci/prepare-simplex-source.sh` fetches an exact commit into a fresh
`mktemp`-style tree, initializes pinned submodules recursively, rejects dirty
trees and `.rej`/`.orig` artifacts, applies any future patch series strictly,
verifies actual HEADs and emits deterministic JSON metadata (tree, index,
submodule and patch SHA-256 digests) before atomically installing the tree.
`scripts/ci/verify-sources.py` verifies the simplexmq pin, manifest agreement
and SHA-256 digests of the fetched `cabal.project`/`.cabal` files.
`scripts/ci/build-simplex-source.sh` validates locks before provisioning the
toolchain, prepares both clean trees, verifies integrity, builds into a fresh
staging directory, emits `SHA256SUMS` and installs outputs plus actual commit
markers atomically. It prefers already active GHC 9.14.2/Cabal 3.16.1.0 and
otherwise provisions those exact GHCup-managed versions using the pinned
checksummed GHCup binary and metadata snapshot.

## Docker build

`Dockerfile.simplex-cli` is a multi-stage Ubuntu 26.04 build:
1. Install pinned GHCUP 0.2.6.2 (SHA-256 verified; build-arg overrides of
   toolchain/checksum/metadata pins are rejected), GHC 9.14.2 and Cabal
   3.16.1.0 from the pinned GHCUP metadata commit
   `a87e777ade5764a1edffa5626b1a60b9ea63edef`.
2. Copy lock manifests, `patches/` and the shared preparation/verification
   scripts; prepare both clean source trees at the exact commits, verify the
   simplexmq pin and SHA-256 fingerprints, assert actual HEADs and record the
   resolved commits as image metadata. Default build compiles upstream
   SQLite/SQLCipher (`--constraint 'direct-sqlcipher +openssl'
   exe:simplex-chat`); optional PostgreSQL builds use build arg
   `SIMPLEX_CLIENT_BACKEND=postgres` (`+client_postgres` constraints).
3. Runtime image contains only the selected binary, licenses,
   version/commit/backend/source metadata and runtime libs
   (libpq5/libgmp/libssl/etc.); no compiler/cabal/GHC/upstream sources.
4. Entrypoint defaults to SQLite/SQLCipher files; optional PostgreSQL uses the
   DSN/password file and `--create-schema`. Tor-only network and fail-closed
   checks remain enforced.

## CI build and automatic updates

`.github/workflows/ci.yml` is manual (`workflow_dispatch`) and reusable
(`workflow_call`). The reusable workflow accepts a candidate manifests artifact
name; each job downloads that exact artifact after checkout so quality,
unit-tests, postgres-integration, both `build-simplex` matrix legs,
simplex-integration, simplex-integration-postgres and containers validate the
same candidate pair. `build-simplex` installs GHC 9.14.2/Cabal 3.16.1.0 from the
pinned metadata commit, runs `scripts/ci/build-simplex-source.sh`, verifies
checksums/versions/commits/backend, and uploads short-lived artifacts with
`if-no-files-found: error`. Cache keys include lock manifests, patches and the
build/preparation/verification scripts; the Cabal cache is restored before
toolchain installation. `simplex-integration` and
`simplex-integration-postgres` verify `SHA256SUMS` and run isolated smoke tests
against a dummy localhost SMP address only using the runner-local PostgreSQL
service with ephemeral test-only credentials.

`.github/workflows/update-simplex.yml` runs weekly on `schedule` and on
`workflow_dispatch` (optional full 40-hex commit inputs). Its `resolve` job
resolves both upstream heads once, derives simplexmq from simplex-chat's
`cabal.project`, records SHA-256 fingerprints and uploads candidate manifests.
`prepare-sources` validates strict clean preparation and integrity metadata;
`validate` calls the reusable `ci` workflow with the same artifact; only the
separate `publish` job has `contents: write` and writes both lock files after
every validation succeeds and the base locks are unchanged. Failed validation
preserves the previous validated pair. All job actions are pinned to full
commit SHAs, checkouts disable credential persistence, and all non-publish jobs
are read-only.

## Updating snapshots

Use `./update-simplex.sh --show/--check/--update/--build` locally:
- `--show` prints pinned commits, versions, branches, dates and SHA-256
  fingerprints; `--check` queries the official branches recorded in the
  manifests and reports compatibility; `--update` delegates to the shared
  `simplex_sources.py` resolver/applier, refuses incompatible pairs, is a no-op
  when commits/branches/versions/integrity are unchanged, writes backups to
  `sources/backups/` and updates both locks atomically with SHA-256 fields;
- `--build` rebuilds CLI containers and recreates only the CLI pair while
  preserving SQLite/PostgreSQL/identity data; rollback restores manifests from
  backups or Git history and rebuilds.

Never manually update locks with candidate revisions that have not passed the
mandatory CI matrix; never claim a version is latest without querying upstream;
never substitute prebuilt binaries. Limitations: builds/downloads require
network access to official GitHub and Hackage/Cabal sources; optional
PostgreSQL CLI builds use the same Dockerfile build arg. Full runtime SimpleX
protocol behavior still requires isolated integration validation in CI. Do not
run tests locally. See `AGENTS.md` and
`.agents/skills/simplex-upstream/SKILL.md`.
