---
name: simplex-upstream
description: Manage pinned SimpleX Chat/SimpleXMQ source snapshots, compatibility checks and source builds with SQLite/SQLCipher default and optional PostgreSQL support.
---
# SimpleX upstream snapshots and source builds

## When to use
When updating `sources/simplex-chat.lock` / `sources/simplexmq.lock`, changing
`Dockerfile.simplex-cli`, or investigating upstream CLI/WebSocket/schema changes.

## Procedure
1. Inspect both lock manifests and `simplex-chat`'s pinned `cabal.project`.
2. Clone official upstream into a fresh `mktemp -d`; never modify an operator
   deployment or compile local images unless explicitly authorized.
3. Compare the simplexmq `source-repository-package` tag with the requested
   simplexmq commit. Reject incompatible pairs.
4. Record full commit SHAs, version, snapshot date and dependencies; update with
   `./update-simplex.sh --update` (it refuses incompatible combinations).
5. Verify the default SQLite/SQLCipher client build (`SIMPLEX_CLIENT_BACKEND=sqlite`,
   `direct-sqlcipher +openssl`), optional `+client_postgres` builds, and
   `+server_postgres` smp-server compilation in CI
   (`scripts/ci/build-simplex-source.sh`).

## Relevant files
`sources/*.lock`, `Dockerfile.simplex-cli`, `entrypoint-cli.sh`,
`update-simplex.sh`, `scripts/ci/verify-sources.py`, `.github/workflows/ci.yml`.

## Mandatory requirements and common errors
- Only immutable commits; never download prebuilt release binaries.
- Do not blindly pair latest master snapshots when simplex-chat pins another
  simplexmq commit.
- Never alter SimpleX internal schemas or convert identity DBs without an
  official upstream migration.
- Do not log private addresses/links or secrets.

## Checks and acceptance
`scripts/ci/verify-sources.py`, ShellCheck, Dockerfile Hadolint, CI build job
reports versions and commit checks. Acceptance: compatible manifests, source
build success, identity preserved across CLI restart.

## Limitations
SQLite/SQLCipher and PostgreSQL support are upstream compile-time-flag dependent;
runtime protocol/CLI behavior requires CI/integration validation, not static
inspection. See
`docs/BUILDING.md` and `docs/ARCHITECTURE.md`.
