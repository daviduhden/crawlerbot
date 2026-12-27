#!/usr/bin/env bash
# crawlerbot — first-run setup (SQLite default for crawlerbot, SQLCipher-capable
# SQLite build for SimpleX CLIs, optional PostgreSQL, Tor-only SimpleX).
# Creates local data directories and file-based secrets, validates pinned
# source manifests, then builds images and starts the compose stack.
set -euo pipefail
# Keep newly created data directories and secret files owner-only.
umask 077
cd "$(dirname "$0")"

echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
echo "  🕷️  crawlerbot — Setup"
echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"

if ! command -v podman &>/dev/null; then
	echo "ERROR: Podman not found. Install it first with your distribution's package manager." >&2
	exit 1
fi
echo "  ✓ Podman $(podman --version | awk '{print $NF}')"

# Prefer the standalone podman-compose binary, falling back to the Podman
# built-in compose provider. Never downloads or runs remote installers.
if command -v podman-compose &>/dev/null; then
	COMIC=(podman-compose)
elif podman compose version &>/dev/null 2>&1; then
	COMIC=(podman compose)
else
	echo "ERROR: podman-compose (or 'podman compose') is not installed." >&2
	echo "Install it through your distribution packages; this script will not run remote installers." >&2
	exit 1
fi

echo "[1/4] Creating data directories and local secrets..."
# Bind-mount targets for SimpleX identities, bot data/logs and secrets.
# Optional PostgreSQL uses the named postgres-data volume/init scripts only
# when the postgres Compose profile is enabled; SQLite is the default store.
mkdir -p simplex-data simplex-data-frontend bot-data bot-data/exports bot-data/avatars logs logs-frontend secrets postgres/init
chmod 700 simplex-data simplex-data-frontend bot-data secrets 2>/dev/null || true
# 24 random bytes rendered as 48 hex characters; safe for SQL/URL literals.
random_hex() {
	od -An -N24 -tx1 /dev/urandom | tr -d ' \n'
}
# Secrets are created once and never regenerated: replacing them would break
# existing PostgreSQL roles or the dashboard login. Existing non-empty files
# are preserved and only re-tightened to mode 0600.
for name in postgres_admin_password crawlerbot_db_password simplex_scraper_db_password simplex_frontend_db_password; do
	f="secrets/$name"
	if [ ! -s "$f" ]; then
		random_hex >"$f"
		chmod 600 "$f"
		echo "  ✓ generated secrets/$name (mode 0600)"
	else
		chmod 600 "$f" 2>/dev/null || true
		echo "  ✓ keeping existing secrets/$name"
	fi
done
# Optional dashboard secret is only required for non-loopback access and is
# imported once from WEBUI_PASSWORD if the secret file does not exist yet.
if [ -n "${WEBUI_PASSWORD:-}" ] && [ ! -s secrets/webui_password ]; then
	printf '%s' "$WEBUI_PASSWORD" >secrets/webui_password
	chmod 600 secrets/webui_password
fi
[ -f bot-data/crawler.db ] && echo "  (note: existing SQLite crawler.db preserved — optional migration is explicit; see docs/administration/migration.md)"

echo "[2/4] Checking pinned SimpleX source manifests..."
# Verify full 40-hex commits and that upstream simplex-chat's cabal.project
# actually pins the recorded simplexmq commit before building images.
python3 - <<'PY'
import json, re
for path in ("sources/simplex-chat.lock", "sources/simplexmq.lock"):
    d = json.load(open(path))
    if not re.fullmatch(r"[0-9a-f]{40}", str(d.get("commit", ""))):
        raise SystemExit(f"invalid commit in {path}")
    print(f"  ✓ {d['name']} {d['version']} @ {d['commit'][:12]}")
PY
COMPAT_DIR=$(mktemp -d "${TMPDIR:-/tmp}/crawlerbot-setup-XXXXXX")
trap 'rm -rf "$COMPAT_DIR"' EXIT
CHAT_PIN=$(python3 -c 'import json; print(json.load(open("sources/simplex-chat.lock"))["commit"])')
MQ_PIN=$(python3 -c 'import json; print(json.load(open("sources/simplexmq.lock"))["commit"])')
if ! curl --proto '=https' --tlsv1.2 -fsSL --max-time 60 \
	"https://raw.githubusercontent.com/simplex-chat/simplex-chat/${CHAT_PIN}/cabal.project" \
	-o "$COMPAT_DIR/cabal.project"; then
	echo "ERROR: could not fetch simplex-chat cabal.project to verify compatibility" >&2
	exit 1
fi
python3 scripts/ci/verify-sources.py sources/simplex-chat.lock "$COMPAT_DIR/cabal.project" "$MQ_PIN"
rm -rf "$COMPAT_DIR"
trap - EXIT

echo "[3/4] Building and starting containers (first source build takes a long time)..."
# Builds all images from the pinned manifests and starts them detached.
"${COMIC[@]}" up -d --build

echo "[4/4] Done."
echo ""
echo "  Next steps:"
echo "  1. Open the dashboard locally: http://127.0.0.1:8000"
echo "     Use Managed permanent links for the frontend address, text export or QR code"
echo "     (API: http://127.0.0.1:8000/api/address, loopback only)."
echo "  2. Optional: enable OSINT with OSINT_ENABLED=1 and recreate bots/web (see INSTALL.md)."
echo ""
# Optional PostgreSQL init scripts run only when its data volume is first
# created; this script and the manager never delete identity/database data.
echo "  Identity note: ./bot-data/crawler.db, optional PostgreSQL data and ./simplex-data*"
echo "  must be backed up as secrets. Never delete them or ./secrets to force recovery."
echo "  Useful: ./manager.sh status ; ./update-simplex.sh --show"
echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
