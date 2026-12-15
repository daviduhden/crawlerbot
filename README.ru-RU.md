# crawlerbot (Русский)

Краткое руководство. Полная техническая документация — на английском:
[README.md](README.md) и `docs/`.

- SQLite/SQLCipher по умолчанию для crawlerbot и профилей SimpleX;
  PostgreSQL опционален (отдельные базы/роли и профиль Compose `postgres`);
  SimpleX Chat собирается из закреплённых исходников с SQLCipher и
  опциональной поддержкой PostgreSQL (`+client_postgres`).
- Весь трафик SimpleX идёт только через Tor (fail-closed, внутренние сети).
- Постоянные приглашения: стабильный адрес frontend, экспорт текста/QR,
  явный отзыв/ротация и переиспользуемые ссылки групп только при явной
  авторизации и правах администратора/владельца.
- Языки: `en-US`, `es-ES`, `ru-RU`, `zh-Hans` (`/language`).
- Приватность: OSINT по умолчанию отключён, ограниченное хранение, экспорт по
  белому списку полей, без телеметрии/CDN.

Запуск: `./setup.sh`. См. `docs/CONFIGURATION.md`, `docs/OPERATIONS.md`,
`docs/POSTGRESQL.md`, `docs/MIGRATION.md`, `docs/INVITATIONS.md`,
`docs/LOCALIZATION.md`, `docs/BUILDING.md`, `docs/SECURITY.md`,
`docs/PRIVACY.md`, `docs/DEVELOPMENT.md`.
