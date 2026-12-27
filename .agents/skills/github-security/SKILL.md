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
   Vulnerability Reporting/Security Advisories (`/security/advisories/new`);
   never ask for sensitive details in public issues. Supported versions are the
   current `main` branch only; do not invent emails, release lines, deadlines,
   guarantees, or rewards.
2. Never publish security advisories or request CVE identifiers without
   explicit owner authorization. Keep advisory details out of public issues,
   comments, commits, CI logs, and docs until publication; use draft advisories
   and temporary private forks for fixes.
3. Configure Dependabot version updates only for present ecosystems (`pip`,
   `github-actions`, `docker`) in `.github/dependabot.yml`; group minor/patch
   updates, keep majors separate, use root directories, avoid unjustified
   `ignore` rules, and keep dependencies pinned. Dependabot alerts, security
   updates, dependency graph/SBOM, secret scanning, push protection and private
   vulnerability reporting are repository settings; verify them read-only with
   `gh api` when authorized to inspect, but never change remote settings
   without explicit owner authorization. Current verified hardening includes
   required SHA pinning for action references, the active `protect-main` ruleset
   blocking default-branch deletion/force pushes, and secret scanning/push
   protection/private reporting/Dependabot alerts and security updates. Secret
   scanning non-provider patterns and validity checks remain disabled on the
   current personal public repository; re-check plan availability before
   claiming they are enabled.
4. Use GitHub CodeQL default setup already configured remotely for Python,
   JavaScript/TypeScript and GitHub Actions. Do not add `.github/workflows/codeql.yml`
   or an advanced CodeQL config while default setup is active. Supplemental
   linters for unsupported languages (ShellCheck, Hadolint) belong in the
   manual-only `security-analysis.yml` workflow with distinct SARIF categories;
   do not present linters as CodeQL equivalents.
5. Keep dependency review manual-only: `dependency-review.yml` uses
   `workflow_dispatch` with explicit `base-ref`/`head-ref` inputs and no
   automatic PR/schedule triggers, no license policy, and least privilege.
   GitHub Actions workflows must remain `workflow_dispatch` only except for
   two narrowly scoped, validated exceptions: `update-simplex.yml` (weekly
   `schedule` + `workflow_dispatch`; only its `publish` job receives
   job-scoped `contents: write` after all read-only validation jobs succeed)
   and `ci.yml`, which may expose `workflow_call` for that reusable validation.
   Never add `push`, `pull_request`, `pull_request_target` or `workflow_run`.
   Pin external actions to full commit SHAs with version comments (use the
   peeled commit object for annotated tags, not the tag object SHA), avoid
   `pull_request_target`/`workflow_run`, disable checkout credential persistence,
   and use top-level `permissions: contents: read`; grant
   `security-events: write` only on manual SARIF upload jobs and
   `contents: write` only on the update workflow publish job.
6. Prefer native GitHub SBOM/dependency graph over synthetic manifests. Do not
   add artifact attestations, publish releases/images, or introduce OIDC/Scorecard
   machinery without a real published artifact requirement and explicit owner
   authorization. Document compatibility limits (for example transitive Python
   dependencies are audited by manual `pip-audit`, not the direct-pin SBOM; the
   `podman-compose.yml` image digest is reviewed manually).
7. Keep secret handling aligned with secret scanning/push protection: no real
   credentials or key material; `secrets/` (0600), `.env*`, `*.pem` and `*.key`
   remain ignored; synthetic ephemeral CI credentials only. Do not rewrite
   history or dismiss/delete alerts; report exposed credential locations
   without reproducing values and recommend revocation.

## Relevant files
`.github/SECURITY.md`, `.github/ISSUE_TEMPLATE/config.yml`,
`.github/dependabot.yml`, `.github/workflows/dependency-review.yml`,
`.github/workflows/security-analysis.yml`, `.github/workflows/ci.yml`,
`scripts/ci/check-github-security.py`, `.github/workflows/update-simplex.yml`,
docs/SECURITY.md, docs/DEVELOPMENT.md, docs/BUILDING.md, CONTRIBUTING.md,
AGENTS.md, `.gitignore`, `.dockerignore`.

## Mandatory requirements and common errors
No automatic/pull-request workflow triggers beyond the reviewed
`update-simplex.yml` weekly schedule; no `pull_request_target`, `write-all`,
unpinned actions, credentials persisted by checkout, write tokens on validation
jobs, secrets in workflow logs/args, or remote repository configuration changes
without explicit owner authorization. No public disclosure of unfixed vulnerabilities, no
unapproved advisory/CVE publication, no license policy not established by the
project, and no duplicate advanced CodeQL setup alongside default setup.

## Checks and acceptance
YAML parses for every `.github` YAML file; `python3 scripts/ci/check-github-security.py`
passes; `actionlint .github/workflows/*.yml` passes when available; manifests,
policy links, issue template, Dependabot ecosystems, ignore patterns and pinned
action SHAs/comments remain consistent; `perl scripts/validate-agent-knowledge.pl
--scope worktree` passes. Remote features remain marked pending validation until
observed in GitHub.

## Limitations
Local static checks cannot verify GitHub remote settings, action runtime behavior,
or actual advisory/dependency-review execution. Do not dispatch workflows or
modify remote settings without explicit owner authorization. See
docs/SECURITY.md and docs/DEVELOPMENT.md.

## Maintenance & Continuous Learning

Before completing a change in this scope, re-read this skill, the root
`AGENTS.md` and any affected sibling skills. When repository security settings,
workflow triggers, pinned actions, Dependabot ecosystems, security policy links,
or validation commands change, update this skill, `.agents/skills/github-ci/SKILL.md`,
`docs/SECURITY.md`, `docs/DEVELOPMENT.md`, `CONTRIBUTING.md` and `AGENTS.md`.
Remove stale guidance and avoid duplicating rules owned by another skill. Report
the reviewed and updated instruction files in the final **Agent & Skills
Synchronization** summary.

Run `perl scripts/validate-agent-knowledge.pl --scope worktree` for local
changes or `--scope range --base <base-ref> --head HEAD` for committed ranges.
The structural validator and its contract tests are shared across repositories;
semantic relevance still requires review. See
`docs/agent-knowledge-validation.md`.
