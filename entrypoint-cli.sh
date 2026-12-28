#!/bin/sh
# shellcheck disable=SC3043  # local is supported by dash (Ubuntu /bin/sh) and bash
# SimpleX CLI entrypoint and supervision watchdog.
#
# No 'set -e': the watchdog loop must survive simplex-chat crashes.
#
# SECURITY / DATA INTEGRITY:
# - The CLI is started ONLY after Tor's SOCKS5 port answers. If Tor is not
#   available, simplex-chat is never started (fail-closed); container network
#   topology also prevents direct clearnet access.
# - The upstream SQLCipher-capable SQLite build is the default SimpleX CLI
#   store; this entrypoint does not inject a passphrase itself. In optional
#   PostgreSQL mode it also waits for a TCP answer from PostgreSQL before
#   starting or respawning simplex-chat. It never creates an identity, schema
#   or database itself; simplex-chat owns its schema.
# - This script NEVER modifies, deletes or checkpoints SimpleX Chat's SQLite
#   databases or their WAL/journal/SHM files. SQLite itself performs crash
#   recovery; deleting auxiliary files can corrupt the cryptographic identity.
#   The optional PostgreSQL backend is likewise left entirely to simplex-chat.
# - Legacy CLEAN_CLI_SENT_ON_START is ignored (kept only to warn operators).
#
# GRACEFUL SHUTDOWN: as PID 1 the shell does not get default SIGTERM handling,
# so the trap forwards TERM and waits for a clean exit (long sleeps run as
# background jobs plus "wait" so signals are handled promptly).
set -u

DB_DIR="${SIMPLEX_DB_DIR:-/root/.simplex-bot}"
FILES_DIR="$DB_DIR/files"
SIMPLEX_PORT_INNER="${SIMPLEX_PORT:-5225}"
TOR_HOST="${TOR_HOST:-tor}"
TOR_PORT="${TOR_PORT:-9050}"
SIMPLEX_DB_BACKEND="${SIMPLEX_DB_BACKEND:-sqlite}"
SIMPLEX_DATABASE_URL="${SIMPLEX_DATABASE_URL:-}"
SIMPLEX_DB_HOST="${SIMPLEX_DB_HOST:-}"
SIMPLEX_DB_PORT="${SIMPLEX_DB_PORT:-5432}"
SIMPLEX_SCHEMA_PREFIX="${SIMPLEX_SCHEMA_PREFIX:-simplex_v1}"
SIMPLEX_DB_POOL_SIZE="${SIMPLEX_DB_POOL_SIZE:-2}"

ts() { date -u '+%Y-%m-%dT%H:%M:%SZ'; }
log() { echo "[$(ts)] [watchdog] $*" >&2; }

# Validate numeric/enum options before they are interpolated into commands.
case "$SIMPLEX_PORT_INNER" in
"" | *[!0-9]*)
	log "ERROR: SIMPLEX_PORT must be numeric"
	exit 2
	;;
esac
if [ "$SIMPLEX_PORT_INNER" -lt 1 ] || [ "$SIMPLEX_PORT_INNER" -gt 65535 ]; then
	log "ERROR: SIMPLEX_PORT out of range"
	exit 2
fi
case "$SIMPLEX_DB_PORT" in
"" | *[!0-9]*)
	log "ERROR: SIMPLEX_DB_PORT must be numeric"
	exit 2
	;;
esac
if [ "$SIMPLEX_DB_PORT" -lt 1 ] || [ "$SIMPLEX_DB_PORT" -gt 65535 ]; then
	log "ERROR: SIMPLEX_DB_PORT out of range"
	exit 2
fi
case "$TOR_PORT" in
"" | *[!0-9]*)
	log "ERROR: TOR_PORT must be numeric"
	exit 2
	;;
esac
if [ "$TOR_PORT" -lt 1 ] || [ "$TOR_PORT" -gt 65535 ]; then
	log "ERROR: TOR_PORT out of range"
	exit 2
fi
case "$TOR_HOST" in
"" | *[!A-Za-z0-9._:-]*)
	log "ERROR: TOR_HOST contains unsupported characters"
	exit 2
	;;
esac
case "$SIMPLEX_DB_POOL_SIZE" in
"" | *[!0-9]*)
	log "ERROR: SIMPLEX_DB_POOL_SIZE must be numeric"
	exit 2
	;;
esac
if [ "$SIMPLEX_DB_POOL_SIZE" -lt 1 ] || [ "$SIMPLEX_DB_POOL_SIZE" -gt 20 ]; then
	log "ERROR: SIMPLEX_DB_POOL_SIZE must be between 1 and 20"
	exit 2
fi
case "$SIMPLEX_SCHEMA_PREFIX" in
"" | *[!A-Za-z0-9_]*)
	log "ERROR: SIMPLEX_SCHEMA_PREFIX must contain only letters, digits and underscores"
	exit 2
	;;
esac

# Fail closed if the runtime DB selection does not match the store compiled
# into the image (the build backend marker is baked into the runtime image).
BUILD_BACKEND_FILE="${SIMPLEX_CLIENT_BACKEND_FILE:-/usr/local/share/simplex-chat.backend}"
if [ ! -r "$BUILD_BACKEND_FILE" ]; then
	log "ERROR: missing built SimpleX client backend marker: $BUILD_BACKEND_FILE"
	exit 1
fi
BUILD_BACKEND=$(tr -d '[:space:]' <"$BUILD_BACKEND_FILE" 2>/dev/null || true)
case "$BUILD_BACKEND" in
sqlite | postgres) ;;
*)
	log "ERROR: invalid built SimpleX client backend marker: ${BUILD_BACKEND:-<empty>}"
	exit 1
	;;
esac
if [ "$BUILD_BACKEND" != "$SIMPLEX_DB_BACKEND" ]; then
	log "ERROR: SIMPLEX_DB_BACKEND=${SIMPLEX_DB_BACKEND} does not match built SimpleX client backend ${BUILD_BACKEND}"
	exit 1
fi

log "SimpleX CLI entrypoint starting (database dir: $DB_DIR, ws port: $SIMPLEX_PORT_INNER)"

if [ "${CLEAN_CLI_SENT_ON_START:-0}" = "1" ]; then
	log "WARNING: CLEAN_CLI_SENT_ON_START is deprecated and ignored; SimpleX DBs are never modified"
fi

# Validate backend selection and fail fast on missing secret/DSN material.
# When SIMPLEX_DB_PASSWORD_FILE is set, its value goes into PGPASSWORD only
# and is never logged (the DSN itself omits the password).
if [ "$SIMPLEX_DB_BACKEND" = "postgres" ]; then
	if [ -z "$SIMPLEX_DATABASE_URL" ]; then
		log "ERROR: SIMPLEX_DATABASE_URL is required when SIMPLEX_DB_BACKEND=postgres"
		exit 1
	fi
	# Never put a password in process arguments: the DSN is passed to the CLI
	# via argv, so require SIMPLEX_DB_PASSWORD_FILE for the secret instead.
	if printf '%s' "$SIMPLEX_DATABASE_URL" | grep -Eiq '^[a-z][a-z0-9+.-]*://[^/@]*:[^@/]*@|(^|[[:space:];&?])password[[:space:]]*='; then
		log "ERROR: SIMPLEX_DATABASE_URL must not embed a password; use SIMPLEX_DB_PASSWORD_FILE"
		exit 1
	fi
	case "$SIMPLEX_DATABASE_URL" in
	postgresql://* | postgres://*) ;;
	*)
		log "ERROR: SIMPLEX_DATABASE_URL must be a postgresql:// URI (no key-value DSN)"
		exit 1
		;;
	esac
	if [ -n "${SIMPLEX_DB_PASSWORD_FILE:-}" ]; then
		if [ ! -r "$SIMPLEX_DB_PASSWORD_FILE" ]; then
			log "ERROR: cannot read SIMPLEX_DB_PASSWORD_FILE"
			exit 1
		fi
		PGPASSWORD=$(cat "$SIMPLEX_DB_PASSWORD_FILE")
		export PGPASSWORD
	fi
	if [ -z "$SIMPLEX_DB_HOST" ]; then
		# Extract host from postgresql://user@host:port/db without logging credentials.
		SIMPLEX_DB_HOST=$(printf '%s' "$SIMPLEX_DATABASE_URL" | sed -E 's#^postgresql://[^@/]*@([^:/]+).*#\1#')
	fi
	case "$SIMPLEX_DB_HOST" in
	"" | *[!A-Za-z0-9._:-]*)
		log "ERROR: SIMPLEX_DB_HOST must be a valid host name or address"
		exit 1
		;;
	esac
elif [ "$SIMPLEX_DB_BACKEND" != "sqlite" ]; then
	log "ERROR: unsupported SIMPLEX_DB_BACKEND=$SIMPLEX_DB_BACKEND (use postgres or sqlite)"
	exit 1
fi

# Prepare only the files directory (mkdir also ensures the parent identity
# mount point exists); the script never creates or inspects database files.
if ! mkdir -p "$FILES_DIR" 2>/dev/null; then
	log "ERROR: cannot create files directory $FILES_DIR (check volume permissions)"
	exit 1
fi
if [ ! -w "$FILES_DIR" ]; then
	log "ERROR: files directory $FILES_DIR is not writable"
	exit 1
fi

CHAT_PID=""
SHUTTING_DOWN=0

# Stop the child cleanly on TERM/INT: ask simplex-chat to exit, allow up to
# 25 seconds to close its store, then force-kill as a last resort.
# shellcheck disable=SC2329  # invoked indirectly by trap
on_shutdown() {
	SHUTTING_DOWN=1
	log "Shutdown signal received — stopping simplex-chat (pid=${CHAT_PID:-?})..."
	if [ -n "$CHAT_PID" ] && kill -0 "$CHAT_PID" 2>/dev/null; then
		kill -TERM "$CHAT_PID" 2>/dev/null || true
		local i
		for i in $(seq 1 25); do
			kill -0 "$CHAT_PID" 2>/dev/null || break
			sleep 1
		done
		if kill -0 "$CHAT_PID" 2>/dev/null; then
			log "simplex-chat did not exit within 25s — SIGKILL"
			kill -9 "$CHAT_PID" 2>/dev/null || true
		fi
	fi
	log "Shutdown complete."
	exit 0
}
trap on_shutdown TERM INT

# TCP reachability probes use bash's /dev/tcp (bash is part of the runtime
# image); they do not query or modify any SimpleX or PostgreSQL state.
tcp_probe_ok() {
	# $1 and $2 intentionally expand inside the child bash process.
	# shellcheck disable=SC2016
	timeout 4 bash -c 'echo >/dev/tcp/"$1"/"$2"' _ "$1" "$2" 2>/dev/null
}

tor_tcp_ok() {
	tcp_probe_ok "$1" "$TOR_PORT"
}

postgres_tcp_ok() {
	[ "$SIMPLEX_DB_BACKEND" = "postgres" ] || return 0
	[ -n "$SIMPLEX_DB_HOST" ] || return 1
	tcp_probe_ok "$SIMPLEX_DB_HOST" "$SIMPLEX_DB_PORT"
}

# Optional PostgreSQL mode: keep the CLI stopped until PostgreSQL answers so a
# transient database outage cannot make simplex-chat start without its store.
wait_for_postgres() {
	[ "$SIMPLEX_DB_BACKEND" = "postgres" ] || return 0
	while [ "$SHUTTING_DOWN" = "0" ]; do
		if postgres_tcp_ok; then
			return 0
		fi
		log "PostgreSQL at ${SIMPLEX_DB_HOST}:${SIMPLEX_DB_PORT} is not reachable; waiting (no identity creation)"
		sleep 5 &
		wait $!
	done
	return 1
}

resolve_tor() {
	local ip
	ip=$(getent ahosts "$TOR_HOST" 2>/dev/null | awk 'NR==1 {print $1}')
	if [ -z "$ip" ]; then
		return 1
	fi
	echo "$ip"
}

# Fail-closed Tor gate: re-resolve the Tor host on each attempt and require an
# accepting SOCKS5 port before simplex-chat is launched.
wait_for_tor() {
	local ip
	while [ "$SHUTTING_DOWN" = "0" ]; do
		ip=$(resolve_tor) || ip=""
		if [ -n "$ip" ]; then
			if tor_tcp_ok "$ip"; then
				echo "$ip"
				return 0
			fi
			log "Tor proxy at ${ip}:${TOR_PORT} is not accepting connections; waiting (fail-closed)"
		else
			log "Could not resolve Tor host '${TOR_HOST}'; waiting (fail-closed)"
		fi
		sleep 5 &
		wait $!
	done
	return 1
}

port_is_open() {
	local port="${1:-$SIMPLEX_PORT_INNER}"
	timeout 3 bash -c "echo >/dev/tcp/127.0.0.1/${port}" 2>/dev/null
}

# Restart backoff: starts at 2s, doubles for repeated failures and is capped
# at 300s. A run lasting at least 300s resets the delay to 2s.
RESTART_DELAY=2
MAX_RESTART_DELAY=300

while [ "$SHUTTING_DOWN" = "0" ]; do
	log "Resolving Tor proxy before starting simplex-chat..."
	TOR_IP=$(wait_for_tor) || break
	log "Tor proxy ready at ${TOR_IP}:${TOR_PORT}"
	wait_for_postgres || break

	STARTED_AT=$(date +%s)
	log "Starting simplex-chat (db backend: ${SIMPLEX_DB_BACKEND})..."
	# Note: --chat-item-ttl is not a CLI flag. Do NOT modify the CLI settings
	# table via SQL; processed items are pruned through the official WebSocket
	# API (/_delete item <ref> <id> internal) by bot.py's delete_worker.
	# Build argv without unquoted word-splitting of environment values.
	if [ "$SIMPLEX_DB_BACKEND" = "postgres" ]; then
		set -- simplex-chat \
			-p "$SIMPLEX_PORT_INNER" \
			--host-mode public \
			-d "$SIMPLEX_DATABASE_URL" \
			--schema-prefix "$SIMPLEX_SCHEMA_PREFIX" \
			--pool-size "$SIMPLEX_DB_POOL_SIZE" \
			--create-schema \
			--socks-proxy "${TOR_IP}:${TOR_PORT}" \
			--socks-mode always \
			--smp-proxy unprotected \
			--smp-proxy-fallback no \
			-q 8192 \
			-y \
			--files-folder "$FILES_DIR" \
			--mute
	else
		set -- simplex-chat \
			-p "$SIMPLEX_PORT_INNER" \
			--host-mode public \
			-d "$DB_DIR/chat" \
			--socks-proxy "${TOR_IP}:${TOR_PORT}" \
			--socks-mode always \
			--smp-proxy unprotected \
			--smp-proxy-fallback no \
			-q 8192 \
			-y \
			--files-folder "$FILES_DIR" \
			--mute
	fi
	if [ -n "${SMP_SERVERS:-}" ]; then
		set -- "$@" -s "$SMP_SERVERS"
	fi
	if [ -n "${BOT_DISPLAY_NAME:-}" ]; then
		set -- "$@" --create-bot-display-name "$BOT_DISPLAY_NAME"
	fi
	# Keep WebSocket command payloads out of container logs. The supervisor
	# reports dependency, readiness, exit and restart events separately.
	"$@" >/dev/null 2>&1 &
	CHAT_PID=$!
	log "simplex-chat running as PID=$CHAT_PID"

	# Wait up to ~90s for the WebSocket port to open; an early process death
	# or timeout terminates the child and goes through the bounded backoff.
	READY=0
	for i in $(seq 1 18); do
		[ "$SHUTTING_DOWN" = "1" ] && break
		sleep 5 &
		wait $!
		if ! kill -0 "$CHAT_PID" 2>/dev/null; then
			log "simplex-chat died during startup"
			break
		fi
		if port_is_open "$SIMPLEX_PORT_INNER"; then
			log "Port $SIMPLEX_PORT_INNER is open — simplex-chat ready"
			READY=1
			break
		fi
		log "Waiting for port $SIMPLEX_PORT_INNER... ($((i * 5))s)"
	done

	if [ "$READY" = "0" ]; then
		if [ "$SHUTTING_DOWN" = "1" ]; then break; fi
		log "simplex-chat failed to become ready; stopping it"
		kill -TERM "$CHAT_PID" 2>/dev/null || true
		sleep 2 &
		wait $!
		kill -9 "$CHAT_PID" 2>/dev/null || true
		wait "$CHAT_PID" 2>/dev/null || true
		CHAT_PID=""
		log "Retrying in ${RESTART_DELAY}s"
		sleep "$RESTART_DELAY" &
		wait $!
		RESTART_DELAY=$((RESTART_DELAY * 2))
		[ "$RESTART_DELAY" -gt "$MAX_RESTART_DELAY" ] && RESTART_DELAY=$MAX_RESTART_DELAY
		continue
	fi

	# ── Continuous health monitor ─────────────────────────────────────────
	# Per-CLI zombie flag paths (written by bot.py when the CLI reports
	# repeated store transaction errors). The legacy DB_DIR path and the two
	# shared bind-mount paths are checked so each profile sees the flag from
	# the bot's writable data directory. The flag only triggers a process
	# restart and is removed; no database files are touched.
	ZOMBIE_FLAG="$DB_DIR/zombie_restart_flag_${SIMPLEX_PORT_INNER}"
	ZOMBIE_FLAG_BOTDATA="/bot-data/zombie_restart_flag_${SIMPLEX_PORT_INNER}"
	ZOMBIE_FLAG_EXPORTS="/app/shared-exports/zombie_restart_flag_${SIMPLEX_PORT_INNER}"
	consecutive_failures=0
	tor_failures=0
	restart_reason=""

	while kill -0 "$CHAT_PID" 2>/dev/null; do
		sleep 10 &
		wait $!
		[ "$SHUTTING_DOWN" = "1" ] && break

		if [ -f "$ZOMBIE_FLAG" ] || [ -f "$ZOMBIE_FLAG_BOTDATA" ] || [ -f "$ZOMBIE_FLAG_EXPORTS" ]; then
			log "Zombie restart flag detected (port $SIMPLEX_PORT_INNER) — restarting simplex-chat"
			rm -f "$ZOMBIE_FLAG" "$ZOMBIE_FLAG_BOTDATA" "$ZOMBIE_FLAG_EXPORTS" 2>/dev/null || true
			restart_reason="zombie_flag"
			kill -TERM "$CHAT_PID" 2>/dev/null || true
			sleep 2 &
			wait $!
			kill -9 "$CHAT_PID" 2>/dev/null || true
			break
		fi

		if ! kill -0 "$CHAT_PID" 2>/dev/null; then
			log "simplex-chat process died"
			break
		fi

		# Fail-closed: two consecutive Tor failures stop the CLI process instead
		# of letting it operate without a working proxy. In PostgreSQL mode a
		# single probe failure also stops it so it cannot run without its store.
		if ! tor_tcp_ok "$TOR_IP"; then
			tor_failures=$((tor_failures + 1))
			log "WARNING: Tor proxy ${TOR_IP}:${TOR_PORT} unreachable (${tor_failures}/2)"
			if [ "$tor_failures" -ge 2 ]; then
				restart_reason="tor_unavailable"
				log "CRITICAL: Tor unavailable — stopping simplex-chat (fail-closed)"
				kill -TERM "$CHAT_PID" 2>/dev/null || true
				sleep 2 &
				wait $!
				kill -9 "$CHAT_PID" 2>/dev/null || true
				break
			fi
		else
			tor_failures=0
		fi

		if ! postgres_tcp_ok; then
			log "WARNING: PostgreSQL ${SIMPLEX_DB_HOST}:${SIMPLEX_DB_PORT} unreachable — stopping simplex-chat (fail-closed)"
			restart_reason="postgres_unavailable"
			kill -TERM "$CHAT_PID" 2>/dev/null || true
			sleep 2 &
			wait $!
			kill -9 "$CHAT_PID" 2>/dev/null || true
			break
		fi

		# Five consecutive failed port probes (~50s) indicate a hung CLI.
		if port_is_open "$SIMPLEX_PORT_INNER"; then
			if [ "$consecutive_failures" -gt 0 ]; then
				log "Port $SIMPLEX_PORT_INNER recovered (was failing $consecutive_failures times)"
			fi
			consecutive_failures=0
		else
			consecutive_failures=$((consecutive_failures + 1))
			log "WARNING: Port $SIMPLEX_PORT_INNER not responding ($consecutive_failures/5)"
			if [ "$consecutive_failures" -ge 5 ]; then
				restart_reason="port_unresponsive"
				log "CRITICAL: simplex-chat unresponsive for 5 checks — restarting"
				kill -TERM "$CHAT_PID" 2>/dev/null || true
				sleep 3 &
				wait $!
				kill -9 "$CHAT_PID" 2>/dev/null || true
				break
			fi
		fi
	done

	wait "$CHAT_PID" 2>/dev/null
	EXIT_CODE=$?
	CHAT_PID=""
	if [ "$SHUTTING_DOWN" = "1" ]; then break; fi

	NOW=$(date +%s)
	RUNTIME=$((NOW - STARTED_AT))
	if [ "$RUNTIME" -ge 300 ]; then
		# A long healthy run resets the restart backoff.
		RESTART_DELAY=2
	fi
	log "simplex-chat exited (exit_code=$EXIT_CODE reason=${restart_reason:-exit} runtime=${RUNTIME}s) — restarting in ${RESTART_DELAY}s"
	sleep "$RESTART_DELAY" &
	wait $!
	RESTART_DELAY=$((RESTART_DELAY * 2))
	[ "$RESTART_DELAY" -gt "$MAX_RESTART_DELAY" ] && RESTART_DELAY=$MAX_RESTART_DELAY
done

log "Entrypoint loop ended"
exit 0
