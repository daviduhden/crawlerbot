# Managed permanent invitations

## Types

- **Permanent contact address** (frontend): created with official `/_address`,
  recovered with `/_show_address`, revoked explicitly with `/_delete_address`.
  Stored in `managed_links` (`link_type='address'`, active unique per
  component) and `stats.bot_address*`.
- **Private one-time invitations**: never stored as managed links, never
  exported/publicized, never logged.
- **Reusable community link**: groups (`/g#`) and channels (`/c#`) created,
  retrieved, role-updated and revoked only through official
  `/_create link #gid [role]`, `/_get link #gid`,
  `/_set link role #gid <role>` and `/_delete link #gid`; admin/owner
  permission is checked by the CLI (and crawlerbot requires a joined admin/
  owner role plus explicit operator publication authorization).
- **Discovered links**: links found in messages/submissions are persisted with
  `provenance='discovered'`, `is_managed=0`, `publication_authorized=0` and
  `join_role='unknown'`; they are never published automatically and never
  convert a community membership into consent.
- **Revoked/invalid links**: retained as audit rows with state `revoked`/
  `invalid`; never included in public exports or active catalog.

## Address behavior

`initialize()` recovers an existing address unchanged. It creates one only when
SimpleX explicitly reports no address (first run) or through an explicit
`create_address`/`rotate_address` admin action. A timeout or database failure
raises/reconnects instead of creating a new identity/address. `/requestlink`
returns the stored short (or full) address.

Dashboard API: `GET /api/address` returns full/short/state; `GET /api/address/qr.svg`
returns a locally generated QR code (qrcode library, no external service).
Admin actions: `POST /api/managed-links/actions` with `component='frontend'`,
`action` in `refresh_address`, `create_address`, `rotate_address`,
`revoke_address`.

## Community types, roles and publication policy

- Community type is verified from official SimpleX `GroupInfo`:
  `groupProfile.publicGroup.groupType == "channel"` (relay channel), non-relay
  groups or `groupType == "group"`, otherwise explicit `unknown` (unknown
  types/relay groups without a recognized type are never guessed).
- Join-role policy: **Group** default `member`, allowed `member`/`observer`;
  **Channel** default `observer`, allowed `observer`/`contributor`; **Unknown**
  has no publishable role. SimpleX has no literal `contributor` CLI role:
  channel `member` can post, so crawlerbot maps `contributor` ↔ CLI `member`
  and `observer` ↔ CLI `observer`; mappings are validated on returned CLI
  responses (`GroupLinkRoleMismatchError` on mismatch).
- Publication requires an active link with `verification_state='verified'`
  (unknown/link_format/revoked states are not public) whose type/role are
  compatible and whose operator `publication_authorized` flag is set. Role or
  type changes clear publication/contributor consent so it must be explicitly
  re-authorized for the new role/link. **Channel
  contributor** links additionally require the separate per-link
  `contributor_publication_authorized` consent; without both flags they are
  excluded from search results, notifications, rankings, public exports and
  public APIs/QR.
- A community may have multiple stored links (managed and discovered), but
  SimpleX permits only one active managed link per identity/community.
  `record_group_link` raises `GroupLinkConflictError` for a different active
  link instead of replacing it, and role changes require the explicit
  `set_group_link_role` action. Never transfer publication consent between
  links or when a community type changes (reconciliation clears consent so the
  operator must re-authorize explicitly).

## Reusable community links and authorization

- Operator toggles per-link publication via
  `POST /api/managed-links/{id}/publication` (with optional
  `contributor_publication_authorized`) and/or group-level consent via
  `POST /api/managed-groups/{component}/{group_id}/publication` or
  `managed_group_publications`.
- `POST /api/managed-links/actions` queues `refresh_group_permissions`,
  `check_group_link`, `create_group_link`, `set_group_link_role`,
  `rotate_group_link`, `revoke_group_link` for `component='scraper'`, a valid
  `group_id`, and an allowed `join_role` where required
  (`contributor_publication_authorized` is stored only for channel contributor
  role actions).
- Duplicate pending actions are deduplicated by component/action/group/role/
  contributor flag; one active managed link per component/community is enforced
  in application logic (discovered links may be multiple).
- `create_group_link` requires explicit publication authorization, verified
  community type and joined admin/owner role; the CLI enforces its own admin
  permission and errors. If SimpleX already has a link with another role, the
  action fails and requires `set_group_link_role` or the explicit destructive
  `rotate_group_link` (which deletes and re-creates, revoking the old row for
  audit) with UI confirmation.
- Revocation marks state revoked and removes from public export; crawlerbot
  never auto-regenerates links against admin/operator wishes. Existing public
  data is not migrated between merged links and explicitly revoked links are
  never regenerated.

## Storage/concurrency

`managed_links` stores type, component, owner, group, link id, full/short link,
state, publication flag, community type, join role, provenance
(`managed`/`discovered`), verification/availability state, contributor
publication consent, public evidence, created/checked/revoked timestamps and
metadata. PostgreSQL migration `005_community_links_and_roles.sql` adds these
columns, replaces the single-active-link unique index with a non-unique query
index and extends the action allowlist; SQLite `init_db()` applies equivalent
non-destructive `ALTER` statements. `managed_link_actions` tracks
requested/started/completed/result/error plus `join_role` and contributor
consent without storing full links in results/logs. Workers claim pending
actions with conditional updates and restart-safe state; errors are explicit
and bounded, and `rotate_group_link` verifies deletion before creating a
replacement. Channel subscriber counts use `GroupSummary.publicMemberCount`
when present; absent counts remain unavailable rather than zero.

## Limits

Exact JSON response field names are based on pinned SimpleX Haskell/Kotlin
sources (`connLinkContact.connFullLink/connShortLink`, `groupLink.groupLinkId`,
`acceptMemberRole`) but require runtime validation against the pinned CLI in
CI/integration. See `docs/ARCHITECTURE.md`, `docs/SECURITY.md`.
