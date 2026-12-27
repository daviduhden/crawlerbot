# Agent instructions and skills

Start with [AGENTS.md](../AGENTS.md) for project priorities, invariants and
mandatory workflow. For any task, load the narrowest relevant skill, then read
the canonical documentation that skill cites in [docs/README.md](../docs/README.md).
Keep changes small, use synthetic data only, and run only static checks
locally.

## How to route a task

1. Read [AGENTS.md](../AGENTS.md) and the guidelines relevant to the change.
2. Choose the narrowest skill from the table below and read its `SKILL.md`.
3. Read the docs linked by the skill before editing; update code, docs,
   instructions and skills together.
4. Run the static checks allowed by
   [validation.md](guidelines/validation.md), never local test suites or
   workflow dispatches.
5. Validate structure with `perl scripts/validate-agent-knowledge.pl --scope
   worktree`, then report the **Agent & Skills Synchronization** summary.

| Task or changed area | Skill |
| --- | --- |
| SimpleX lock manifests, snapshot updates, source builds, backups/rollback, CLI compatibility | [update-simplex](skills/update-simplex/SKILL.md) |
| Upstream patch audit, removal or regeneration and lock `patches` arrays | [regenerate-patches](skills/regenerate-patches/SKILL.md) |
| Workflow authoring and CI failure triage | [diagnose-ci](skills/diagnose-ci/SKILL.md) |
| Optional PostgreSQL schema, SQL translation, migrations and roles | [maintain-postgresql](skills/maintain-postgresql/SKILL.md) |
| Data minimization, OSINT, retention, exports, logging and consent | [review-privacy](skills/review-privacy/SKILL.md) |
| Search grammar, filters, link policy and backend parity | [maintain-search](skills/maintain-search/SKILL.md) |
| Bot/web boundaries, event processing, workers, CLI builders and request security | [maintain-crawler](skills/maintain-crawler/SKILL.md) |
| Locale catalogs, bot language preference and web locale selector | [maintain-localization](skills/maintain-localization/SKILL.md) |
| Documentation, scripts, licensing, dependencies, packaging and diff review | [maintain-documentation](skills/maintain-documentation/SKILL.md) |
| Dockerfile and Compose isolation, mounts, limits and secrets | [container-hardening](skills/container-hardening/SKILL.md) |
| GitHub policy, Dependabot, CodeQL, SARIF, secret scanning and Actions hardening | [github-security](skills/github-security/SKILL.md) |
| SimpleX addresses, managed links, roles and publication consent | [invitation-management](skills/invitation-management/SKILL.md) |
| Static validators, conservative parsing checks and residual-risk reporting | [static-analysis](skills/static-analysis/SKILL.md) |
| Tor-only networking, DNS isolation, fail-closed entrypoint and proxy flags | [tor-network-security](skills/tor-network-security/SKILL.md) |

## Guidelines

These cross-cutting files are additional instruction files through
`instruction_globs` in `.agent-knowledge-validator.toml`:

- [security-and-privacy.md](guidelines/security-and-privacy.md): Tor-only
  fail-closed networking, container hardening, database safety, untrusted
  input, publication consent, logging, secrets and disclosure rules.
- [validation.md](guidelines/validation.md): synthetic fixtures, the actual
  static checks available locally, what not to run, and reporting obligations.
- [git-and-change-control.md](guidelines/git-and-change-control.md): owner
  authorization, Git identity, focused diffs, workflow restrictions, licensing
  and final review.
- [knowledge-maintenance.md](guidelines/knowledge-maintenance.md): the detailed
  synchronization procedure, contract requirements, validator usage, skill
  renaming and reporting format.

## Contract reminders

- `AGENTS.md` must contain the exact heading
  `## Continuous Agent & Skills Maintenance`.
- Every `.agents/skills/<name>/SKILL.md` starts with simple frontmatter:
  `---`, `name: <name>`, `description: <one line>`, `---`; `name` must equal
  the directory name, and the file must contain the exact heading
  `## Maintenance & Continuous Learning`.
- Keep all relative Markdown links resolving inside the repository. From a
  skill, use `../../../docs/...` for root docs, `../../guidelines/...` for
  guidelines, `../../README.md` for this index and `../../../AGENTS.md` for
  root guidance. Avoid old documentation paths.
- Do not use symlinks for instruction files; the validator skips them. When
  renaming a skill, move its directory, update its frontmatter `name` and every
  reference here, in `AGENTS.md`, other skills and docs, and remove the old
  directory.
- Keep guidance scoped and concise. Do not duplicate another skill's rules or
  copy maintenance sections verbatim; link to the owning guideline instead.

## Validator

```sh
perl scripts/validate-agent-knowledge.pl --scope worktree
perl scripts/validate-agent-knowledge.pl --scope worktree --format json
perl scripts/validate-agent-knowledge.pl \
  --scope range --base BASE_REF --head HEAD_REF
```

Exit code `0` means no policy errors, `1` a policy violation and `2` invalid
arguments, configuration, Git state or execution. The manual
`.github/workflows/agent-knowledge-validation.yml` workflow runs the canonical
contract tests and validation; do not run the contract test suite locally
during static work. See
[agent-knowledge-validation.md](agent-knowledge-validation.md) for the full
contract.
