# Building SimpleX from pinned sources

crawlerbot builds SimpleX Chat and SimpleXMQ from pinned source snapshots; no
prebuilt upstream release binary is downloaded in CI or container builds. For
operator tasks see [Operations](../administration/operations.md); for the
optional PostgreSQL backend see [PostgreSQL](../administration/postgresql.md)
and [Migration](../administration/migration.md). For system context see
[Architecture](../architecture/README.md) and [Security](../security/README.md).

## Source manifests and integrity

`sources/simplex-chat.lock` and `sources/simplexmq.lock` record the official
repository URL, branch, full 40-hex commit, version, snapshot date, dependency
pin and SHA-256 fingerprints (`upstream_sha256`) of the upstream build files
(`cabal.project` and the `.cabal` file). The current validated pair is always
shown by `./update-simplex.sh --show`; do not hardcode mutable commit hashes in
documentation.

SimpleX Chat's `cabal.project` pins the exact simplexmq commit, and crawlerbot
never pairs a different simplexmq revision (including a newer `simplexmq`
`master`) independently. The pinned line requires GHC 9.14.2 and Cabal
3.16.1.0 from the pinned GHCup metadata commit; upstream `cabal.project` pins
its GHC 9.14-compatible dependency forks and `index-state`.

No SimpleX Chat or SimpleXMQ patches are currently required. `patches/` holds
only policy READMEs; if a minimal patch becomes unavoidable, it must be
justified in the README, stored as a unified diff, applied strictly with
`git apply --check` followed by `git apply --index` (no fuzz or partial/reverse
application), and never modify SimpleX protocols, cryptography or
authorization checks. Fingerprinted build files (`cabal.project` and the
`.cabal` file) may not be patched. Prefer upstream APIs/configuration and
crawlerbot-side adapters first.

Patch audit/regeneration procedure:

1. List active patches with `find patches -name '*.patch' -print | sort`; read
   each patch and its README entry (purpose, files, internal dependencies,
   removal condition, risk, privacy impact). The authoritative patch list and
   SHA-256 digests are the `patches` arrays in `sources/<name>.lock`. The patch
   directory may contain only `README.md` and `*.patch`, and patches must modify
   tracked files only (no untracked files may remain after application).
2. Mark obsolete/integrated/redundant patches for removal; delete only the
   patch file after confirming no code/build step references it, remove its
   entry from the `sources/<name>.lock` `patches` array, update the README, and
   run `python3 scripts/ci/simplex_sources.py validate` plus static validation.
3. To regenerate a still-necessary patch, first remove the old patch file and
   its lock `patches` entry (otherwise strict preparation insists the patch
   directory matches the lock and applies the old patch to the fresh tree), or
   obtain a clean upstream tree in a fresh temporary directory with a direct
   `git clone`/checkout at the exact lock commit. Make the minimal intended edit
   there and emit a unified diff with relative paths. For example, set
   `clean` to the edited temporary checkout and run
   `git -C "$clean" diff --no-ext-diff --no-renames > patches/<name>/NNNN-purpose.patch`
   from the crawlerbot root. Keep the old diff outside the repository until
   review is complete. Use separate clean directories for each revision.
4. Do not edit line numbers/hunks mechanically. Update the `patches` array in
   `sources/<name>.lock` with each new filename and SHA-256 digest, then verify
   by running the strict preparation script and full-integrity verification, for
   example:

   ```bash
   bash scripts/ci/prepare-simplex-source.sh simplex-chat \
     https://github.com/simplex-chat/simplex-chat.git <chat-commit> \
     <temp-target> --patches patches/simplex-chat --metadata <temp-json>

   python3 scripts/ci/verify-sources.py sources/simplex-chat.lock \
     <fetched-cabal.project> <mq-commit> \
     --mq-lock sources/simplexmq.lock \
     --chat-cabal <fetched-simplex-chat.cabal> \
     --mq-project <fetched-mq-cabal.project> \
     --mq-cabal <fetched-simplexmq.cabal>
   ```

Preparation checks the requested SHA and both Cabal files against the lock
before initializing submodules. Use the corresponding candidate manifests in
a separate staging checkout to check another revision. Keep both target and
metadata outside the repository, with metadata outside the target. Compare
the JSON from two preparations byte for byte. Hidden entries, symbolic links,
empty changes and renames of protected files fail preparation. Complete the
same checks for `simplexmq` and run the CI
validation matrix before publishing lock updates. Pin-only `verify-sources.py`
takes just the three positional arguments. The scheduled/manual update workflow
does automatically apply any existing lock-declared patches strictly during
source preparation and fails closed if they no longer apply; it never
auto-regenerates patches or changes their functional meaning.

**Current patch-build wiring limitation:** `scripts/ci/build-simplex-source.sh`
builds `smp-server` from the prepared patched `simplexmq` tree;
`Dockerfile.simplex-cli` only prepares/verifies `simplexmq` metadata and builds
`simplex-chat`, whose Cabal build resolves its own upstream
`source-repository-package` pin and does not consume the prepared `simplexmq`
tree. Do not introduce `simplexmq` patches expecting them to affect the SimpleX
CLI client image until that build wiring is fixed.

`scripts/ci/simplex_sources.py` provides shared manifest validation
(`validate`; syntax/dependency/patch-list checks only, it does not inspect
patch files or upstream digests), candidate resolution (`resolve`) and
candidate application (`apply`) plus `pin` and `verify-candidate` helpers.
Lock-pair replacement is restore-on-exception rather than fully crash-atomic,
and concurrent local updates are not serialized.
`scripts/ci/prepare-simplex-source.sh` fetches an exact commit into a fresh
`mktemp`-style tree, initializes pinned submodules recursively, rejects dirty
trees and `.rej`/`.orig` artifacts, applies any future patch series strictly,
verifies actual HEADs and emits deterministic JSON metadata (Git `tree` object
hash, `index_sha256`, per-patch SHA-256/`patch_series_sha256`, and submodule
commit/path list) before installing the tree and metadata. The tree and
metadata installation handles normal failures with rollback but is not fully
crash-atomic.
`scripts/ci/verify-sources.py` verifies the simplexmq pin, manifest agreement
and SHA-256 digests of the fetched `cabal.project`/`.cabal` files.
`scripts/ci/build-simplex-source.sh` validates locks before provisioning the
toolchain, prepares both clean trees, verifies integrity, builds into a fresh
staging directory, emits `SHA256SUMS` and installs outputs plus actual commit
markers. It prefers already active exact GHC 9.14.2/Cabal 3.16.1.0 binaries and
otherwise provisions those versions using GHCup. Active GHC/Cabal binaries are
checked by exact numeric version; an existing `ghcup` binary found in the
prefix/PATH is trusted without version or checksum verification, and only a
freshly downloaded GHCup binary is checksum-verified. Builders should verify
toolchain provenance or use CI/Docker. It also builds `simplexmq`'s `smp-server`
with `+server_postgres` to verify upstream support; crawlerbot does not deploy
SMP/XFTP servers.

## Docker build

`Dockerfile.simplex-cli` is a multi-stage Ubuntu 26.04 build:

1. Install pinned GHCup 0.2.6.2 (downloaded binary SHA-256 verified per
   architecture; version/metadata-URL build-arg overrides are rejected), GHC
   9.14.2 and Cabal 3.16.1.0 from the pinned GHCup metadata commit
   `a87e777ade5764a1edffa5626b1a60b9ea63edef` (the metadata commit URL is
   pinned; its file is not separately checksum-verified).
2. Copy lock manifests, `patches/` and the shared preparation/verification
   scripts; prepare both clean source trees at the exact commits, verify the
   simplexmq pin and SHA-256 fingerprints, assert actual HEADs and record the
   resolved commits as image metadata. The default build compiles upstream
   SQLite/SQLCipher (`--constraint 'direct-sqlcipher +openssl'
   exe:simplex-chat`); optional PostgreSQL builds use build arg
   `SIMPLEX_CLIENT_BACKEND=postgres` (`+client_postgres` constraints).
3. The runtime image contains only the selected binary, licenses,
   version/commit/backend/source metadata and runtime libraries
   (`libpq5`, `libgmp`, `libssl`, and so on); no compiler, Cabal, GHC or
   upstream sources are shipped.
4. The entrypoint defaults to SQLite/SQLCipher files; optional PostgreSQL uses
   the DSN/password file and `--create-schema`. Tor-only networking and
   fail-closed checks remain enforced.

## CI build and update workflows

`.github/workflows/ci.yml` is manual (`workflow_dispatch`) and reusable
(`workflow_call`). The reusable workflow accepts a candidate manifests artifact
name; each job downloads that exact artifact after checkout so `quality`,
`unit-tests`, `postgres-integration`, both `build-simplex` matrix legs,
`simplex-integration`, `simplex-integration-postgres` and `containers` validate
the same candidate pair. `build-simplex` installs GHC 9.14.2/Cabal 3.16.1.0
from the pinned metadata commit, runs `scripts/ci/build-simplex-source.sh`,
verifies `SHA256SUMS`, commit markers and compiled backend (it prints the
version rather than asserting it equals the lock version), and uploads
short-lived artifacts with `if-no-files-found: error`. Cache keys include
runner OS and architecture, backend, toolchain, lock files, patches, the CI
workflow, CLI Dockerfile and build scripts. CI restores the cache before
toolchain installation. `simplex-integration` and `simplex-integration-postgres` verify
`SHA256SUMS` and run isolated smoke tests against dummy loopback SMP, XFTP
and SOCKS endpoints. Each PostgreSQL job uses a separate ephemeral runner,
a non-superuser database owner and a generated password.

`.github/workflows/update-simplex.yml` runs weekly on `schedule` and on
`workflow_dispatch` (optional full 40-hex commit inputs). Its `resolve` job
records the MQ branch head independently and resolves Chat once unless an
explicit commit was supplied. Chat's `cabal.project` selects MQ. A conflicting
explicit MQ commit or a changed fingerprint at an unchanged commit stops
resolution. The workflow retains resolution and source metadata and candidate
locks for 14 days. Each validation job checks the exact commits and SHA-256
of the downloaded manifests.
`prepare-sources` validates strict clean preparation and integrity metadata;
`validate` calls the reusable `ci` workflow with the same artifact; only the
separate `publish` job has job-scoped `contents: write` and writes both lock
files only when running on `refs/heads/main`, resolution `changed == true`,
all validation jobs succeeded, base locks are unchanged, and local/remote
`main` still matches the triggered SHA. It commits directly to `main` as the
fixed owner identity and pushes with `GITHUB_TOKEN` without force. Failed
validation preserves the previous validated pair. All job actions are pinned to
full commit SHAs, checkouts disable credential persistence, and all
non-publish jobs in the update/CI matrix are read-only (the separate manual
SARIF workflow grants job-scoped `security-events: write`).

The two source builds, CLI image and publication must match
the SHA-256 of both prepared JSON files concatenated in Chat then MQ order.
This covers the Git tree, index, submodules and patch series. Source builds
run Cabal dry runs before compilation to distinguish solver errors. CI checks
application image imports without networking before building the CLI.
Maintainers dispatch the manual workflows.

## Updating snapshots

Use `./update-simplex.sh --show/--check/--update/--build` locally:

- `--show` prints pinned commits, versions, branches, dates and SHA-256
  fingerprints.
- `--check` queries the official branches recorded in the manifests and
  reports compatibility; it does not modify the project.
- `--update` delegates to the shared `simplex_sources.py` resolver/applier,
  refuses incompatible pairs, is a no-op when commits/branches/versions/
  integrity are unchanged, writes backups to `sources/backups/` and applies
  both locks with SHA-256 fields and restore-on-exception rollback. It validates
  manifest structure and pin compatibility only; it does not run full source
  verification, build or the CI matrix. Do not deploy an updated pair as
  validated without a CI run. Concurrent local updates are not serialized, and
  a crash between the two file replacements can leave mismatched locks; restore
  both backups and validate.
- `--build` builds the CLI images from current pinned locks, stops both bots,
  force-recreates only the CLI containers (`--no-deps`), waits for ports, then
  restarts the bots while preserving SQLite/PostgreSQL/identity data. A build
  failure leaves bots running; if CLI recreation fails after the bots are
  stopped, the script exits and can leave the bots stopped until they are
  restarted manually. The command uses the ambient environment;
  for optional PostgreSQL deployments export `SIMPLEX_CLIENT_BACKEND=postgres`
  and the PostgreSQL profile/backend variables before rebuilding or the image
  backend marker can fail closed at startup. Rollback restores manifests from
  `sources/backups/` or Git history and rebuilds the CLI containers without
  regenerating identities.

Do not manually update locks with candidate revisions that have not passed the
full CI validation matrix, and do not claim a version is latest without
querying upstream. Never substitute prebuilt binaries.

## Limitations

- Source builds and lock resolution require network access to official GitHub,
  raw GitHub metadata, GHCup/Haskell download hosts, Ubuntu apt repositories
  and Hackage/Cabal sources; builds are not offline or bit-for-bit hermetic.
  The build stage executes upstream build code and apt/Cabal package resolution
  is not fully locked.
- Optional PostgreSQL CLI builds use the same Dockerfile build arg and a
  separate compile-time client store; existing SQLite identities are not
  automatically converted (see [Migration](../administration/migration.md)).
- Full runtime SimpleX protocol behavior, permissions and identity persistence
  still require isolated integration validation in the CI matrix; static
  checks and metadata verification cannot replace runtime tests.
- Builds are pinned to the recorded GHC 9.14.2 / Cabal 3.16.1.0 line while the
  locks follow the upstream GHC 9.14 line; do not substitute other toolchain
  versions.
- The local `--update` path can bypass full CI validation, and existing local
  `ghcup`/matching active GHC/Cabal binaries are not provenance-verified.
  Prepared `simplexmq` patches are not wired into the `simplex-chat` Cabal
  build as described above.
