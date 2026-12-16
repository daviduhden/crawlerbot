# crawlerbot (Русский)

Краткое руководство. Полная техническая документация — на английском:
[README.md](README.md) и `docs/`.

- SQLite/SQLCipher по умолчанию для crawlerbot и профилей SimpleX;
  PostgreSQL опционален (отдельные базы/роли и профиль Compose `postgres`);
  SimpleX Chat собирается из закреплённых исходников с SQLCipher и
  опциональной поддержкой PostgreSQL (`+client_postgres`).
- Весь трафик SimpleX идёт только через Tor (fail-closed, внутренние сети).
- Сообщества (группы и каналы): проверенный тип, роли вступления
  (`member`/`observer`/`contributor`), несколько ссылок на сообщество,
  фильтры `type:`/`role:`, счётчик подписчиков канала и веб-представление
  групп/каналов.
- Постоянные приглашения: стабильный адрес frontend, экспорт текста/QR,
  явный отзыв/ротация и переиспользуемые ссылки сообществ только при явной
  авторизации и правах администратора/владельца. Ссылки канала как
  Контрибьютор требуют отдельного явного согласия; конфликты и замены никогда
  не выполняются молча.
- Языки: `en-US`, `es-ES`, `ru-RU`, `zh-Hans` (`/language`).
- Приватность: OSINT по умолчанию отключён, ограниченное хранение, экспорт по
  белому списку полей, без телеметрии/CDN.

Запуск: `./setup.sh`. См. `docs/CONFIGURATION.md`, `docs/OPERATIONS.md`,
`docs/POSTGRESQL.md`, `docs/MIGRATION.md`, `docs/INVITATIONS.md`,
`docs/LOCALIZATION.md`, `docs/BUILDING.md`, `docs/SECURITY.md`,
`docs/PRIVACY.md`, `docs/DEVELOPMENT.md`.
