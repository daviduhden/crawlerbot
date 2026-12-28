#!/usr/bin/env bash
# Build pinned SimpleX Chat (SQLite/SQLCipher client store by default, optional
# PostgreSQL client store) and simplexmq smp-server (PostgreSQL server store)
# from immutable source commits.
# Used by CI; never downloads prebuilt release binaries. Sources are fetched
# shallowly by exact commit from GitHub into a fresh temporary directory using
# prepare-simplex-source.sh, verified against lock manifests/checksums, and
# Haskell dependencies are compiled by Cabal. On success only binaries,
# metadata and SHA256SUMS are installed atomically into OUT_DIR (arg 1,
# default ./out-simplex).
set -euo pipefail
# Resolve paths from the repository root so the script works from any cwd.
ROOT_DIR="$(cd "$(dirname "$0")/../.." && pwd -P)"
cd "$ROOT_DIR"

# The pinned SimpleXMQ 7.2 line is GHC 9.14.2-only and requires Cabal
# 3.16.1.0 so the solver uses GHC 9.14 boot packages without rebuilding them.
REQUIRED_GHC_VERSION="9.14.2"
REQUIRED_CABAL_VERSION="3.16.1.0"
GHCUP_VERSION="0.2.6.2"
GHCUP_SHA256_AMD64="9ed5da5449b48043a0d17e767c05d2ef585e25a639bb934329496c6d2fad9cf8"
GHCUP_SHA256_ARM64="65a5f05120288ee4f1a81d28825374b6af317456a351a586adfce90c6dc29e3b"
GHCUP_METADATA_URL="https://raw.githubusercontent.com/haskell/ghcup-metadata/a87e777ade5764a1edffa5626b1a60b9ea63edef/ghcup-0.1.0.yaml"

toolchain_matches() {
	command -v ghc >/dev/null 2>&1 &&
		[ "$(ghc --numeric-version 2>/dev/null || true)" = "$REQUIRED_GHC_VERSION" ] &&
		command -v cabal >/dev/null 2>&1 &&
		[ "$(cabal --numeric-version 2>/dev/null || true)" = "$REQUIRED_CABAL_VERSION" ]
}

ensure_toolchain() {
	if toolchain_matches; then
		return 0
	fi

	# Prefer an already active exact version. If it is missing or different,
	# use/provision the exact GHC and Cabal builds managed by GHCup instead of
	# silently accepting system or Homebrew versions.
	local prefix bin_dir ghcup_bin ghcup_dir arch digest download temp_dir
	if [ -n "${GHCUP_INSTALL_BASE_PREFIX:-}" ]; then
		prefix="$GHCUP_INSTALL_BASE_PREFIX"
	elif [ -n "${HOME:-}" ]; then
		prefix="$HOME"
	else
		echo "ERROR: HOME or GHCUP_INSTALL_BASE_PREFIX is required for GHCup" >&2
		return 1
	fi
	bin_dir="$prefix/.ghcup/bin"
	ghcup_bin="$bin_dir/ghcup"
	if [ ! -x "$ghcup_bin" ]; then
		if command -v ghcup >/dev/null 2>&1; then
			ghcup_bin="$(command -v ghcup)"
		else
			command -v curl >/dev/null 2>&1 ||
				{
					echo "ERROR: curl is required to provision GHCup" >&2; return 1
				}
			case "$(uname -m)" in
			x86_64)
				arch="x86_64"
				digest="$GHCUP_SHA256_AMD64"
				;;
			aarch64)
				arch="aarch64"
				digest="$GHCUP_SHA256_ARM64"
				;;
			*)
				echo "ERROR: unsupported architecture for GHCup: $(uname -m)" >&2; return 1
				;;
			esac
			mkdir -p "$bin_dir"
			temp_dir="$(mktemp -d "${TMPDIR:-/tmp}/ghcup-toolchain.XXXXXX")"
			download="$temp_dir/ghcup"
			if ! curl --proto '=https' --tlsv1.2 -fsSL --retry 3 \
				"https://downloads.haskell.org/~ghcup/${GHCUP_VERSION}/${arch}-linux-ghcup-${GHCUP_VERSION}" \
				-o "$download"; then
				rm -rf "$temp_dir"
				echo "ERROR: failed to download GHCup ${GHCUP_VERSION}" >&2
				return 1
			fi
			if ! printf '%s  %s\n' "$digest" "$download" | sha256sum -c - >/dev/null 2>&1; then
				rm -rf "$temp_dir"
				echo "ERROR: GHCup download checksum mismatch" >&2
				return 1
			fi
			chmod 0755 "$download"
			mv -f "$download" "$ghcup_bin"
			rmdir "$temp_dir" 2>/dev/null || rm -rf "$temp_dir"
		fi
	fi

	local ghc_where cabal_where
	ghcup_dir="$(dirname "$ghcup_bin")"
	ghc_where="$("$ghcup_bin" whereis ghc "$REQUIRED_GHC_VERSION" 2>/dev/null || true)"
	cabal_where="$("$ghcup_bin" whereis cabal "$REQUIRED_CABAL_VERSION" 2>/dev/null || true)"
	if [ ! -x "$ghc_where" ] || [ ! -x "$cabal_where" ]; then
		"$ghcup_bin" config set url-source "$GHCUP_METADATA_URL" >/dev/null
		if [ ! -x "$ghc_where" ]; then
			"$ghcup_bin" install ghc "$REQUIRED_GHC_VERSION"
		fi
		if [ ! -x "$cabal_where" ]; then
			"$ghcup_bin" install cabal "$REQUIRED_CABAL_VERSION"
		fi
	fi
	export PATH="$prefix/.cabal/bin:$ghcup_dir:$bin_dir:$PATH"
	"$ghcup_bin" set ghc "$REQUIRED_GHC_VERSION" >/dev/null
	"$ghcup_bin" set cabal "$REQUIRED_CABAL_VERSION" >/dev/null
	if ! toolchain_matches; then
		echo "ERROR: GHC $REQUIRED_GHC_VERSION and Cabal $REQUIRED_CABAL_VERSION from GHCup are required (found GHC $(ghc --numeric-version 2>/dev/null || echo missing), Cabal $(cabal --numeric-version 2>/dev/null || echo missing))" >&2
		return 1
	fi
}

OUT_DIR="${1:-$ROOT_DIR/out-simplex}"
CLIENT_BACKEND="${SIMPLEX_CLIENT_BACKEND:-sqlite}"
case "$CLIENT_BACKEND" in
sqlite | postgres) ;;
*)
	echo "ERROR: SIMPLEX_CLIENT_BACKEND must be sqlite or postgres (got: $CLIENT_BACKEND)" >&2
	exit 2
	;;
esac

# Validate lock manifest structure/hashes and read immutable commits before any
# network access or toolchain modification; commits must be full 40-hex SHAs.
python3 "$ROOT_DIR/scripts/ci/simplex_sources.py" validate \
	--chat-lock "$ROOT_DIR/sources/simplex-chat.lock" \
	--mq-lock "$ROOT_DIR/sources/simplexmq.lock"
CHAT_COMMIT=$(python3 - "$ROOT_DIR/sources/simplex-chat.lock" <<'PY'
import json, sys
print(json.load(open(sys.argv[1], encoding="utf-8"))["commit"])
PY
)
MQ_COMMIT=$(python3 - "$ROOT_DIR/sources/simplexmq.lock" <<'PY'
import json, sys
print(json.load(open(sys.argv[1], encoding="utf-8"))["commit"])
PY
)
[[ $CHAT_COMMIT =~ ^[0-9a-f]{40}$ ]] || {
	echo "ERROR: invalid simplex-chat commit" >&2; exit 1
}
[[ $MQ_COMMIT =~ ^[0-9a-f]{40}$ ]] || {
	echo "ERROR: invalid simplexmq commit" >&2; exit 1
}

while [ "$OUT_DIR" != "/" ] && [ "${OUT_DIR%/}" != "$OUT_DIR" ]; do
	OUT_DIR="${OUT_DIR%/}"
done
mkdir -p "$(dirname "$OUT_DIR")"
OUT_PARENT="$(cd "$(dirname "$OUT_DIR")" && pwd -P)"
OUT_DIR="$OUT_PARENT/$(basename "$OUT_DIR")"
if [[ $OUT_DIR == */. || $OUT_DIR == */.. || $OUT_DIR == */ || -L $OUT_DIR || ( -e $OUT_DIR && ! -d $OUT_DIR ) || "$ROOT_DIR/" == "$OUT_DIR/"* ]]; then
	echo "ERROR: expected a dedicated build output directory" >&2
	exit 2
fi

# Temporary upstream checkouts and staging output live outside the repository
# (unless the caller explicitly chooses otherwise) and are always cleaned up.
WORK_DIR="$(mktemp -d "${TMPDIR:-/tmp}/simplex-source-build-XXXXXX")"
STAGE_DIR="$(mktemp -d "$OUT_PARENT/.simplex-out-XXXXXX")"
OLD_OUT=""
cleanup() {
	local status=$?
	trap - EXIT INT TERM HUP
	set +e
	rm -rf "$WORK_DIR"
	if [ -n "$OLD_OUT" ]; then
		# The final rename commits the installation, even if a signal
		# arrives before Bash can execute the next statement.
		if [ -d "$STAGE_DIR" ] && [ -d "$OLD_OUT/previous" ]; then
			if ! mv -T "$OLD_OUT/previous" "$OUT_DIR"; then
				echo "ERROR: previous build retained in $OLD_OUT/previous" >&2
				exit 1
			fi
		fi
		rm -rf "$OLD_OUT"
	fi
	rm -rf "$STAGE_DIR"
	exit "$status"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
trap 'exit 129' HUP

# Fetch exact commits into fresh clean trees, initialize submodules, apply any
# future patch series strictly and verify the simplexmq pin + SHA-256 digests
# before provisioning the Haskell toolchain or building anything.
bash "$ROOT_DIR/scripts/ci/prepare-simplex-source.sh" \
	simplex-chat https://github.com/simplex-chat/simplex-chat.git \
	"$CHAT_COMMIT" "$WORK_DIR/chat" --metadata "$STAGE_DIR/simplex-chat.source.json"
bash "$ROOT_DIR/scripts/ci/prepare-simplex-source.sh" \
	simplexmq https://github.com/simplex-chat/simplexmq.git \
	"$MQ_COMMIT" "$WORK_DIR/mq" --metadata "$STAGE_DIR/simplexmq.source.json"
python3 "$ROOT_DIR/scripts/ci/verify-sources.py" \
	"$ROOT_DIR/sources/simplex-chat.lock" "$WORK_DIR/chat/cabal.project" "$MQ_COMMIT" \
	--mq-lock "$ROOT_DIR/sources/simplexmq.lock" \
	--chat-cabal "$WORK_DIR/chat/simplex-chat.cabal" \
	--mq-project "$WORK_DIR/mq/cabal.project" \
	--mq-cabal "$WORK_DIR/mq/simplexmq.cabal"

ACTUAL_CHAT_COMMIT="$(git -C "$WORK_DIR/chat" rev-parse HEAD)"
ACTUAL_MQ_COMMIT="$(git -C "$WORK_DIR/mq" rev-parse HEAD)"
if [ "$ACTUAL_CHAT_COMMIT" != "$CHAT_COMMIT" ] || [ "$ACTUAL_MQ_COMMIT" != "$MQ_COMMIT" ]; then
	echo "ERROR: prepared source commits do not match lock manifests" >&2
	exit 1
fi

if [ -n "${PREPARED_SHA256:-}" ]; then
	digest="$(cat "$STAGE_DIR/simplex-chat.source.json" "$STAGE_DIR/simplexmq.source.json" | sha256sum)"
	if [ "${digest%% *}" != "$PREPARED_SHA256" ]; then
		echo "ERROR: prepared source metadata differs from candidate preparation ($CHAT_COMMIT, $MQ_COMMIT)" >&2
		exit 1
	fi
fi

ensure_toolchain

# Build simplex-chat for the selected client store; upstream chooses SQLite/
# SQLCipher or PostgreSQL at compile time. Install the executable, version and
# backend marker into the clean staging directory.
if [ "$CLIENT_BACKEND" = "postgres" ]; then
	CABAL_ARGS=(--constraint 'simplexmq +client_postgres' --constraint 'simplex-chat +client_postgres')
else
	CABAL_ARGS=(--constraint 'direct-sqlcipher +openssl')
fi
echo "Building simplex-chat $CHAT_COMMIT for client store $CLIENT_BACKEND (simplexmq $MQ_COMMIT)"
(
	cd "$WORK_DIR/chat"
	cabal update
	echo "Resolving simplex-chat dependencies for $CLIENT_BACKEND"
	cabal build --dry-run "${CABAL_ARGS[@]}" exe:simplex-chat
	echo "Compiling simplex-chat for $CLIENT_BACKEND"
	cabal build -j "${CABAL_ARGS[@]}" exe:simplex-chat
	BIN=$(cabal list-bin "${CABAL_ARGS[@]}" exe:simplex-chat | tail -n 1)
	install -D -m 0755 "$BIN" "$STAGE_DIR/simplex-chat"
	"$STAGE_DIR/simplex-chat" --version | sed -n '1p' >"$STAGE_DIR/simplex-chat.version"
	printf '%s\n' "$CLIENT_BACKEND" >"$STAGE_DIR/simplex-chat.backend"
)

# smp-server is built only to verify upstream's +server_postgres flag compiles;
# crawlerbot does not deploy SMP/XFTP servers.
echo "Building simplexmq smp-server ($MQ_COMMIT) with +server_postgres"
(
	cd "$WORK_DIR/mq"
	echo "Resolving smp-server dependencies"
	cabal build --dry-run -fserver_postgres --constraint 'direct-sqlcipher +openssl' exe:smp-server
	echo "Compiling smp-server"
	cabal build -j -fserver_postgres --constraint 'direct-sqlcipher +openssl' exe:smp-server
	BIN=$(cabal list-bin -fserver_postgres --constraint 'direct-sqlcipher +openssl' exe:smp-server | tail -n 1)
	install -D -m 0755 "$BIN" "$STAGE_DIR/smp-server"
	"$STAGE_DIR/smp-server" -v 2>&1 | sed -n '1p' >"$STAGE_DIR/smp-server.version"
	test -s "$STAGE_DIR/smp-server.version"
)

# Commit markers let CI assert the built binaries match the lock manifests;
# values come from the verified checked-out HEAD, not merely from the manifest.
printf '%s\n' "$ACTUAL_CHAT_COMMIT" >"$STAGE_DIR/simplex-chat.commit"
printf '%s\n' "$ACTUAL_MQ_COMMIT" >"$STAGE_DIR/simplexmq.commit"
(
	cd "$STAGE_DIR"
	sha256sum \
		simplex-chat simplex-chat.version simplex-chat.backend \
		simplex-chat.commit simplexmq.commit \
		simplex-chat.source.json simplexmq.source.json \
		smp-server smp-server.version >SHA256SUMS
)

# Install the verified build output atomically, replacing any stale artifacts
# from an earlier run only after the full build and checksum list succeeded.
chmod 0755 "$STAGE_DIR"
if [ -e "$OUT_DIR" ]; then
	OLD_OUT="$(mktemp -d "$OUT_PARENT/.old-simplex-out-XXXXXX")"
	mv -T "$OUT_DIR" "$OLD_OUT/previous"
fi
mv -T "$STAGE_DIR" "$OUT_DIR"
ls -l "$OUT_DIR"
