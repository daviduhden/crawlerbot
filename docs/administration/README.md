# Administration

Guides for installing, operating, configuring and recovering a crawlerbot
deployment.

- [Installation](../../INSTALL.md) — host requirements, first-run setup,
  optional PostgreSQL selection and dashboard authentication wiring.
- [Operations](operations.md) — manager commands, logs, backups, restore,
  SimpleX snapshot updates, diagnostics, maintenance mode and retention.
- [Optional PostgreSQL](postgresql.md) — architecture, roles/databases, SCRAM,
  migrations, upstream SimpleX support and runtime limits.
- [Migration to PostgreSQL](migration.md) — migrating crawlerbot's own SQLite
  data, safety, dry-run and rollback.
- [Managed links and invitations](invitations.md) — permanent addresses,
  reusable community links, roles, publication authorization and consent.
- [Configuration reference](../reference/configuration.md) — environment
  variables, defaults, validation and dashboard security settings.
- [Building SimpleX from pinned sources](../development/building-simplex.md) —
  source manifests, toolchain pins, build and snapshot updates.

Related background:

- [Architecture](../architecture/README.md)
- [Security and privacy](../security/README.md)
- [Security policy and private vulnerability reporting](../../.github/SECURITY.md)
