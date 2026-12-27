# crawlerbot

A free, self-hosted **SimpleX community crawler, search bot and web dashboard**.
crawlerbot indexes public group and channel metadata discovered through invite
links, lets people search that catalog by messaging the bot, and gives the
operator a local dashboard for moderation, invitations and catalog policy.

The application is written in **Python 3.12** (`bot.py` and the FastAPI
dashboard in `web_ui.py`) and runs as a rootless Podman Compose stack. SimpleX
Chat and SimpleXMQ are built from pinned upstream source snapshots inside the
container image; crawlerbot itself contains no Haskell code.

## What it does

- **Community catalog** for SimpleX groups and channels, including verified
  community type, join-role policy (`member`, `observer`, `contributor`),
  multiple stored links per community, `type:`/`role:` search filters and
  channel subscriber counts when the upstream report provides them.
- **Chat search and commands** in one-to-one messages: keyword and boolean
  search, browsing, link submission, saved-search notifications, reporting,
  opt-in leaderboard, language selection, public catalog export and source ZIP.
- **Web dashboard** for catalog and queue visibility, captcha handling,
  contact controls, maintenance mode, broadcasts, and explicit management of
  permanent addresses and reusable community links.
- **Privacy-conscious defaults**: member search (OSINT) is disabled by default;
  DMs, media, OSINT rows and captcha capture images have configurable retention
  controls with documented gaps (captcha pending rows/answers and frontend
  temporary exports are not automatically pruned under default Compose); public
  exports use an explicit field allowlist and authorized public links only; no
  telemetry, trackers or external CDN assets are included.
- **Hardened deployment**: rootless Podman, read-only root filesystems,
  non-root UIDs, dropped capabilities, no-new-privileges, resource limits,
  internal-only service networks and fail-closed Tor-only SimpleX traffic.
- **Supported storage**: SQLite by default for crawlerbot and the SimpleX CLI
  profiles, with an optional PostgreSQL profile using separate databases and
  least-privilege roles.
- **Localization**: English (`en-US`), Spanish (`es-ES`), Russian (`ru-RU`) and
  Simplified Chinese (`zh-Hans`) catalogs for the bot and dashboard.

## Architecture at a glance

| Component | Purpose |
|---|---|
| `tor` | Only service on the external `egress` network; provides SOCKS5 and DNS for SimpleX traffic |
| `simplex-cli` / `crawler-bot` | Scraper profile: joins submitted communities and indexes public metadata |
| `simplex-cli-frontend` / `crawler-bot-frontend` | Frontend profile: handles DMs, commands, notifications and managed links |
| `web-ui` | FastAPI dashboard bound to host loopback (`127.0.0.1:8000`) |
| `postgres` | Optional PostgreSQL 17 behind Compose profile `postgres`; no published port |

crawlerbot's default database is plain SQLite via Python's standard `sqlite3`
module at `bot-data/crawler.db`; it does **not** apply application-level
SQLCipher encryption, so protect that file through host or volume encryption.
The upstream SimpleX CLI profiles use their SQLCipher-capable SQLite build by
default (no passphrase is injected by the entrypoint; at-rest protection still
depends on host/volume encryption). See
[docs/architecture/README.md](docs/architecture/README.md) and
[docs/administration/postgresql.md](docs/administration/postgresql.md).

## Requirements

- Linux host with rootless [Podman](https://podman.io/) and `podman-compose`
  (or `podman compose`)
- `python3` and `curl` for `setup.sh` and helper tooling
- Runtime sizing: roughly 2 GB RAM and a few GB of disk for a small instance.
  The **first image build** compiles SimpleX Chat/SimpleXMQ from source with
  GHC/Cabal and takes considerably longer and needs more temporary disk.
- **Runtime network**: SimpleX traffic is Tor-only and fail-closed after the
  stack starts. Host setup and image builds need separate network access
  (GitHub, Hackage/Cabal, GHCup and Ubuntu apt). Optional host-side `ntfy`
  alerts also leave the host directly unless you configure a proxy.
- Optional PostgreSQL runs only when enabled with the `postgres` Compose profile
  and explicit backend environment variables; see
  [docs/administration/postgresql.md](docs/administration/postgresql.md).

## Quick start

```bash
./setup.sh
```

`setup.sh` creates local data directories and owner-only secret files under the
gitignored `secrets/` directory, verifies the pinned SimpleX source manifests,
builds the images and starts the stack. It creates PostgreSQL secret files even
when the optional profile is off; it creates `secrets/webui_password` only if
`WEBUI_PASSWORD` is set, and Compose wiring is still required before dashboard
authentication is active.

After startup:

1. Open the dashboard locally at <http://127.0.0.1:8000>. The dashboard
   publishes only on host loopback and reads only crawlerbot's database — never
   SimpleX credentials or CLI databases.
2. Use **Managed permanent links** in the dashboard to retrieve the frontend
   bot address, export it as text or download a QR code.
3. Send `/help` to the bot in a direct message, or send a group/channel invite
   link (or `/add <link>`) to queue it for indexing.
4. Check stack status and source pins with `./manager.sh status` and
   `./update-simplex.sh --show`.

### Dashboard access and authentication

The dashboard is intended for loopback access first. Use an SSH tunnel or a TLS
reverse proxy for remote access; set `WEBUI_ALLOWED_HOSTS` to the proxied
hostname so the Host allowlist accepts it.

Never expose the dashboard without a password and TLS. Without a configured
password, a local reverse proxy or forwarded tunnel connects from loopback and
is treated as passwordless; the Host allowlist is not authentication. Configure
a password before exposing the dashboard through any proxy, tunnel or remote
route. The application accepts `WEBUI_PASSWORD_FILE` (preferred) or
`WEBUI_PASSWORD`, and enforces a configured password for loopback and proxied
clients too. **Current Compose wiring gap:**
`podman-compose.yml` leaves those environment variables commented out and does
not mount `secrets/webui_password` into `web-ui`, so setting
`WEBUI_PASSWORD_FILE` in the shell alone is not enough. Follow the exact
compose edit/override steps in [INSTALL.md](INSTALL.md#dashboard-authentication)
before enabling authentication. Also see
[docs/security/README.md](docs/security/README.md) for the full exposure
guidance.

## Documentation

Full documentation is organized by audience in [docs/README.md](docs/README.md).

- **Install and operate**: [INSTALL.md](INSTALL.md),
  [operations](docs/administration/operations.md),
  [configuration reference](docs/reference/configuration.md),
  [PostgreSQL](docs/administration/postgresql.md),
  [migration](docs/administration/migration.md),
  [managed links and invitations](docs/administration/invitations.md).
- **Use the bot and dashboard**: [user guide](docs/user-guide/README.md),
  [bot guide](docs/user-guide/bot.md),
  [dashboard guide](docs/user-guide/dashboard.md),
  [command reference](docs/reference/commands.md),
  [search syntax](docs/reference/search.md).
- **Build and develop**: [architecture](docs/architecture/README.md),
  [development guide](docs/development/README.md),
  [SimpleX source builds](docs/development/building-simplex.md),
  [localization](docs/development/localization.md),
  [reference](docs/reference/README.md).
- **Security and privacy**: [security policy and reporting](.github/SECURITY.md),
  [threat model](docs/security/README.md),
  [privacy](docs/security/privacy.md),
  [repository security](docs/development/repository-security.md).
- **Contribute**: [CONTRIBUTING.md](CONTRIBUTING.md) and
  [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md).

Localized overviews: [Español](README.es-ES.md) · [Русский](README.ru-RU.md) ·
[简体中文](README.zh-Hans.md). The complete guides are maintained in English.

## License and acknowledgements

MIT — see [LICENSE](LICENSE). SimpleX Chat and SimpleXMQ are upstream projects
by SimpleX Chat Ltd; this project is not affiliated with them. License files for
the pinned upstream components are included in the SimpleX CLI runtime image.
