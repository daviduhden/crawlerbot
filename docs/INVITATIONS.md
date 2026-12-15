# Managed permanent invitations

## Types

- **Permanent contact address** (frontend): created with official `/_address`,
  recovered with `/_show_address`, revoked explicitly with `/_delete_address`.
  Stored in `managed_links` (`link_type='address'`, active unique per
  component) and `stats.bot_address*`.
- **Private one-time invitations**: never stored as managed links, never
  exported/publicized, never logged.
- **Reusable group invitation link**: created/retrieved/revoked only through
  `/_create link #gid`, `/_get link #gid`, `/_delete link #gid`; admin/owner
  permission is checked by the CLI (and crawlerbot requires a joined admin/
  owner role plus explicit operator publication authorization).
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

## Reusable group links and authorization

- Operator toggles `publication_authorized` via `POST /api/managed-links/{id}/publication`
  or `managed_group_publications` (explicit consent record).
- `POST /api/managed-links/actions` queues `refresh_group_permissions`,
  `check_group_link`, `create_group_link`, `revoke_group_link` for
  `component='scraper'` and a valid `group_id`.
- Duplicate pending actions are deduplicated; unique active indexes prevent
  duplicate active links per component/group; rotations revoke the old row.
- `create_group_link` requires explicit publication authorization and joined
  admin/owner role; the CLI enforces its own admin permission and errors.
- Revocation marks state revoked and removes from public export; crawlerbot
  never auto-regenerates links against admin/operator wishes.

## Storage/concurrency

`managed_links` stores type, component, owner, group, link id, full/short link,
state, publication flag, role, created/checked/revoked timestamps and metadata.
`managed_link_actions` tracks requested/started/completed/result/error without
storing full link in results/logs. Workers claim pending actions with
conditional updates and restart-safe state; errors are explicit and bounded.

## Limits

Exact JSON response field names are based on pinned SimpleX Haskell/Kotlin
sources (`connLinkContact.connFullLink/connShortLink`, `groupLink.groupLinkId`,
`acceptMemberRole`) but require runtime validation against the pinned CLI in
CI/integration. See `docs/ARCHITECTURE.md`, `docs/SECURITY.md`.
