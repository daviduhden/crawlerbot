#!/bin/bash
# ============================================================================
# crawlerbot manager — start/stop/status/logs/update for the crawler stack
#
# Services managed (podman-compose stack in this directory):
#   tor                SOCKS5 proxy for all SimpleX traffic
#   postgres           Optional PostgreSQL 17 (compose profile "postgres")
#   cli                SimpleX CLI, scraper profile   (WS port 5225)
#   scraper            bot.py BOT_ROLE=scraper        (group scraping, joins)
#   cli-frontend       SimpleX CLI, public profile    (WS port 5226)
#   frontend           bot.py BOT_ROLE=frontend       (DM search, commands)
#   web-ui             web_ui.py dashboard            (port 8000)
#
# Design rules (learned the hard way, see docs/administration/operations.md):
#   1. NEVER remove containers to stop them ("podman stop" only).
#      Recreating a CLI container preserves mounted data, but replaces its
#      container-local rootfs/tmpfs; restarting is safer and keeps container-
#      local state (netns, IPs) stable.
#   2. Stop timeouts are calibrated per container: bot.py can take up to
#      ~30s just to notice SIGTERM (its main loop waits in 30s slices).
#      A short timeout means SIGKILL every time = no graceful shutdown.
#   3. Whenever a CLI container is restarted, the bots sharing its network
#      namespace MUST be restarted too: they stay attached to the dead
#      netns otherwise and become zombies ("connection refused" forever).
#   4. sx_watchdog.sh is alert-only. ws_check.sh performs a bounded WebSocket
#      probe and auto-restarts a CLI+bot pair only on a detected CLI zombie,
#      guarded by an exclusive lock and a per-stack cooldown. This manager
#      remains the primary operator start/stop interface.
#
# Usage:
#   ./manager.sh              interactive menu
#   ./manager.sh 1 3 5        run menu selections non-interactively
#   ./manager.sh status       print service status and exit
#   ./manager.sh versions     print pinned CLI versions and upstream comparison
# ============================================================================

APP_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$APP_DIR" || exit 1

run_compose() {
	if command -v podman-compose >/dev/null 2>&1; then
		podman-compose "$@"
	else
		podman compose "$@"
	fi
}

# Container names (must match podman-compose.yml)
C_TOR="crawlerbot-tor"
C_POSTGRES="crawlerbot-postgres"
C_CLI="crawlerbot-cli"
C_SCRAPER="crawlerbot-scraper"
C_CLI_FE="crawlerbot-cli-frontend"
C_FRONTEND="crawlerbot-frontend"
C_WEBUI="crawlerbot-web-ui"

# Internal WebSocket ports of the two CLIs (used by wait_port)
PORT_CLI=5225
PORT_CLI_FE=5226

# Calibrated stop timeouts (seconds). podman stop returns as soon as the
# process exits; the timeout is just the ceiling, so generous values cost
# nothing when the process exits quickly.
T_TOR=10
T_CLI=20
T_BOT=35 # bot.py: main loop waits up to 30s before noticing SIGTERM
T_WEBUI=15

# Colors
R='\033[0;31m'
G='\033[0;32m'
Y='\033[0;33m'
B='\033[1;36m'
N='\033[0m'

is_running() { podman inspect "$1" --format '{{.State.Status}}' 2>/dev/null | grep -q running; }
exists() { podman inspect "$1" >/dev/null 2>&1; }

ensure_container() {
	# Start the container if it exists but is not running; create it via
	# compose if it does not exist yet. Existing containers are never removed
	# or recreated here, preserving their network namespace and mounted data.
	local c="$1" svc="$1"
	case "$c" in
	crawlerbot-tor) svc=tor ;;
	crawlerbot-postgres) svc=postgres ;;
	crawlerbot-cli) svc=simplex-cli ;;
	crawlerbot-scraper) svc=crawler-bot ;;
	crawlerbot-cli-frontend) svc=simplex-cli-frontend ;;
	crawlerbot-frontend) svc=crawler-bot-frontend ;;
	crawlerbot-web-ui) svc=web-ui ;;
	esac
	if ! exists "$c"; then
		echo "  $c does not exist — creating with podman-compose..."
		run_compose up -d "$svc" >/dev/null 2>&1
	elif ! is_running "$c"; then
		podman start "$c" >/dev/null 2>&1
	fi
}

wait_port() {
	# Wait until the container's internal WS port answers (via podman exec).
	local c="$1" port="$2" max="${3:-60}"
	local i=0
	while [ "$i" -lt "$max" ]; do
		if podman exec "$c" bash -c "echo >/dev/tcp/127.0.0.1/$port" 2>/dev/null; then
			return 0
		fi
		sleep 1
		i=$((i + 1))
	done
	return 1
}

gstop() {
	# Stop with a measured timeout; report whether the exit was graceful.
	local c="$1" t="$2"
	local start
	start=$(date +%s)
	podman stop -t "$t" "$c" >/dev/null 2>&1
	local rc=$?
	local dur=$(($(date +%s) - start))
	if [ $rc -eq 0 ] && [ "$dur" -lt "$t" ]; then
		printf "  ${G}graceful${N} stop %s (%ss)\n" "$c" "$dur"
	else
		printf "  ${R}forced${N} (timeout) stop %s after %ss\n" "$c" "$t"
	fi
}

cli_version() {
	local c="$1"
	if is_running "$c"; then
		podman exec "$c" simplex-chat --version 2>&1 | head -1
	else
		echo "(stopped)"
	fi
}

# ── Actions ──────────────────────────────────────────────────────────────

# Bring the stack up in dependency order: Tor first (and optional PostgreSQL
# when its profile/container is enabled), then each CLI before the bot that
# shares its network namespace. Readiness waits are best-effort; the CLIs'
# own entrypoint enforces fail-closed gates.
start_stack() {
	echo -e "${B}== Starting crawlerbot stack ==${N}"

	echo -e "\n${B}[1/7] Tor proxy${N}"
	ensure_container "$C_TOR"
	for i in $(seq 1 30); do
		podman exec "$C_TOR" sh -c "nc -z 127.0.0.1 9050" 2>/dev/null && break
		sleep 1
	done

	if exists "$C_POSTGRES" || [[ ",${COMPOSE_PROFILES:-}," == *",postgres,"* ]]; then
		echo -e "\n${B}[2/7] PostgreSQL (optional profile enabled)${N}"
		ensure_container "$C_POSTGRES"
		for i in $(seq 1 60); do
			podman exec "$C_POSTGRES" pg_isready -U postgres -d postgres >/dev/null 2>&1 && break
			sleep 1
		done
	else
		echo -e "\n${B}[2/7] PostgreSQL (optional, disabled; using SQLite/SQLCipher)${N}"
	fi

	echo -e "\n${B}[3/7] SimpleX CLI (scraper profile)${N}"
	ensure_container "$C_CLI"
	if wait_port "$C_CLI" "$PORT_CLI" 90; then
		echo "  CLI ready on port $PORT_CLI"
	else
		echo -e "  ${R}WARNING:${N} CLI port $PORT_CLI not answering yet (check: podman logs $C_CLI)"
	fi

	echo -e "\n${B}[4/7] Crawler scraper bot${N}"
	ensure_container "$C_SCRAPER"

	echo -e "\n${B}[5/7] SimpleX CLI (frontend profile)${N}"
	ensure_container "$C_CLI_FE"
	if wait_port "$C_CLI_FE" "$PORT_CLI_FE" 90; then
		echo "  CLI ready on port $PORT_CLI_FE"
	else
		echo -e "  ${R}WARNING:${N} CLI port $PORT_CLI_FE not answering yet (check: podman logs $C_CLI_FE)"
	fi

	echo -e "\n${B}[6/7] Crawler frontend bot${N}"
	ensure_container "$C_FRONTEND"

	echo -e "\n${B}[7/7] Web dashboard${N}"
	ensure_container "$C_WEBUI"

	echo -e "\n${G}Stack requested. Status:${N}"
	status
	echo "Dashboard: http://127.0.0.1:8000"
}

stop_stack() {
	echo -e "${B}== Stopping crawlerbot stack ==${N}"
	# Stop bots first so they release CLI connections, then CLIs, web,
	# PostgreSQL and Tor. Containers and their volumes are preserved.
	gstop "$C_FRONTEND" "$T_BOT"
	gstop "$C_SCRAPER" "$T_BOT"
	gstop "$C_CLI_FE" "$T_CLI"
	gstop "$C_CLI" "$T_CLI"
	gstop "$C_WEBUI" "$T_WEBUI"
	if exists "$C_POSTGRES"; then
		gstop "$C_POSTGRES" 30
	fi
	gstop "$C_TOR" "$T_TOR"
	echo -e "${G}Stack stopped (containers preserved — restart with start).${N}"
}

restart_stack() {
	stop_stack
	echo ""
	start_stack
}

restart_cli_netns() {
	# Restart one CLI + the bot attached to its network namespace. The bot is
	# stopped first, then restarted after the CLI; the port wait is best-effort
	# so the bot can join the CLI's fresh network namespace.
	local which="$1"
	if [ "$which" = "scraper" ]; then
		echo -e "${B}== Restarting CLI (scraper) + scraper bot ==${N}"
		gstop "$C_SCRAPER" "$T_BOT"
		podman restart "$C_CLI" >/dev/null
		wait_port "$C_CLI" "$PORT_CLI" 90 || true
		podman start "$C_SCRAPER" >/dev/null
	else
		echo -e "${B}== Restarting CLI (frontend) + frontend bot ==${N}"
		gstop "$C_FRONTEND" "$T_BOT"
		podman restart "$C_CLI_FE" >/dev/null
		wait_port "$C_CLI_FE" "$PORT_CLI_FE" 90 || true
		podman start "$C_FRONTEND" >/dev/null
	fi
	echo -e "${G}Done. Both containers share the fresh network namespace now.${N}"
}

status() {
	printf "${B}%-26s %-12s %s${N}\n" "CONTAINER" "STATE" "WS/PORT"
	for c in "$C_TOR" "$C_POSTGRES" "$C_CLI" "$C_SCRAPER" "$C_CLI_FE" "$C_FRONTEND" "$C_WEBUI"; do
		local st="(missing)"
		exists "$c" && st=$(podman inspect "$c" --format '{{.State.Status}}' 2>/dev/null)
		local color="$Y"
		[ "$st" = "running" ] && color="$G"
		printf "%-26s ${color}%-12s${N} %s\n" "$c" "$st" \
			"$(podman inspect "$c" --format '{{range .State.HealthCheck.Status}}{{.}}{{end}}' 2>/dev/null || true)"
	done
	echo ""
	echo "Web dashboard: http://127.0.0.1:8000"
}

show_logs() {
	local c
	echo "Which logs? [1] scraper bot  [2] frontend bot  [3] cli  [4] cli-frontend  [5] web-ui  [6] postgres"
	read -r c
	case "$c" in
	1) podman logs --tail=200 -f "$C_SCRAPER" ;;
	2) podman logs --tail=200 -f "$C_FRONTEND" ;;
	3) podman logs --tail=200 -f "$C_CLI" ;;
	4) podman logs --tail=200 -f "$C_CLI_FE" ;;
	5) podman logs --tail=200 -f "$C_WEBUI" ;;
	6) podman logs --tail=200 -f "$C_POSTGRES" ;;
	*) echo "Aborted." ;;
	esac
}

# Print running CLI versions plus pinned manifest state and upstream comparison
# (--check contacts GitHub over HTTPS; failures are non-fatal here).
versions() {
	printf "%-26s %s\n" "$C_CLI" "$(cli_version "$C_CLI")"
	printf "%-26s %s\n" "$C_CLI_FE" "$(cli_version "$C_CLI_FE")"
	if [ -x ./update-simplex.sh ]; then
		./update-simplex.sh --show
		./update-simplex.sh --check || true
	fi
	echo "Update snapshots with ./update-simplex.sh --update, then build with option U / --build."
}

# Rebuild CLI images from pinned sources and recreate both CLI containers.
# update-simplex.sh stops/recreates the CLIs and preserves PostgreSQL and
# bind-mounted identity data; bots are started afterward to rejoin netns.
update_cli_binary() {
	echo -e "${B}== Building pinned SimpleX source snapshots and recreating CLI containers ==${N}"
	./update-simplex.sh --build
	echo ""
	echo -e "${Y}The CLI containers were recreated — restarting the bots in their${N}"
	echo -e "${Y}network namespaces too (netns rule, see header).${N}"
	podman start "$C_SCRAPER" >/dev/null 2>&1 || true
	podman start "$C_FRONTEND" >/dev/null 2>&1 || true
}

# Rebuild all application images without cache and restart the stack.
# Named/bind-mounted data volumes and SimpleX/PostgreSQL data are untouched.
rebuild_images() {
	echo -e "${B}== Rebuilding container images (code changes) ==${N}"
	echo "This rebuilds Dockerfile images from source. Data volumes are not touched."
	read -r -p "Proceed? [y/N] " a
	[ "$a" = "y" ] || {
		echo "Aborted."; return
	}
	stop_stack
	run_compose build --no-cache
	start_stack
}

# ── Menu ─────────────────────────────────────────────────────────────────

menu() {
	echo ""
	echo -e "${B}╔══════════════════════════════════════════════╗${N}"
	echo -e "${B}║          crawlerbot manager                  ║${N}"
	echo -e "${B}╚══════════════════════════════════════════════╝${N}"
	echo "  1) Start all"
	echo "  2) Stop all (graceful)"
	echo "  3) Restart all"
	echo "  4) Status"
	echo "  5) Logs (follow)"
	echo "  6) Restart CLI scraper + bot   (netns-safe)"
	echo "  7) Restart CLI frontend + bot  (netns-safe)"
	echo "  U) Update simplex-chat binary  (both CLIs)"
	echo "  R) Rebuild images from source"
	echo "  V) Pinned snapshots vs upstream master"
	echo "  Q) Quit"
	echo ""
}

run_action() {
	case "$1" in
	1) start_stack ;;
	2) stop_stack ;;
	3) restart_stack ;;
	4) status ;;
	5) show_logs ;;
	6) restart_cli_netns scraper ;;
	7) restart_cli_netns frontend ;;
	U | u) update_cli_binary ;;
	R | r) rebuild_images ;;
	V | v) versions ;;
	Q | q) exit 0 ;;
	*) return 1 ;;
	esac
	return 0
}

if [ $# -ge 1 ]; then
	# Non-interactive mode: run the given menu selections in order.
	if [ "$1" = "status" ]; then
		status; exit 0
	fi
	if [ "$1" = "versions" ]; then
		versions; exit 0
	fi
	for sel in "$@"; do run_action "$sel" || echo "Unknown selection: $sel"; done
	exit 0
fi

while true; do
	menu
	read -r -p "Selection (multiple allowed, e.g. '1 4'): " input
	[ -z "$input" ] && continue
	found=0
	for sel in $input; do
		if run_action "$sel"; then found=1; fi
	done
	[ "$found" = "0" ] && echo "No valid selection."
done
