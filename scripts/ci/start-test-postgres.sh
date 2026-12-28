#!/usr/bin/env bash
# Provision an isolated, unprivileged database owner on a fresh Actions runner.
set -euo pipefail
case "${1:-}" in
crawlerbot_test | simplex_test) database="$1" ;;
*) echo "Expected a CI database name" >&2; exit 2 ;;
esac
: "${GITHUB_ENV:?Requires an ephemeral Actions runner}"
sudo systemctl start postgresql.service
for _ in $(seq 1 30); do
	if pg_isready -h 127.0.0.1 -p 5432 >/dev/null 2>&1; then break; fi
	sleep 1
done
pg_isready -h 127.0.0.1 -p 5432
password="$(openssl rand -hex 32)"
echo "::add-mask::$password"
# Send the generated hex value over stdin. Never put it in argv or the DSN.
sudo -u postgres psql -X -v ON_ERROR_STOP=1 -d postgres <<SQL
SET password_encryption = 'scram-sha-256';
CREATE ROLE crawler_ci LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD '$password';
CREATE DATABASE $database OWNER crawler_ci;
SQL
PGPASSWORD="$password" psql -X -h 127.0.0.1 -U crawler_ci -d "$database" -v ON_ERROR_STOP=1 -c 'SELECT 1'
echo "PGPASSWORD=$password" >> "$GITHUB_ENV"
