# Privacy

## Data categories and minimization

- Public group metadata: names, descriptions, member counts, activity counts,
  public group links — indexed for catalog search.
- Private group information, one-time invite links, DMs and member rosters are
  not treated as public authorization. DMs retained for bounded period;
  full member indexing is opt-in OSINT only.
- Internal identifiers are used only for operations; avoid logging/exporting
  unnecessary IDs. Operational data guided by retention settings.

## OSINT and user protection

`OSINT_ENABLED=0` by default disables roster indexing and `/osint` + web member
APIs. Enabling requires explicit policy/consent; profile/PFP hashes are
heuristic correlation, not anonymity. Retention via `OSINT_RETENTION_DAYS`
(default 90) and `DM_RETENTION_DAYS` (default 30). `/notify off all` removes
subscriptions, sent records and outbox; `/declinerank` clears ranking name and
opt-in. Leaderboard counts only non-failed submissions to discourage spam.

## Exports

`/exportdatabase` and dashboard `/api/exportdatabase` return versioned JSON
(`format`, `version`, groups with explicit allowlisted fields and links). They
exclude DMs, member identifiers, internal numeric IDs, timestamps, credentials
and SimpleX CLI databases; exports include only visible groups and active
group links explicitly authorized for publication (`managed_links`), with
group count limits, file permissions 0600, per-user rate limit and stale-file
pruning.

## Logging and notifications

Do not log private message text, invite links, passwords, tokens or keys;
links are logged only as short SHA-256 prefixes; `send_cmd` errors redacted.
Watchdog `ntfy` notifications are optional, aggregate-only, validated
topic/URL, no private content; without proxy they leave the host via clearnet
(operator choice; use self-hosted ntfy/proxy).

## Deletion/removal

Group ban/hide/delete controls and export filters support operator exclusion.
Manual OSINT purge procedure documented in `docs/OPERATIONS.md`. Never claim
hashes anonymize people; do not expand tracking/correlation without consent.
