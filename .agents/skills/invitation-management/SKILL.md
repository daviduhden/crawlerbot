---
name: invitation-management
description: Implement and review permanent SimpleX addresses and authorized reusable group or channel links without fabricating protocol links.
---
# Invitation and managed-link management

## When to use
Work on `/requestlink`, address export/QR, managed group/channel links,
publication authorization, link rotation, revocation or discovery provenance.

## Procedure
1. Use only official SimpleX CLI operations: `/_show_address`, `/_address`,
   `/_delete_address`, `/_get link #gid`, `/_create link #gid [role]`,
   `/_set link role #gid <role>`, `/_delete link #gid`. Never fabricate
   protocol links or private invitations.
2. Persist metadata in `managed_links`, validate type/role/publication with
   `community_model.py`, queue explicit asynchronous operations in
   `managed_link_actions`, and record operator authorization in
   `managed_group_publications` plus per-link publication/contributor flags.
   Keep operations idempotent and audit-friendly.
3. Verify admin/owner role, known community type and
   `publication_authorized` before creating or publishing a link; rely on CLI
   role enforcement too. Membership never implies publication consent.
4. Enforce the role matrix: groups default to `member` (`member`/`observer`);
   channels default to `observer` (`observer`/`contributor`, mapping
   contributor to CLI role `member`, validated against returned
   `acceptMemberRole`). Channel contributor publication requires BOTH
   `publication_authorized` and `contributor_publication_authorized`; otherwise
   exclude the link from search, notifications, rankings, exports, public APIs
   and QR. Channel links use `/c#`; unknown communities never auto-publish.
5. Only links with `verification_state='verified'` may be publicly visible;
   unknown, `link_format`, revoked and absent states stay private. Role or
   community-type changes and group-level publication withdrawal clear
   publication and contributor consent and require explicit re-authorization
   for the new role/link (re-authorizing a group never resurrects withdrawn
   contributor consent). Revocation clears publication flags. Discovered links
   require valid format and stay unpublished even after group authorization;
   managed authorization updates must not publish discovered or revoked rows.
6. Store discovered links as `provenance='discovered'`,
   `publication_authorized=0`, `join_role='unknown'`; never auto-publish them.
   Enforce one active managed link per identity/community in application logic:
   raise `GroupLinkConflictError` for a different active managed link and
   require explicit `set_group_link_role` or destructive `rotate_group_link`
   (verify delete before create and revoke old row for audit). Role/type
   changes and group-level withdrawal clear publication/contributor consent;
   a non-contributor link recorded/rotated after active group-level
   publication authorization can inherit that group flag, but contributor
   publication consent requires its own explicit flag and is never inherited
   silently. Do not silently replace, revoke or re-publish.
7. Detect absent/revoked links and mark their state revoked; never
   auto-regenerate. On startup recover an existing address; create an identity
   or address only on an explicit no-address response, never on timeout or
   database outage. Check structured `chatCmdError` tags for `noActiveUser`
   and `userContactLinkNotFound`. Never infer absence from free text or reuse
   stale lookup results after a reconnect. Known implementation gap: group deletion/dead-link
   detection does not currently auto-revoke active `managed_links` rows, and
   revoking a group link updates active rows without filtering provenance;
   review operator authorization explicitly after such events.
8. Keep schema contract and migrations aligned: current community type, role,
   provenance, verification/availability/contributor consent columns come from
   `migrations/postgres/` versioned migrations and `schema_contract.py`
   mirrored in SQLite startup migrations. Do not rely on stale numbered
   migration globs or edit applied migrations; add a new versioned migration
   and update `schema_contract.py` together.

## Relevant files and canonical docs
`community_model.py`, `managed_links.py`, `bot.py` (`initialize`,
`managed_link_worker`, managed action execution, search/formatting commands),
`web_ui.py` (`/api/address`, `/api/managed-links`, `/api/groups`),
`migrations/postgres/`, `schema_contract.py`, `tests/test_managed_links.py`,
`tests/test_community_model.py`.

Read [invitations](../../../docs/administration/invitations.md),
[architecture](../../../docs/architecture/README.md) and
[security overview](../../../docs/security/README.md). See
[maintain-postgresql](../maintain-postgresql/SKILL.md) for schema details and
[maintain-search](../maintain-search/SKILL.md) for public-link filtering.

## Mandatory requirements and common errors
No synthetic links, no private one-time invitations in storage/exports/logs,
no permission bypass, no automatic re-creation after revocation, no logging
full links or storing them in action results, and no publication of
discovered/revoked/unauthorized contributor links. Never create an
identity/address on transient failure and never transfer consent between
links or community types.

## Checks and acceptance
Do not run tests locally. Prepare coverage for manual CI (`unit-tests`,
`postgres-integration`, `simplex-integration`, `simplex-integration-postgres`,
`containers`) covering parsing/persistence/actions, permission cases,
revocation, conflict/rotation, consent clearing and migration schema parity.
Add i18n strings to all four catalogs with matching placeholders; UI/API
changes require auth/CSRF review. Acceptance: idempotent duplicate prevention,
explicit authorization/consent required, stable address across restarts and
clean CLI integration validation.

## Limitations
Exact CLI JSON shapes and command behavior must be validated against the
pinned SimpleX version in CI/integration. Static review cannot prove runtime
reconciliation, role enforcement or address persistence.

## Maintenance & Continuous Learning
When official SimpleX address/link commands, authorization states, role
matrix, publication/contributor consent or export fields change, update this
skill together with
[invitations.md](../../../docs/administration/invitations.md),
[architecture](../../../docs/architecture/README.md),
[security overview](../../../docs/security/README.md),
[schema contract docs](../../../docs/reference/database-schema.md) and tests.
Re-read [AGENTS.md](../../../AGENTS.md) first. Run `perl
scripts/validate-agent-knowledge.pl --scope worktree`, follow
[knowledge maintenance](../../guidelines/knowledge-maintenance.md), and report
the **Agent & Skills Synchronization** result.
