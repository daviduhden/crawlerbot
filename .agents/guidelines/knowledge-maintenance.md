# Knowledge maintenance procedure

Agent instructions and skills are living repository artifacts. Every
repository change—code, configuration, dependencies, tests, workflows,
documentation or architecture—needs an agent/skills synchronization review
before completion. See [AGENTS.md](../../AGENTS.md) for the mandatory summary.

## Instruction files and contract

Recognized instruction files include root `AGENTS.md`, `.agents/README.md`,
`.agents/guidelines/*.md`, and `.agents/skills/*/SKILL.md`, plus any
tool-specific instruction files present (`AGENT.md`, `CLAUDE.md`, `GEMINI.md`,
`copilot-instructions.md`, `.cursorrules`, `.windsurfrules`, `*.agent.md`,
`*.instructions.md`, `*.mdc`). The repository configuration
`.agent-knowledge-validator.toml` adds `.agents/README.md` and
`.agents/guidelines/*.md` through `instruction_globs`; it currently sets no
`exclude_paths`, `strict_text`, `required_headings`, `inline_path_checks` or
other optional rules.

Contract requirements:

- `AGENTS.md` must contain the exact heading
  `## Continuous Agent & Skills Maintenance`.
- Each `.agents/skills/<name>/SKILL.md` must start with simple frontmatter:
  `---`, `name: <name>`, `description: <one-line>`, `---`. `name` must equal
  the skill directory name. Each skill must contain the exact heading
  `## Maintenance & Continuous Learning`.
- Relative Markdown links in recognized instruction files must resolve to
  existing files inside the repository. Check renamed or moved targets and use
  the new canonical paths; old documentation paths must not be linked.
- The validator warns on exact duplicate instruction files and directly
  opposed modal directives (AK006). Keep skills scoped, link to owning
  guidelines and tailor maintenance sections instead of copying them verbatim.

## Validator commands

Run from inside the repository worktree:

```sh
perl scripts/validate-agent-knowledge.pl --help
perl scripts/validate-agent-knowledge.pl --scope worktree
perl scripts/validate-agent-knowledge.pl --scope worktree --format json
perl scripts/validate-agent-knowledge.pl \
  --scope range --base BASE_REF --head HEAD_REF
perl scripts/validate-agent-knowledge.pl \
  --scope range --base BASE_REF --head HEAD_REF --format json
```

`worktree` includes staged/unstaged tracked changes, untracked non-ignored
files, renames and deletions. `range` compares the merge base with the head
commit and must run from a clean checkout of the head revision. Exit `0`
means no policy errors, `1` a policy violation and `2` invalid arguments,
configuration, Git state or execution; warnings do not fail the exit code.

The manual `.github/workflows/agent-knowledge-validation.yml` workflow runs
the canonical contract tests (`prove
tests/agent_knowledge_validator/test_validator.pl`) and worktree/range
validation. Do not run the contract test suite locally during static work;
delegate it to CI. Running the validator itself is a static check and is
allowed. Never auto-edit instruction files just to satisfy the gate, and never
modify `scripts/validate-agent-knowledge.pl`,
`tests/agent_knowledge_validator/test_validator.pl` or the validation workflow
during ordinary changes; keep the shared contract byte-identical across
adopting repositories unless the contract is updated everywhere.

## Review and synchronization steps

1. Inventory the instruction files above and the changed paths.
2. Map each changed area or behavior to affected skills and guidelines, and
   read them plus the canonical docs they cite under
   [docs/README.md](../../docs/README.md).
3. Update affected skills/guidelines when procedures, commands, paths,
   assumptions, validations or reusable knowledge changed. Remove stale or
   contradictory guidance, and keep root `AGENTS.md` concise.
4. Keep canonical human docs as the source of truth for operator and developer
   detail; agent files should route, summarize invariants and link rather than
   duplicate long documentation. Keep human docs free of agent-only workflow
   procedures.
5. Validate structure, check that all links resolve, and perform semantic
   review yourself: the validator cannot prove relevance (AK004 only warns on
   substantive instruction edits).
6. Report in the final **Agent & Skills Synchronization** section: instruction
   files reviewed/updated, knowledge incorporated or corrected, validations
   actually run, and validator `PASS`/`FAIL`. Do not claim checks that were not
   run.

## Renaming or consolidating a skill

Move or create the directory under `.agents/skills/`, set frontmatter `name`
to the new directory name, and update the exact heading if needed. Update
every reference in `.agents/README.md` (routing table and index),
`AGENTS.md`, guidelines, sibling skills and human docs. Remove the old
directory rather than leaving a symlink or stale copy, and update the config
`instruction_globs` only if the instruction layout changes. Re-run the
validator and search for the old skill name to confirm no stale references
remain.
