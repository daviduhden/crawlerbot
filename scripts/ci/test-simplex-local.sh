#!/usr/bin/env bash
# Isolated local smoke test for source-built SimpleX Chat with PostgreSQL.
# Never contacts public SimpleX servers: only a dummy 127.0.0.1 SMP address
# is configured, and no groups/contacts are joined.
#
# Assumes a disposable PostgreSQL at 127.0.0.1:5432 with database simplex_test
# (user postgres, password PGPASSWORD or the CI test default) and the Python
# websockets module. It creates a unique timestamp+PID schema and a local test
# profile, and does not drop the schema; never point it at an operator or
# production database.
set -euo pipefail
SIMPLEX_BIN="${SIMPLEX_BIN:-./simplex-chat}"
if [[ -z $SIMPLEX_BIN ]] || [ ! -x "$SIMPLEX_BIN" ]; then
	echo "ERROR: built simplex-chat binary not found at $SIMPLEX_BIN" >&2
	exit 1
fi
# Temporary work/files directory; cleanup always stops the CLI and removes the
# temp dir, but intentionally leaves the test schema in PostgreSQL for CI to
# discard.
WORK=$(mktemp -d "${TMPDIR:-/tmp}/simplex-local-ci-XXXXXX")
cleanup() {
	if [ -n "${CHAT_PID:-}" ] && kill -0 "$CHAT_PID" 2>/dev/null; then
		kill -TERM "$CHAT_PID" 2>/dev/null || true
		wait "$CHAT_PID" 2>/dev/null || true
	fi
	rm -rf "$WORK"
}
trap cleanup EXIT INT TERM
mkdir -p "$WORK/files"
# Hardcoded local test endpoint and non-production WebSocket port 55225; the
# unique schema prefix separates repeated runs in the same test database (the
# fixed port means concurrent local runs would collide).
DSN="postgresql://postgres:${PGPASSWORD:-postgres_test_password}@127.0.0.1:5432/simplex_test"
PORT=55225
SCHEMA="ci_$(date +%s)_$$"

# Start simplex-chat with --create-schema and wait up to ~90s for its local
# WebSocket port; log capture is printed only on startup failure.
start_cli() {
	"$SIMPLEX_BIN" \
		-p "$PORT" --host-mode public \
		-d "$DSN" --schema-prefix "$SCHEMA" --pool-size 2 --create-schema \
		-s "127.0.0.1:1" -q 2048 -y \
		--files-folder "$WORK/files" --mute >"$WORK/cli.log" 2>&1 &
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
asyncio.run(main())
PY
}

# First start: obtain or create a local user and verify a userId is returned.
start_cli
USER1=$(ws_cmd "/user")
UID1=$(printf '%s' "$USER1" | python3 -c 'import json,sys; d=json.load(sys.stdin); print((d.get("user") or {}).get("userId", ""))')
if [ -z "$UID1" ]; then
	echo "No local user yet; creating profile on PostgreSQL test schema"
	ws_cmd '/_create user {"displayName":"ci-bot"}' >/dev/null
	USER1=$(ws_cmd "/user")
	UID1=$(printf '%s' "$USER1" | python3 -c 'import json,sys; d=json.load(sys.stdin); print((d.get("user") or {}).get("userId", ""))')
fi
[ -n "$UID1" ] || {
	echo "ERROR: failed to obtain local userId" >&2; exit 1
}
ws_cmd "/_show_address $UID1" >"$WORK/address.json" || true
# Restart against the same PostgreSQL schema; the userId must survive.
stop_cli
start_cli
USER2=$(ws_cmd "/user")
UID2=$(printf '%s' "$USER2" | python3 -c 'import json,sys; d=json.load(sys.stdin); print((d.get("user") or {}).get("userId", ""))')
if [ "$UID1" != "$UID2" ]; then
	echo "ERROR: SimpleX identity did not persist across restart ($UID1 != $UID2)" >&2
	exit 1
fi
stop_cli
echo "SimpleX PostgreSQL smoke test passed: user $UID1 persisted across restart (schema $SCHEMA)"
