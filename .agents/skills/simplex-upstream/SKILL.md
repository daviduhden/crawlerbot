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
4. Record full commit SHAs, branch, version, snapshot date and dependencies;
   update with `./update-simplex.sh --update` (it refuses incompatible
   combinations and follows branches recorded in the lock manifests). If
   upstream `simplexmq` master has moved ahead but latest simplex-chat's
   `cabal.project` still pins the previous simplexmq commit, run `--check`,
   then pass the pinned simplexmq SHA via `--mq-commit` together with the
   latest simplex-chat SHA; never advance simplexmq independently. Keep
   GHC/Cabal aligned with the pinned simplexmq requirements (current pinned
   commit 2e8255ea requires GHC 9.14.2 and Cabal 3.16.1.0, including the pinned
   GHCUP metadata commit in `Dockerfile.simplex-cli` and CI, and uses the
   `cbits/libntruprime` submodule fetched by recursive submodule init). Prefer an active
   exact version; if missing, use the GHCup-managed exact versions via
   `scripts/ci/build-simplex-source.sh` rather than system/Homebrew versions.
   When an upstream staging branch merges into `master` (such as the
   simplex-chat GHC 9.14.2 branch merged by commit `676efa9`), change the
   recorded branch field to `master` and re-run compatibility verification.
5. Verify the default SQLite/SQLCipher client build (`SIMPLEX_CLIENT_BACKEND=sqlite`,
   `direct-sqlcipher +openssl`), optional `+client_postgres` builds, and
   `+server_postgres` smp-server compilation in CI
   (`scripts/ci/build-simplex-source.sh`; manual workflow matrix builds and
   smoke-tests both sqlite and postgres clients).
6. Before changing any CLI command, inspect the pinned Haskell/TypeScript API
   sources in a temporary checkout and confirm exact syntax, arguments and
   structured response fields. Known pinned syntax includes `/_delete item
   <chatRef> <itemIds> internal`, `/_join #<gid>`, `/_create user <NewUser
   JSON>`, `/_send <ref> json <ComposedMessage[]>`, and `/_show_address`,
   `/_address`, `/_delete_address`, `/_get link`, `/_create link`,
   `/_delete link`. Avoid parsing human-facing text; tolerate unknown events.
   Pinned simplex-chat (since `676efa9`) also suppresses errors for events of
   a cancelled file receipt (`SERcvFileNotFoundXFTP`), so keep
   `rcvFileComplete` handling tolerant of a missing/cancelled local file.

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
`scripts/ci/verify-sources.py`, `scripts/ci/build-simplex-source.sh` toolchain
version guard, ShellCheck, Dockerfile Hadolint, CI build job reports versions
and commit checks. Acceptance: compatible manifests, source build success with
GHC 9.14.2/Cabal 3.16.1.0, identity preserved across CLI restart.

## Limitations
SQLite/SQLCipher and PostgreSQL support are upstream compile-time-flag dependent;
runtime protocol/CLI behavior requires CI/integration validation, not static
inspection. See
`docs/BUILDING.md` and `docs/ARCHITECTURE.md`.

## Maintenance & Continuous Learning

Before completing a change in this scope, re-read this skill, the root
`AGENTS.md` and any affected sibling skills. When source locks, upstream build requirements, GHC/Cabal toolchain pins or CLI command syntax change, update this skill and `docs/BUILDING.md`; verify lock-pair compatibility before building. Remove stale guidance and
avoid duplicating rules owned by another skill. Report the reviewed and updated
instruction files in the final **Agent & Skills Synchronization** summary.

Run `perl scripts/validate-agent-knowledge.pl --scope worktree` for local
changes or `--scope range --base <base-ref> --head HEAD` for committed ranges.
The structural validator and its contract tests are shared across repositories;
semantic relevance still requires review. See
`docs/agent-knowledge-validation.md`.
