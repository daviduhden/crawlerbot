# crawlerbot (Español)

Resumen en español. La documentación técnica completa está en inglés:
[README.md](README.md), [INSTALL.md](INSTALL.md) y [docs/README.md](docs/README.md).

- **Aplicación Python 3.12** (`bot.py` y panel FastAPI `web_ui.py`) sobre Podman
  sin root; SimpleX Chat/SimpleXMQ se compilan desde fuentes fijadas.
- **Almacenamiento**: SQLite es el backend por defecto de crawlerbot (Python
  `sqlite3`, sin cifrado SQLCipher a nivel de aplicación; proteja el archivo con
  cifrado de host/volumen). Los perfiles del CLI de SimpleX usan su compilación
  SQLite con soporte SQLCipher. PostgreSQL es opcional (perfil `postgres`,
  bases y roles separados).
- **Red**: todo el tráfico SimpleX pasa por Tor con redes internas y fallo
  seguro. La instalación y la primera compilación de imágenes requieren acceso
  de red propio (GitHub, Hackage/Cabal, GHCup, apt).
- **Comunidades (grupos y canales)**: tipo verificado, roles de incorporación
  (`member`/`observer`/`contributor`), múltiples enlaces por comunidad, filtros
  `type:`/`role:`, contadores de suscriptores de canal cuando existen.
- **Enlaces gestionados**: dirección permanente del frontend, exportación de
  texto/QR, revocación/rotación explícita y enlaces reutilizables de comunidad
  solo mediante operaciones oficiales de SimpleX y autorización del operador.
  Los enlaces de canal como Contribuidor requieren consentimiento adicional.
- **Privacidad**: OSINT desactivado por defecto, controles de retención con
  limitaciones documentadas (las filas/respuestas de captcha y las
  exportaciones temporales del frontend no se limpian automáticamente en el
  Compose predeterminado), exportación con lista explícita de campos y sin
  telemetría/CDN.
- **Idiomas del bot y panel**: `en-US`, `es-ES`, `ru-RU`, `zh-Hans`
  (`/language`).

Inicio: `./setup.sh`. Consulte [INSTALL.md](INSTALL.md) para requisitos,
compilación inicial y **cómo activar correctamente la autenticación del panel**
(el archivo Compose actual no monta la contraseña por sí solo; sin contraseña,
un proxy inverso o túnel SSH local se considera loopback y también queda sin
autenticación; no exponga el panel sin autenticación y TLS).

Guías principales: [bot](docs/user-guide/bot.md),
[panel](docs/user-guide/dashboard.md),
[operaciones](docs/administration/operations.md),
[configuración](docs/reference/configuration.md),
[PostgreSQL](docs/administration/postgresql.md),
[migración](docs/administration/migration.md),
[invitaciones](docs/administration/invitations.md),
[seguridad](docs/security/README.md),
[privacidad](docs/security/privacy.md) y
[desarrollo](docs/development/README.md).
