# crawlerbot (Español)

Guía rápida en español. La documentación técnica completa está en inglés en
[README.md](README.md) y `docs/`.

- Backend SQLite/SQLCipher por defecto para crawlerbot y los perfiles SimpleX,
  con PostgreSQL opcional (bases y roles separados y perfil de Compose
  `postgres`); SimpleX Chat se compila desde snapshots fijados con SQLCipher y
  soporte PostgreSQL opcional (`+client_postgres`).
- Todo el tráfico de SimpleX pasa por Tor con redes internas y fallo seguro.
- Comunidades (grupos y canales): tipo verificado, roles de incorporación
  (`member`/`observer`/`contributor`), múltiples enlaces por comunidad,
  filtros `type:`/`role:`, contadores de suscriptores de canal y vista web de
  grupos/canales.
- Invitaciones permanentes: dirección estable del frontend, exportación de
  texto/QR, revocación/rotación explícita y enlaces de comunidad reutilizables
  solo con autorización administrativa y permisos de administrador/owner. Los
  enlaces de canal como Contribuidor requieren consentimiento adicional
  explícito; los conflictos y rotaciones nunca son silenciosos.
- Idiomas del bot y panel: `en-US`, `es-ES`, `ru-RU`, `zh-Hans` (`/language`).
- Privacidad: OSINT desactivado por defecto, retención acotada, exportación con
  lista explícita de campos y sin telemetría/CDN.

Inicio: `./setup.sh`; consulte `docs/CONFIGURATION.md`, `docs/OPERATIONS.md`,
`docs/POSTGRESQL.md`, `docs/MIGRATION.md`, `docs/INVITATIONS.md`,
`docs/LOCALIZATION.md`, `docs/BUILDING.md`, `docs/SECURITY.md`,
`docs/PRIVACY.md` y `docs/DEVELOPMENT.md`.
