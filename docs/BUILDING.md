# Building SimpleX from pinned sources

## Source manifests

`sources/simplex-chat.lock` and `sources/simplexmq.lock` record official URL,
branch, full 40-hex commit, version, snapshot date and dependency pin. Current
pinned snapshots:
- simplex-chat `93d90fa1555a1a34fab40f4bd12aacbfe7a3a714` (v7.2.0.0, master,
  2026-12-15) — `cabal.project` pins simplexmq commit
  `81da81c90c2c6889937968bcce7d90b324b7d2f8`.
- simplexmq `81da81c90c2c6889937968bcce7d90b324b7d2f8` (v7.2.0.0, master,
  2026-12-12).

`scripts/ci/verify-sources.py` verifies the `source-repository-package` tag
matches the manifest before building; incompatible pairs are rejected.

## Docker build

`Dockerfile.simplex-cli` is multi-stage Ubuntu 24.04:
1. Install pinned GHCUP (SHA-256 verified), GHC 9.6.3 and Cabal 3.10.2.0.
2. Fetch both commits with `git fetch --depth 1 <sha>` (no floating refs),
   verify simplexmq pin. Default build compiles upstream SQLite/SQLCipher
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
trigger). Job `build-simplex` installs GHC/Cabal on `ubuntu-latest`, runs
`scripts/ci/build-simplex-source.sh`, builds
`simplex-chat` with the default SQLite/SQLCipher store and `simplexmq
smp-server` with `+server_postgres`, verifies versions/commit/backend metadata
and uploads short-lived artifacts without publishing releases/images.
`simplex-integration` runs an isolated SQLite/SQLCipher smoke test (including
SQLCipher key handling and identity persistence) using a dummy localhost SMP
address only. The `unit-tests` and `postgres-integration` jobs exercise the
bot with both SQLite and optional PostgreSQL.

## Updating snapshots

Use `./update-simplex.sh --check/--update/--build`: manifests only change on
explicit update after compatibility check; backups stored under
`sources/backups/`; builds use immutable commits. Never claim a version is
latest without querying upstream; never substitute prebuilt binaries.

Limitations: builds/downloads require network access to official GitHub and
Hackage/Cabal sources; optional PostgreSQL CLI builds use the same Dockerfile
build arg. Manual CI validates default SQLite/SQLCipher compilation and bot
tests with SQLite and PostgreSQL, while full runtime SimpleX protocol behavior
still requires future isolated integration tests in manual CI. Do not run tests
locally. See
`AGENTS.md` and `.agents/skills/simplex-upstream/SKILL.md`.
