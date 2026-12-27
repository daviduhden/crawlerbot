# crawlerbot (Русский)

Краткий обзор на русском языке. Полная техническая документация — на
английском: [README.md](README.md), [INSTALL.md](INSTALL.md) и
[docs/README.md](docs/README.md).

- **Приложение на Python 3.12** (`bot.py` и панель FastAPI `web_ui.py`) в
  rootless Podman Compose; SimpleX Chat/SimpleXMQ собираются из закреплённых
  исходников.
- **Хранение**: по умолчанию crawlerbot использует обычный Python `sqlite3`
  (без прикладного шифрования SQLCipher; защищайте файл шифрованием
  хоста/тома). Профили SimpleX CLI используют сборку SQLite с поддержкой
  SQLCipher. PostgreSQL опционален (профиль `postgres`, отдельные базы и роли).
- **Сеть**: весь трафик SimpleX идёт только через Tor (fail-closed, внутренние
  сети). Установка и первая сборка образов требуют отдельного доступа в сеть
  (GitHub, Hackage/Cabal, GHCup, apt).
- **Сообщества (группы и каналы)**: проверенный тип, роли вступления
  (`member`/`observer`/`contributor`), несколько ссылок на сообщество, фильтры
  `type:`/`role:`, счётчик подписчиков канала при наличии данных.
- **Управляемые ссылки**: постоянный адрес frontend, экспорт текста/QR, явный
  отзыв/ротация и переиспользуемые ссылки сообществ только через официальные
  операции SimpleX и с разрешения оператора. Ссылки канала как Contributor
  требуют отдельного явного согласия.
- **Приватность**: OSINT по умолчанию отключён, настраиваемое хранение с
  документированными ограничениями (строки/ответы captcha и временные экспорты
  frontend не очищаются автоматически в конфигурации Compose по умолчанию),
  экспорт по белому списку полей, без телеметрии/CDN.
- **Языки**: `en-US`, `es-ES`, `ru-RU`, `zh-Hans` (`/language`).

Запуск: `./setup.sh`. См. [INSTALL.md](INSTALL.md), чтобы узнать требования,
особенности первой сборки и **как правильно включить аутентификацию панели**
(текущий Compose-файл сам по себе не монтирует пароль; без пароля локальный
обратный прокси или SSH-туннель считается loopback и тоже остаётся без
аутентификации; не открывайте панель без аутентификации и TLS).

Основные руководства: [бот](docs/user-guide/bot.md),
[панель](docs/user-guide/dashboard.md),
[эксплуатация](docs/administration/operations.md),
[конфигурация](docs/reference/configuration.md),
[PostgreSQL](docs/administration/postgresql.md),
[миграция](docs/administration/migration.md),
[ссылки и приглашения](docs/administration/invitations.md),
[безопасность](docs/security/README.md),
[приватность](docs/security/privacy.md) и
[разработка](docs/development/README.md).
