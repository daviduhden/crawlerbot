# Building SimpleX from pinned sources

## Source manifests

`sources/simplex-chat.lock` and `sources/simplexmq.lock` record official URL,
branch, full 40-hex commit, version, snapshot date and dependency pin. Current
pinned snapshots:
- simplex-chat `0777fb0d08f1d1f941e0627ecf264905dea097fa` (v7.2.0.0,
  branch `master`, 2026-12-16) — current upstream master head (docs: user
  guide describes the database backup `#8591`, after the UI read-more change
  and the GHC 9.14.2 core merge `676efa9`); its `cabal.project` continues to
  pin simplexmq commit
  `ab2e289de9d02ca229c26c05df2660c3075819e6`. The GHC 9.14.2 line also fixes
  cancelled XFTP file-receipt event handling (`processAgentMsgRcvFile` ignores
  a missing cancelled file) without changing crawlerbot's CLI command syntax.
- simplexmq `ab2e289de9d02ca229c26c05df2660c3075819e6` (v7.2.0.0, master,
  2026-12-15) — compatible pin required by simplex-chat's `cabal.project`,
  commit "core: build with GHC 9.14.2 only (#2116)". Upstream simplexmq
  `master` may be newer, but crawlerbot must not pair a different commit
  unless simplex-chat pins it.
  It requires GHC 9.14.2 and Cabal 3.16.1.0 (base 4.22, bytestring 0.12,
  containers 0.8, filepath 1.5, template-haskell 2.24, text 2.1, time 1.15),
  uses `index-state: 2026-11-28`, and pins updated dependency forks in
  `cabal.project` (aeson `ffd6c0d8`, hs-socks `d57ec130`, wai `5642f69c`,
  cborg/serialise `60b6b2fe`, and postgresql-simple `b82b7742` with the base
  4.22 bounds needed for GHC 9.14). The update brings upstream TLS 2.6,
  crypton/x509 dependency updates and TCP_NODELAY changes; SimpleX CLI command
  syntax remains compatible with the crawlerbot command builders.

`scripts/ci/verify-sources.py` verifies the `source-repository-package` tag
matches the manifest before building; incompatible pairs are rejected.
`scripts/ci/build-simplex-source.sh` prefers already active GHC 9.14.2 and
Cabal 3.16.1.0; if either exact version is missing, it uses/provisions the exact
GHCup-managed versions (verifying the pinned GHCup binary when downloaded and
using the pinned metadata commit) instead of accepting another system or
Homebrew version.

## Docker build

`Dockerfile.simplex-cli` is multi-stage Ubuntu 24.04:
1. Install pinned GHCUP 0.2.6.2 (SHA-256 verified), GHC 9.14.2 and Cabal
   3.16.1.0 from the pinned GHCUP metadata commit
   `a87e777ade5764a1edffa5626b1a60b9ea63edef` (which contains those downloads).
2. Fetch both commits with `git fetch --depth 1 <sha>` (no floating refs),
   initialize the pinned submodules (`git submodule update --init --recursive
   --depth 1`), and verify the simplexmq pin. Default build compiles upstream SQLite/SQLCipher
   (`--constraint 'direct-sqlcipher +openssl' exe:simplex-chat`); optional
   PostgreSQL builds use build arg `SIMPLEX_CLIENT_BACKEND=postgres`
   (`+client_postgres` constraints).
3. Runtime image contains only the selected binary, licenses,
   version/commit/backend metadata and runtime libs
   (libpq5/libgmp/libssl/etc.); no compiler/cabal/GHC.
4. Entrypoint defaults to SQLite/SQLCipher files; optional PostgreSQL uses the
   DSN/password file and `--create-schema`. Tor-only network and fail-closed
   checks remain enforced.

## CI build

`.github/workflows/ci.yml` is manual-only (`workflow_dispatch` is its sole
trigger). Job `build-simplex` is a matrix over `sqlite` and `postgres`: it
installs GHC 9.14.2/Cabal 3.16.1.0 on `ubuntu-latest` from the pinned GHCUP
metadata commit, runs `scripts/ci/build-simplex-source.sh`,
builds `simplex-chat` with the selected client store and `simplexmq smp-server`
with `+server_postgres`, verifies versions/commit/backend metadata and uploads
short-lived artifacts without publishing releases/images. The Cabal cache key
includes the lock files, toolchain versions and build script. `simplex-integration`
runs an isolated SQLite/SQLCipher smoke test (including SQLCipher key handling
and identity persistence) using a dummy localhost SMP address only;
`simplex-integration-postgres` runs the equivalent restart/identity smoke test
against the runner's preinstalled local PostgreSQL service using ephemeral
test-only credentials for the `+client_postgres` build (avoiding external
container image pulls). The `unit-tests` and `postgres-integration` jobs
exercise the bot with both SQLite and optional PostgreSQL.

## Updating snapshots

Use `./update-simplex.sh --check/--update/--build`: manifests only change on
explicit update after compatibility check; backups stored under
`sources/backups/`; builds use immutable commits. `--check` and default
`--update` follow the official upstream branches recorded in the lock manifests
(both locks track `master`), and `--update` accepts explicit commits/branch
names while refusing incompatible pairs. Never claim a version is latest without querying upstream; never
substitute prebuilt binaries.

Limitations: builds/downloads require network access to official GitHub and
Hackage/Cabal sources; optional PostgreSQL CLI builds use the same Dockerfile
build arg. Manual CI validates SQLite/SQLCipher and PostgreSQL SimpleX client
compilation/smoke tests plus bot tests with SQLite and PostgreSQL, while full
runtime SimpleX protocol behavior still requires future isolated integration
tests in manual CI. Do not run tests locally. See
`AGENTS.md` and `.agents/skills/simplex-upstream/SKILL.md`.
