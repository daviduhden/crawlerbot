# Managed links and invitations

crawlerbot creates, retrieves, updates and revokes permanent addresses and
reusable community links only through official SimpleX Chat CLI operations. It
never fabricates SimpleX links and never modifies SimpleX internal databases.
See the [architecture overview](../architecture/README.md) and
[security and privacy guide](../security/README.md) for the surrounding trust
model.

During initialization the CLI must report structured `noActiveUser` or
`userContactLinkNotFound` errors for first-time creation. The bot checks the
active user again after reconnecting and stops initialization if it changes.
The frontend stores the recovered address and managed record together.

## Types

- **Permanent contact address** (frontend component): created with official
  `/_address`, recovered with `/_show_address`, revoked explicitly with
  `/_delete_address`. Stored in `managed_links` (`link_type='address'`, one
  active address per component) and address metadata in `stats.bot_address*`.
- **Private one-time invitations**: never stored as managed links, never
  exported or publicized, never logged.
- **Reusable community link**: groups (`/g#`) and channels (`/c#`) created,
  retrieved, role-updated and revoked only through official
  `/_create link #gid [role]`, `/_get link #gid`,
  `/_set link role #gid <role>` and `/_delete link #gid`. Admin/owner
  permission is checked by the CLI (and crawlerbot requires a joined
  admin/owner role plus explicit operator publication authorization).
- **Discovered links**: links found in messages or submissions are persisted
  with `provenance='discovered'`, `is_managed=0`,
  `publication_authorized=0` and `join_role='unknown'`; they are never
  published automatically and never convert a community membership into
  consent.
- **Revoked or invalid links**: retained as audit rows with state
  `revoked`/`invalid`; never included in public exports or the active catalog.

## Address behavior

`initialize()` recovers an existing address unchanged. It creates one only
when SimpleX explicitly reports no address (first run) or through an explicit
`create_address`/`rotate_address` admin action. A timeout or database failure
raises/reconnects instead of creating a new identity or address.
`/requestlink` returns the stored short (or full) address.

Dashboard API:

- `GET /api/address` returns full/short/state.
- `GET /api/address/qr.svg` returns a locally generated QR code (qrcode
  library, no external service).
- `POST /api/managed-links/actions` with `component='frontend'` and action in
  `refresh_address`, `create_address`, `rotate_address` or `revoke_address`.

## Community types, roles and publication policy

- Community type is verified from official SimpleX `GroupInfo`: a channel
  requires `publicGroup.groupType == "channel"` with `useRelays` not `false`; a
  group requires either no `publicGroup` with `useRelays is False` or
  `publicGroup.groupType == "group"` with `useRelays` not `false`; all other or
  contradictory combinations stay explicit `unknown`. Unknown types are never
  guessed for publication.
- Join-role policy:
  - **Group**: default `member`, allowed `member`/`observer`.
  - **Channel**: default `observer`, allowed `observer`/`contributor`.
  - **Unknown**: no publishable role.

  SimpleX has no literal `contributor` CLI role: a channel `member` can post,
  so crawlerbot maps `contributor` to CLI `member` and `observer` to CLI
  `observer`. Returned CLI responses are validated against the requested
  mapping (`GroupLinkRoleMismatchError` on mismatch).
- Publication requires an active link with
  `verification_state='verified'` (unknown/link_format/revoked states are not
  public) whose type and role are compatible and whose operator
  `publication_authorized` flag is set. Role or type changes clear publication
  authorization and normally clear contributor consent, except that an explicit
  role-change action may supply fresh contributor consent for the new
  contributor role; otherwise the new role/link must be explicitly
  re-authorized.
- **Channel contributor** links additionally require the separate per-link
  `contributor_publication_authorized` consent. Without both flags they are
  excluded from search results, notifications, rankings, public exports and
  public APIs/QR.
- A community may have multiple stored links (managed and discovered), but
  SimpleX permits only one active managed link per identity/community.
  `record_group_link` raises `GroupLinkConflictError` for a different active
  link instead of replacing it, and role changes require the explicit
  `set_group_link_role` action. Role or community-type changes and group-level
  publication withdrawal clear publication/contributor consent for explicit
  re-authorization. A non-contributor managed link recorded or rotated after
  an active group-level publication authorization can inherit that group
  publication flag, but channel contributor publication consent requires its
  own explicit per-link flag and is never transferred silently; rotation is
  still an explicit, confirmed destructive action.

## Reusable community links and authorization

- Operator toggles per-link publication via
  `POST /api/managed-links/{id}/publication` (with optional
  `contributor_publication_authorized`) and/or group-level consent via
  `POST /api/managed-groups/{component}/{group_id}/publication` or the
  `managed_group_publications` records.
- `POST /api/managed-links/actions` queues `refresh_group_permissions`,
  `check_group_link`, `create_group_link`, `set_group_link_role`,
  `rotate_group_link` and `revoke_group_link` for `component='scraper'`, a
  valid `group_id`, and an allowed `join_role` where required.
  `contributor_publication_authorized` is stored only for channel contributor
  role actions.
- `GET /api/managed-links` lists managed links, the latest actions and recent
  publication records.
- Duplicate pending actions are deduplicated by
  component/action/group/role/contributor flag; one active managed link per
  component/community is enforced in application logic (multiple discovered
  links are allowed).
- `create_group_link` requires explicit publication authorization, verified
  community type and joined admin/owner role; the CLI also enforces its own
  admin permission and errors. If SimpleX already has a link with another
  role, the action fails and requires `set_group_link_role` or the explicit
  destructive `rotate_group_link` (which deletes and re-creates, revoking the
  old row for audit) with UI confirmation.
- Revocation marks the link revoked and removes it from public exports;
  crawlerbot never auto-regenerates links against admin/operator wishes.
  Existing public data is not migrated between merged links, and explicitly
  revoked links are never regenerated. Group deletion or dead-link detection
  currently updates group/queue state but does not automatically revoke an
  active managed-link row; review authorized links explicitly after such
  events. Group deletion does not drive automatic `managed_links` revocation.

## Storage and concurrency

`managed_links` stores type, component, owner, group, link id, full/short
link, state, publication flag, community type, join role, provenance
(`managed`/`discovered`), verification/availability state, contributor
publication consent, public evidence, created/checked/revoked timestamps and
metadata. Publication is not granted solely by existence: type/role/join
fields must be verified and operator-authorized, and channel contributor
consent is never inferred from membership. `managed_link_actions` tracks requested/started/completed/result/
error plus `join_role` and contributor consent without storing full links in
results/logs. `managed_group_publications` records explicit group-level
publication authorization.

PostgreSQL schema changes are delivered through versioned migrations under
`migrations/postgres/`, including the columns, action allowlist and query
indexes for community links and roles. `schema_contract.py` defines the shared
required-column contract validated after PostgreSQL migrations and at SQLite
initialization; SQLite `init_db()` applies equivalent non-destructive `ALTER`
statements and index changes. Keep SQLite startup migrations, the schema
contract and PostgreSQL migrations aligned rather than relying on a specific
migration number.

Workers claim pending actions with conditional updates and restart-safe state;
errors are explicit and bounded. `rotate_group_link` checks that the
`/_delete link` response is not an error or timeout before creating a
replacement (it does not issue a separate post-delete `/_get link` lookup). Publication changes can fail to publish a link while
the group is left/leaving visibility state; verify the public surface after
reconciliation. Channel subscriber counts use `GroupSummary.publicMemberCount`
when present; absent counts remain unavailable rather than zero, and once a
count has been recorded as known later unknown updates do not reset it to
unknown.

## Limits and validation

Exact JSON response field names are based on the pinned upstream SimpleX Chat
Haskell/Kotlin sources (`connLinkContact.connFullLink/connShortLink`,
`groupLink.groupLinkId`, `acceptMemberRole`), not on crawlerbot's own storage
model, and require runtime validation against the pinned CLI in integration
tests. See [architecture](../architecture/README.md),
[security and privacy](../security/README.md) and
[operations](operations.md).
