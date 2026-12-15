# crawlerbot (Español)

Guía rápida en español. La documentación técnica completa está en inglés en
[README.md](README.md) y `docs/`.

- Backend PostgreSQL por defecto con bases y roles separados para crawlerbot,
  SimpleX scraper y SimpleX frontend; SimpleX Chat se compila desde snapshots
  fijados con soporte `+client_postgres`.
- Todo el tráfico de SimpleX pasa por Tor con redes internas y fallo seguro.
- Invitaciones permanentes: dirección estable del frontend, exportación de
  texto/QR, revocación/rotación explícita y enlaces de grupo reutilizables solo
  con autorización administrativa y permisos de administrador/owner.
- Idiomas del bot y panel: `en-US`, `es-ES`, `ru-RU`, `zh-Hans` (`/language`).
- Privacidad: OSINT desactivado por defecto, retención acotada, exportación con
  lista explícita de campos y sin telemetría/CDN.

Inicio: `./setup.sh`; consulte `docs/CONFIGURATION.md`, `docs/OPERATIONS.md`,
`docs/POSTGRESQL.md`, `docs/MIGRATION.md`, `docs/INVITATIONS.md`,
`docs/LOCALIZATION.md`, `docs/BUILDING.md`, `docs/SECURITY.md`,
`docs/PRIVACY.md` y `docs/DEVELOPMENT.md`.
