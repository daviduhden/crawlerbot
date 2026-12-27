# Privacy

## Data categories and minimization

- Public community metadata: group/channel type, names, descriptions,
  member/subscriber counts when known, activity counts and authorized public
  links with explicit join role — indexed for catalog search. Hidden,
  banned/dont_join, deleted and duplicate groups are excluded from public
  search/browse, `/searchlink`, notifications and exports (administrators can
  still inspect them with explicit dashboard filters). Discovered and
  unpublished links stay internal; channel contributor links additionally need
  explicit contributor publication consent before any public surface.
- Private group information, one-time invite links, DMs and member rosters are
  not treated as public authorization. DMs retained for bounded period;
  full member indexing is opt-in OSINT only. Contact profile image data URIs
  are not stored in `contacts.image` (only bounded avatar files); ignored
  contacts receive no bot replies; member endpoints and OSINT temporary image
  routes are gated on `OSINT_ENABLED`. Received media copies and captcha
  captures follow
  `MEDIA_RETENTION_DAYS`/`CAPTCHA_RETENTION_DAYS`; temporary exports/source
  archives follow `EXPORT_MAX_AGE_HOURS`, and cached member avatar files follow
  `OSINT_RETENTION_DAYS` when OSINT is enabled. Legacy `contacts.image` data
  URIs are cleared on startup/contact update. `/source` validation rejects VCS,
  env/secret, database and key files from the public ZIP.
- Internal identifiers are used only for operations; avoid logging/exporting
  unnecessary IDs. Operational data guided by retention settings.

## OSINT and user protection

`OSINT_ENABLED=0` by default disables roster indexing and `/osint` + web member
APIs (including group member listing). Enabling requires explicit
policy/consent; operator opt-in does not replace consent of the people
affected. Retention pruning for previously collected member rows/avatars still
runs when OSINT is disabled so old data does not remain indefinitely.
Profile/PFP hashes are heuristic correlation, not anonymity.
Retention via `OSINT_RETENTION_DAYS` (default 90), `DM_RETENTION_DAYS`
(default 30), `MEDIA_RETENTION_DAYS` (default 30) and `CAPTCHA_RETENTION_DAYS`
(default 7). `/notify off all` removes
subscriptions, sent records and outbox; `/declinerank` clears ranking name and
opt-in. Leaderboard counts only non-failed submissions to discourage spam.

## Exports

`/exportdatabase` and dashboard `/api/exportdatabase` return versioned JSON
(`format`, `version` 2, communities with explicit allowlisted fields:
`community_type`, name/full_name/bio/description, `member_count` only when
known, public discovery/update dates and links with URL/community type/join
role). They exclude DMs, member identifiers, internal numeric IDs, credentials,
aliases and SimpleX CLI databases; exports include only visible communities and
active policy-compatible links explicitly authorized for publication
(`managed_links`), where channel contributor links additionally require
`contributor_publication_authorized`. Discovered/private/revoked links and
unauthorized contributor links never appear in exports, search results,
notifications, rankings or public APIs/QR; notifications require a matching
authorized public link. Group count limits, file permissions 0600, per-user
rate limit and stale-file pruning remain in force.

## Logging and notifications

Do not log private message text, invite links, passwords, tokens or keys;
links are logged only as short SHA-256 prefixes; `send_cmd` errors redacted.
Watchdog `ntfy` notifications are optional, aggregate-only, validated
topic/URL, no private content; without proxy they leave the host via clearnet
(operator choice; use self-hosted ntfy/proxy).

## Deletion/removal

Group ban/hide/delete controls and export filters support operator exclusion;
hiding or deleting a group in the dashboard purges its member-presence and
OSINT roster rows (best effort), and search/link indexes exclude hidden and
banned groups. Manual OSINT purge procedure documented in `docs/OPERATIONS.md`. Never claim
hashes anonymize people; do not expand tracking/correlation without consent.
