# crawlerbot (Русский)

Краткое руководство. Полная техническая документация — на английском:
[README.md](README.md) и `docs/`.

- PostgreSQL по умолчанию с отдельными базами/ролями для crawlerbot,
  SimpleX scraper и SimpleX frontend; SimpleX Chat собирается из закреплённых
  исходников с `+client_postgres`.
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
