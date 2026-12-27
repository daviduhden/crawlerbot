# Git and change control

- Do not make commits, pushes, releases or publications unless the repository
  owner explicitly authorizes them. If authorized, use the owner's configured
  Git identity and never add an agent as author or co-author.
- Never force-push or weaken branch protections, SHA pinning, secret scanning
  or other remote repository settings without explicit owner authorization.
- Respect pre-existing local changes; do not rewrite unrelated work. Keep
  diffs small, focused and reviewable, and preserve the MIT license and
  existing attributions.
- Do not run destructive migrations or container tests against operator data.
  Use synthetic fixtures only and leave dynamic validation to CI. See
  [validation.md](validation.md).
- Keep temporary upstream checkouts in `mktemp -d` directories and remove them
  when finished.
- Workflow policy: manual-only `workflow_dispatch` is the default. The only
  reviewed exceptions are the weekly `schedule` plus `workflow_dispatch` on
  `.github/workflows/update-simplex.yml` and `workflow_call` on
  `.github/workflows/ci.yml` for its reusable validation matrix. Never add
  `push`, `pull_request`, `pull_request_target`, `workflow_run` or other
  automatic triggers. Keep top-level permissions read-only, pin external
  actions to full commit SHAs with version comments, and disable checkout
  credential persistence. Do not make remote GitHub security changes without
  owner authorization, and do not add releases, images, attestations or
  Scorecard/OIDC machinery without a real published artifact requirement and
  explicit authorization. See
  [repository security](../../docs/development/repository-security.md).
- Update documentation, scripts and agent knowledge whenever behavior,
  procedures, paths or validation commands change. Keep human docs synchronized
  with [CONTRIBUTING.md](../../CONTRIBUTING.md) and
  [.github/SECURITY.md](../../.github/SECURITY.md).
- Before finishing, review the complete diff (including a whitespace-ignoring
  diff to separate formatting from behavior), run `git diff --check`, verify no
  secrets, debug placeholders, telemetry or generated/runtime artifacts remain,
  and run `python3 scripts/ci/check-github-security.py` for GitHub config
  changes.
