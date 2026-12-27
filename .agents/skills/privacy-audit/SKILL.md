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
3. Check exports use explicit allowlists (v2 `crawlerbot-groups-export`:
   community type, name/descriptions, known member count, public dates, link
   URL/type/join role) and include only active policy-compatible links with
   publication_authorized. Channel contributor links additionally require
   contributor_publication_authorized; discovered/private/revoked links and
   unauthorized contributor links must stay out of search results,
   notifications, rankings, exports and public APIs/QR. Banned/dont_join,
   hidden, deleted and duplicate groups are excluded from public search,
   browse, `/searchlink`, notifications and exports; admin filters may still
   inspect them explicitly. Notifications require a matching authorized public
   link and per-community deduplication; never include DM/SimpleX DBs/tokens.
   Never log remote file names/captions/paths or raw CLI error payloads; redact
   before truncating and gate OSINT temporary media routes on OSINT enabled.
4. Enforce retention (`DM_RETENTION_DAYS`, `OSINT_RETENTION_DAYS`,
   `EXPORT_MAX_AGE_HOURS`, `MEDIA_RETENTION_DAYS`, `CAPTCHA_RETENTION_DAYS`) and
   validate incoming media/file descriptors are bounded, numeric-token checked
   and logged without filenames; and
   subscription deletion (`/notify off all`); OSINT retention pruning must run
   even when collection is later disabled so old member data does not persist. Do not answer ignored contacts;
   gate member endpoints on `OSINT_ENABLED`; validate `/source` archives exclude
   secrets/VCS/DB/key files.
5. Do not expand correlation of people; hashes are not anonymity.

## Relevant files
`bot.py`, `web_ui.py`, `community_model.py`, `managed_links.py`,
`config.py`, retention/prune code, export APIs, `docs/PRIVACY.md`.

## Mandatory requirements and common errors
Do not log untrusted content, add trackers/telemetry, expose full links or
unpublished/contributor-unauthorized channel links in results/notifications/
rankings/exports/public APIs/QR, or enable OSINT by default. Backups contain
identity/secrets and must be owner-only and include OSINT roster data when
present. Absent channel
subscriber counts stay `N/A` rather than being fabricated as zero. Redact
errors before logging.

## Checks and acceptance
Static grep for logs/exports, i18n/no-new-tracking review, test fixtures only.
Acceptance: data-minimized fields, explicit consent/publication flags, retention
documented and tested.

## Limitations
Operator policy and legal consent remain deployment responsibilities. See
`docs/PRIVACY.md`.

## Maintenance & Continuous Learning

Before completing a change in this scope, re-read this skill, the root
`AGENTS.md` and any affected sibling skills. When data retention, OSINT gates, exports, logging or notification fields change, update this skill and `docs/PRIVACY.md`/`docs/SECURITY.md`. Remove stale guidance and
avoid duplicating rules owned by another skill. Report the reviewed and updated
instruction files in the final **Agent & Skills Synchronization** summary.

Run `perl scripts/validate-agent-knowledge.pl --scope worktree` for local
changes or `--scope range --base <base-ref> --head HEAD` for committed ranges.
The structural validator and its contract tests are shared across repositories;
semantic relevance still requires review. See
`docs/agent-knowledge-validation.md`.
