#!/usr/bin/env bash
# Isolated local smoke test for source-built SimpleX Chat. Default backend is
# SQLite/SQLCipher; set SIMPLEX_TEST_BACKEND=postgres to exercise an optional
# PostgreSQL build. Never contacts public SimpleX servers: only dummy
# loopback SMP, XFTP and SOCKS endpoints are configured, and no groups/contacts are joined.
#
# SQLite mode uses temporary database files and a synthetic SQLCipher test key
# to verify encryption capability, then checks identity persistence across a
# restart. PostgreSQL mode assumes a disposable PostgreSQL at 127.0.0.1:5432
# with database simplex_test (owner crawler_ci, password in PGPASSWORD), creates a unique schema and drops it during cleanup.
set -euo pipefail
SIMPLEX_BIN="${SIMPLEX_BIN:-./simplex-chat}"
if [[ -z $SIMPLEX_BIN ]] || [ ! -x "$SIMPLEX_BIN" ]; then
	echo "ERROR: built simplex-chat binary not found at $SIMPLEX_BIN" >&2
	exit 1
fi
BACKEND="${SIMPLEX_TEST_BACKEND:-sqlite}"
case "$BACKEND" in
sqlite | postgres) ;;
*)
	echo "ERROR: SIMPLEX_TEST_BACKEND must be sqlite or postgres" >&2
	exit 2
	;;
esac
# Temporary work/files directory; cleanup always stops the CLI, removes the
# temp dir and drops the unique PostgreSQL test schema when available.
CHAT_PID=""
SCHEMA=""
# Ephemeral local test endpoint: choose a free loopback port so concurrent
# runs on the same host do not collide. The test PostgreSQL password is passed
# via PGPASSWORD, never embedded in the DSN/argv.
DSN="postgresql://crawler_ci@127.0.0.1:5432/simplex_test"
if [ "$BACKEND" = postgres ]; then
	: "${PGPASSWORD:?Set the disposable crawler_ci password}"
fi
WORK=$(mktemp -d "${TMPDIR:-/tmp}/simplex-local-ci-XXXXXX")
cleanup() {
	local status=$?
	trap - EXIT INT TERM
	set +e
	if [ -n "${CHAT_PID:-}" ] && kill -0 "$CHAT_PID" 2>/dev/null; then
		kill -TERM "$CHAT_PID" 2>/dev/null || true
		for _ in $(seq 1 25); do
			kill -0 "$CHAT_PID" 2>/dev/null || break
			sleep 1
		done
		if kill -0 "$CHAT_PID" 2>/dev/null; then kill -9 "$CHAT_PID" 2>/dev/null || true; fi
		wait "$CHAT_PID" 2>/dev/null || true
	fi
	if [ "$BACKEND" = "postgres" ] && [ -n "${SCHEMA:-}" ] && command -v psql >/dev/null 2>&1; then
		psql "$DSN" -v ON_ERROR_STOP=1 -q \
			-c "DROP SCHEMA IF EXISTS \"${SCHEMA}_chat_schema\" CASCADE;" \
			-c "DROP SCHEMA IF EXISTS \"${SCHEMA}_agent_schema\" CASCADE;" >/dev/null 2>&1 || true
	fi
	rm -rf "$WORK"
	exit "$status"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
mkdir -p "$WORK/files"
PORT=$(python3 - <<'PYPORT'
import socket
s = socket.socket()
s.bind(("127.0.0.1", 0))
print(s.getsockname()[1])
s.close()
PYPORT
)
if ! [[ $PORT =~ ^[0-9]+$ ]]; then
	echo "ERROR: could not allocate a local test port" >&2
	exit 1
fi
SCHEMA="ci_$(date +%s)_$$"
[[ $SCHEMA =~ ^ci_[0-9]+_[0-9]+$ ]] || {
	echo "ERROR: generated invalid PostgreSQL test schema name" >&2
	exit 1
}
DB_PREFIX="$WORK/simplex"
SQLCIPHER_KEY="ci-sqlcipher-test-key"

# Start simplex-chat with the selected store and wait up to ~90s for its local
# WebSocket port; keep raw CLI diagnostics private.
start_cli() {
	if [ "$BACKEND" = "postgres" ]; then
		"$SIMPLEX_BIN" \
			-p "$PORT" --host-mode public \
			-d "$DSN" --schema-prefix "$SCHEMA" --pool-size 2 --create-schema \
			-s "smp://LcJU@127.0.0.1:1" --xftp-server "xftp://LcJU@127.0.0.2:2" \
			--socks-proxy 127.0.0.1:1 --socks-mode always --smp-proxy-fallback no -q 2048 -y \
			--create-bot-display-name ci-bot \
			--files-folder "$WORK/files" --mute >"$WORK/cli.log" 2>&1 &
	else
		"$SIMPLEX_BIN" \
			-p "$PORT" --host-mode public \
			-d "$DB_PREFIX" -k "$SQLCIPHER_KEY" \
			-s "smp://LcJU@127.0.0.1:1" --xftp-server "xftp://LcJU@127.0.0.2:2" \
			--socks-proxy 127.0.0.1:1 --socks-mode always --smp-proxy-fallback no -q 2048 -y \
			--create-bot-display-name ci-bot \
			--files-folder "$WORK/files" --mute >"$WORK/cli.log" 2>&1 &
	fi
	CHAT_PID=$!
	for _ in $(seq 1 90); do
		if ! kill -0 "$CHAT_PID" 2>/dev/null; then
			echo "ERROR: simplex-chat exited during startup" >&2
			exit 1
		fi
		if timeout 2 bash -c "echo >/dev/tcp/127.0.0.1/$PORT" 2>/dev/null; then
			return 0
		fi
		sleep 1
	done
	echo "ERROR: simplex-chat WebSocket did not open" >&2
	exit 1
}

stop_cli() {
	if [ -n "${CHAT_PID:-}" ] && kill -0 "$CHAT_PID" 2>/dev/null; then
		kill -TERM "$CHAT_PID" 2>/dev/null || true
		for _ in $(seq 1 25); do
			kill -0 "$CHAT_PID" 2>/dev/null || break
			sleep 1
		done
		if kill -0 "$CHAT_PID" 2>/dev/null; then kill -9 "$CHAT_PID" 2>/dev/null || true; fi
		wait "$CHAT_PID" 2>/dev/null || true
	fi
	CHAT_PID=""
}

ws_cmd() {
	python3 - "$PORT" "$1" <<'PY'
import asyncio, json, sys
port, cmd = int(sys.argv[1]), sys.argv[2]
async def main():
    import websockets
    async with websockets.connect(f"ws://127.0.0.1:{port}", max_size=2*1024*1024, open_timeout=10) as ws:
        await ws.send(json.dumps({"corrId": "ci1", "cmd": cmd}))
        for _ in range(10):
            m = json.loads(await asyncio.wait_for(ws.recv(), 20))
            if m.get("corrId") == "ci1":
                print(json.dumps(m.get("resp", {})))
                return
        raise SystemExit("timed out waiting for a CLI response")
asyncio.run(main())
PY
}

# Only an explicit noActiveUser reply permits creation on this fresh store.
active_user_id() {
	python3 -c '
import json, sys
match json.load(sys.stdin):
    case {"type": "activeUser", "user": {"userId": uid}} if type(uid) is int and uid > 0:
        print(uid)
    case {"type": "chatCmdError", "chatError": {"type": "error", "errorType": {"type": "noActiveUser"}}}:
        pass
    case _:
        raise SystemExit("ERROR: unexpected active user response")
'
}
start_cli
UID1=$(ws_cmd "/user" | active_user_id)
if [ -z "$UID1" ]; then
	echo "No local user yet; creating profile on $BACKEND test store"
	created=$(ws_cmd '/_create user {"profile":{"displayName":"ci-bot","fullName":"","localAlias":""},"pastTimestamp":false,"userChatRelay":false}' | active_user_id)
	UID1=$(ws_cmd "/user" | active_user_id)
	if [ -z "$UID1" ] || [ "$UID1" != "$created" ]; then
		echo "ERROR: failed to confirm local test user" >&2
		exit 1
	fi
fi
ADDR_RESP=$(ws_cmd "/_show_address $UID1")
printf '%s' "$ADDR_RESP" | python3 -c '
import json, sys
response = json.load(sys.stdin)
match response:
    case {"type": "userContactLink", "contactLink": dict()}:
        pass
    case {"type": "chatCmdError", "chatError": {"type": "errorStore", "storeError": {"type": "userContactLinkNotFound"}}}:
        pass
    case _:
        raise SystemExit("ERROR: unexpected /_show_address response")
'
stop_cli
if [ "$BACKEND" = "sqlite" ]; then
	if [ ! -s "${DB_PREFIX}_chat.db" ]; then
		echo "ERROR: expected non-empty SQLite/SQLCipher chat database was not created" >&2
		exit 1
	fi
	if [ "$(head -c 15 "${DB_PREFIX}_chat.db" 2>/dev/null)" = "SQLite format 3" ]; then
		echo "ERROR: SQLCipher key was not applied to the SQLite store" >&2
		exit 1
	fi
fi
# Restart against the same SQLite/SQLCipher files or PostgreSQL schema; the
# userId must survive.
start_cli
UID2=$(ws_cmd "/user" | active_user_id)
if [ "$UID1" != "$UID2" ]; then
	echo "ERROR: SimpleX identity did not persist across restart" >&2
	exit 1
fi
stop_cli
if [ "$BACKEND" = "postgres" ]; then
	echo "SimpleX PostgreSQL smoke test passed: identity persisted across restart"
else
	echo "SimpleX SQLite/SQLCipher smoke test passed: identity persisted across restart"
fi
