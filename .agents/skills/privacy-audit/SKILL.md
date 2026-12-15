---
name: privacy-audit
description: Review data minimization, OSINT opt-in, retention, exports, logging and user-consent boundaries.
---
# Privacy audit

## When to use
New persistence fields, command responses, export/API fields, logging changes,
member indexing or notification features.

## Procedure
1. Classify data: public group metadata, private group info, DMs, internal IDs,
   member data, operational data, consented publication.
2. Verify OSINT remains default-off; minimize/redact private identifiers and
   never log messages, private links, credentials or DMs.
3. Check exports use explicit allowlists and include only authorized managed
   group links; never include DM/SimpleX DBs/tokens.
4. Enforce retention (`DM_RETENTION_DAYS`, `OSINT_RETENTION_DAYS`) and
   subscription deletion (`/notify off all`).
5. Do not expand correlation of people; hashes are not anonymity.

## Relevant files
`bot.py`, `web_ui.py`, `managed_links.py`, `config.py`, retention/prune code,
export APIs, `docs/PRIVACY.md`.

## Mandatory requirements and common errors
Do not log untrusted content, add trackers/telemetry, expose full links in
metrics/public exports, or enable OSINT by default. Redact errors before logging.

## Checks and acceptance
Static grep for logs/exports, i18n/no-new-tracking review, test fixtures only.
Acceptance: data-minimized fields, explicit consent/publication flags, retention
documented and tested.

## Limitations
Operator policy and legal consent remain deployment responsibilities. See
`docs/PRIVACY.md`.
