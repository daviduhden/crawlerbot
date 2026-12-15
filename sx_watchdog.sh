#!/bin/bash
# ============================================================================
# sx_watchdog.sh — crawlerbot stack health monitor + ntfy notifications
#
# PHILOSOPHY: ALERT ONLY, never act. This script never restarts anything —
# it tells you when something is wrong so a human (or the manager) can
# decide. The only self-healing that exists in the project lives inside
# bot.py / entrypoint-cli.sh (zombie flag) and ws_check.sh (CLI restart).
#
# WHAT IT CHECKS (every run, typically from cron every 5 minutes):
#   crawler : 6 core containers running (tor, CLIs, bots, web-ui) +
#             both CLIs healthy + fresh scraper/frontend bot logs
#             (optional PostgreSQL container is not required by default)
#   webui   : dashboard API answering on port 8000 (loopback /api/stats)
#   disk    : project filesystem below 95%
#
# NOTIFICATIONS (https://ntfy.sh):
#   Set NTFY_TOPIC to a random, unguessable topic name to receive alerts on
#   your phone (install the ntfy app and subscribe to the same topic).
#   Leave it empty to disable notifications entirely (log-only mode).
#   NTFY_URL must be https://; optional NTFY_PROXY can route curl via Tor.
#     - DOWN      🚨 urgent
#     - RECOVERY  ✅ default, includes the outage duration
#     - HEARTBEAT 📊 low, once a day after 09:00 local only when all checks
#                    pass; stats are read best-effort from default SQLite
#                    bot-data/crawler.db (optional PostgreSQL deployments show
#                    "stats unavailable" unless a compatible file exists)
#     - MONITOR   📡 default, one-shot confirmation on first run
#
# Setup (cron, every 5 minutes):
#   crontab -e
#   */5 * * * * /path/to/crawlerbot/sx_watchdog.sh
#
# Files:
#   watchdog/state         alert state ("key|status|epoch" per line)
#   watchdog/last_heartbeat
#   /tmp/crawlerbot_watchdog.log   run log (kept outside the project tree;
#                                  use a tmpfs-backed /tmp for zero disk writes)
# ============================================================================
# No 'set -e': a failing probe or notification attempt must not abort the
# remaining checks or prevent state from being saved and the cycle logged.
set -u

APP_DIR="$(cd "$(dirname "$0")" && pwd)"
DB_PATH="$APP_DIR/bot-data/crawler.db"
WD_DIR="$APP_DIR/watchdog"
STATE_FILE="$WD_DIR/state"
NTFY_TOPIC="${NTFY_TOPIC:-}"            # empty = notifications disabled
NTFY_URL="${NTFY_URL:-https://ntfy.sh}" # self-hosted ntfy supported
NTFY_PROXY="${NTFY_PROXY:-}"            # e.g. socks5h://127.0.0.1:9050
LOG="/tmp/crawlerbot_watchdog.log"
STALE_BOT_LOG=1800 # 30 min without fresh bot logs = alert
CRAWLER_LOG_SCRAPER="$APP_DIR/logs/crawler.log"
CRAWLER_LOG_FRONTEND="$APP_DIR/logs-frontend/crawler.log"
WEBUI_URL="${WEBUI_URL:-http://127.0.0.1:8000/api/stats}"

# Validate notification settings up front: topic names are restricted to URL-
# safe characters and transport is HTTPS-only (no cleartext alerts).
if [ -n "$NTFY_TOPIC" ] && ! [[ $NTFY_TOPIC =~ ^[A-Za-z0-9_-]{1,64}$ ]]; then
	echo "Invalid NTFY_TOPIC (allowed: A-Z a-z 0-9 _ -, max 64 chars)" >&2
	exit 2
fi
if ! [[ $NTFY_URL =~ ^https://[^[:space:]]+$ ]]; then
	echo "NTFY_URL must be an https:// URL" >&2
	exit 2
fi
NTFY_URL="${NTFY_URL%/}"

# Core containers required by the default SQLite/SQLCipher stack; the optional
# PostgreSQL container (crawlerbot-postgres) is only present when its profile
# is enabled and is intentionally not part of the liveness check below.
CONTAINERS=(crawlerbot-tor crawlerbot-cli crawlerbot-scraper crawlerbot-cli-frontend crawlerbot-frontend crawlerbot-web-ui)
CLIS=(crawlerbot-cli crawlerbot-cli-frontend)

now=$(date +%s)
ts() { date '+%Y-%m-%d %H:%M:%S'; }
log() { echo "[$(ts)] $*" >>"$LOG"; }

mkdir -p "$WD_DIR"

is_running() { [ "$(podman inspect --format '{{.State.Status}}' "$1" 2>/dev/null)" = "running" ]; }
is_healthy() { [ "$(podman inspect --format '{{.State.Health.Status}}' "$1" 2>/dev/null)" = "healthy" ]; }

# Notifications are best-effort: two HTTPS attempts with a short timeout;
# failure is logged locally and never changes the monitor exit status.
ntfy() { # $1=title $2=body $3=priority(min|low|default|high|urgent) $4=tags $5=click(optional)
	[ -z "$NTFY_TOPIC" ] && return 0
	local _i _hdrs
	for _i in 1 2; do
		_hdrs=(-H "Title: $1" -H "Priority: ${3:-high}" -H "Tags: ${4:-warning}")
		[ -n "${5:-}" ] && _hdrs+=(-H "Click: $5")
		local _proxy_args=()
		[ -n "$NTFY_PROXY" ] && _proxy_args=(--proxy "$NTFY_PROXY")
		curl -fsS --proto '=https' --max-time 10 "${_proxy_args[@]}" "${_hdrs[@]}" \
			-d "$2" "${NTFY_URL}/${NTFY_TOPIC}" >/dev/null 2>&1 && return 0
		sleep 5
	done
	log "NTFY DELIVERY FAILED (2 attempts): $1"
}

# Load prior alert state. The epoch is the start of the current outage and is
# preserved across runs so RECOVERY can report total downtime; malformed or
# missing timestamps are reset to now.
declare -A PREV
if [ -f "$STATE_FILE" ]; then
	# format "key|status|epoch"
	while IFS='|' read -r k v rest; do
		[ -n "$k" ] || continue
		case "$rest" in '' | *[!0-9]*) rest=$now ;; esac
		PREV["$k"]="$v|$rest"
	done <"$STATE_FILE"
fi
FIRST_RUN=0
[ -f "$STATE_FILE" ] || FIRST_RUN=1

declare -A CUR

# Emit DOWN once per outage, keep the original outage start while failing,
# and emit RECOVERY with duration when the check returns to ok.
check() { # $1=key $2=result(0 ok / 1 down) $3=detail
	local key=$1 prev="${PREV[$1]:-}" pstatus psince mins
	pstatus="${prev%%|*}"
	[ -z "$pstatus" ] && pstatus=ok
	psince="${prev#*|}"
	case "$psince" in '' | *[!0-9]*) psince=$now ;; esac
	if [ "$2" = "0" ]; then
		CUR[$key]="ok|$psince"
		if [ "$pstatus" = "err" ]; then
			mins=$(((now - psince) / 60))
			ntfy "[crawlerbot] $key RECOVERED" \
				"Back online after ${mins} min of downtime (detected $(date '+%F %H:%M'))." \
				"default" "white_check_mark"
			log "RECOVERY $key (down ~${mins} min)"
		fi
	else
		if [ "$pstatus" = "err" ]; then
			CUR[$key]="err|$psince" # keep the real start of the outage
		else
			CUR[$key]="err|$now"
			ntfy "[crawlerbot] $key DOWN" \
				"$3 — detected $(date '+%F %H:%M'). Check: ./manager.sh status ; ./manager.sh 5 (logs)" \
				"urgent" "rotating_light"
			log "ALERT $key: $3"
		fi
	fi
	return 0
}

file_age() { [ -f "$1" ] && echo $((now - $(stat -c %Y "$1" 2>/dev/null || echo 0))) || echo 999999999; }

chk_crawler() {
	local c age
	for c in "${CONTAINERS[@]}"; do
		is_running "$c" || {
			check crawler 1 "$c is not running"; return
		}
	done
	for c in "${CLIS[@]}"; do
		is_healthy "$c" || {
			check crawler 1 "$c unhealthy"; return
		}
	done
	age=$(file_age "$CRAWLER_LOG_SCRAPER")
	[ "$age" -lt "$STALE_BOT_LOG" ] || {
		check crawler 1 "scraper: no log output for $((age / 60)) min"; return
	}
	age=$(file_age "$CRAWLER_LOG_FRONTEND")
	[ "$age" -lt "$STALE_BOT_LOG" ] || {
		check crawler 1 "frontend: no log output for $((age / 60)) min"; return
	}
	check crawler 0 ""
}

chk_webui() {
	if curl -fsS --max-time 10 "$WEBUI_URL" >/dev/null 2>&1; then
		check webui 0 ""
	else
		check webui 1 "dashboard not answering on $WEBUI_URL"
	fi
}

chk_disk() {
	local pct
	pct=$(df --output=pcent "$APP_DIR" 2>/dev/null | tail -1 | tr -dc '0-9')
	if [ -n "$pct" ] && [ "$pct" -ge 95 ]; then
		check disk 1 "filesystem at ${pct}% (project dir)"
	else
		check disk 0 ""
	fi
}

# Run all checks, then persist current state for the next cron cycle.
chk_crawler
chk_webui
chk_disk

# save state atomically so an interrupted run cannot corrupt prior state
STATE_TMP="$STATE_FILE.tmp.$$"
: >"$STATE_TMP"
for k in "${!CUR[@]}"; do echo "$k|${CUR[$k]}" >>"$STATE_TMP"; done
mv -f "$STATE_TMP" "$STATE_FILE"

# first run: one-shot confirmation that the monitor is alive
if [ "$FIRST_RUN" = "1" ]; then
	ntfy "[crawlerbot] monitor started" \
		"sx_watchdog is running (every 5 min via cron). Notifications: ${NTFY_TOPIC:+on}${NTFY_TOPIC:-off (set NTFY_TOPIC to enable)}${NTFY_PROXY:+ via proxy}" \
		"default" "satellite"
	log "FIRST RUN: startup notification sent"
fi

# ── Daily heartbeat (after 09:00, once per day, only when everything OK) ──
# Includes stats read directly from the default SQLite crawler.db using a
# read-only SQLite URI when that file exists. PostgreSQL is not queried here;
# if the file is absent or the query fails, a placeholder is sent instead.
# The heartbeat timestamp file is touched after the notification attempt so
# the heartbeat runs at most once per day regardless of delivery outcome.
HB="$WD_DIR/last_heartbeat"
hb_day=""
[ -f "$HB" ] && hb_day=$(date -d "@$(stat -c %Y "$HB")" '+%F' 2>/dev/null)
if [ "$hb_day" != "$(date '+%F')" ] && [ "$(date +%H)" -ge 9 ]; then
	allok=1
	for k in "${!CUR[@]}"; do [ "${CUR[$k]%%|*}" = "ok" ] || allok=0; done
	if [ "$allok" = "1" ] && [ ${#CUR[@]} -gt 0 ]; then
		STATS=""
		if [ -f "$DB_PATH" ]; then
			STATS=$(sqlite3 "file:$DB_PATH?mode=ro" "
                SELECT 'groups indexed: ' || (SELECT COUNT(*) FROM groups WHERE status!='deleted' AND duplicate_of_group_id IS NULL)
                    || chr(10) || 'links waiting/connecting: ' || (SELECT COUNT(*) FROM submitted_links WHERE status IN ('pending','connecting'));
            " 2>/dev/null)
		fi
		[ -n "$STATS" ] || STATS="(stats unavailable this cycle)"
		ntfy "[crawlerbot] daily heartbeat" "All services healthy ($(date '+%F %H:%M')).

$STATS" "low" "bar_chart"
		touch "$HB"
		log "Daily heartbeat sent (with stats)"
	fi
fi

log "cycle completed: $(for k in "${!CUR[@]}"; do printf '%s=%s ' "$k" "${CUR[$k]%%|*}"; done)"
# Bound the local run log (best effort) so cron never grows it without limit.
if [ -f "$LOG" ]; then
	if [ "$(wc -c <"$LOG" 2>/dev/null || echo 0)" -gt 262144 ]; then
		if tail -n 500 "$LOG" >"$LOG.tmp.$$" 2>/dev/null; then
			mv -f "$LOG.tmp.$$" "$LOG" 2>/dev/null || rm -f "$LOG.tmp.$$" 2>/dev/null
		else
			rm -f "$LOG.tmp.$$" 2>/dev/null
		fi
	fi
fi
exit 0
