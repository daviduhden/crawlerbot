# Repository security configuration

This is a maintainer-facing reference for crawlerbot's GitHub repository
security configuration. For vulnerability reporting and coordinated
disclosure, see [.github/SECURITY.md](../../.github/SECURITY.md). For the
project threat model, guarantees and residual risks, see the
[security overview](../security/README.md). For operational security procedures
see [Operations](../administration/operations.md).

## Reporting and advisory procedure

Private vulnerability reporting and GitHub Security Advisories are enabled for
this public repository. Reports must use GitHub Private Vulnerability Reporting
at <https://github.com/daviduhden/crawlerbot/security/advisories/new>; the
issue-template configuration exposes that private contact link and does not
request public disclosure.

Maintainers triage reports privately in a draft advisory, prepare and validate
fixes before publication, publish advisories only with explicit repository-owner
authorization, and request a CVE through GitHub only when justified and
authorized. Do not move vulnerability details into public issues, discussions,
pull requests, logs, documentation or commits. Full reporter instructions and
the maintainer procedure are in [.github/SECURITY.md](../../.github/SECURITY.md).

## Verified repository security settings

The following settings are maintained in the repository's GitHub settings and
were observed through the GitHub API during a repository security audit.
Re-verify them with the read-only commands below rather than assuming this
snapshot is current, and change remote settings only with explicit
repository-owner authorization. Note that `scripts/ci/check-github-security.py`
validates local workflow/YAML/policy/ignore files only; it cannot verify these
remote settings.

- Dependabot alerts, Dependabot security updates, the dependency graph/SBOM,
  secret scanning, push protection and private vulnerability reporting are
  enabled.
- GitHub Actions requires full-length commit SHA action pins
  (`sha_pinning_required: true`).
- The active `protect-main` ruleset blocks default-branch deletion and
  non-fast-forward (force) pushes while allowing normal owner fast-forward
  pushes.
- GitHub CodeQL default setup is configured for GitHub Actions,
  JavaScript/TypeScript and Python (weekly schedule plus repository events). Do
  not add an advanced CodeQL workflow alongside active default setup; change
  default setup in repository settings if the language coverage needs to
  change.
- Default `GITHUB_TOKEN` permissions are read-only, and workflow approvals for
  pull request reviews are disabled.

Documented limitation: secret scanning non-provider patterns and validity checks
remain disabled. The repository update API left them disabled for this personal
public repository, and validity checks require an organization-owned repository
with GitHub Secret Protection. Re-check these settings under repository
**Settings > Advanced Security** and enable them only if the repository's plan
supports them.

## Workflow trigger and permission policy

Workflows are deliberately manual and least-privilege. There are two narrow,
reviewed exceptions to manual-only execution:

- `.github/workflows/update-simplex.yml` has weekly `schedule` and
  `workflow_dispatch` triggers. Its read-only jobs resolve, prepare and
  validate one candidate SimpleX snapshot pair; only its separate `publish`
  job receives job-scoped `contents: write` and runs after all validation jobs
  succeed.
- `.github/workflows/ci.yml` exposes `workflow_call` in addition to
  `workflow_dispatch` so the update workflow can run the full reusable
  validation matrix against that candidate pair.

All other workflows remain `workflow_dispatch` only; no `push`,
`pull_request`, `pull_request_target` or additional automatic triggers are
used. Top-level workflow permissions are read-only (`contents: read`).
`security-events: write` is granted only to the manual SARIF-upload jobs, and
timeouts/concurrency are declared. External actions are pinned to full commit
SHAs with version comments, and every `actions/checkout` step disables
credential persistence (`persist-credentials: false`).

## Dependabot and dependency review

`.github/dependabot.yml` configures version updates for `pip`,
`github-actions` and `docker` in the repository root. Minor/patch updates are
grouped, major updates stay separate for manual review, and no license policy is
imposed. Python dependencies are pinned directly without a lockfile, so the
GitHub dependency graph/SBOM covers direct Python pins and workflow actions,
while the manual CI `pip-audit` step resolves and audits the Python dependency
tree including transitive dependencies.

SimpleX source commits are custom immutable pins with SHA-256 build-file
fingerprints managed by `update-simplex.sh` and the `update-simplex.yml`
workflow. The PostgreSQL image digest in `podman-compose.yml` is not matched by
Dependabot's Docker Compose detector and is reviewed manually.

## Manual security workflows

- `.github/workflows/dependency-review.yml` compares two supplied refs with the
  GitHub Dependency Review action (`fail-on-severity: moderate`, runtime,
  development and unknown scopes, no license policy, no OpenSSF Scorecard
  display). It is a manual review aid, not a required branch protection check.
  Dispatch with:

  ```bash
  gh workflow run dependency-review.yml --ref main -f base-ref=<ref> -f head-ref=<ref>
  ```

- `.github/workflows/security-analysis.yml` uploads ShellCheck and Hadolint
  SARIF results to code scanning with distinct categories (`shellcheck`,
  `hadolint-<dockerfile-slug>`). `security-events: write` is granted only to
  those SARIF upload jobs. Dispatch with:

  ```bash
  gh workflow run security-analysis.yml --ref main
  ```

Neither workflow blocks development or has automatic triggers; dispatch them
only with repository-owner authorization.

## Static GitHub security checks

`scripts/ci/check-github-security.py` statically validates workflow triggers,
least-privilege permissions, SHA-pinned actions with version comments, checkout
credential persistence, Dependabot coverage, security policy/issue template
links, and secret ignore patterns. Run it after editing GitHub configuration:

```bash
python3 scripts/ci/check-github-security.py
```

## Provenance, attestations and Scorecard

Build provenance/artifact attestations and SBOM attestations are not configured
because the workflows do not publish releases, packages or container images;
CI artifacts are short-lived internal handoffs. If publishing is added later,
use `actions/attest` with scoped `id-token: write` and `attestations: write`
plus an SBOM/checksum workflow, subject to owner authorization. OIDC cloud
deployment is not used by this project.

OpenSSF Scorecard is not added because its typical automatic triggers conflict
with the repository's reviewed manual workflow-trigger policy and it would add
an external service/workflow dependency. The purpose-built checks in
`scripts/ci/check-github-security.py` enforce the local policy.

## Read-only verification commands

Use these commands to inspect remote security settings without modifying them:

```bash
gh api repos/daviduhden/crawlerbot --jq '.security_and_analysis'
gh api repos/daviduhden/crawlerbot/private-vulnerability-reporting
gh api repos/daviduhden/crawlerbot/vulnerability-alerts
gh api repos/daviduhden/crawlerbot/automated-security-fixes
gh api repos/daviduhden/crawlerbot/code-scanning/default-setup
gh api repos/daviduhden/crawlerbot/actions/permissions --jq '{enabled, allowed_actions, sha_pinning_required}'
gh api repos/daviduhden/crawlerbot/actions/permissions/workflow
gh api repos/daviduhden/crawlerbot/dependency-graph/sbom
gh api repos/daviduhden/crawlerbot/rulesets --jq '.[] | {id, name, enforcement}'
gh api repos/daviduhden/crawlerbot/rulesets/<ruleset-id>
```

Use the ruleset ID returned above to inspect its rules and bypass actors.
Verify PVR, Dependabot, dependency graph/SBOM, secret scanning/push protection,
SHA-pinning, CodeQL default setup and workflow approval settings in the same
read-only way before changing or relying on them.
