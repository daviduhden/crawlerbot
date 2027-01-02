# Web dashboard HTTP API

This reference summarizes the FastAPI routes implemented in `web_ui.py` for the
dashboard pages and scripts. It is grouped by area and focuses on request
parameters, limits and behavior; use the source for exact response schemas.
For the UI workflow, see [Using the web dashboard](../user-guide/dashboard.md);
for configuration variables, see the [configuration reference](configuration.md)
and [INSTALL.md](../../INSTALL.md).

## Security, middleware and limits

Every request passes through the security middleware:

- **Host allowlist:** `Host` must match `127.0.0.1`, `localhost`, `::1` or an
  entry in `WEBUI_ALLOWED_HOSTS` (comma-separated; hostnames only). Invalid
  Host → `400`.
- **Query/body limits:** query strings longer than 16,384 bytes → `414`;
  request bodies over `WEBUI_MAX_BODY_BYTES` (default 2 MiB, clamped
  1 KiB–64 MiB) → `413`, including chunked bodies counted by the ASGI
  middleware; invalid/negative `Content-Length` → `400`.
- **Rate limits (in-memory per process):** global per-client limit
  `WEBUI_RATE_LIMIT_PER_MINUTE` (default 600/minute) → `429`; failed Basic auth
  limit `WEBUI_AUTH_FAILURE_LIMIT` (default 20/minute) → `429`; buckets are not
  shared across multiple workers/processes.
- **Authentication:** loopback (`127.0.0.1`, `::1`, `localhost`, and
  `::ffff:127.0.0.1` after IPv4-mapped normalization) is passwordless only when
  no password is configured (or `WEBUI_ALLOW_LOOPBACK_NO_AUTH=1`). Non-loopback
  without a configured password → `403`. If `WEBUI_PASSWORD_FILE` or
  `WEBUI_PASSWORD` is configured, HTTP Basic auth is required for loopback too;
  the password comes from the configured file (an unreadable or empty file
  fails closed with `403 Authentication configuration unavailable`, without
  falling back to `WEBUI_PASSWORD`) or, when no file is configured, from the
  environment variable; username is ignored; missing/wrong credentials → `401`
  with `WWW-Authenticate: Basic realm="Restricted"`.
- **CSRF/same-origin:** `POST`, `PUT`, `PATCH`, `DELETE` require
  `X-Requested-With: XMLHttpRequest`; if `Origin` is present it must parse as
  http/https, use an allowlisted host, and match the request `Host` hostname
  (and port when explicit; reverse-proxy default 80/443 origins are accepted
  when Host has no explicit port). Failures → `403`.
- **Headers:** responses include `X-Content-Type-Options: nosniff`,
  `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`,
  `Permissions-Policy`, a self-only Content-Security-Policy (inline
  script/style allowed, images self/data/blob), `Cross-Origin-Opener-Policy:
  same-origin`, and `Cross-Origin-Resource-Policy: same-origin`. `/api/*`, `/`,
  `/queue` and `/graph` are `no-store`/`no-cache` by default; avatar/media
  responses use their own cache headers. Known limitations: the Origin check
  does not compare scheme and has port-normalization edge cases, CSP allows
  inline scripts/styles, and rate-limit buckets are per-process/in-memory and
  keyed by peer address (so clients behind a local reverse proxy can share a
  bucket).
- **Avatars and media:** use real directories for avatar and media roots.
  The dashboard accepts a single image basename and rejects symlinks at the
  root or file. Names use ASCII letters, digits, underscores, hyphens
  and non-leading dots. Media names may also contain embedded spaces.
  On Linux, keep `/proc/self/fd` available inside the web
  container. Streaming and byte-range requests use the open file descriptor
  so that renaming or replacing the image cannot redirect a pending response.
- The server binds `WEBUI_HOST` (default `127.0.0.1`) and `WEBUI_PORT` (default
  `8000`) with `proxy_headers=False`; forwarded client-IP headers are not
  trusted for loopback/remote decisions.
- Unless noted, API responses are JSON; pages/assets are self-hosted (no
  external CDN/fonts/trackers). The dashboard reads only the crawlerbot
  database (and OSINT sidecar in SQLite mode), never SimpleX CLI databases or
  credentials.
- **OSINT gate:** `OSINT_ENABLED=1` (with `MEMBER_INDEX_ENABLED`, the shared
  security config) enables member endpoints. When disabled: `/api/members`,
  `/api/osint`, `/api/group/{gid}/members` and `/api/member_history/...` return
  `403`; member avatar endpoints return `404`; `/api/recent_commands` omits
  `/osint` rows.

## Pages, assets and localization

| Route | Notes |
|---|---|
| `GET /` | Serves self-hosted `index.html` (dashboard shell). |
| `GET /queue` | Serves `queue.html` (link queue map) or a 404 fallback. |
| `GET /graph` | Serves `graph.html` (SMP server distribution) or a minimal fallback HTML message. |
| `GET /shared_styles.css`, `GET /chart-lite.js` | Self-hosted shared CSS/charting script. |
| `GET /i18n.js` | Serves the locale selector/DOM translation script. |
| `GET /api/i18n/locales` | `{default, locales}` for `en-US`, `es-ES`, `ru-RU`, `zh-Hans`. |
| `GET /api/i18n/{locale}` | `{locale, messages}` normalized catalog; unknown locale normalizes to `en-US`, non-default catalog load failures fall back to `en-US`, and failure to load the default catalog returns `404`. |
| `GET /media/{filename}` | Serves allowlisted image files from fixed data roots (`media-host`, `captcha_captures`, and OSINT send roots only when OSINT enabled); basename-only, no traversal/symlinks, extensions `png/jpg/jpeg/gif/webp/bmp`; missing → `404`. |

## Health, stats and analytics

| Method and path | Parameters / behavior |
|---|---|
| `GET /api/health` | Lightweight DB liveness check: `{"status":"ok","database":"ok","container_introspection":"disabled"}` or `503 {"status":"degraded","database":"error","error":"database unavailable"}`. No container-runtime/process introspection. |
| `GET /api/stats` | Cached ~8 s. Returns `stats` row fields plus derived counters (visible/joined/left/pending/review/duplicate group counts, link/queue counts, message/DM splits, active users 48h, online flag based on `last_ping <= 30s`) and simple-flat directory-import state from `directory_import_runs` (last run, running, 40-hour interval/next time, last status/new links/entries). Partial query failures add `stats_partial_error`; DB failure returns `error`/offline. |
| `GET /api/analytics?days=30` | `days` validated 1–90 (out-of-range → `422`). Returns `groups_by_date`, `messages_by_date` (from `group_activity`), `top_members` (joined groups by `member_count`, top 10) and `top_messages` (joined groups by 42-hour activity, top 10). |
| `POST /api/notifications/reset` | Returns current max message IDs for non-deleted canonical groups and non-hidden contacts, used by the client to seed "read" state. |

## Catalog and groups

| Method and path | Parameters / behavior |
|---|---|
| `GET /api/groups` | Query params: `q` (truncated to 200; shared boolean/NFKD search, parsed with `support_flags=False`; still honors `-regex`), `sort` (`recent` default, `popular`, `members`, `name`), `filter` allowlist (`active` default, `all`, `banned`, `dont_join`, `hidden`, `deleted_by_creator`, `captcha`; invalid falls back to `active`), `community_type` (`all`/empty or `group`/`channel`/`unknown`), `join_role` (member/observer/contributor/unknown; over authorized public links), `publication` (`published`/`unpublished`/empty), `limit` 1–10,000 default 2,000, `offset` 0–1,000,000. Returns group rows plus 42h activity, last/last-user message IDs, review labels/events, pending link status/error, like/dislike counts, multi-profile count, community type, bot effective role/admin flag, public roles/has-public-links, managed-link counts, display fields, labels. Search runs in Python over bounded SQL chunks with early stop. `captcha` filter returns `pending_review`/`pending_approval` rows with `has_directory_captcha=1`. |
| `GET /api/group/{gid}` | Group detail row with computed 42h activity, review fields, link status, display/review labels and role fields; excludes `status='deleted'`. Negative `gid` maps to a synthetic row from `submitted_links` (id = `-link_id`) with status/error and N/A metadata; missing → `404`. |
| `GET /api/group/{gid}/v` | Lightweight 16-char MD5 state signature (not authentication) of cluster rows, message count/max ID and alias-link count, plus canonical `gid`; used for 6-second live-update polling. |
| `GET /api/groups/{gid}/duplicates` | Canonical plus live duplicates for a group (resolves one hop), flags non-canonical active rows with `will_leave`; excludes deleted/deleted_by_creator. |
| `GET /api/group/{gid}/links` | All known links for the canonical group and siblings, deduplicated by link/group-link-id: primary, aliases, submitted links, and managed-link metadata (community type, join role, provenance, verification/availability, publication/contributor flags, `public_visible`). Negative ids return the single submitted link. Prefers short `/g#`/`/c#` links; keeps distinct group-link IDs as separate aliases. |
| `GET /api/group/{gid}/members` | **OSINT-gated (403 when disabled).** Members observed in the canonical group from `member_presence`, `limit` 1–1,000 default 300, pictures first, returns profile/PFP fields. |
| `GET /api/group/{group_id}/review-events` | Latest 50 `group_review_events` rows for the group. |
| `GET /api/group/{group_id}/messages` | `limit` 1–5,000 default 1,000; `profile_id` selects a duplicate local profile's `group_id`; negative `group_id` returns a synthetic system status row. Adds `file_url` for media; prepends pending/failed outbox rows from last 24 hours as negative-id synthetic Bot rows. |
| `DELETE /api/group/{gid}/messages` | Deletes stored messages for the group (not the group row/outbox). |
| `GET /api/messages` | `limit` 1–200 default 50, `before_id`, optional `group_id`/`contact_id`. With neither, returns the Live Feed: real incoming group messages only (`group_id IS NOT NULL`, sender not Bot/System/SafeIntent/SafeInternet, group not deleted), including duplicate profiles; ordered newest first. |
| `GET /api/link_feed` | `limit` 1–200 default 50. Recent submitted links with derived origin and coarse outcome/status, newest row per URL. |

## Group moderation and queue actions

| Method and path | Parameters / behavior |
|---|---|
| `POST /api/submit` | Body `{link}` (10–4,096 chars, NUL stripped); extracts first valid SimpleX group/channel link and canonicalizes it. Deduplicates exact and same short token; re-queues archived/paused (reset `group_id=NULL`) and failed/error links; reports already queued/processing/requested/connecting/connected without duplicating. Enforces active queue cap (`MAX_PENDING_LINKS=5000`) with `429`. New rows use submitter `web_ui` and increment `stats.total_submitted`; records discovered managed link. |
| `GET /api/queue` | Read-only aggregate counts by `submitted_links.status` plus error category keyword counts: `auth`, `blocked` (requires both `blocked` and `blockinfo`), `expired`, `timeout`, `transaction`, and `network` (matches `network` or `broker`); categories may overlap. |
| `GET /api/queue/links` | Query `status`, `limit` clamped 1–500 default 100, `offset` clamped 0–10,000,000, `search` (escaped substring over link/error/submitter, truncated 200), `sort` allowlisted (`id`, `link`, `status`, `attempts`, `last_error`, `submitted_by`, `submitted_at`, `processing_started_at`), `dir` (`asc` or `desc`). Returns `{links, total}`; default order is queue-stage priority then newest id. |
| `POST /api/transient-reset` | Re-queues `processing`/`error` rows whose `last_error` matches transient keywords (`timeout`, `network`, `socket`, `locked`, `transaction`) to `pending`, keeping attempts; returns `{reset}`. |
| `POST /api/retry-server-errors` | Resets all `failed_server` rows to `pending` with attempts 0; returns `{ok, reset}`. |
| `POST /api/group/{gid}/leave` | Queues `/_leave #<gid>` once if no pending/in-progress command exists and marks group `leaving` (never optimistic `left`); returns `{status:"leaving"}`. |
| `DELETE /api/group/{gid}` | Ban/Dont Join: queues leave when applicable, sets `status='dont_join'`, `banned=1`, `membership_status='blocked'`, deletes stored messages and purges member/OSINT correlation rows. |
| `POST /api/group/{gid}/unban` | Clears ban, sets `status='left'`, clears duplicate parent; manual rejoin still required. |
| `POST /api/group/{gid}/hide` | Sets `hidden=1` and purges member/OSINT correlation rows; `POST /api/group/{gid}/unhide` clears it. |
| `POST /api/group/{gid}/rejoin` | Queues primary link plus every validated alias/submitted backup newest-first as `manual_rejoin`; marks left/deleted rows `left`; returns queued/candidates or `400` when no known valid links, `404` if missing. |
| `POST /api/rejoin-left?limit=2000` | `limit` 1–5,000. Queues primary + alias + submitted candidates for canonical `status='left'` groups (oldest updated first), resetting eligible link statuses to `pending` with `auto_rejoin_left`; returns `{groups_touched, links_queued}`. |
| `POST /api/resend-knock-intro-all` | Clears `intro_sent_at` for `pending_review`/`pending_approval` groups whose intro is missing/errored; returns `{groups_reset}`. |
## Contacts, avatars, replies and chat send

| Method and path | Parameters / behavior |
|---|---|
| `GET /api/contacts` | Optional `last_seen` JSON map (max 65,536 chars; first 500 entries) and `limit` 1–2,000 default 500. Returns non-hidden contacts with last message/time, last user message id, linked submitter counts, accepted rank/name, ignored, rate-limit-exempt, closed timestamp and unread counts (server `read_state` wins; `last_seen` only fills contacts without a `read_state` row). |
| `GET /api/contact/{contact_id}/messages` | `limit` 1–5,000 default 1,000. Newest-first DM history with media `file_url` plus pending/failed outbox rows from last 24h as negative-id synthetic rows. |
| `DELETE /api/contact/{contact_id}/messages` | Deletes stored messages for the contact (not contact/outbox). |
| `DELETE /api/contact/{contact_id}` | Soft-hides contact (`hidden=1`); messages/row retained. Returns `{status:"ok"}`. |
| `POST /api/contact/{contact_id}/ignore` | Toggles `ignored` flag (returns `{status, ignored}` or 404). |
| `POST /api/contact/{contact_id}/rate-limit-exempt` | Toggles `contacts.rate_limit_exempt` (returns `{status, rate_limit_exempt}` or 404). |
| `GET/HEAD /api/avatar/contact/{contact_id}` | Serves contact avatar with ETag/`If-None-Match` (`304`), `204` when absent; supports HEAD. |
| `GET/HEAD /api/avatar/group/{group_id}` | Serves group avatar with ETag/`If-None-Match` (`304`), `204` when absent; supports HEAD. |
| `GET /api/avatar/member-file/{filename}` | **OSINT-gated (404 when disabled).** Serves `member_*` avatar basename inside avatar root; invalid/bad basename → `400`/`204`. |
| `GET /api/avatar/member/{member_id:path}` | **OSINT-gated (404 when disabled).** Resolves latest `member_presence.image_file` for raw member ID (path may contain base64 `=`); `204` when absent, invalid → `400`, errors → `500`. |
| `POST /api/reply` | Body `{contact_id?, group_id?, text}`: `text` 1–4,096 chars, NUL stripped, not whitespace-only; contact takes precedence over group; target ref built server-side (`@<id>`, `#<gid>`, or `#<gid>(_support)` for pending review/approval); inserts into `outbox`; returns queued or `400`. |
| `POST /api/chat/send` | Body `{target, text}`: target must match `^[@#][0-9]{1,20}(\(_support\))?$` (max 80 chars), text non-empty max 4,096 chars/NUL stripped. Rewrites plain group refs for knocking groups to support scope; inserts outbox row. |
| `POST /api/broadcast_dm` | Body `{message}` non-empty max 4,096 chars/NUL stripped. Snapshots up to 5,000 active contacts (`hidden=0`, not ignored, not closed), creates `broadcasts` row (`pending` or `queued` if one is pending/running) and one pending `outbox` row per contact with `broadcast_id`; returns `{ok, queued, broadcast_id, status, message}` or `400`. |
| `GET /api/broadcast_dm/progress` | Returns current running broadcast progress (`percent`, `total`, `sent`, `failed`, `started_at`, `queued_count`), pending `starting` state, or idle state. |
| `GET /api/read_state` | Returns `{ok: true, states: [...]}` with all `(chat_type, chat_id, last_seen_msg_id)` read-state rows. |
| `POST /api/read_state/{chat_type}/{chat_id}` | Body `{last_seen_msg_id}` (0–2^63-1); `chat_type` must be `contact`/`group`; monotonic upsert (only advances). |
| `POST /api/mark_all_read` | Writes monotonic read state for all contacts to their max non-Bot message id; returns `{ok, last_seen}` map. |
| `GET /api/recent_commands` | `limit` 1–500 default 100. Recent user `/osint` (only when OSINT enabled) and `/exportdatabase` messages with contact metadata, parsed args (first 200 chars), and inferred result count from the immediate bot reply for `/osint`; message text omitted from response. |
| `GET /api/dm-maintenance` | Returns `{enabled, message}` from flag/message files (default message if unset). |
| `POST /api/dm-maintenance` | Body `{enabled?: bool, message?: str}`; enabled toggles flag file, message max 2,000 chars persisted (empty/omitted preserves existing); returns status/enabled/message. Validation/type errors return `400`; file-write/toggle I/O failures return HTTP `200` with `{"status":"error", "error": ...}`. |

## Captchas

| Method and path | Parameters / behavior |
|---|---|
| `GET /api/captcha/pending` | Pending `captcha_pending` rows (id, group_id, image_path, text_hint, status, created_at, group_name) newest first. |
| `GET /api/groups/{gid}/captcha` | Latest pending captcha for a group with inline base64 `image_data_url` (PNG, max 5 MiB), or `{pending:false}` (with `error` when file missing/unreadable/too large). |
| `GET /api/captcha/{captcha_id}/image` | Serves captcha image PNG via `FileResponse`; `404` if missing/not found. |
| `POST /api/captcha/{captcha_id}/solve` | JSON `{answer}`: non-empty, NUL-stripped, max 1,000 chars. Writes a 0600 JSON flag file `<data dir>/captcha_answers/captcha_answer_<group_id>` for the bot answer worker and updates `captcha_pending` status `solved` with answer in `text_hint`; `400`/`404` errors. |
| `POST /api/captcha/{captcha_id}/skip` | Marks captcha `skipped`; returns `{ok:true}`. |
| `GET /api/captchas` | Recent messages that are captchas or belong to chats with a captcha in the last 24 hours, limit 100, with contact/group names and media `file_url`. |

## Managed links and permanent address

| Method and path | Parameters / behavior |
|---|---|
| `GET /api/managed-links` | Query `component` (`scraper`/`frontend`/none; invalid → 400), `group_id` (>=1), `include_revoked` (bool). Returns `links` (with normalized community type/role and computed `public_visible`), latest 50 `actions`, latest 200 `publications`. Read-only. |
| `POST /api/managed-links/actions` | Body `{component, action, group_id?, join_role?, contributor_publication_authorized?}`; `component` is `scraper` or `frontend`, `action` at most 64 characters. Frontend allows address actions (`refresh_address`, `create_address`, `rotate_address`, `revoke_address`); scraper allows group actions (`check_group_link`, `create_group_link`, `revoke_group_link`, `set_group_link_role`, `rotate_group_link`, `refresh_group_permissions`). Group actions require `group_id` except `refresh_group_permissions`; group actions also require a joined admin/owner role where applicable, `create_group_link` requires explicit publication authorization and verified community type, and role-changing/creating actions require an allowed `join_role`. Duplicate pending/processing action tuples return the existing `action_id` without enqueueing another row. `403` on permission errors, `400` on validation/conflict, returns `{ok, action_id, status:"queued"}`. |
| `POST /api/managed-links/{link_id}/publication` | Body `{authorized: bool, contributor_publication_authorized?: bool}`. Only for a managed group link; sets per-link publication flags; withdrawing publication clears contributor consent. Returns updated flags/type/role or `404`. |
| `POST /api/managed-groups/{component}/{group_id}/publication` | Body `{authorized: bool}`; sets explicit component/group publication authorization in `managed_group_publications` (invalid component → `400`), propagates `publication_authorized=1` to existing active managed group links when enabling, and clears publication plus contributor publication flags on those links when disabling. Does not create/revoke links. Returns `{ok, component, group_id, publication_authorized}`. |
| `GET /api/address?component=frontend` | `component` `frontend`/`scraper` (else 400). Returns active managed permanent address for the component, or falls back to legacy `stats.bot_address*` for frontend; if none `{available:false, component}`; otherwise `{available:true, component, full_link, short_link, state, last_checked_at}`. Read-only; creation/rotation/revocation are queued actions. |
| `GET /api/address/qr.svg?short=false` | Frontend permanent address as SVG QR code; `short=true` prefers short link then full; `404` when no address, `503` when optional `qrcode` dependency/generation unavailable; `Cache-Control: no-store`. Known inconsistency: unlike `/api/address`, the QR endpoint does not fall back to legacy `stats.bot_address*`, so a legacy-only address can return text but 404 for QR. |

## Public export

| Method and path | Parameters / behavior |
|---|---|
| `GET /api/exportdatabase` | Downloadable JSON attachment `groups-export.json`: `format: "crawlerbot-groups-export"`, `version: 2`, allowlisted `groups` limited to 5,000 non-hidden, non-banned, non-deleted/dont_join, non-duplicate communities. Each group has `community_type`, `name`, `full_name`, `bio`, `description`, `welcome_message` (empty), `member_count` (integer or null when unknown), `discovered_at`, `last_updated`, and `links` from active, operator-authorized public managed links (`url`, `community_type`, `join_role`). No private links, aliases, DMs, contacts, members, internal IDs or SimpleX data. |

## OSINT and member history

| Method and path | Parameters / behavior |
|---|---|
| `GET /api/members?q=...` | **OSINT-gated (403 when disabled).** `q` required min length 1, max 100 chars; `limit` 1–500 default 200. Case-insensitive substring match over display name (suffix-stripped), full name and bio across `member_presence` and the OSINT roster (same PostgreSQL DB or read-only SQLite sidecar), excluding hidden/banned/deleted groups. Groups into profiles by `(base name lowercased, bio, avatar content hash/no-PFP marker)`, computes missing avatar hashes lazily from disk, returns `primary_name`, `name`, `bio`, `has_bio`, image fields, `groups` (one per logical group, newest seen), `group_count`, `all_names`, `first_seen`, `last_seen`; sorted by group count then last seen. |
| `GET /api/osint?q=...` | Legacy alias for `/api/members` with the same parameters and gate. |
| `GET /api/member_history/{member_id:path}` | **OSINT-gated (403 when disabled).** `limit` 1–200 default 50; member_id max 300 chars (else 400); returns name/bio change rows excluding hidden/banned/deleted/dont_join groups. |

## Graph

| Method and path | Parameters / behavior |
|---|---|
| `GET /api/graph/data` | Group visible named non-deleted communities with a non-empty `group_link_id` (deduplicated by link ID, preferring joined rows and canonical `/g#`/`/c#` submitted links), extract SMP hostname from https or `simplex:`/`smp=` links, classify standard (`*.simplex.im`, `*.simplexonflux.com`) vs custom vs onion, return `{servers:[{server, count, is_custom, links:[{link, status, group_name, is_custom}], group_names}], total}` sorted by count descending then server. |

## Script/automation notes

- All mutating endpoints require `X-Requested-With: XMLHttpRequest` and are
  subject to the Host allowlist and global/auth rate limits; scripts must send
  the header (or use only GET endpoints) and Basic auth when configured.
- Endpoints only record operator intent/queue rows for managed links,
  broadcasts, replies and moderation; the bot workers perform the actual
  allowlisted SimpleX CLI operations. No endpoint accepts raw CLI commands.
- The application never introspects containers through Podman/Docker sockets;
  `/api/health` checks only database liveness and is subject to the same
  Host/auth middleware. Queue queries and transient resets close their
  connections on database errors. Captcha
  answer flag writes use the hardcoded `<data dir>/captcha_answers` path
  rather than `CAPTCHA_ANSWER_FLAG_DIR`.
