#!/usr/bin/env bash
# Prepare a clean SimpleX upstream source tree at an immutable commit.
#
# Usage:
#   prepare-simplex-source.sh <name> <url> <40-hex-commit> <target-dir>
#                             [--patches <dir>] [--metadata <file>]
#
# The script fetches the exact commit shallowly, initializes pinned submodules,
# verifies clean trees/submodule status, rejects .rej/.orig artifacts and
# applies the strict patch series declared in sources/<name>.lock in
# deterministic filename order with git apply --check then git apply --index
# (no fuzz, no partial or reverse application). Fingerprinted upstream build
# files (cabal.project/*.cabal) may not be patched. The tree and provenance metadata
# are installed by separate renames after all checks pass. Roll back on
# ordinary errors and catchable interruptions before the final rename.
set -euo pipefail
export LC_ALL=C
export GIT_TERMINAL_PROMPT=0

usage() {
	cat <<'USAGE'
Usage: prepare-simplex-source.sh <name> <url> <40-hex-commit> <target-dir>
                                 [--patches <dir>] [--metadata <file>]
USAGE
}

if [ $# -lt 4 ]; then
	usage >&2
	exit 2
fi
NAME="$1"
URL="$2"
COMMIT="$3"
TARGET="$4"
shift 4
PATCH_DIR=""
METADATA=""
while [ $# -gt 0 ]; do
	case "$1" in
	--patches)
		[ $# -ge 2 ] || {
			usage >&2
			exit 2
		}
		PATCH_DIR="$2"
		shift
		;;
	--metadata)
		[ $# -ge 2 ] || {
			usage >&2
			exit 2
		}
		METADATA="$2"
		shift
		;;
	-h | --help)
		usage
		exit 0
		;;
	*)
		echo "ERROR: unknown argument: $1" >&2
		usage >&2
		exit 2
		;;
	esac
	shift
done

case "$NAME" in
simplex-chat)
	EXPECTED_URL="https://github.com/simplex-chat/simplex-chat.git"
	PROTECTED_FILES=("cabal.project" "simplex-chat.cabal")
	;;
simplexmq)
	EXPECTED_URL="https://github.com/simplex-chat/simplexmq.git"
	PROTECTED_FILES=("cabal.project" "simplexmq.cabal")
	;;
*)
	echo "ERROR: unsupported source name: $NAME" >&2
	exit 2
	;;
esac
if [ "$URL" != "$EXPECTED_URL" ]; then
	echo "ERROR: expected $NAME repository URL $EXPECTED_URL, got: $URL" >&2
	exit 2
fi
COMMIT="${COMMIT,,}"
[[ $COMMIT =~ ^[0-9a-f]{40}$ ]] || {
	echo "ERROR: commit must be a full 40-hex SHA: $COMMIT" >&2
	exit 2
}
[ -n "$TARGET" ] || {
	echo "ERROR: target directory is required" >&2
	exit 2
}

REPO_ROOT="$(cd "$(dirname "$0")/../.." && pwd -P)"
LOCK_FILE="$REPO_ROOT/sources/$NAME.lock"
[ -f "$LOCK_FILE" ] || {
	echo "ERROR: missing source lock for patch policy: $LOCK_FILE" >&2
	exit 1
}
if [ -z "$PATCH_DIR" ]; then
	PATCH_DIR="$REPO_ROOT/patches/$NAME"
fi
if [ ! -d "$PATCH_DIR" ] || [ -L "$PATCH_DIR" ]; then
	echo "ERROR: patch directory not found: $PATCH_DIR" >&2
	exit 1
fi
PATCH_DIR="$(cd "$PATCH_DIR" && pwd -P)"

TARGET_PARENT="$(dirname "$TARGET")"
mkdir -p "$TARGET_PARENT"
TARGET_PARENT="$(cd "$TARGET_PARENT" && pwd -P)"
TARGET="$TARGET_PARENT/$(basename "$TARGET")"
if [[ $TARGET == */. || $TARGET == */.. || $TARGET == */ || "$REPO_ROOT/" == "$TARGET/"* || -L $TARGET || ( -e $TARGET && ! -d $TARGET ) ]]; then
	echo "ERROR: expected a dedicated source directory" >&2
	exit 2
fi

if [ -n "$METADATA" ]; then
	mkdir -p "$(dirname "$METADATA")"
	METADATA_PARENT="$(cd "$(dirname "$METADATA")" && pwd -P)"
	METADATA="$METADATA_PARENT/$(basename "$METADATA")"
	if [[ $METADATA == "$TARGET" || $METADATA == "$TARGET/"* || -d $METADATA || -L $METADATA ]]; then
		echo "ERROR: metadata must be a regular file outside the prepared target" >&2
		exit 2
	fi
fi
if ! command -v python3 >/dev/null 2>&1; then
	echo "ERROR: python3 is required for source metadata/patch policy" >&2
	exit 1
fi

check_for_rejects() {
	local root="$1"
	local found
	found="$(find "$root" -path "$root/.git" -prune -o \
		\( -name '*.rej' -o -name '*.orig' \) -print -quit)"
	if [ -n "$found" ]; then
		echo "ERROR: rejected/orig artifact found in prepared source: $found" >&2
		return 1
	fi
}

check_clean_tree() {
	local root="$1"
	local status
	status="$(git -C "$root" status --porcelain --untracked-files=all)"
	if [ -n "$status" ]; then
		echo "ERROR: prepared source is not clean:" >&2
		printf '%s\n' "$status" >&2
		return 1
	fi
}

check_submodules() {
	local root="$1"
	local status line dirty
	status="$(git -C "$root" submodule status --recursive)"
	while IFS= read -r line; do
		[ -n "$line" ] || continue
		case "$line" in
		' '*) ;;
		*)
			echo "ERROR: submodule is not cleanly pinned: $line" >&2
			return 1
			;;
		esac
	done <<<"$status"
	dirty="$(git -C "$root" submodule foreach --quiet --recursive \
		'git status --porcelain --untracked-files=all')"
	if [ -n "$dirty" ]; then
		echo "ERROR: dirty submodule checkout detected:" >&2
		printf '%s\n' "$dirty" >&2
		return 1
	fi
}

WORK_DIR="$(mktemp -d "$TARGET_PARENT/.prepare-${NAME}-XXXXXX")"
INSTALL_STARTED=0
METADATA_TMP=""
cleanup() {
	local status=$?
	trap - EXIT INT TERM HUP
	set +e
	# Inspect the actual renames, including signals between shell commands.
	if [ "$INSTALL_STARTED" = 1 ] && { [ -e "$WORK_DIR/repo" ] || [ -e "$METADATA_TMP" ]; }; then
		if [ ! -e "$WORK_DIR/repo" ]; then
			rm -rf "$TARGET"
		fi
		if [ -d "$WORK_DIR/previous" ] && ! mv -T "$WORK_DIR/previous" "$TARGET"; then
			echo "ERROR: previous $NAME tree retained in $WORK_DIR/previous" >&2
			exit 1
		fi
	fi
	if [ -n "$METADATA_TMP" ]; then
		rm -f "$METADATA_TMP"
	fi
	rm -rf "$WORK_DIR"
	exit "$status"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
trap 'exit 129' HUP

echo "Preparing $NAME at $COMMIT"
git init -q "$WORK_DIR/repo"
git -C "$WORK_DIR/repo" remote add origin "$URL"
git -C "$WORK_DIR/repo" fetch --depth 1 origin "$COMMIT"
git -C "$WORK_DIR/repo" checkout --detach FETCH_HEAD
ACTUAL_COMMIT="$(git -C "$WORK_DIR/repo" rev-parse HEAD)"
if [ "$ACTUAL_COMMIT" != "$COMMIT" ]; then
	echo "ERROR: fetched $NAME commit $ACTUAL_COMMIT does not match requested $COMMIT" >&2
	exit 1
fi
EXPECTED_PATCHES=()
EXPECTED_OUTPUT="$(python3 - "$LOCK_FILE" "$NAME" "$COMMIT" "$WORK_DIR/repo" "$PATCH_DIR" <<'PYEXPECTED'
import hashlib
import json
import re
import sys
from pathlib import Path

lock_path, repo_name, commit, root, patch_dir = sys.argv[1:]
lock = json.loads(Path(lock_path).read_text(encoding="utf-8"))
if lock.get("name") != repo_name or lock.get("commit") != commit:
    raise SystemExit(f"ERROR: {repo_name} {commit} does not match {lock_path}")
for name in ("cabal.project", f"{repo_name}.cabal"):
    path = Path(root) / name
    if path.is_symlink() or not path.is_file():
        raise SystemExit(f"ERROR: expected a regular file for {repo_name} {name}")
    actual = hashlib.sha256(path.read_bytes()).hexdigest()
    if actual != lock["upstream_sha256"][name]:
        raise SystemExit(f"ERROR: {repo_name} {commit} {name} SHA-256 mismatch ({actual})")
for path in Path(patch_dir).iterdir():
    if path.is_symlink() or not path.is_file() or (
        path.name != "README.md" and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*\.patch", path.name)
    ):
        raise SystemExit(f"ERROR: unexpected entry in patch set: {path.name!r}")
patches = lock.get("patches")
if not isinstance(patches, list):
    raise SystemExit("ERROR: lock patches must be a list")
for entry in sorted(patches, key=lambda item: item["file"]):
    name = entry.get("file")
    digest = entry.get("sha256")
    if not isinstance(name, str) or not isinstance(digest, str):
        raise SystemExit("ERROR: malformed patch entry in lock")
    print(f"{name}={digest}")
PYEXPECTED
)" || {
	echo "ERROR: source or patch verification failed for $LOCK_FILE" >&2
	exit 1
}
while IFS= read -r line; do
	if [ -n "$line" ]; then
		EXPECTED_PATCHES+=("$line")
	fi
done <<<"$EXPECTED_OUTPUT"

shopt -s nullglob
PATCH_FILES=("$PATCH_DIR"/*.patch)
shopt -u nullglob
if [ "${#PATCH_FILES[@]}" -ne "${#EXPECTED_PATCHES[@]}" ]; then
	echo "ERROR: patch set mismatch for $NAME: found ${#PATCH_FILES[@]} file(s), lock declares ${#EXPECTED_PATCHES[@]}" >&2
	exit 1
fi

git -C "$WORK_DIR/repo" submodule update --init --recursive --depth 1
check_clean_tree "$WORK_DIR/repo"
check_submodules "$WORK_DIR/repo"
check_for_rejects "$WORK_DIR/repo"

if [ "${#PATCH_FILES[@]}" -gt 0 ]; then
	mkdir -p "$WORK_DIR/patches"
fi
for i in "${!PATCH_FILES[@]}"; do
	patch_file="${PATCH_FILES[$i]}"
	patch_base="$(basename "$patch_file")"
	[[ $patch_base =~ ^[A-Za-z0-9][A-Za-z0-9._-]*\.patch$ ]] || {
		echo "ERROR: unsafe patch filename: $patch_base" >&2
		exit 1
	}
	staged_patch="$WORK_DIR/patches/$patch_base"
	cp "$patch_file" "$staged_patch"
	patch_sha="$(sha256sum "$staged_patch" | awk '{print $1}')"
	actual_entry="$patch_base=$patch_sha"
	expected_entry="${EXPECTED_PATCHES[$i]}"
	if [ "$actual_entry" != "$expected_entry" ]; then
		echo "ERROR: patch series mismatch: expected $expected_entry, got $actual_entry" >&2
		exit 1
	fi
	echo "Checking patch $patch_base for $NAME at $COMMIT"
	before_tree="$(git -C "$WORK_DIR/repo" write-tree)"
	git -C "$WORK_DIR/repo" apply --check --whitespace=error "$staged_patch"
	git -C "$WORK_DIR/repo" apply --index --whitespace=error "$staged_patch"
	after_tree="$(git -C "$WORK_DIR/repo" write-tree)"
	if [ "$before_tree" = "$after_tree" ]; then
		echo "ERROR: patch $patch_base did not change $NAME at $COMMIT" >&2
		exit 1
	fi
	check_for_rejects "$WORK_DIR/repo"
	CHANGED_PATHS="$(git -C "$WORK_DIR/repo" diff --cached --no-renames --name-only)"
	while IFS= read -r changed_path; do
		[ -n "$changed_path" ] || continue
		for protected in "${PROTECTED_FILES[@]}"; do
			if [ "$changed_path" = "$protected" ]; then
				echo "ERROR: patch $patch_base may not modify fingerprinted build file $protected" >&2
				exit 1
			fi
		done
	done <<<"$CHANGED_PATHS"
done

WORK_STATUS="$(git -C "$WORK_DIR/repo" status --porcelain --untracked-files=all)"
case "$WORK_STATUS" in
'?? '* | *$'\n?? '*)
	echo "ERROR: patches introduced untracked files" >&2
	printf '%s\n' "$WORK_STATUS" >&2
	exit 1
	;;
esac
if ! git -C "$WORK_DIR/repo" diff --quiet; then
	echo "ERROR: patch application left unstaged working-tree changes" >&2
	exit 1
fi
git -C "$WORK_DIR/repo" diff --cached --check
check_submodules "$WORK_DIR/repo"
check_for_rejects "$WORK_DIR/repo"

TREE_HASH="$(git -C "$WORK_DIR/repo" write-tree)"
INDEX_SHA256="$(git -C "$WORK_DIR/repo" ls-files -s | sha256sum | awk '{print $1}')"
PATCH_ARGS=()
for i in "${!PATCH_FILES[@]}"; do
	patch_base="$(basename "${PATCH_FILES[$i]}")"
	patch_sha="$(sha256sum "$WORK_DIR/patches/$patch_base" | awk '{print $1}')"
	PATCH_ARGS+=("$patch_base=$patch_sha")
done

write_metadata() {
	local output="$1"
	python3 - "$NAME" "$URL" "$COMMIT" "$TREE_HASH" "$INDEX_SHA256" \
		${PATCH_ARGS[@]+"${PATCH_ARGS[@]}"} >"$output" <<'PYMETA'
import hashlib
import json
import subprocess
import sys

name, url, commit, tree, index_sha = sys.argv[1:6]
patches = []
series_lines = []
for item in sys.argv[6:]:
    filename, digest = item.split("=", 1)
    patches.append({"file": filename, "sha256": digest})
    series_lines.append(f"{filename}:{digest}\n")
series_sha = hashlib.sha256("".join(series_lines).encode("utf-8")).hexdigest()
status = subprocess.run(
    ["git", "submodule", "status", "--recursive"],
    check=True,
    capture_output=True,
    text=True,
).stdout
submodules = []
for line in status.splitlines():
    fields = line.strip().split()
    if len(fields) >= 2:
        if not line.startswith(" "):
            raise SystemExit(f"ERROR: unclean submodule status: {line}")
        submodules.append({"commit": fields[0], "path": fields[1]})
print(
    json.dumps(
        {
            "name": name,
            "url": url,
            "commit": commit,
            "tree": tree,
            "index_sha256": index_sha,
            "patches": patches,
            "patch_series_sha256": series_sha,
            "submodules": submodules,
        },
        indent=2,
        sort_keys=True,
    )
)
PYMETA
}

if [ -n "$METADATA" ]; then
	(
		cd "$WORK_DIR/repo"
		write_metadata "$WORK_DIR/metadata.json"
	)
	METADATA_TMP="$(mktemp "${METADATA}.tmp-XXXXXX")"
	cp "$WORK_DIR/metadata.json" "$METADATA_TMP"
	chmod 0644 "$METADATA_TMP"
fi
INSTALL_STARTED=1
if [ -e "$TARGET" ]; then
	mv -T "$TARGET" "$WORK_DIR/previous"
fi
mv -T "$WORK_DIR/repo" "$TARGET"
if [ -n "$METADATA" ]; then
	mv -fT "$METADATA_TMP" "$METADATA"
fi
echo "Prepared $NAME source at $TARGET (tree $TREE_HASH, ${#PATCH_FILES[@]} patch(es))"
