#!/usr/bin/env bash
# Isolated local smoke test for source-built SimpleX Chat. Default backend is
# SQLite/SQLCipher; set SIMPLEX_TEST_BACKEND=postgres to exercise an optional
# PostgreSQL build. Never contacts public SimpleX servers: only a dummy
# 127.0.0.1 SMP address is configured, and no groups/contacts are joined.
#
# SQLite mode uses temporary database files and a synthetic SQLCipher test key
# to verify encryption capability, then checks identity persistence across a
# restart. PostgreSQL mode assumes a disposable PostgreSQL at 127.0.0.1:5432
# with database simplex_test (user postgres, password PGPASSWORD or the CI
# test default), creates a unique schema and drops it during cleanup.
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
WORK=$(mktemp -d "${TMPDIR:-/tmp}/simplex-local-ci-XXXXXX")
CHAT_PID=""
SCHEMA=""
# Ephemeral local test endpoint: choose a free loopback port so concurrent
# runs on the same host do not collide. The test PostgreSQL password is passed
# via PGPASSWORD, never embedded in the DSN/argv.
DSN="postgresql://postgres@127.0.0.1:5432/simplex_test"
export PGPASSWORD="${PGPASSWORD:-postgres_test_password}"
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
trap cleanup EXIT INT TERM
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
# WebSocket port; log capture is printed only on startup failure.
start_cli() {
	if [ "$BACKEND" = "postgres" ]; then
		"$SIMPLEX_BIN" \
			-p "$PORT" --host-mode public \
			-d "$DSN" --schema-prefix "$SCHEMA" --pool-size 2 --create-schema \
			-s "smp://LcJU@127.0.0.1:1" -q 2048 -y \
			--create-bot-display-name ci-bot \
			--files-folder "$WORK/files" --mute >"$WORK/cli.log" 2>&1 &
	else
		"$SIMPLEX_BIN" \
			-p "$PORT" --host-mode public \
			-d "$DB_PREFIX" -k "$SQLCIPHER_KEY" \
			-s "smp://LcJU@127.0.0.1:1" -q 2048 -y \
			--create-bot-display-name ci-bot \
			--files-folder "$WORK/files" --mute >"$WORK/cli.log" 2>&1 &
	fi
	CHAT_PID=$!
	for _ in $(seq 1 90); do
		if ! kill -0 "$CHAT_PID" 2>/dev/null; then
			echo "ERROR: simplex-chat exited during startup" >&2
			tail -50 "$WORK/cli.log" >&2 || true
			exit 1
		fi
		if timeout 2 bash -c "echo >/dev/tcp/127.0.0.1/$PORT" 2>/dev/null; then
			return 0
		fi
		sleep 1
	done
	echo "ERROR: simplex-chat WebSocket did not open" >&2
	tail -50 "$WORK/cli.log" >&2 || true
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
        raise SystemExit(f"timed out waiting for response to {cmd!r}")
asyncio.run(main())
PY
}

# First start: obtain or create a local user and verify a userId is returned.
start_cli
USER1=$(ws_cmd "/user")
UID1=$(printf '%s' "$USER1" | python3 -c 'import json,sys; d=json.load(sys.stdin); print((d.get("user") or {}).get("userId", ""))')
if [ -z "$UID1" ]; then
	echo "No local user yet; creating profile on $BACKEND test store"
	CREATE_RESP=$(ws_cmd '/_create user {"profile":{"displayName":"ci-bot","fullName":"","localAlias":""},"pastTimestamp":false,"userChatRelay":false}')
	printf '%s' "$CREATE_RESP" | python3 -c 'import json,sys; d=json.load(sys.stdin); t=d.get("type"); uid=((d.get("user") or {}).get("userId")); raise SystemExit(0) if t == "activeUser" and uid else SystemExit("ERROR: creating local user failed: "+str(t))'
	USER1=$(ws_cmd "/user")
	UID1=$(printf '%s' "$USER1" | python3 -c 'import json,sys; d=json.load(sys.stdin); print((d.get("user") or {}).get("userId", ""))')
fi
[ -n "$UID1" ] || {
	echo "ERROR: failed to obtain local userId" >&2; exit 1
}
ADDR_RESP=$(ws_cmd "/_show_address $UID1")
printf '%s' "$ADDR_RESP" | python3 -c 'import json,sys; json.load(sys.stdin)' >/dev/null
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
USER2=$(ws_cmd "/user")
UID2=$(printf '%s' "$USER2" | python3 -c 'import json,sys; d=json.load(sys.stdin); print((d.get("user") or {}).get("userId", ""))')
if [ "$UID1" != "$UID2" ]; then
	echo "ERROR: SimpleX identity did not persist across restart ($UID1 != $UID2)" >&2
	exit 1
fi
stop_cli
if [ "$BACKEND" = "postgres" ]; then
	echo "SimpleX PostgreSQL smoke test passed: user $UID1 persisted across restart (schema $SCHEMA)"
else
	echo "SimpleX SQLite/SQLCipher smoke test passed: user $UID1 persisted across restart"
fi
