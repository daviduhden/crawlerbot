---
name: regenerate-patches
description: Audit, regenerate or remove minimal upstream SimpleX patches and keep lock patch arrays and digests synchronized.
---
# Regenerate SimpleX upstream patches

## When to use
Adding, updating, removing or auditing patches under `patches/simplex-chat/`
or `patches/simplexmq/`, checking patch applicability against pinned or
candidate commits, or synchronizing `patches` arrays in `sources/*.lock`.

## Procedure
1. Start from no patches: none are currently required. Prefer, in order,
   official upstream API/CLI behavior, crawlerbot changes, official build or
   configuration options, crawlerbot adapters, and only then a minimal
   upstream patch. Read `patches/*/README.md` for the current rationale and
   removal conditions.
2. Reject patches to protocols, cryptography, permission/authorization checks
   or access controls. Keep each patch a narrowly scoped unified diff named
   `NNNN-short-description.patch`; do not touch fingerprinted build files
   (`cabal.project`/`*.cabal`) that the strict preparation flow protects.
3. Generate or regenerate against a fresh `mktemp -d` checkout of the exact
   pinned upstream commit (and, when claiming candidate compatibility, the
   candidate commit) using `git diff --no-ext-diff` so paths and context are
   deterministic. Never patch an operator deployment, and remove temporary
   checkouts afterward.
4. Test strict application on a clean tree: `git apply --check` then `git
   apply --index` (no fuzz, no reverse or partial application, no `|| true`),
   rejecting `.rej`/`.orig` and untracked residue. Preparation requires the
   matching lock revision and both Cabal fingerprints. Use isolated candidate
   manifests for candidate checks. Reject hidden files, symlinks, no-op
   patches and renames of protected files. Preserve the previous target
   on failure and compare repeat-preparation metadata in CI.
5. Synchronize the authoritative `patches` array (`file` + `sha256`) in
   `sources/simplex-chat.lock` or `sources/simplexmq.lock` with
   `patches/<name>/` exactly: every `*.patch` has one matching entry with its
   actual SHA-256, and no stale or extra entry remains. Keep README files
   limited to rationale, affected files, internal dependencies, removal
   condition and risks; do not add unexpected files to the patch directory.
6. Verify full integrity against fetched metadata using all four flags
   (`--mq-lock`, `--chat-cabal`, `--mq-project`, `--mq-cabal`) with
   `scripts/ci/verify-sources.py`, validate the lock with
   `scripts/ci/simplex_sources.py validate`, and run strict source preparation
   against the patch directories; `validate` alone checks lock syntax/patch
   list and does not inspect patch files or upstream digests. Preparation
   metadata records each applied patch SHA-256. Existing lock-declared patches
   are automatically applied during scheduled/manual update preparation and
   fail closed if stale; never add automatic patch regeneration.

## Relevant files and canonical docs
`patches/simplex-chat/README.md`, `patches/simplexmq/README.md`,
`patches/*/*.patch`, `sources/simplex-chat.lock`, `sources/simplexmq.lock`,
`scripts/ci/prepare-simplex-source.sh`, `scripts/ci/verify-sources.py`,
`scripts/ci/simplex_sources.py`, `tests/test_source_manifests.py`,
`tests/test_simplex_sources.py`.

Read [building SimpleX](../../../docs/development/building-simplex.md) and the
[update-simplex skill](../update-simplex/SKILL.md) for snapshot, toolchain and
build context.

## Mandatory requirements and common errors
Never patch SimpleX protocols, cryptography or authorization/access checks.
Avoid fuzzy application, hand-edited hashes, stale patch files or lock entries,
binary diffs, and automatic regeneration during scheduled updates. Do not
download or patch upstream trees outside `mktemp -d`, and do not run builds or
tests locally; keep warnings and errors visible instead of suppressing them.

## Checks and acceptance
Static checks per [validation](../../guidelines/validation.md):
`python3 scripts/ci/simplex_sources.py validate`,
`python3 scripts/ci/verify-sources.py` with the three positional arguments or
all four integrity flags against fetched metadata,
`python3 scripts/ci/check-github-security.py` when workflow/config files change,
and ShellCheck for preparation scripts. Report the manual CI jobs that must
prove clean application and source builds (`quality`, `build-simplex`,
`simplex-integration`, `simplex-integration-postgres`). Acceptance: every
patch applies cleanly to pinned and candidate revisions in CI, lock hashes
match byte-for-byte, and the full-integrity check passes.

## Limitations
Actual `git apply` traversal and source builds require fetched upstream trees
and CI; static inspection cannot prove a patch compiles or preserves upstream
runtime behavior. Upstream changes may make a patch obsolete, which requires
explicit removal rather than silent carry-forward. Current build wiring builds
`smp-server` from a prepared patched simplexmq tree but does not feed that tree
to the simplex-chat Cabal client build; do not expect simplexmq patches to
affect the client image until that limitation is fixed.

## Maintenance & Continuous Learning
When a patch is added, changed or removed, update this skill,
[update-simplex](../update-simplex/SKILL.md) if preparation or lock behavior
changes, and [building-simplex.md](../../../docs/development/building-simplex.md).
Re-read root [AGENTS.md](../../../AGENTS.md), the patch READMEs and sibling
skills; keep only reusable, current guidance. Run `perl
scripts/validate-agent-knowledge.pl --scope worktree`, follow
[knowledge maintenance](../../guidelines/knowledge-maintenance.md), and report
the **Agent & Skills Synchronization** result.
