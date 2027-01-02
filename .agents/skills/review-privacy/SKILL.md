---
name: review-privacy
description: Review data minimization, OSINT opt-in, retention, exports, notifications, logging and user-consent boundaries.
---
# Privacy review

## When to use
New persistence fields, command responses, export/API fields, logging changes,
member indexing, media handling or notification features.

## Procedure
1. Classify data: public group metadata, private group info, DMs, internal IDs,
   member data, operational data and consented publication. Keep fields
   minimized to the purpose and never expand member correlation without
   explicit opt-in policy and consent; profile hashes are not anonymity.
2. Verify OSINT remains default-off (`OSINT_ENABLED=0`). With OSINT on and
   `MEMBER_INDEX_ENABLED=0`, check that member commands, API and media
   endpoints remain unavailable and passive events store no member profiles
   or avatars. OSINT retention pruning must still run when
   collection is later disabled so old member data does not persist. Never
   answer ignored contacts. Validate incoming media/file descriptors are
   bounded, numeric-token checked and logged without filenames or captions.
   Verify ignored and hidden contact checks, free space on both mounts,
   persistent rolling quotas and replay handling on both SQL backends.
3. Check exports use explicit allowlists (v2 `crawlerbot-groups-export`:
   community type, name/descriptions, known member count, public dates, link
   URL/type/join role) and include only active policy-compatible verified
   links with `publication_authorized`. Channel contributor links additionally
   require `contributor_publication_authorized`; discovered, private, revoked
   and unauthorized contributor links stay out of search results,
   notifications, rankings, exports, public APIs and QR codes. Banned,
   `dont_join`, hidden, deleted and duplicate groups are excluded from public
   search, browse, `/searchlink`, notifications and exports; admin filters may
   inspect them only explicitly.
4. Notifications require a matching authorized public link and per-community
   deduplication; never include DMs, SimpleX databases or tokens. Never log
   remote file names, captions or paths, raw CLI error payloads, messages,
   private links, DSNs or passwords; redact before truncating. Subscription
   deletion (`/notify off all`) and retention cleanup must remove stored
   notification state.
5. Enforce documented retention: `DM_RETENTION_DAYS`, `OSINT_RETENTION_DAYS`,
   `EXPORT_MAX_AGE_HOURS`, `MEDIA_RETENTION_DAYS` and
   `CAPTCHA_RETENTION_DAYS`. Validate `/source` archives as public source only
   with bounded entries/uncompressed size and exclusion of VCS, env, secret,
   database and key paths. Backups contain identity/secrets and must be
   owner-only and include OSINT roster data when present. Absent channel
   subscriber counts stay `N/A` rather than fabricated as zero.

## Relevant files and canonical docs
`bot.py`, `web_ui.py`, `community_model.py`, `managed_links.py`,
`config.py`, retention/prune code, export APIs,
`tests/test_managed_links.py`, `tests/test_web_ui_security.py`.

Read [privacy](../../../docs/security/privacy.md) and
[security overview](../../../docs/security/README.md). See
[invitation-management](../invitation-management/SKILL.md) for publication
consent and [maintain-crawler](../maintain-crawler/SKILL.md) for request/file
bounds.

## Mandatory requirements and common errors
Do not log untrusted content, add telemetry/trackers, expose full links or
unpublished/contributor-unauthorized channel links in results, notifications,
rankings, exports, public APIs or QR, or enable OSINT by default. Do not leave
old OSINT data after collection is disabled, emit file names/captions in logs,
answer ignored contacts, or bypass explicit publication/consent flags. Redact
errors before logging and never store secret values in action results.

## Checks and acceptance
Static review only per [validation](../../guidelines/validation.md): grep
logging/exports, i18n/tracking review, config/retention checks and synthetic
fixtures. Do not run tests locally; prepare fixtures and name required manual
CI jobs (`quality`, `unit-tests`, `postgres-integration`,
`simplex-integration`, `containers`). Acceptance: data-minimized fields,
explicit consent/publication flags enforced consistently, retention documented
and exercised by CI.

Keep the CLI child streams out of container logs. Upstream WebSocket
diagnostics can include complete commands. Preserve supervisor events.

## Limitations
Operator policy and legal consent remain deployment responsibilities. Static
inspection cannot prove actual deletion, backup contents or runtime data flow;
leave those to manual CI and operator verification without touching real data.
Do not hide known retention gaps documented in
[privacy.md](../../../docs/security/privacy.md): frontend export/source/
OSINT-send temp cleanup may not run under default Compose; captcha DB rows,
answers and flag files are not pruned; many operational tables and avatars
have no general expiry; member profile names/bios are still scanned for links
when OSINT is disabled. Check ignored contacts before crawler or Directory
pagination and skip replies if the policy lookup fails. Keep these limitations visible when changing retention or
cleanup behavior.

## Maintenance & Continuous Learning
When retention settings, OSINT gates, export allowlists, notification fields or
logging/redaction rules change, update this skill and
[privacy.md](../../../docs/security/privacy.md)/
[security overview](../../../docs/security/README.md), and check sibling
[maintain-search](../maintain-search/SKILL.md) and
[invitation-management](../invitation-management/SKILL.md) skills for shared
publication policy. Re-read [AGENTS.md](../../../AGENTS.md) first. Run
`perl scripts/validate-agent-knowledge.pl --scope worktree`, follow
[knowledge maintenance](../../guidelines/knowledge-maintenance.md), and report
the **Agent & Skills Synchronization** result.
