#!/usr/bin/env bash
# Build pinned SimpleX Chat (SQLite/SQLCipher client store by default, optional
# PostgreSQL client store) and simplexmq smp-server (PostgreSQL server store)
# from immutable source commits.
# Used by CI; never downloads prebuilt release binaries. Sources are fetched
# shallowly by exact commit from GitHub and Haskell dependencies are compiled
# by Cabal; the temporary checkout is removed on exit, leaving only binaries
# and version/commit metadata in OUT_DIR (arg 1, default ./out-simplex).
set -euo pipefail
# Resolve paths from the repository root so the script works from any cwd.
ROOT_DIR="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$ROOT_DIR"

# Pinned SimpleXMQ 7.2 (2e8255ea) is GHC 9.14.2-only and requires Cabal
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

ensure_toolchain

OUT_DIR="${1:-$ROOT_DIR/out-simplex}"
mkdir -p "$OUT_DIR"
CLIENT_BACKEND="${SIMPLEX_CLIENT_BACKEND:-sqlite}"
case "$CLIENT_BACKEND" in
sqlite | postgres) ;;
*)
	echo "ERROR: SIMPLEX_CLIENT_BACKEND must be sqlite or postgres (got: $CLIENT_BACKEND)" >&2
	exit 2
	;;
esac

# Read immutable commits from the JSON lock manifests and reject malformed
# values before any network access; commits must be full 40-hex SHAs.
CHAT_COMMIT=$(python3 -c 'import json; print(json.load(open("sources/simplex-chat.lock"))["commit"])' 2>/dev/null || true)
if [ -z "$CHAT_COMMIT" ]; then
	CHAT_COMMIT=$(python3 -c "import json; print(json.load(open('$ROOT_DIR/sources/simplex-chat.lock'))['commit'])")
fi
MQ_COMMIT=$(python3 -c "import json; print(json.load(open('$ROOT_DIR/sources/simplexmq.lock'))['commit'])")
[[ $CHAT_COMMIT =~ ^[0-9a-f]{40}$ ]] || {
	echo "ERROR: invalid simplex-chat commit" >&2; exit 1
}
[[ $MQ_COMMIT =~ ^[0-9a-f]{40}$ ]] || {
	echo "ERROR: invalid simplexmq commit" >&2; exit 1
}

# Temporary upstream checkouts stay outside the repository and are always
# cleaned up; build output is installed separately into OUT_DIR.
WORK_DIR="$(mktemp -d "${TMPDIR:-/tmp}/simplex-source-build-XXXXXX")"
cleanup() { rm -rf "$WORK_DIR"; }
trap cleanup EXIT INT TERM

# Fetch simplex-chat at the pinned commit, then verify its cabal.project pins
# the exact simplexmq commit from the lock before building anything.
git init "$WORK_DIR/chat"
git -C "$WORK_DIR/chat" remote add origin https://github.com/simplex-chat/simplex-chat.git
git -C "$WORK_DIR/chat" fetch --depth 1 origin "$CHAT_COMMIT"
git -C "$WORK_DIR/chat" checkout --detach FETCH_HEAD
git -C "$WORK_DIR/chat" submodule update --init --recursive --depth 1
python3 "$ROOT_DIR/scripts/ci/verify-sources.py" \
	"$ROOT_DIR/sources/simplex-chat.lock" "$WORK_DIR/chat/cabal.project" "$MQ_COMMIT"

git init "$WORK_DIR/mq"
git -C "$WORK_DIR/mq" remote add origin https://github.com/simplex-chat/simplexmq.git
git -C "$WORK_DIR/mq" fetch --depth 1 origin "$MQ_COMMIT"
git -C "$WORK_DIR/mq" checkout --detach FETCH_HEAD
git -C "$WORK_DIR/mq" submodule update --init --recursive --depth 1

# Build simplex-chat for the selected client store; upstream chooses SQLite/
# SQLCipher or PostgreSQL at compile time. Install the executable, version and
# backend marker.
if [ "$CLIENT_BACKEND" = "postgres" ]; then
	CABAL_ARGS=(--constraint 'simplexmq +client_postgres' --constraint 'simplex-chat +client_postgres')
else
	CABAL_ARGS=(--constraint 'direct-sqlcipher +openssl')
fi
echo "Building simplex-chat $CHAT_COMMIT for client store $CLIENT_BACKEND (simplexmq $MQ_COMMIT)"
(
	cd "$WORK_DIR/chat"
	cabal update
	cabal build -j "${CABAL_ARGS[@]}" exe:simplex-chat
	BIN=$(cabal list-bin "${CABAL_ARGS[@]}" exe:simplex-chat | tail -n 1)
	install -D -m 0755 "$BIN" "$OUT_DIR/simplex-chat"
	"$OUT_DIR/simplex-chat" --version | head -n 1 >"$OUT_DIR/simplex-chat.version"
	printf '%s\n' "$CLIENT_BACKEND" >"$OUT_DIR/simplex-chat.backend"
)

# smp-server is built only to verify upstream's +server_postgres flag compiles;
# crawlerbot does not deploy SMP/XFTP servers. Version capture is best-effort.
echo "Building simplexmq smp-server ($MQ_COMMIT) with +server_postgres"
(
	cd "$WORK_DIR/mq"
	cabal build -j -fserver_postgres --constraint 'direct-sqlcipher +openssl' exe:smp-server
	BIN=$(cabal list-bin -fserver_postgres --constraint 'direct-sqlcipher +openssl' exe:smp-server | tail -n 1)
	install -D -m 0755 "$BIN" "$OUT_DIR/smp-server"
	"$OUT_DIR/smp-server" -v 2>&1 | head -n 1 >"$OUT_DIR/smp-server.version" || true
)

# Commit markers let CI assert the built binaries match the lock manifests.
printf '%s\n' "$CHAT_COMMIT" >"$OUT_DIR/simplex-chat.commit"
printf '%s\n' "$MQ_COMMIT" >"$OUT_DIR/simplexmq.commit"
ls -l "$OUT_DIR"
