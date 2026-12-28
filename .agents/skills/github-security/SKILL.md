---
name: github-security
description: Maintain GitHub security policy, private vulnerability reporting, advisories, Dependabot, CodeQL default setup, manual SARIF analysis, secret scanning and Actions hardening.
---
# GitHub security integration

## When to use
Editing `.github/SECURITY.md`, issue templates, `.github/dependabot.yml`,
security workflows, dependency/supply-chain settings, secret handling, or
reviewing GitHub-native security features.

## Procedure
1. Keep vulnerability reporting private: `.github/SECURITY.md` and
   `.github/ISSUE_TEMPLATE/config.yml` direct reports to GitHub Private
   Vulnerability Reporting/Security Advisories
   (`/security/advisories/new`). Never ask for sensitive details in public
   issues. Supported versions are the current `main` branch only; do not
   invent emails, release lines, deadlines, guarantees or rewards.
2. Never publish security advisories or request CVE identifiers without
   explicit owner authorization. Keep unfixed vulnerability details out of
   public issues, comments, commits, CI logs and docs until coordinated
   publication; use draft advisories and temporary private forks for fixes.
3. Check scanning alerts against the analyzed SHA and current main.
   Distinguish GitHub-managed AI Scan from CodeQL and manual SARIF uploads.
   Leave real findings pending a fresh scan. Document individual false
   positives with evidence. Compare both runtime pins for shared packages.
   Configure Dependabot version updates only for present ecosystems (`pip`,
   `github-actions`, `docker`) in `.github/dependabot.yml`; group minor/patch
   updates, keep majors separate, use root directories, avoid unjustified
   `ignore` rules and keep dependencies pinned. Dependabot alerts, security
   updates, dependency graph/SBOM, secret scanning, push protection and private
   vulnerability reporting are remote repository settings: verify them
   read-only with `gh api` when authorized to inspect, and never change remote
   settings without explicit owner authorization. Current verified hardening
   includes required SHA pinning for action references
   (`sha_pinning_required: true`), the active `protect-main` ruleset blocking
   default-branch deletion/force pushes, and enabled alerts/updates/secret
   scanning/push protection/private reporting. Secret scanning non-provider
   patterns and validity checks remain disabled on the current personal public
   repository; re-check plan availability before claiming they are enabled.
4. Use GitHub CodeQL default setup already configured remotely for Python,
   JavaScript/TypeScript and GitHub Actions. Do not add
   `.github/workflows/codeql.yml` or an advanced CodeQL config while default
   setup is active. Supplemental linters for unsupported languages
   (ShellCheck, Hadolint) belong in the manual-only
   `security-analysis.yml` workflow with distinct SARIF categories; do not
   present linters as CodeQL equivalents.
5. Keep dependency review manual-only: `dependency-review.yml` uses
   `workflow_dispatch` with explicit `base-ref`/`head-ref` inputs, no
   automatic PR/schedule triggers, no license policy and least privilege.
   Workflow trigger/permission policy is detailed in
   [diagnose-ci](../diagnose-ci/SKILL.md): manual-only except
   `update-simplex.yml` (weekly `schedule` + `workflow_dispatch`, only its
   `publish` job gets job-scoped `contents: write` after validation) and
   `ci.yml` (`workflow_call`). Never add `push`, `pull_request`,
   `pull_request_target` or `workflow_run`. Pin external actions to full commit
   SHAs with version comments (peeled commit for annotated tags), disable
   checkout credential persistence, keep top-level permissions read-only, and
   grant `security-events: write` only on manual SARIF-upload jobs.
6. Prefer native GitHub SBOM/dependency graph over synthetic manifests. Do not
   add artifact attestations, publish releases/images or introduce
   OIDC/Scorecard machinery without a real published artifact requirement and
   explicit owner authorization. Document compatibility limits (for example
   transitive Python dependencies are audited by manual `pip-audit`, not the
   direct-pin SBOM; the `podman-compose.yml` image digest is reviewed
   manually).
7. Keep secrets compatible with secret scanning/push protection: no real
   credentials or key material; `secrets/` (0600), `.env*`, `*.pem` and
   `*.key` remain ignored; use ephemeral synthetic CI credentials only. Do not
   rewrite history or dismiss/delete alerts; report exposed credential
   locations without reproducing values and recommend revocation.

## Relevant files and canonical docs
`.github/SECURITY.md`, `.github/ISSUE_TEMPLATE/config.yml`,
`.github/dependabot.yml`, `.github/workflows/dependency-review.yml`,
`.github/workflows/security-analysis.yml`, `.github/workflows/ci.yml`,
`.github/workflows/update-simplex.yml`,
`scripts/ci/check-github-security.py`, `.gitignore`, `.dockerignore`,
`CONTRIBUTING.md`.

Read [repository security](../../../docs/development/repository-security.md),
[security overview](../../../docs/security/README.md) and
[.github/SECURITY.md](../../../.github/SECURITY.md).

## Mandatory requirements and common errors
No automatic/pull-request workflow triggers beyond the reviewed
`update-simplex.yml` weekly schedule; no `pull_request_target`, `write-all`,
unpinned actions, credentials persisted by checkout, write tokens on validation
jobs, secrets in workflow logs/args or remote repository configuration changes
without explicit owner authorization. Never publish unfixed vulnerability
details, unapproved advisories/CVEs or a license policy the project did not
adopt, and never add duplicate advanced CodeQL setup alongside default setup.

## Checks and acceptance
Static checks per [validation](../../guidelines/validation.md): YAML parses
for every `.github` YAML file,
`python3 scripts/ci/check-github-security.py` passes,
`actionlint .github/workflows/*.yml` when available,
`perl scripts/validate-agent-knowledge.pl --scope worktree`, and review that
policy links, issue template, Dependabot ecosystems, ignore patterns and pinned
action SHAs/comments remain consistent. Remote features remain pending
validation until observed in GitHub.

## Limitations
Local static checks cannot verify remote GitHub settings, action runtime
behavior or actual advisory/dependency-review execution. Do not dispatch
workflows or modify remote settings without explicit owner authorization. See
[repository security](../../../docs/development/repository-security.md) and
[security overview](../../../docs/security/README.md).

## Maintenance & Continuous Learning
When repository security settings, workflow triggers, pinned actions,
Dependabot ecosystems, policy links or validation commands change, update this
skill, [diagnose-ci](../diagnose-ci/SKILL.md),
[repository-security.md](../../../docs/development/repository-security.md),
[security overview](../../../docs/security/README.md),
[.github/SECURITY.md](../../../.github/SECURITY.md), `CONTRIBUTING.md` and
[AGENTS.md](../../../AGENTS.md). Re-read affected siblings before editing; do
not duplicate trigger policy owned by `diagnose-ci`. Run `perl
scripts/validate-agent-knowledge.pl --scope worktree`, follow
[knowledge maintenance](../../guidelines/knowledge-maintenance.md), and report
the **Agent & Skills Synchronization** summary.
