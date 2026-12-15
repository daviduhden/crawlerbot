#!/bin/bash
# ============================================================================
# ws_check.sh — FUNCTIONAL bot-to-CLI WebSocket check with verified auto-heal
#
# A container can be "Up/healthy" while the bot inside is dead or the CLI's
# backing store is stuck (zombie; the CLI still emits legacy SQLite-style
# transaction errors). This script performs a small WebSocket round-trip
# from inside each bot container:
#
#   1. podman exec into the bot container (it shares the CLI's netns)
#   2. opens a WebSocket to 127.0.0.1:<port> and sends /user
#   3. if the response contains dBException/cannot-start-transaction =>
#      CLI ZOMBIE => AUTO-FIX: restart the CLI container + its bot, then
#      VERIFY with a second probe
#   4. if TCP/WS unreachable => alert only (possible netns split after a CLI
#      restart; fix = restart the CLI + bot pair, manager.sh 6/7)
#
# COORDINATION: uses an exclusive flock lock so overlapping cron runs cannot
# restart the same stack twice, and respects a per-stack cooldown (30 min).
# The marker file is written before an intervention and removed on success;
# on failure it remains so alerts/actions are suppressed for the cooldown.
# The CLI entrypoint also restarts simplex-chat internally; this script only
# restarts the container when the entrypoint could not recover.
#
# NOTIFICATIONS: NTFY_TOPIC, optional NTFY_URL and NTFY_PROXY (same variables
# as sx_watchdog.sh); empty topic = log-only.
#
# Setup (cron, every 5 minutes):
#   */5 * * * * /path/to/crawlerbot/ws_check.sh
#
# Log: watchdog/ws_check.log
# ============================================================================
# Best-effort monitor/auto-heal: do not abort on probe or notification errors.
set -u
APP_DIR="$(cd "$(dirname "$0")" && pwd)"
STATE_DIR="$APP_DIR/watchdog"
NTFY_TOPIC="${NTFY_TOPIC:-}"
NTFY_URL="${NTFY_URL:-https://ntfy.sh}"
NTFY_PROXY="${NTFY_PROXY:-}"
COOLDOWN=1800 # seconds between interventions on the same stack

# Validate notification settings up front: URL-safe topic, HTTPS-only URL.
if [ -n "$NTFY_TOPIC" ] && ! [[ $NTFY_TOPIC =~ ^[A-Za-z0-9_-]{1,64}$ ]]; then
	echo "Invalid NTFY_TOPIC (allowed: A-Z a-z 0-9 _ -, max 64 chars)" >&2
	exit 2
fi
if ! [[ $NTFY_URL =~ ^https://[^[:space:]]+$ ]]; then
	echo "NTFY_URL must be an https:// URL" >&2
	exit 2
fi
NTFY_URL="${NTFY_URL%/}"

ts() { date '+%F %T'; }
mkdir -p "$STATE_DIR"

# Serialize overlapping cron invocations. If flock is unavailable the script
# still runs; the per-stack marker below limits repeated interventions.
exec 9>"$STATE_DIR/ws_check.lock"
if command -v flock >/dev/null 2>&1; then
	flock -n 9 || exit 0
fi

# Notifications are best-effort with two HTTPS attempts; delivery failures are
# ignored so probing/healing still completes.
ntfy() { # $1=title $2=body $3=priority $4=tags
	[ -z "$NTFY_TOPIC" ] && return 0
	local i _proxy_args=()
	[ -n "$NTFY_PROXY" ] && _proxy_args=(--proxy "$NTFY_PROXY")
	for i in 1 2; do
		curl -fsS --proto '=https' --max-time 10 "${_proxy_args[@]}" \
			-H "Title: $1" -H "Priority: ${3:-urgent}" \
			-H "Tags: ${4:-warning}" -d "$2" "${NTFY_URL}/${NTFY_TOPIC}" \
			>/dev/null 2>&1 && return 0
		sleep 4
	done
	return 1
}

# ws_probe <bot-container> <port> -> rc 0=OK 1=UNREACHABLE 2=ZOMBIE
# Runs inside the bot container (sharing the CLI netns) and suppresses output;
# only the exit code matters.
ws_probe() {
	podman exec "$1" python3 -c "
import asyncio, json, sys
async def t():
    import websockets
    try:
        async with websockets.connect('ws://127.0.0.1:$2', ping_interval=None, max_size=1048576, open_timeout=8, close_timeout=3) as ws:
            await ws.send(json.dumps({'corrId':'wscheck','cmd':'/user'}))
            for _ in range(5):
                r = await asyncio.wait_for(ws.recv(), 15)
                if 'dBException' in r or 'cannot start a transaction' in r:
                    print('ZOMBIE'); sys.exit(2)
                try:
                    m = json.loads(r)
                except Exception:
                    continue
                if str(m.get('corrId','')) == 'wscheck':
                    resp_type = (m.get('resp') or {}).get('type')
                    if resp_type in ('activeUser', 'chatCmdError', 'chatError'):
                        print('OK'); sys.exit(0)
            print('UNREACHABLE'); sys.exit(1)
    except Exception:
        print('UNREACHABLE'); sys.exit(1)
asyncio.run(t())
" >/dev/null 2>&1
}

wait_port() {
	local ctr="$1" port="$2" max="${3:-60}" i=0
	while [ "$i" -lt "$max" ]; do
		if podman exec "$ctr" bash -c "echo >/dev/tcp/127.0.0.1/$port" 2>/dev/null; then
			return 0
		fi
		sleep 1
		i=$((i + 1))
	done
	return 1
}

restart_pair() {
	# Restart a CLI container and the bot attached to its network namespace.
	# The bot must start after the CLI so it joins the fresh netns; transient
	# CLI states such as restarting/paused are skipped to avoid interfering
	# with an in-progress restart.
	local cli="$1" bot="$2" port="$3"
	# Do not interfere with a CLI container that is already being restarted.
	local cli_state
	cli_state=$(podman inspect --format '{{.State.Status}}' "$cli" 2>/dev/null || echo missing)
	case "$cli_state" in
	running | exited | stopped) ;;
	*)
		echo "[$(ts)] $cli state=$cli_state; skipping restart" >>"$STATE_DIR/ws_check.log"; return 1
		;;
	esac
	podman stop -t 35 "$bot" >/dev/null 2>&1 || true
	podman restart "$cli" >/dev/null 2>&1 || true
	wait_port "$cli" "$port" 60 || true
	podman start "$bot" >/dev/null 2>&1 || true
	return 0
}

# check_stack <name> <bot-container> <cli-container> <port>
# Probe both stacks independently; healthy probes clear any stale marker.
# Only a zombie result triggers restart_pair plus a post-fix verification.
check_stack() {
	local name=$1 ctr=$2 cli=$3 port=$4
	local marker="$STATE_DIR/heal_${name}"

	ws_probe "$ctr" "$port"
	local rc=$?
	[ $rc -eq 0 ] && {
		rm -f "$marker" 2>/dev/null; return 0
	}

	# problem: per-stack cooldown
	local now last=0
	now=$(date +%s)
	[ -f "$marker" ] && last=$(cat "$marker" 2>/dev/null || echo 0)
	[ $((now - last)) -lt $COOLDOWN ] && return 1
	echo "$now" >"$marker"

	if [ $rc -eq 2 ]; then
		echo "[$(ts)] $name ZOMBIE (port $port) -> restarting $cli + $ctr" >>"$STATE_DIR/ws_check.log"
		ntfy "[crawlerbot] $name CLI ZOMBIE — auto-fix started" \
			"CLI SQLite stuck on port $port ($(date '+%F %H:%M')). Restarting the CLI + bot pair; verification follows." \
			urgent skull
		restart_pair "$cli" "$ctr" "$port"
		sleep 25
		ws_probe "$ctr" "$port"
		local rc2=$?
		if [ $rc2 -eq 0 ]; then
			echo "[$(ts)] $name POST-FIX OK" >>"$STATE_DIR/ws_check.log"
			rm -f "$marker" 2>/dev/null
			ntfy "[crawlerbot] $name RESOLVED" \
				"Auto-fix succeeded: CLI back in operation ($(date '+%F %H:%M')). No action needed." \
				default white_check_mark
		else
			echo "[$(ts)] $name POST-FIX STILL FAILING (rc=$rc2)" >>"$STATE_DIR/ws_check.log"
			ntfy "[crawlerbot] $name NOT recovered" \
				"Auto-fix was not enough (port $port, probe rc=$rc2; 2=zombie, 1=unreachable) at $(date '+%F %H:%M'). Manual intervention needed: ./manager.sh status + logs." \
				urgent rotating_light
		fi
	else
		echo "[$(ts)] $name UNREACHABLE $ctr:$port (rc=$rc)" >>"$STATE_DIR/ws_check.log"
		ntfy "[crawlerbot] $name NOT connected to its CLI" \
			"$ctr cannot reach 127.0.0.1:$port ($(date '+%F %H:%M')). Probable netns split: fix with ./manager.sh option 6 or 7 (restarts CLI + bot)." \
			urgent electric_plug
	fi
	return 1
}

check_stack scraper crawlerbot-scraper crawlerbot-cli 5225
check_stack frontend crawlerbot-frontend crawlerbot-cli-frontend 5226

# Summary state for quick diagnostics: a lingering marker means at least one
# intervention for that stack is still within cooldown / unresolved.
OK_N=0
FAIL_N=0
for f in scraper frontend; do
	if [ -f "$STATE_DIR/heal_$f" ]; then FAIL_N=$((FAIL_N + 1)); else OK_N=$((OK_N + 1)); fi
done
echo "ws|ok=$OK_N fail=$FAIL_N|$(date '+%F %T')" >"$STATE_DIR/ws_state"

# Bound the diagnostic log to the last 200 lines (best effort).
if [ -f "$STATE_DIR/ws_check.log" ]; then
	tail -200 "$STATE_DIR/ws_check.log" >"$STATE_DIR/ws_check.log.tmp" &&
		mv "$STATE_DIR/ws_check.log.tmp" "$STATE_DIR/ws_check.log"
fi
exit 0
