#!/usr/bin/env python3
"""Static assertions for crawlerbot's container topology.

Validates the committed compose file without starting containers: required
services and internal-only networks must exist, every container must be
hardened (no host networking, no privileged mode, read-only rootfs, all
capabilities dropped, no-new-privileges, no container socket mounts,
memory/PID limits), SimpleX CLI containers must stay on Tor-internal networks
only, Tor owns egress, optional PostgreSQL must not publish ports and must load
secrets as files, web-ui must bind only to loopback, and the default stack
must use SQLite/SQLCipher with PostgreSQL only behind the optional profile.
Exit 0 if all checks pass, 1 with errors on stderr otherwise.
"""

from __future__ import annotations

import sys
from pathlib import Path

import yaml


def main() -> int:
    """Load the compose YAML (argv[1] or podman-compose.yml) and check it."""
    path = Path(sys.argv[1] if len(sys.argv) > 1 else "podman-compose.yml")
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    services = data.get("services", {})
    networks = data.get("networks", {})
    errors: list[str] = []

    def require(cond: bool, msg: str) -> None:
        if not cond:
            errors.append(msg)

    # Required topology: both SimpleX profiles, Tor, PostgreSQL, both bots, UI.
    for name in (
        "tor",
        "postgres",
        "simplex-cli",
        "simplex-cli-frontend",
        "crawler-bot",
        "crawler-bot-frontend",
        "web-ui",
    ):
        require(name in services, f"missing service: {name}")
    # Only Tor may bridge internal SimpleX/DB/web networks to egress.
    for name in ("simplex_scraper", "simplex_frontend", "db", "web"):
        require(
            name in networks and networks[name].get("internal") is True,
            f"network {name} must be internal",
        )
    # Baseline container hardening and resource limits for every service.
    for name, svc in services.items():
        require(
            svc.get("network_mode") != "host", f"{name}: network_mode host is forbidden"
        )
        require(
            "privileged" not in svc or not svc.get("privileged"),
            f"{name}: privileged container forbidden",
        )
        require(svc.get("read_only") is True, f"{name}: read_only rootfs required")
        require("ALL" in (svc.get("cap_drop") or []), f"{name}: cap_drop ALL required")
        require(
            any("no-new-privileges" in str(x) for x in (svc.get("security_opt") or [])),
            f"{name}: no-new-privileges required",
        )
        require(
            not any(
                "/run/podman" in str(v)
                or "podman.sock" in str(v)
                or "/var/run/docker.sock" in str(v)
                for v in (svc.get("volumes") or [])
            ),
            f"{name}: container socket mount forbidden",
        )
        require(
            "mem_limit" in svc and "pids_limit" in svc,
            f"{name}: resource limits required",
        )
    # SimpleX CLI instances must only reach Tor's internal network, never
    # egress directly (that would bypass Tor-only traffic handling).
    for name in ("simplex-cli", "simplex-cli-frontend"):
        nets = services.get(name, {}).get("networks") or {}
        require("egress" not in nets, f"{name}: must not attach to egress network")
        require(
            "simplex_scraper" in nets or "simplex_frontend" in nets,
            f"{name}: missing internal Tor network",
        )
    pg_service = services.get("postgres", {})
    require(
        "postgres" in (pg_service.get("profiles") or []),
        "postgres must be an optional compose profile",
    )
    for name, svc in services.items():
        deps = svc.get("depends_on") or {}
        require(
            "postgres" not in deps,
            f"{name}: PostgreSQL is optional and must not be a hard dependency",
        )
    for name in ("simplex-cli", "simplex-cli-frontend"):
        svc = services.get(name, {})
        build_args = (svc.get("build") or {}).get("args") or {}
        require(
            "sqlite" in str(build_args.get("SIMPLEX_CLIENT_BACKEND", "")),
            f"{name}: default SimpleX client backend must be SQLite/SQLCipher",
        )
        env = svc.get("environment") or []
        require(
            any("SIMPLEX_DB_BACKEND=" in str(e) and "sqlite" in str(e) for e in env),
            f"{name}: default SimpleX DB backend must be SQLite/SQLCipher",
        )
        volumes = [str(v) for v in (svc.get("volumes") or [])]
        require(
            any("bot-data/exports" in v for v in volumes),
            f"{name}: must share only the bot-data/exports subdirectory",
        )
        require(
            not any(v.split(":", 1)[0].rstrip("/") == "./bot-data" for v in volumes),
            f"{name}: must not mount the full bot-data directory",
        )
        require(
            not any(v.split(":", 1)[0].rstrip("/") == "bot-data" for v in volumes),
            f"{name}: must not mount the full bot-data directory",
        )
    tor_nets = services.get("tor", {}).get("networks") or {}
    require("egress" in tor_nets, "tor must own the egress network attachment")
    require(
        not (services.get("postgres", {}).get("ports")),
        "postgres must not publish ports",
    )
    # The dashboard is host-local only; all entries must use loopback binding.
    web_ports = services.get("web-ui", {}).get("ports") or []
    require(
        all(str(p).startswith("127.0.0.1:") for p in web_ports),
        "web-ui must bind only to 127.0.0.1",
    )
    # Credentials are provided as mounted secret files, not inline env values.
    require(
        any(
            str(v).startswith(("secrets/", "./secrets/"))
            for v in (services.get("postgres", {}).get("volumes") or [])
        ),
        "postgres secrets must be mounted as files",
    )
    # Default crawlerbot backend is SQLite/SQLCipher; optional PostgreSQL uses
    # a secret-file password when the postgres profile is enabled.
    for name in ("crawler-bot", "crawler-bot-frontend", "web-ui"):
        env = services.get(name, {}).get("environment") or []
        require(
            any("CRAWLER_DB_BACKEND=" in str(e) and "sqlite" in str(e) for e in env),
            f"{name}: default crawlerbot DB backend must be SQLite/SQLCipher",
        )
        require(
            any("CRAWLER_DB_PASSWORD_FILE=" in str(e) for e in env),
            f"{name}: optional PostgreSQL password must come from a secret file",
        )
    if errors:
        print("\n".join(f"ERROR: {e}" for e in errors), file=sys.stderr)
        return 1
    print("compose topology checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
