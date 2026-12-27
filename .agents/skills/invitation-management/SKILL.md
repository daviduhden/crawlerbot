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
   `/_delete_address`, `/_get link #gid`, `/_create link #gid [role]`,
   `/_set link role #gid <role>`, `/_delete link #gid`.
2. Persist metadata in `managed_links` and validate type/role/publication via
   `community_model.py`; queue explicit actions in `managed_link_actions`;
   record operator authorization in `managed_group_publications` and per-link
   publication/contributor flags.
3. Verify admin/owner role, known community type and publication_authorized
   before creating a link; rely on CLI role enforcement too. Never treat
   membership as consent.
4. Enforce the role matrix: group default `member` (`member`/`observer`);
   channel default `observer` (`observer`/`contributor`, mapping contributor
   to CLI role `member`, validated against returned `acceptMemberRole`).
   Channel contributor publication requires BOTH publication_authorized and
   `contributor_publication_authorized`; otherwise exclude it from search,
   notifications, rankings, exports, APIs and QR.
5. Only links with `verification_state='verified'` may be publicly visible;
   unknown/link_format/revoked/absent states stay private. Role or community-type
   changes and group-level publication withdrawal clear publication and
   contributor consent and require explicit re-authorization for the new
   role/link (re-authorizing a group never resurrects withdrawn contributor
   consent). Revocation clears publication flags. Discovered links require
   valid format and stay unpublished even after group authorization; managed
   authorization updates must not publish discovered/revoked rows.
6. Discovered links are stored `provenance='discovered'`,
   `publication_authorized=0`, `join_role='unknown'`; never auto-publish them.
   Never replace/revoke silently: raise `GroupLinkConflictError` on a different
   active managed link and offer explicit `set_group_link_role` or destructive
   `rotate_group_link` (verify delete before create, revoke old row for audit).
   Never transfer consent across links or community type changes; reconciliation
   clears consent.
7. Detect absent/revoked links and mark state revoked; never auto-regenerate.
8. On startup recover existing address; create only on explicit no-address
   response. Never create identity/address on timeout/database outage.

## Relevant files
`community_model.py`, `managed_links.py`, `bot.py` (`initialize`,
`managed_link_worker`, `_execute_managed_action`, search/formatting commands),
`web_ui.py` (`/api/address`, `/api/managed-links`, `/api/groups`),
`migrations/postgres/004_*`, `migrations/postgres/005_*`,
`tests/test_managed_links.py`, `tests/test_community_model.py`,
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
