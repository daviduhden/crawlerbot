---
name: maintain-crawler
description: Maintain bot and web application boundaries, event processing, workers, CLI builders, request security and packaging sync.
---
# Crawler application maintenance

## When to use
Editing `bot.py` or `web_ui.py` event processing, commands, join queue,
workers, recovery/concurrency, SimpleX CLI builders, `/source`/media bounds,
web request security, or runtime module packaging.

## Procedure
1. Preserve boundaries: `bot.py` owns scraper/frontend event processing,
   commands, join queue/backoff, i18n dispatch, managed-link workers and
   pinned SimpleX CLI builders. `web_ui.py` is the FastAPI dashboard and must
   never read SimpleX credentials, identity stores or CLI databases; it uses
   the crawlerbot database/API only. Keep business logic out of SQL strings
   and presentation layers.
2. Event handling: distinguish DM, group, scraper and frontend events; prune
   group messages after processing and apply `DM_RETENTION_DAYS` to DMs.
   Treat unknown events as harmless no-ops, respect operator-ignored contacts,
   bans, admin decisions and rejections, and never derive CLI commands from
   raw message text. Use only official allowlisted SimpleX CLI command
   builders with validated tokens, structured `/_send ... json` payloads and
   structured API responses preferred over parsing human-facing text.
3. Join queue, workers and recovery: validate links before queueing, keep
   queue/backoff and retry bounds, enforce one active managed link per
   identity/community, and use idempotent asynchronous actions in
   `managed_link_actions`. Wrap multi-statement writes in
   `db.transaction(conn)`. Serialize/bound CLI command access, handle graceful
   shutdown and DB/CLI outages fail-closed, and recover an existing identity
   at startup—create only on explicit no-address response, never on timeout or
   database failure. Keep outbox/notification deduplication atomic.
   Never use mutable `profile:` hashes for group identity, automatic leaves,
   alias reassignment or ban propagation. Check periodic repair and backfill
   alongside event handling.
4. Bounds on `/source` and media: `/source` archives are public source only
   with bounded entry count/uncompressed size, path/zip-slip validation and
   exclusion of VCS, env, secret, database and key paths. Incoming file
   descriptors require positive bounded size, numeric `fileId` validation and
   a durable per-contact and global quota before auto-acceptance. Require
   matching single-use reservations for completion. Enforce media/captcha
   retention and gate member routes on both indexing flags.
5. Web security: enforce explicit Host allowlist, apply configured Basic auth
   to loopback/proxied clients too, require CSRF protection against
   browser-cached Basic credentials, set CSP and security headers, enforce
   `WEBUI_MAX_BODY_BYTES` without Content-Length bypass, and apply global and
   auth-failure rate limits. No credentials in web, no CLI DB access, no
   external CDNs/trackers, no secret or private-content logging. Open avatar
   and media basenames relative to their directory descriptors without
   following symlinks. Match the filename alphabet used by the bot and
   allow embedded spaces only in media. Reject unmatched names instead
   of rewriting them to a different file. Normalize against the configured
   absolute directory before taking the basename. Retain O_NOFOLLOW on
   both opens because a string check cannot guard against a rename.
   Keep the checked regular file open until streaming
   finishes or fails. Cover renames, range reads and conditional requests
   with synthetic fixtures. An ASGI receive fixture must yield control
   after the request body. Use a queue and bound the whole response with
   a timeout. Test both the pre-2.4 disconnect listener and 2.4 sends.
6. Packaging sync: every local Python module imported at runtime must appear
   in Dockerfile `COPY` lists and Compose bind mounts; keep Dockerfile copy
   lists, compose mounts and packaging tests synchronized. Verify module
   imports in CI image smoke steps instead of locally.

## Relevant files and canonical docs
`bot.py`, `web_ui.py`, `community_model.py`, `community_search.py`,
`managed_links.py`, `link_utils.py`, `db.py`, `security_utils.py`,
`net_utils.py`, `simplex_link_parser.py`, `Dockerfile*`, `podman-compose.yml`,
`tests/test_bot_logic.py`, `tests/test_web_api.py`,
`tests/test_web_ui_security.py`, `tests/test_packaging.py`.

Read [architecture](../../../docs/architecture/README.md),
[security overview](../../../docs/security/README.md),
[web API](../../../docs/reference/web-api.md) and
[commands](../../../docs/reference/commands.md). See
[container-hardening](../container-hardening/SKILL.md) and
[maintain-search](../maintain-search/SKILL.md) for adjacent policies.

## Mandatory requirements and common errors
Never access SimpleX CLI DBs/credentials from web, expose untrusted CLI
operations, log private content/secrets, add host networking or published
internal ports, weaken request limits/auth/CSRF/CSP, or modify SimpleX
DB/WAL/SHM/journal files. Do not add telemetry or external assets, do not
answer ignored contacts, and do not run test suites locally.

## Checks and acceptance
Static checks per [validation](../../guidelines/validation.md): Ruff,
`python3 -m py_compile`, `i18n.validate_catalogs()`,
`python3 scripts/ci/check-compose.py podman-compose.yml`, and YAML parsing.
Manual CI must run `unit-tests`, `postgres-integration`,
`simplex-integration`, `simplex-integration-postgres` and `containers`
(including packaging/import smoke checks); report those jobs rather than
claiming local execution. Acceptance: bounded workers and requests,
idempotent actions, no credential/web DB crossing, packaging tests passing.

## Limitations
Exact CLI JSON shapes, timeouts, concurrency and SimpleX smoke behavior need
integration CI against the pinned snapshot; browser CSRF/CSP behavior and
reverse-proxy/TLS deployment are runtime/operator concerns. Static review
cannot prove concurrency safety. Register the optional member index worker
only when enabled. Drain reader and auxiliary tasks after startup failure.
Check contact policy before automatic pagination and DM reindexing. Keep
Directory follow-ups scoped to scrape contacts. Reset reconnect delay only
after successful initialization. Keep offsets, filters, type
and sort together in a transaction. Pillow previews remain undeclared,
bot/web OSINT search fields differ; some multi-statement mutations run
outside `db.transaction(conn)`; token/link parser and dedup/merge paths have
known edge bugs.

## Maintenance & Continuous Learning
When event handling, command allowlists, worker/recovery flows, CLI builders,
request limits or packaging mounts change, update this skill and the relevant
[architecture](../../../docs/architecture/README.md),
[web API](../../../docs/reference/web-api.md),
[commands](../../../docs/reference/commands.md) and
[security](../../../docs/security/README.md) docs, plus packaging tests in CI.
Re-read [AGENTS.md](../../../AGENTS.md) and sibling skills first. Run
`perl scripts/validate-agent-knowledge.pl --scope worktree`, follow
[knowledge maintenance](../../guidelines/knowledge-maintenance.md), and report
the **Agent & Skills Synchronization** summary.
