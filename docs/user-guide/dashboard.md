# Using the web dashboard

crawlerbot's dashboard is a self-hosted FastAPI web application backed by the
shared crawlerbot database. In the default Compose stack it is published only
on host loopback:

```
http://127.0.0.1:8000
```

The dashboard reads **only crawlerbot's own database** (`bot-data/crawler.db`
or the optional PostgreSQL crawlerbot database, plus the SQLite OSINT roster
sidecar when enabled). It never receives SimpleX credentials, SimpleX CLI
databases, or mounts into the SimpleX CLI data directories. The web container
is attached only to internal `web`/`db` networks and mounts `bot-data`, source
files, migrations, locales and the crawlerbot database secret. Pages and
assets are self-hosted: there are no external fonts, scripts, CDNs, trackers or
telemetry, and the Content-Security-Policy restricts content to `'self'` (plus
inline script/style and local images/data/blob). For the HTTP contract, see the
[web dashboard API reference](../reference/web-api.md).

## Authentication, Host allowlist and CSRF

- **Loopback first:** with no password configured, only literal loopback
  clients (`127.0.0.1`, `::1`, or `localhost`) may use the dashboard; direct
  non-loopback requests are rejected with `403`. A local reverse proxy or
  forwarded tunnel connects from loopback, so it is also passwordless without a
  configured password. Configure a password before any proxy, tunnel or remote
  exposure; the Host allowlist is not authentication.
- **Passwords:** configure `WEBUI_PASSWORD_FILE` (preferred; unreadable file
  fails closed) or `WEBUI_PASSWORD`. A configured password is enforced for
  loopback and proxied clients too, using HTTP Basic auth. The username is
  ignored; the password is compared in constant time. Failed Basic auth has a
  separate per-client rate limit (default 20/minute, `401`/`429`).
  `WEBUI_ALLOW_LOOPBACK_NO_AUTH=1` is an explicit local-development opt-out
  that disables the password requirement for loopback only; do not use it on a
  shared or exposed host.
- **Compose wiring caveat:** `podman-compose.yml` currently leaves
  `WEBUI_PASSWORD_FILE`/`WEBUI_PASSWORD` commented out and does not mount
  `secrets/webui_password` into `web-ui`. Setting the variable in the host
  shell alone is not enough. Follow the exact Compose edit/override steps in
  [INSTALL.md](../../INSTALL.md) before enabling dashboard authentication.
- **Host allowlist:** the `Host` header must match an allowlisted hostname.
  Defaults are `127.0.0.1`, `localhost`, `::1`; extend with
  `WEBUI_ALLOWED_HOSTS` (comma-separated) when using a reverse proxy or tunnel.
  DNS-rebinding-style requests with other Host headers get `400`.
- **CSRF/same-origin:** every state-changing request (`POST`, `PUT`, `PATCH`,
  `DELETE`) must carry `X-Requested-With: XMLHttpRequest` and, when an `Origin`
  header is present, be same-origin against an allowed host (default ports
  80/443 are accepted when `Host` has no explicit port). The dashboard's
  bundled pages add the header through a fetch wrapper.
- **Bounds:** query strings over 16 KiB get `414`; bodies over
  `WEBUI_MAX_BODY_BYTES` (default 2 MiB, including chunked requests) get
  `413`; a global in-memory per-client rate limit defaults to 600 requests per
  minute (`WEBUI_RATE_LIMIT_PER_MINUTE`); security headers (`nosniff`,
  frame deny, no-referrer, permissions policy, CSP, COOP/CORP) are applied to
  all responses; API/HTML responses are `no-store`.
- The server runs uvicorn with `proxy_headers=False`; forwarded client-IP
  headers are not trusted for the loopback/remote decision. Use an SSH tunnel
  or a TLS reverse proxy and follow [INSTALL.md](../../INSTALL.md) and the
  [security overview](../security/README.md) for remote access. Never expose
  the dashboard without a password and TLS.

## Views and tabs

The main page (`/`) has a collapsible system-stats header and five tabs:
**Dashboard**, **Groups**, **Live Feed**, **Contacts** and **OSINT Search**. A
top navigation bar links to **Groups** (`/`), **Queue** (`/queue`), **Graph**
(`/graph`) and **Stats** (toggles the header counters on the dashboard or
returns to it).

### Dashboard tab

- **Deploy Target:** paste a SimpleX group/channel invite link and submit it to
  queue a join via `/api/submit` (validated, deduplicated and bounded by the
  pending queue limit).
- **Analytics & Insights:** charts for groups discovered over time and daily
  message activity over a selectable range (7, 14, 30 or 90 days; default 30),
  top groups by member count, and most active groups in the last **42 hours**.
- **SimpleX Directory Import:** status panel for the periodic directory import
  (last run/status, entries scanned, new links, next run; UI text says a
  40-hour interval).
- **Bot Contact Link:** full and short permanent frontend address, click-to-copy
  and **Export text**, QR code image (`/api/address/qr.svg?short=true`), plus
  **Regenerate address** and **Revoke address** actions that enqueue official
  SimpleX operations.
- **Managed permanent links:** list of managed links with component
  (`scraper`/`frontend`), type, state, community type, join role, provenance,
  verification/availability state, publication authorization and contributor
  consent. Operators can enter a community ID, choose component and join role,
  and queue actions: refresh permissions, check link, authorize/unpublish,
  create reusable link, set link role, rotate link (revoke old), revoke reusable
  link, and per-link publish/unpublish/contributor-consent toggles. Actions are
  asynchronous requests executed by the owning bot component through official
  SimpleX CLI commands; the list shows the latest actions.

### Groups tab

- Sidebar search, sort (Most Recent, Most Popular (42h), Most Members, Name
  A-Z), status filter (Active groups, All, Dont Join, Hidden, Deleted by
  creator, Captcha verifications (Directory bot)), community type (All/Groups/
  Channels/Unknown), join role (Any/Member/Observer/Contributor over
  authorized public links) and publication filter (Any/Published/Not
  published). The **Rejoin ALL left** button queues primary and backup links
  for left groups (up to the requested limit, default 2,000, max 5,000).
- When no community is selected, the main pane shows the live link feed of
  recently received links and their outcomes.
- Selecting a community opens its message history (with multiple-profile
  selector when duplicate local profiles exist), group message composer
  (queued via outbox; sent only after client confirmation), **Clear** message
  history, and an **Info** pane with metadata, status/review banner, active
  profiles, links (live links separated from dead ones, with managed-link
  metadata and per-link publication/contributor toggles), member count, and
  actions: leave, force rejoin (tries primary and every known backup link),
  hide/unhide, Dont Join/ban, unban and resend knocking intro for pending-review
  groups (global button in the sidebar).
- Review states (`pending_review`, `pending_approval`, `connecting`, `left`,
  `deleted_by_creator`) are shown with badges/banners; members and activity are
  displayed as `N/A` while a join is pending/connecting.

### Live Feed tab

Shows the newest incoming group messages from the database (default limit 50),
including messages from duplicate local profiles so duplicate-join problems are
visible. Deleted groups and bot/system senders are excluded.

### Contacts tab

- Direct-message list with search, unread badges backed by server-side
  `read_state`, **All read**, and **Broadcast**.
- Selecting a contact opens direct-message history (including pending/failed
  outbox rows shown as waiting/not confirmed), a reply composer (queued to the
  outbox), **Clear** history, and an **Info** pane with contact metadata,
  contributed-link count, ignore/unignore toggle, rate-limit exemption toggle
  and **Hide Contact** (soft-hide). Recent `/osint` and `/exportdatabase`
  commands issued by users are shown in the activity strip for the contact.

### OSINT Search tab

Searches member profiles across groups by case-insensitive substring over
display name, full name and bio via `/api/members` when OSINT/member indexing is
enabled. Results are grouped by profile fingerprint. When
`OSINT_ENABLED=0` (default), the tab's requests return `403` and the UI shows
an error. Only enable member indexing where consent/privacy requirements are
met; see [Privacy and data handling](../security/privacy.md).

### Queue and Graph pages

- **Queue (`/queue`):** link queue status counts and error breakdown
  (`/api/queue`), a clickable flow map of link statuses, paginated link details
  (`/api/queue/links`), **Retry Server Errors** and **Reset Transient** buttons.
  Note that both buttons in the current page post to `/api/transient-reset`;
  the dedicated `/api/retry-server-errors` endpoint exists for resetting
  `failed_server` rows and can be called directly.
- **Graph (`/graph`):** SMP server distribution for visible named communities
  with a `group_link_id`, grouped/deduplicated by SMP host, classified as
  standard/custom/onion, with search and per-server group lists
  (`/api/graph/data`).

## Captchas

Captcha support is exposed through API endpoints rather than a dedicated
solving panel in the current dashboard HTML:

- Groups can be filtered to **Captcha verifications (Directory bot)** (pending
  `pending_review`/`pending_approval` communities marked
  `has_directory_captcha=1`).
- `GET /api/captcha/pending`, `GET /api/groups/{gid}/captcha` (inline base64
  image), `GET /api/captcha/{captcha_id}/image`, `POST
  /api/captcha/{captcha_id}/solve` (JSON `{"answer": ...}`, max 1,000 chars)
  and `POST /api/captcha/{captcha_id}/skip` implement pending-captcha listing,
  image retrieval and queuing an answer. Unsolved/solved/skipped status is
  recorded in `captcha_pending`; the bot's answer worker reads the queued flag
  file and sends the answer into the group's support chat. Note: the web writer
  uses the hardcoded `<data dir>/captcha_answers` path and does not honor
  `CAPTCHA_ANSWER_FLAG_DIR`; captcha rows/answers/flag files also have no
  automatic retention cleanup.
- `GET /api/captchas` lists up to 100 recent captcha-related messages, including
  messages from chats that sent a captcha in the last 24 hours and every stored
  `is_captcha` message.
- The localized catalog includes a `Captchas` tab label, but the current
  `index.html` does not render a separate captcha tab or interactive solver.
  Use the API endpoints directly or adapt the UI accordingly.

## Reports and moderation notes

- `/reportlisting` and `/report` from chat write per-contact entries to
  `user_reports`; they only filter that user's results when `-filterresults` is
  used and are not a global report queue. The current dashboard does not expose
  a report review list.
- Review/knocking events for a group are available via
  `GET /api/group/{group_id}/review-events` (latest 50) and are summarized in
  the group info/detail responses. Use the Groups info pane to leave, ban
  (Dont Join), unban, hide/unhide, force-rejoin and clear stored messages.
- Hidden/banned/deleted groups are removed from public search, exports,
  notifications, rankings and API catalog listings; hiding a group also purges
  its stored member/OSINT correlation rows.

## Managed permanent links and publication policy

- Permanent addresses and reusable group/channel links are created, refreshed,
  rotated and revoked only through official SimpleX operations. The dashboard
  records operator intent in `managed_link_actions`; the owning component's
  bot worker executes the allowlisted action and records the result. Links are
  never fabricated from operator input.
- Publication authorization is separate from link existence and membership:
  `GET /api/managed-links` shows `publication_authorized`,
  `contributor_publication_authorized`, verification/availability and computed
  `public_visible`. A public link must be active, have operator publication
  authorization, pass the verified community type/role policy and, for a
  channel `contributor` link (which grants posting rights), have the extra
  per-link contributor consent. Withdrawing publication clears contributor
  consent so stale consent is never retained.
- Discovery links are stored with provenance `discovered` and remain
  unpublished/unknown role until reconciled and explicitly authorized. One
  active managed link per identity/community is enforced in application logic;
  role changes and rotations are explicit actions (conflicts are rejected
  rather than silently replacing a link). Use **Revoke**/**Rotate** deliberately:
  rotation revokes the old link and the old SimpleX link cannot be restored.
  See [Managed links and invitations](../administration/invitations.md).

## Maintenance, broadcast, ignore and rate-limit controls

- **DM maintenance mode:** the header button/pane reads and writes
  `/api/dm-maintenance`. When enabled, real users' DMs receive only the chosen
  maintenance message (max 2,000 characters; defaults exist) instead of normal
  processing, at most once per user per 10 minutes. Scrape-only contacts and
  other bots still get normal scraping/pagination handling. This is separate
  from the file-based global maintenance notice flag that operators can create
  in the data directory.
- **Broadcast DM:** from Contacts, queue a message to all active contacts
  (`hidden=0`, not ignored, not closed; snapshots up to 5,000 contacts).
  Message text is limited to 4,096 characters and validated without becoming a
  CLI command. Broadcasts run one at a time via the frontend outbox; progress
  and queued count are shown in the modal and global progress bar.
- **Ignore contact:** toggles `contacts.ignored`; the bot skips normal replies
  and notifications/broadcasts for that contact. Known caveat: some automatic
  external-crawler pagination paths run before the ignore check, so an ignored
  contact matching those heuristics may still receive an automated command.
  **Hide contact** soft-hides the contact row (`hidden=1`) while retaining
  messages.
- **Rate-limit exemption:** toggles `contacts.rate_limit_exempt`, bypassing the
  bot's per-user rate limit for that contact. The current UI toast mentions
  "200 msg / 3 min"; that text is stale — the bot defaults are 250 messages per
  300 seconds for direct-message sends, 150/300 s for the incognito heuristic
  at pre-dispatch, and an 0.85 s global outbound throttle. See the
  [command reference](../reference/commands.md#rate-limits-and-delivery).

## Exports

- The dashboard exposes a downloadable public catalog JSON at
  `GET /api/exportdatabase` (attachment `groups-export.json`,
  `crawlerbot-groups-export` v2): allowlisted community metadata and active,
  operator-authorized public links only, limited to non-hidden, non-duplicate
  live communities (up to 5,000). Private invitations, aliases, DMs, contacts,
  member data, internal IDs and SimpleX data are excluded. Users can also get
  the same format from the bot with `/exportdatabase` (subject to its cooldown).
- Stored messages/media/temporary exports are subject to operator retention
  settings; check [Privacy and data handling](../security/privacy.md) before
  exporting or retaining data.

## Localization selector

`i18n.js` injects a locale selector into the top navigation. Supported
catalogs are `en-US` (default/fallback), `es-ES`, `ru-RU` and `zh-Hans`.
The choice is persisted in browser `localStorage` (`crawlerbot_locale`), with
browser-language fallback, and fetches `/api/i18n/{locale}` from the local
server (never an external translation service). Static shell labels and
marked elements are translated; some dynamically generated strings remain in
English. For the bot side, users change language with `/language`.

## High-level security checklist

1. Keep the default loopback binding (`127.0.0.1:8000`) or access it through an
   SSH tunnel/TLS reverse proxy; set `WEBUI_ALLOWED_HOSTS` for the proxied host.
2. If you enable a dashboard password, wire it through the Compose file and
   secret mount as documented in [INSTALL.md](../../INSTALL.md); a configured
   but unreadable password file fails closed.
3. Do not enable OSINT without consent/privacy review; it is off by default.
4. Review publication authorization and contributor consent per link; hidden
   and unauthorized links never appear publicly.
5. See the [web API reference](../reference/web-api.md) for endpoint-level
   limits and the [security overview](../security/README.md) for the threat
   model and residual risks.
