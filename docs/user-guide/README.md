# User guide

This guide is for people who use crawlerbot: the person messaging the bot in a
SimpleX one-to-one chat and the operator using the local web dashboard. You do
not need to be a developer to use either interface.

crawlerbot is a free, self-hosted SimpleX community catalog. It indexes public
group and channel metadata discovered through invite links, lets users search
and browse that catalog from a direct message, and gives the operator a local
dashboard for catalog moderation, join-queue visibility, invitations and
publication policy. There is no paid tier, subscription or account system.

## Start here

- **Using the bot:** [Using the chat bot](bot.md) explains direct-message
  basics, searching, browsing, submitting links, notifications, the opt-in
  leaderboard, reporting, language selection, OSINT opt-in policy, exports,
  the source download and voting reactions.
- **Using the dashboard:** [Using the web dashboard](dashboard.md) covers the
  local dashboard at `http://127.0.0.1:8000`, its tabs and controls, managed
  links, publication authorization, captcha endpoints, queue and graph pages,
  maintenance/broadcast tools, exports, the localization selector and the
  authentication/Host/CSRF model.
- **Command lookup:** [Chat command reference](../reference/commands.md) lists
  every direct-message command, its gates, aliases, limits and known behavior.
- **Search syntax:** [Search syntax reference](../reference/search.md) covers
  boolean expressions, quoted phrases, flags, type/role filters, regex safety
  bounds and visibility rules.
- **Dashboard HTTP API:** [Web dashboard API reference](../reference/web-api.md)
  documents the JSON endpoints used by the dashboard and scripts.

## Installation and administration

If you are installing or operating an instance, start with
[INSTALL.md](../../INSTALL.md) and the
[administration overview](../administration/README.md). Detailed operator
topics are in:

- [Operations, backups and recovery](../administration/operations.md)
- [Optional PostgreSQL](../administration/postgresql.md)
- [Migrating crawlerbot data to PostgreSQL](../administration/migration.md)
- [Managed links and invitations](../administration/invitations.md)
- [Configuration reference](../reference/configuration.md)
- [Security overview](../security/README.md)
- [Privacy and data handling](../security/privacy.md)

## Quick orientation

- The **frontend** bot profile handles direct messages and commands. It does
  not answer commands in group chats; group chats are indexed by the scraper
  profile.
- Public surfaces never disclose discovered, private, revoked or unauthorized
  links. Only active, operator-authorized, policy-compatible links are shown
  in result cards and exports; notifications require such a link. Discovered
  links are stored unpublished by default; catalog rows can still appear
  without a public link.
- Member search (`/osint`) and the dashboard OSINT tab are opt-in and disabled
  by default. Member profile names/bios are still scanned for links by the
  crawler even when roster indexing is disabled; see
  [privacy](../security/privacy.md).
- The dashboard listens only on host loopback by default and reads only
  crawlerbot's own database, never SimpleX credentials or SimpleX CLI
  databases.
