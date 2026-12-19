# crawlerbot

An open-source, self-hosted **SimpleX Chat group crawler** with a bot
interface, a multilingual web dashboard, SQLite/SQLCipher storage with optional
PostgreSQL, managed permanent invitations and Tor-only SimpleX networking.

crawlerbot joins SimpleX groups it discovers through invite links, indexes
their public metadata (name, descriptions, activity) and lets people search
the catalog by chatting with the bot. A built-in dashboard gives the operator
visibility and control over the crawl.

## Highlights

- **SQLite/SQLCipher default backend** for crawlerbot and both SimpleX Chat
  profiles, with **optional PostgreSQL** (separate databases/roles, Compose
  profile `postgres`, transaction helper, and manual CI tests/builds for both
  bot and SimpleX client backends).
- **SimpleX Chat built from pinned source snapshots** with SQLCipher-capable
  SQLite by default; optional PostgreSQL uses upstream `+client_postgres`.
  SimpleXMQ is pinned at the exact commit required by SimpleX Chat's
  `cabal.project`.
- **Tor-only SimpleX traffic** with fail-closed container networking, Tor DNS,
  and no clearnet fallback.
- **Community catalog (groups and channels)**: verified group/channel type,
  explicit join-role policy (`member`/`observer`/`contributor`), multiple
  links per community, `type:`/`role:` search filters, channel subscriber
  counts and a groups/channels dashboard view.
- **Permanent invitations**: stable frontend contact address, QR/text export,
  explicit operator revocation/rotation, and authorized reusable community
  links managed only through official SimpleX CLI operations. Channel
  contributor links need explicit additional consent and conflicts/rotations
  are never silent.
- **Internationalization**: English (en-US), Spanish (es-ES), Russian
  (ru-RU), Simplified Chinese (zh-Hans) for bot and web UI.
- **Privacy-first defaults**: OSINT member indexing disabled by default,
  bounded retention (DMs/media/captchas/exports), validated `/source` ZIP
  contents, explicit public export allowlist, no telemetry/CDN.
- **Hardened containers**: rootless Podman, non-root UIDs, read-only rootfs,
  capability drop, no-new-privileges, resource limits, internal networks.
- **Explicit optional SQLite-to-PostgreSQL migration tool** for crawlerbot's
  own data with `--dry-run`, idempotency and verification.

## Requirements

- Linux host with rootless [Podman](https://podman.io/) and `podman-compose`
  (or `podman compose`)
- ~2 GB RAM and a few GB of disk for a small instance
- Outbound internet access via Tor (the Tor container is the only service on
  the external `egress` network)
- Python 3.12+ for helper tools/tests

## Quick start

```bash
./setup.sh
```

`setup.sh` creates data directories and local secret files in `secrets/`
(mode 0600, gitignored), prepares the optional PostgreSQL/secret directories,
builds images from pinned source snapshots (SQLite/SQLCipher by default) and
starts the stack.

Then:

1. Open the dashboard locally at <http://127.0.0.1:8000> (loopback bind only).
   Use **Managed permanent links** to retrieve the bot address, export text
   or download a QR code.
2. Review the source snapshots with `./update-simplex.sh --show`.
3. Feed group links by DM to the bot or via `/add <link>`.

Never expose the dashboard without setting `WEBUI_PASSWORD_FILE` (or
`WEBUI_PASSWORD`) and a TLS reverse proxy/SSH tunnel. When a password is
configured it is required for loopback clients too (preventing proxy/tunnel
bypass); Host headers are validated against `WEBUI_ALLOWED_HOSTS` (default
loopback hostnames).

## Commands

| Command | Description |
|---|---|
| `<keyword>` | Search communities (`AND`/`OR`/`NOT` with parentheses, `"exact phrase"`, `type:group\|channel`, `role:member\|observer\|contributor`, `-regex`, `-filterresults`, `-hidedead`) |
| `/add link` | Submit a group or channel link |
| `/groups [query]`, `/channels [query]` | Browse or search only groups/channels |
| `/new [groups\|channels]`, `/all`, `/next`, `/fastview [groups\|channels]`, `/hot [groups\|channels]` | Browse the catalog |
| `/searchlink link` | Find a community by link (or add it) |
| `/osint username` | Member search (only with `OSINT_ENABLED=1`) |
| `/notify query` | Saved search notifications with `type:`/`role:` filters, only for matching authorized public links |
| `/rank`, `/acceptrank`, `/declinerank`, `/setnamerank` | Opt-in leaderboard |
| `/requestlink` | Get the permanent frontend address |
| `/exportdatabase` | Versioned public catalog export |
| `/source` | Send the crawlerbot GitHub source ZIP in a 1-to-1 chat (fetched through Tor) |
| `/language [en-US\|es-ES\|ru-RU\|zh-Hans]` | Change your bot language |
| `/help` | Help message |

## Documentation

- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
- [docs/CONFIGURATION.md](docs/CONFIGURATION.md)
- [docs/OPERATIONS.md](docs/OPERATIONS.md)
- [docs/POSTGRESQL.md](docs/POSTGRESQL.md)
- [docs/MIGRATION.md](docs/MIGRATION.md)
- [docs/INVITATIONS.md](docs/INVITATIONS.md)
- [docs/LOCALIZATION.md](docs/LOCALIZATION.md)
- [docs/BUILDING.md](docs/BUILDING.md)
- [.github/SECURITY.md](.github/SECURITY.md) security policy and private vulnerability reporting
- [docs/SECURITY.md](docs/SECURITY.md)
- [docs/PRIVACY.md](docs/PRIVACY.md)
- [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md)
- [AGENTS.md](AGENTS.md) and `.agents/skills/` for development agents.

Localized quick starts: [Español](README.es-ES.md) · [Русский](README.ru-RU.md) · [简体中文](README.zh-Hans.md).

## License

MIT — see [LICENSE](LICENSE). SimpleX Chat/SimpleXMQ are projects by SimpleX
Chat Ltd; this project is not affiliated with them.
