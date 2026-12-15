#!/bin/bash
# Manage pinned SimpleX Chat / SimpleXMQ source snapshots and rebuild the CLI
# containers from source. Never replaces binaries inside a running container
# and never touches PostgreSQL/SimpleX identity data. Only lock manifests
# under sources/ (plus timestamped backups under sources/backups) are edited;
# --build recreates CLI containers from the pinned commits while preserving
# named and bind-mounted data.
set -euo pipefail
cd "$(dirname "$0")"

CHAT_URL="https://github.com/simplex-chat/simplex-chat.git"
MQ_URL="https://github.com/simplex-chat/simplexmq.git"
CHAT_LOCK="sources/simplex-chat.lock"
MQ_LOCK="sources/simplexmq.lock"

usage() {
	cat <<'USAGE'
Usage:
  ./update-simplex.sh --show
  ./update-simplex.sh --check
  ./update-simplex.sh --update [--chat-commit <40-hex>] [--mq-commit <40-hex>]
  ./update-simplex.sh --build
  ./update-simplex.sh --update --build

Options:
  --show          Print pinned commits and versions from sources/*.lock.
  --check         Query official master branches and report newer commits and
                  whether the latest simplex-chat pins the latest simplexmq.
  --update        Atomically update manifests to compatible immutable commits
                  (latest master by default, or explicit commits). Refuses
                  incompatible combinations. Does not build or restart anything.
  --build         Rebuild CLI images from pinned sources and recreate CLI
                  containers, preserving PostgreSQL and bind-mounted data.
USAGE
}

CHAT_COMMIT=""
MQ_COMMIT=""
DO_SHOW=0
DO_CHECK=0
DO_UPDATE=0
DO_BUILD=0
# Temporary cabal.project/cabal files live in a mktemp directory removed by
# the trap below; nothing temporary is written into the project tree.
TMPDIR_LOCAL=""
cleanup() { [ -z "$TMPDIR_LOCAL" ] || rm -rf "$TMPDIR_LOCAL"; }
trap cleanup EXIT INT TERM

while [ $# -gt 0 ]; do
	case "$1" in
	--show) DO_SHOW=1 ;;
	--check) DO_CHECK=1 ;;
	--update) DO_UPDATE=1 ;;
	--build) DO_BUILD=1 ;;
	--chat-commit)
		[ $# -ge 2 ] || {
			usage >&2; exit 2
		}
		CHAT_COMMIT="$2"; shift
		;;
	--mq-commit)
		[ $# -ge 2 ] || {
			usage >&2; exit 2
		}
		MQ_COMMIT="$2"; shift
		;;
	-h | --help)
		usage; exit 0
		;;
	*)
		echo "Unknown argument: $1" >&2
		usage >&2; exit 2
		;;
	esac
	shift
done

if [ "$DO_SHOW$DO_CHECK$DO_UPDATE$DO_BUILD" = "0000" ]; then
	usage >&2
	exit 2
fi
for f in "$CHAT_LOCK" "$MQ_LOCK"; do
	[ -f "$f" ] || {
		echo "ERROR: missing manifest $f" >&2; exit 1
	}
done

pinned_chat=$(python3 -c 'import json; print(json.load(open("sources/simplex-chat.lock"))["commit"])')
pinned_mq=$(python3 -c 'import json; print(json.load(open("sources/simplexmq.lock"))["commit"])')

if [ "$DO_SHOW" = "1" ]; then
	python3 - <<'PY'
import json
for path in ("sources/simplex-chat.lock", "sources/simplexmq.lock"):
    d = json.load(open(path))
    print(f"{d['name']}: commit={d['commit']} version={d.get('version','?')} branch={d.get('branch','?')} date={d.get('snapshot_date','?')}")
PY
fi

# --check is read-only with respect to the project: it queries upstream master
# refs (non-interactive git) and downloads the latest cabal.project over HTTPS
# to report whether upstream pins a different simplexmq commit.
if [ "$DO_CHECK" = "1" ]; then
	latest_chat=$(GIT_TERMINAL_PROMPT=0 git ls-remote "$CHAT_URL" refs/heads/master | awk '{print $1}' | head -n 1)
	latest_mq=$(GIT_TERMINAL_PROMPT=0 git ls-remote "$MQ_URL" refs/heads/master | awk '{print $1}' | head -n 1)
	[ -n "$latest_chat" ] && [ -n "$latest_mq" ] || {
		echo "ERROR: could not query upstream master" >&2; exit 1
	}
	echo "Pinned simplex-chat: $pinned_chat"
	echo "Latest simplex-chat: $latest_chat"
	echo "Pinned simplexmq:    $pinned_mq"
	echo "Latest simplexmq:    $latest_mq"
	[ "$pinned_chat" = "$latest_chat" ] && echo "simplex-chat: up to date" || echo "simplex-chat: update available"
	[ "$pinned_mq" = "$latest_mq" ] && echo "simplexmq: up to date" || echo "simplexmq: update available"
	TMPDIR_LOCAL=$(mktemp -d "${TMPDIR:-/tmp}/simplex-check-XXXXXX")
	curl --proto '=https' --tlsv1.2 -fsSL \
		"https://raw.githubusercontent.com/simplex-chat/simplex-chat/${latest_chat}/cabal.project" \
		-o "$TMPDIR_LOCAL/cabal.project"
	latest_chat_pin=$(python3 - "$TMPDIR_LOCAL/cabal.project" <<'PINEOF'
import re, sys
text = open(sys.argv[1]).read()
for block in re.split(r"(?im)^source-repository-package\s*$", text)[1:]:
    block = block.split("source-repository-package", 1)[0]
    if "simplexmq.git" in block:
        m = re.search(r"(?im)^\s*tag:\s*([0-9a-f]{40})\s*$", block)
        if m:
            print(m.group(1).lower()); raise SystemExit(0)
print("")
PINEOF
	)
	if [ -n "$latest_chat_pin" ] && [ "$latest_chat_pin" = "$latest_mq" ]; then
		echo "compatibility: latest simplex-chat pins latest simplexmq"
	else
		echo "compatibility: latest simplex-chat pins simplexmq ${latest_chat_pin:-unknown} (not latest ${latest_mq}); update uses the compatible pair"
	fi
fi

# --update validates full 40-hex commit IDs, then requires the selected
# simplex-chat cabal.project to pin exactly the requested simplexmq commit.
# Existing manifests are copied to sources/backups before any rewrite, and
# both manifests are rewritten only after the compatibility check passes.
if [ "$DO_UPDATE" = "1" ]; then
	if [ -z "$CHAT_COMMIT" ]; then
		CHAT_COMMIT=$(GIT_TERMINAL_PROMPT=0 git ls-remote "$CHAT_URL" refs/heads/master | awk '{print $1}' | head -n 1)
	fi
	if [ -z "$MQ_COMMIT" ]; then
		MQ_COMMIT=$(GIT_TERMINAL_PROMPT=0 git ls-remote "$MQ_URL" refs/heads/master | awk '{print $1}' | head -n 1)
	fi
	for c in "$CHAT_COMMIT" "$MQ_COMMIT"; do
		[[ $c =~ ^[0-9a-f]{40}$ ]] || {
			echo "ERROR: commit must be a full 40-hex SHA: $c" >&2; exit 2
		}
	done
	TMPDIR_LOCAL=$(mktemp -d "${TMPDIR:-/tmp}/simplex-update-XXXXXX")
	curl --proto '=https' --tlsv1.2 -fsSL \
		"https://raw.githubusercontent.com/simplex-chat/simplex-chat/${CHAT_COMMIT}/cabal.project" \
		-o "$TMPDIR_LOCAL/cabal.project"
	chat_pin=$(python3 - "$TMPDIR_LOCAL/cabal.project" <<'PY'
import re, sys
text = open(sys.argv[1]).read()
for block in re.split(r"(?im)^source-repository-package\s*$", text)[1:]:
    block = block.split("source-repository-package", 1)[0]
    if "simplexmq.git" in block:
        m = re.search(r"(?im)^\s*tag:\s*([0-9a-f]{40})\s*$", block)
        if m:
            print(m.group(1).lower()); raise SystemExit(0)
print("")
PY
	)
	if [ -z "$chat_pin" ] || [ "$chat_pin" != "$MQ_COMMIT" ]; then
		echo "ERROR: incompatible snapshots: selected simplex-chat $CHAT_COMMIT pins simplexmq ${chat_pin:-unknown}, requested $MQ_COMMIT" >&2
		echo "Nothing was changed. Run --update with --mq-commit ${chat_pin:-<pinned>}." >&2
		exit 1
	fi
	curl --proto '=https' --tlsv1.2 -fsSL \
		"https://raw.githubusercontent.com/simplex-chat/simplex-chat/${CHAT_COMMIT}/simplex-chat.cabal" -o "$TMPDIR_LOCAL/chat.cabal"
	curl --proto '=https' --tlsv1.2 -fsSL \
		"https://raw.githubusercontent.com/simplex-chat/simplexmq/${MQ_COMMIT}/simplexmq.cabal" -o "$TMPDIR_LOCAL/mq.cabal"
	mkdir -p sources/backups
	stamp=$(date -u +%Y%m%dT%H%M%SZ)
	cp "$CHAT_LOCK" "sources/backups/simplex-chat-${stamp}.lock"
	cp "$MQ_LOCK" "sources/backups/simplexmq-${stamp}.lock"
	python3 - "$CHAT_COMMIT" "$MQ_COMMIT" "$TMPDIR_LOCAL/chat.cabal" "$TMPDIR_LOCAL/mq.cabal" "$stamp" <<'PY'
import json, re, sys
chat_commit, mq_commit, chat_cabal, mq_cabal, stamp = sys.argv[1:]
def version(path):
    m = re.search(r"(?m)^version:\s*([^\s]+)", open(path).read())
    return m.group(1) if m else ""
chat = json.load(open("sources/simplex-chat.lock"))
mq = json.load(open("sources/simplexmq.lock"))
now = stamp[:4] + "-" + stamp[4:6] + "-" + stamp[6:8] + "T" + stamp[9:11] + ":" + stamp[11:13] + ":" + stamp[13:15] + "Z"
chat.update({"commit": chat_commit, "version": version(chat_cabal), "snapshot_date": now})
chat.setdefault("dependencies", {}).setdefault("simplexmq", {})["commit"] = mq_commit
mq.update({"commit": mq_commit, "version": version(mq_cabal), "snapshot_date": now})
open("sources/simplex-chat.lock", "w").write(json.dumps(chat, indent=2) + "\n")
open("sources/simplexmq.lock", "w").write(json.dumps(mq, indent=2) + "\n")
print(f"Updated manifests: simplex-chat {chat_commit} ({chat['version']}), simplexmq {mq_commit} ({mq['version']})")
PY
fi

# --build builds images from the current lock files, stops the bots, and
# force-recreates only the CLI containers without dependencies. PostgreSQL and
# bind-mounted identity volumes are preserved; bots are restarted afterward
# to join the CLI containers' fresh network namespaces.
if [ "$DO_BUILD" = "1" ]; then
	if command -v podman-compose >/dev/null 2>&1; then
		COMIC=(podman-compose)
	elif podman compose version >/dev/null 2>&1; then
		COMIC=(podman compose)
	else
		echo "ERROR: podman-compose is required for --build" >&2
		exit 1
	fi
	echo "Building CLI image from pinned sources (PostgreSQL client flags enabled)..."
	"${COMIC[@]}" build simplex-cli simplex-cli-frontend
	echo "Stopping bots before recreating CLI containers..."
	for b in crawlerbot-scraper crawlerbot-frontend; do
		if podman inspect "$b" >/dev/null 2>&1; then podman stop -t 35 "$b" >/dev/null 2>&1 || true; fi
	done
	echo "Recreating CLI containers (PostgreSQL data and identity volumes are preserved)..."
	"${COMIC[@]}" up -d --force-recreate --no-deps simplex-cli simplex-cli-frontend
	# Wait up to 120s per CLI for the container-internal WS port (5225
	# scraper, 5226 frontend); failure reports an error but still restarts bots.
	wait_port() {
		local ctr="$1" port="$2" max="${3:-120}" i=0
		while [ "$i" -lt "$max" ]; do
			podman exec "$ctr" bash -c "echo >/dev/tcp/127.0.0.1/$port" 2>/dev/null && return 0
			sleep 1
			i=$((i + 1))
		done
		return 1
	}
	ok=1
	wait_port crawlerbot-cli 5225 120 || ok=0
	wait_port crawlerbot-cli-frontend 5226 120 || ok=0
	[ "$ok" = "1" ] || echo "ERROR: a CLI did not become ready; check podman logs" >&2
	for b in crawlerbot-scraper crawlerbot-frontend; do
		if podman inspect "$b" >/dev/null 2>&1; then podman start "$b" >/dev/null 2>&1 || true; fi
	done
	exit $((ok == 1 ? 0 : 1))
fi
