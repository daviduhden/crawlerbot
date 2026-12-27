# Installation

crawlerbot runs as a rootless Podman Compose stack. crawlerbot uses plain SQLite
via Python's standard `sqlite3` module by default (not application-level
SQLCipher-encrypted); both SimpleX Chat CLI profiles use the upstream
SQLCipher-capable SQLite build by default. PostgreSQL is optional. SimpleX
runtime traffic is Tor-only.

## Requirements

- Linux host (amd64 or arm64 for the pinned SimpleX source build) with
  rootless [Podman](https://podman.io/) and either the `podman-compose` binary
  or the `podman compose` provider. `setup.sh` accepts either, prefers
  `podman-compose`, and does not download installers. Configure rootless
  subuid/subgid mappings, user namespaces/keep-id UID mapping, cgroups v2 and
  rootless networking before starting; containers map UID 1000 (and UID 70 for
  PostgreSQL). On SELinux hosts, verify behavior of the shared `:Z` bind
  mounts instead of disabling SELinux globally.
- Host tools `bash`, `git`, `python3` (3.12+ recommended), `curl`, and GNU
  coreutils for the scripts/monitoring; optional monitoring tools are the
  `sqlite3` CLI for watchdog heartbeat stats and `flock` (util-linux) for
  `ws_check.sh` locking. `setup.sh` uses `python3` and `curl` to validate the
  pinned source manifests and fetch the upstream `cabal.project` for the
  compatibility check; `update-simplex.sh` also needs `git`.
- Internal static networks use four `/24` subnets inside `10.89.0.0/16`:
  `10.89.10.0/24` (`simplex_scraper`), `10.89.20.0/24` (`simplex_frontend`),
  `10.89.30.0/24` (`web`) and `10.89.40.0/24` (`db`), with fixed service
  addresses. Check for conflicts with host, VPN or other container networks
  before first start. Changing these addresses requires synchronizing
  `podman-compose.yml` service `ipv4_address`/`dns`/`TOR_*`/DSN values and
  `torrc` static `SocksPort`/`DNSPort` bindings.
- Runtime resources: roughly 2 GB RAM and a few GB of disk for a small
  instance, plus space for logs, media, exports and backups.
- Build resources and time: the first SimpleX Chat source build is much
  heavier and slower than normal startup. It installs the pinned GHC/Cabal
  toolchain and compiles SimpleX Chat and SimpleXMQ from source, so allow
  substantial CPU, RAM, disk and time for that build; later rebuilds reuse
  layers where possible.
- Network: `setup.sh` and image builds perform clearnet HTTPS downloads from
  GitHub, Hackage/Cabal/GHCup, PyPI and distribution package mirrors (for
  example the compatibility check fetches `raw.githubusercontent.com`). This
  build-time activity is separate from runtime policy: SimpleX CLI containers
  are attached only to internal networks and all SimpleX traffic traverses the
  Tor container, with no clearnet fallback.
- Optional monitoring: host-side ntfy notifications from `ws_check.sh` and
  `sx_watchdog.sh` use clearnet HTTPS to `https://ntfy.sh` or a self-hosted
  URL unless `NTFY_PROXY` routes those requests through a proxy.

## First-run setup

From the repository root:

```bash
./setup.sh
```

`setup.sh` performs four steps:

1. **Create directories and secrets.** It creates `simplex-data/`,
   `simplex-data-frontend/`, `bot-data/` (including `exports/` and `avatars/`),
   `logs/`, `logs-frontend/`, `secrets/` and `postgres/init/`, with owner-only
   permissions on sensitive directories. It generates four random secret files
   once if they are absent:
   - `secrets/postgres_admin_password`
   - `secrets/crawlerbot_db_password`
   - `secrets/simplex_scraper_db_password`
   - `secrets/simplex_frontend_db_password`

   Files are mode `0600` and preserved on later runs (never regenerated,
   because replacing them breaks existing PostgreSQL roles). If `WEBUI_PASSWORD`
   is set and `secrets/webui_password` is not yet non-empty, it is imported
   into `secrets/webui_password` once; Compose wiring is still required as
   described below. Existing `bot-data/crawler.db` is preserved.
2. **Validate pinned sources.** It reads `sources/simplex-chat.lock` and
   `sources/simplexmq.lock`, checks the commits and fetches the pinned
   upstream `cabal.project` to verify the recorded SimpleXMQ pin.
3. **Build and start.** It runs `podman-compose up -d --build` (or
   `podman compose up -d --build`) to build images from the pinned sources and
   start the stack detached.
4. **Print next steps.**

Treat `bot-data/crawler.db`, `bot-data/osint_roster.db` (when enabled),
`simplex-data/`, `simplex-data-frontend/`, `secrets/` and optional PostgreSQL
data as secrets. Never delete them or `secrets/` to force recovery.

## First access

- Open the dashboard locally at <http://127.0.0.1:8000>. The host port is
  published only on `127.0.0.1`.
- Use **Managed permanent links** to retrieve the frontend bot address, export
  text or download a QR code (API: `http://127.0.0.1:8000/api/address`).
- Feed community links to the bot by direct message or with `/add <link>`.
- Check the stack and source pins with:

```bash
./manager.sh status
./update-simplex.sh --show
```

See [operations](docs/administration/operations.md) for day-to-day commands,
backups, diagnostics and recovery.

## Optional PostgreSQL

SQLite is the default and requires no extra setup. To run the optional
PostgreSQL 17 profile, select the profile and both backends before building
and starting:

```bash
COMPOSE_PROFILES=postgres \
CRAWLER_DB_BACKEND=postgres \
SIMPLEX_DB_BACKEND=postgres \
SIMPLEX_CLIENT_BACKEND=postgres \
./setup.sh
```

`SIMPLEX_CLIENT_BACKEND` is a build argument, so the SimpleX CLI images must be
rebuilt when switching between SQLite and PostgreSQL. Keep these variables set
for compose or manager calls that recreate containers; `manager.sh` selections
`1`/`3` only start/restart existing containers and preserve their old
environment, so after changing Compose/backend settings recreate the affected
services explicitly as described in
[operations](docs/administration/operations.md). PostgreSQL runs internally on
the `db` network with no published port, SCRAM-SHA-256 authentication and
separate databases/roles for crawlerbot, the scraper CLI and the frontend CLI.
Its init scripts create roles/databases only on first initialization of an
empty `postgres-data` volume. Existing SimpleX SQLite identities are not
converted automatically.

See [PostgreSQL](docs/administration/postgresql.md) for architecture and
operations and [migration](docs/administration/migration.md) for the optional
crawlerbot-data migration tool.

## Dashboard authentication

The dashboard port is published on `127.0.0.1:8000` on the host; inside the
container it listens on `0.0.0.0:8000` on internal Web/DB networks only. Without
a configured password, direct non-loopback TCP clients are rejected, but a
local reverse proxy or forwarded SSH tunnel connects from loopback and is
treated as passwordless; the Host allowlist is not authentication. Configure a
password before exposing the dashboard through any proxy, tunnel or remote
route. When a password is configured, HTTP Basic authentication is required
for all clients, including loopback and proxy/tunnel connections, which
prevents bypass through a local reverse proxy. `Host` headers are also
validated against `WEBUI_ALLOWED_HOSTS` (default `127.0.0.1,localhost,::1`;
requests with unknown hosts are rejected).

**Important Compose wiring gap:** `podman-compose.yml` leaves
`WEBUI_PASSWORD_FILE`/`WEBUI_PASSWORD` commented out and does **not** mount
`secrets/webui_password` into `web-ui`. Setting `WEBUI_PASSWORD` or
`WEBUI_PASSWORD_FILE` in your shell alone does not pass it into the container.
You must wire the password into the `web-ui` service and recreate the
container.

### Option A: secret file (recommended)

1. Create the secret file with a strong password, mode `0600`:

   ```bash
   printf '%s' 'use-a-long-random-password' > secrets/webui_password
   chmod 600 secrets/webui_password
   ```

   Alternatively, exporting `WEBUI_PASSWORD` before the first `./setup.sh` run
   imports it into `secrets/webui_password`; the Compose wiring below is still
   required.

2. Edit `podman-compose.yml`, service `web-ui`, to add the read-only secret
   mount and the environment variable:

   ```yaml
   services:
     web-ui:
       volumes:
         # ... existing volumes ...
         - ./secrets/webui_password:/run/secrets/webui_password:ro,Z
       environment:
         # ... existing environment entries ...
         - WEBUI_PASSWORD_FILE=/run/secrets/webui_password
   ```

   For a reverse proxy, also add the proxied hostname, for example:

   ```yaml
         - WEBUI_ALLOWED_HOSTS=bot.example.com,127.0.0.1,localhost
   ```

3. Recreate the `web-ui` container so the new mount and environment take
   effect (a plain `podman restart` or `./manager.sh` restart does not apply
   Compose changes):

   ```bash
   podman-compose up -d --force-recreate web-ui
   # or: podman compose up -d --force-recreate web-ui
   ```

You can instead keep a separate Compose override file containing the same
`web-ui` volume and environment entries and apply it with
`podman-compose -f podman-compose.yml -f <override>.yml up -d --force-recreate web-ui`.
`manager.sh` always invokes the default Compose files, so either merge the
changes into `podman-compose.yml` or use the same `-f` options for every
operation.

### Option B: environment variable

As a less preferred alternative, set the password directly in the `web-ui`
environment rather than a secret file:

```yaml
       environment:
         - WEBUI_PASSWORD=${WEBUI_PASSWORD}
```

Export `WEBUI_PASSWORD` in the shell that runs Compose and recreate `web-ui`.
This exposes the password in container configuration (`podman inspect`), so
the secret-file option is preferred. Never commit a password into Git.

### Remote access and proxy rules

- Use an SSH tunnel, for example
  `ssh -L 8000:127.0.0.1:8000 user@your-host`, and browse
  `http://127.0.0.1:8000`, or place a TLS-terminating reverse proxy in front of
  `127.0.0.1:8000`.
- Set `WEBUI_ALLOWED_HOSTS` to the public hostname used by the proxy. The
  application does not trust `X-Forwarded-*` headers for client identity.
- Basic authentication applies to loopback/proxied clients too, so configure a
  password before exposing the dashboard through any proxy or tunnel.
- **Never expose the dashboard publicly without authentication and TLS.**
  `WEBUI_ALLOW_LOOPBACK_NO_AUTH=1` is a development-only opt-out; do not use
  it in production.
- An unreadable or empty configured password fails closed: authenticated
  access is denied rather than falling back to passwordless mode.

## Backups, updates and next reading

- Back up data and secrets as secrets; see
  [operations](docs/administration/operations.md#backup-and-restore).
- Inspect the pinned SimpleX snapshots with `./update-simplex.sh --show` and
  read [building SimpleX from pinned sources](docs/development/building-simplex.md)
  before updating.
- Configuration and environment variables are documented in the
  [configuration reference](docs/reference/configuration.md).
- Exposure and privacy guidance: [security documentation](docs/security/README.md)
  and [.github/SECURITY.md](.github/SECURITY.md).
- License: [MIT](LICENSE).
