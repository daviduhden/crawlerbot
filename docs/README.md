# crawlerbot documentation

This directory holds the documentation for bot users, operators and
developers.

## Start here

- **New operator**: [INSTALL.md](../INSTALL.md), then
  [operations](administration/operations.md) and
  [configuration reference](reference/configuration.md).
- **Bot user**: [user guide](user-guide/README.md) and
  [command reference](reference/commands.md).
- **Developer or contributor**: [development guide](development/README.md),
  [architecture](architecture/README.md) and
  [CONTRIBUTING.md](../CONTRIBUTING.md).

## User guide

- [User guide overview](user-guide/README.md)
- [Using the bot](user-guide/bot.md)
- [Using the web dashboard](user-guide/dashboard.md)

## Administration

- [Administration overview](administration/README.md)
- [Operations, backups and recovery](administration/operations.md)
- [Optional PostgreSQL](administration/postgresql.md)
- [Migrating crawlerbot data to PostgreSQL](administration/migration.md)
- [Managed links and invitations](administration/invitations.md)

## Architecture and development

- [Architecture](architecture/README.md)
- [Development guide](development/README.md)
- [Building SimpleX from pinned sources](development/building-simplex.md)
- [Localization](development/localization.md)
- [Repository security and maintainer workflow](development/repository-security.md)

## Security and privacy

- [Security policy and private vulnerability reporting](../.github/SECURITY.md)
- [Threat model, guarantees and limits](security/README.md)
- [Privacy and data handling](security/privacy.md)

## Reference

- [Reference overview](reference/README.md)
- [Chat commands](reference/commands.md)
- [Search syntax](reference/search.md)
- [Configuration and environment variables](reference/configuration.md)
- [Web dashboard HTTP API](reference/web-api.md)
- [Database schema and migrations](reference/database-schema.md)
- [Scripts and maintenance tools](reference/scripts.md)

## Documentation map

Some legacy documentation paths under `docs/` now redirect to the guides above
so links from issues, older commits and external pages continue to work. The
moved pages are:

| Legacy path | New location |
|---|---|
| `docs/ARCHITECTURE.md` | [architecture/README.md](architecture/README.md) |
| `docs/BUILDING.md` | [development/building-simplex.md](development/building-simplex.md) |
| `docs/CONFIGURATION.md` | [reference/configuration.md](reference/configuration.md) |
| `docs/DEVELOPMENT.md` | [development/README.md](development/README.md) |
| `docs/INVITATIONS.md` | [administration/invitations.md](administration/invitations.md) |
| `docs/LOCALIZATION.md` | [development/localization.md](development/localization.md) |
| `docs/MIGRATION.md` | [administration/migration.md](administration/migration.md) |
| `docs/OPERATIONS.md` | [administration/operations.md](administration/operations.md) |
| `docs/POSTGRESQL.md` | [administration/postgresql.md](administration/postgresql.md) |
| `docs/PRIVACY.md` | [security/privacy.md](security/privacy.md) |
| `docs/SECURITY.md` | [security/README.md](security/README.md) |
