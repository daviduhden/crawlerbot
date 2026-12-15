---
name: invitation-management
description: Implement and review permanent SimpleX addresses and authorized reusable group links without fabricating protocol links.
---
# Invitation management

## When to use
Work on `/requestlink`, address export/QR, managed group links, revocation or
publication authorization.

## Procedure
1. Use only official SimpleX CLI operations: `/_show_address`, `/_address`,
   `/_delete_address`, `/_get link`, `/_create link`, `/_delete link`.
2. Persist metadata in `managed_links`; queue explicit actions in
   `managed_link_actions`; record operator authorization in
   `managed_group_publications`.
3. Verify admin/owner role and publication_authorized before creating a group
   link; rely on CLI role enforcement too. Never treat membership as consent.
4. Detect absent/revoked links and mark state revoked; never auto-regenerate.
5. On startup recover existing address; create only on explicit no-address
   response. Never create identity/address on timeout/database outage.

## Relevant files
`managed_links.py`, `bot.py` (`initialize`, `managed_link_worker`, `/requestlink`),
`web_ui.py` (`/api/address`, `/api/managed-links`), `migrations/postgres/004_*`,
`docs/INVITATIONS.md`.

## Mandatory requirements and common errors
No synthetic links, no private one-time invites in storage/export/logs, no
permission bypass, no automatic re-creation after revocation. Do not log full
links or store them in action results.

## Checks and acceptance
Tests (executed only in future manual CI) for parsing/persistence/actions, permission cases, revocation;
i18n strings for all locales; UI/API require auth/CSRF. Acceptance: idempotent
duplicate prevention, explicit authorization required, stable address across
restarts.

## Limitations
Exact CLI JSON shapes must be validated against the pinned SimpleX version in
CI/integration. See `docs/INVITATIONS.md`.

## Maintenance & Continuous Learning

Before completing a change in this scope, re-read this skill, the root
`AGENTS.md` and any affected sibling skills. When official SimpleX address/group-link commands, authorization states or export fields change, update this skill together with `docs/INVITATIONS.md` and tests. Remove stale guidance and
avoid duplicating rules owned by another skill. Report the reviewed and updated
instruction files in the final **Agent & Skills Synchronization** summary.

Run `perl scripts/validate-agent-knowledge.pl --scope worktree` for local
changes or `--scope range --base <base-ref> --head HEAD` for committed ranges.
The structural validator and its contract tests are shared across repositories;
semantic relevance still requires review. See
`docs/agent-knowledge-validation.md`.
