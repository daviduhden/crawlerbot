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
                               [--chat-branch <branch>] [--mq-branch <branch>]
  ./update-simplex.sh --build
  ./update-simplex.sh --update --build

Options:
  --show          Print pinned commits and versions from sources/*.lock.
  --check         Query the official upstream branches recorded in the lock
                  manifests and report newer commits and whether the latest
                  simplex-chat pins the latest simplexmq.
  --update        Atomically update manifests to compatible immutable commits.
                  By default uses latest simplex-chat on the recorded branch and
                  automatically selects the simplexmq commit pinned by its
                  cabal.project; explicit --mq-commit mismatches are refused.
                  Does not build or restart anything.
  --build         Rebuild CLI images from pinned sources and recreate CLI
                  containers, preserving PostgreSQL and bind-mounted data.
USAGE
}

CHAT_COMMIT=""
MQ_COMMIT=""
CHAT_BRANCH=""
MQ_BRANCH=""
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
	--chat-branch)
		[ $# -ge 2 ] || {
			usage >&2; exit 2
		}
		CHAT_BRANCH="$2"; shift
		;;
	--mq-branch)
		[ $# -ge 2 ] || {
			usage >&2; exit 2
		}
		MQ_BRANCH="$2"; shift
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
locked_chat_branch=$(python3 -c 'import json; print(json.load(open("sources/simplex-chat.lock")).get("branch", "master"))')
locked_mq_branch=$(python3 -c 'import json; print(json.load(open("sources/simplexmq.lock")).get("branch", "master"))')
chat_branch="${CHAT_BRANCH:-$locked_chat_branch}"
mq_branch="${MQ_BRANCH:-$locked_mq_branch}"
for branch in "$chat_branch" "$mq_branch"; do
	if ! [[ $branch =~ ^[A-Za-z0-9][A-Za-z0-9._/-]{0,199}$ ]] || [[ $branch == *".."* ]]; then
		echo "ERROR: invalid branch name: $branch" >&2
		exit 2
	fi
done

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
	latest_chat=$(GIT_TERMINAL_PROMPT=0 git ls-remote "$CHAT_URL" "refs/heads/$chat_branch" | awk '{print $1}' | head -n 1)
	latest_mq=$(GIT_TERMINAL_PROMPT=0 git ls-remote "$MQ_URL" "refs/heads/$mq_branch" | awk '{print $1}' | head -n 1)
	[ -n "$latest_chat" ] && [ -n "$latest_mq" ] || {
		echo "ERROR: could not query upstream branches ($chat_branch, $mq_branch)" >&2; exit 1
	}
	echo "Pinned simplex-chat: $pinned_chat ($chat_branch)"
	echo "Latest simplex-chat: $latest_chat ($chat_branch)"
	echo "Pinned simplexmq:    $pinned_mq ($mq_branch)"
	echo "Latest simplexmq:    $latest_mq ($mq_branch)"
	[ "$pinned_chat" = "$latest_chat" ] && echo "simplex-chat: up to date" || echo "simplex-chat: update available"
	[ "$pinned_mq" = "$latest_mq" ] && echo "simplexmq: up to date" || echo "simplexmq: update available"
	TMPDIR_LOCAL=$(mktemp -d "${TMPDIR:-/tmp}/simplex-check-XXXXXX")
	curl --proto '=https' --tlsv1.2 -fsSL --max-time 60 \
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
	MQ_COMMIT_EXPLICIT=0
	[ -n "$MQ_COMMIT" ] && MQ_COMMIT_EXPLICIT=1
	if [ -z "$CHAT_COMMIT" ]; then
		CHAT_COMMIT=$(GIT_TERMINAL_PROMPT=0 git ls-remote "$CHAT_URL" "refs/heads/$chat_branch" | awk '{print $1}' | head -n 1)
	fi
	if [ -z "$CHAT_COMMIT" ]; then
		echo "ERROR: could not resolve upstream simplex-chat commit ($chat_branch)" >&2
		exit 1
	fi
	[[ $CHAT_COMMIT =~ ^[0-9a-f]{40}$ ]] || {
		echo "ERROR: commit must be a full 40-hex SHA: $CHAT_COMMIT" >&2; exit 2
	}
	TMPDIR_LOCAL=$(mktemp -d "${TMPDIR:-/tmp}/simplex-update-XXXXXX")
	curl --proto '=https' --tlsv1.2 -fsSL --max-time 60 \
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
	if [ -z "$MQ_COMMIT" ]; then
		if [ -n "$chat_pin" ]; then
			MQ_COMMIT="$chat_pin"
			echo "Selected simplexmq $MQ_COMMIT pinned by simplex-chat $CHAT_COMMIT"
		else
			MQ_COMMIT=$(GIT_TERMINAL_PROMPT=0 git ls-remote "$MQ_URL" "refs/heads/$mq_branch" | awk '{print $1}' | head -n 1)
		fi
	fi
	if [ -z "$MQ_COMMIT" ]; then
		echo "ERROR: could not resolve upstream simplexmq commit ($mq_branch)" >&2
		exit 1
	fi
	[[ $MQ_COMMIT =~ ^[0-9a-f]{40}$ ]] || {
		echo "ERROR: commit must be a full 40-hex SHA: $MQ_COMMIT" >&2; exit 2
	}
	if [ -z "$chat_pin" ] || [ "$chat_pin" != "$MQ_COMMIT" ]; then
		echo "ERROR: incompatible snapshots: selected simplex-chat $CHAT_COMMIT pins simplexmq ${chat_pin:-unknown}, requested $MQ_COMMIT" >&2
		echo "Nothing was changed. Run --update with --mq-commit ${chat_pin:-<pinned>}." >&2
		exit 1
	fi
	if [ "$MQ_COMMIT_EXPLICIT" = "0" ] && [ -n "$chat_pin" ]; then
		echo "compatibility: using simplexmq $MQ_COMMIT required by simplex-chat $CHAT_COMMIT"
	fi
	curl --proto '=https' --tlsv1.2 -fsSL --max-time 60 \
		"https://raw.githubusercontent.com/simplex-chat/simplex-chat/${CHAT_COMMIT}/simplex-chat.cabal" -o "$TMPDIR_LOCAL/chat.cabal"
	curl --proto '=https' --tlsv1.2 -fsSL --max-time 60 \
		"https://raw.githubusercontent.com/simplex-chat/simplexmq/${MQ_COMMIT}/simplexmq.cabal" -o "$TMPDIR_LOCAL/mq.cabal"
	mkdir -p sources/backups
	stamp=$(date -u +%Y%m%dT%H%M%SZ)
	cp "$CHAT_LOCK" "sources/backups/simplex-chat-${stamp}.lock"
	cp "$MQ_LOCK" "sources/backups/simplexmq-${stamp}.lock"
	python3 - "$CHAT_COMMIT" "$MQ_COMMIT" "$TMPDIR_LOCAL/chat.cabal" "$TMPDIR_LOCAL/mq.cabal" "$stamp" "$CHAT_BRANCH" "$MQ_BRANCH" <<'PY'
import json, os, re, sys, tempfile
chat_commit, mq_commit, chat_cabal, mq_cabal, stamp, chat_branch_arg, mq_branch_arg = sys.argv[1:]
def version(path):
    with open(path, encoding="utf-8") as fh:
        m = re.search(r"(?m)^version:\s*([^\s]+)", fh.read())
    return m.group(1) if m else ""
def atomic_write(path, text):
    directory = os.path.dirname(path) or "."
    fd, tmp = tempfile.mkstemp(prefix=".lock-", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
with open("sources/simplex-chat.lock", encoding="utf-8") as fh:
    chat = json.load(fh)
with open("sources/simplexmq.lock", encoding="utf-8") as fh:
    mq = json.load(fh)
old_mq_commit = str(mq.get("commit", ""))
now = stamp[:4] + "-" + stamp[4:6] + "-" + stamp[6:8] + "T" + stamp[9:11] + ":" + stamp[11:13] + ":" + stamp[13:15] + "Z"
chat.update({"commit": chat_commit, "version": version(chat_cabal), "snapshot_date": now})
if chat_branch_arg:
    chat["branch"] = chat_branch_arg
if old_mq_commit and isinstance(chat.get("notes"), str):
    chat["notes"] = chat["notes"].replace(old_mq_commit, mq_commit)
chat.setdefault("dependencies", {}).setdefault("simplexmq", {})["commit"] = mq_commit
mq.update({"commit": mq_commit, "version": version(mq_cabal), "snapshot_date": now})
if mq_branch_arg:
    mq["branch"] = mq_branch_arg
if old_mq_commit and isinstance(mq.get("notes"), str):
    mq["notes"] = mq["notes"].replace(old_mq_commit, mq_commit)
atomic_write("sources/simplex-chat.lock", json.dumps(chat, indent=2) + "\n")
atomic_write("sources/simplexmq.lock", json.dumps(mq, indent=2) + "\n")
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
	echo "Building CLI image from pinned sources (client backend: ${SIMPLEX_CLIENT_BACKEND:-sqlite})..."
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
