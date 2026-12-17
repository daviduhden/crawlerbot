#!/bin/sh
# Create isolated crawlerbot, SimpleX scraper and SimpleX frontend databases
# with independent least-privilege roles using SCRAM-SHA-256 passwords.
#
# Lifecycle: the official PostgreSQL entrypoint executes this file only when
# initializing an empty postgres-data volume. It must not be re-run against an
# existing cluster (role/database CREATE would fail on existing objects).
# Secrets are read from read-only mounts under /run/secrets and never logged.
set -eu

# Read a password file, failing closed if missing, unreadable or empty.
read_secret() {
	file="$1"
	if [ ! -r "$file" ]; then
		echo "ERROR: missing PostgreSQL secret file: $file" >&2
		exit 1
	fi
	value=$(cat "$file")
	if [ -z "$value" ]; then
		echo "ERROR: empty PostgreSQL secret file: $file" >&2
		exit 1
	fi
	printf '%s' "$value"
}

CRAWLERBOT_PW=$(read_secret /run/secrets/crawlerbot_db_password)
SCRAPER_PW=$(read_secret /run/secrets/simplex_scraper_db_password)
FRONTEND_PW=$(read_secret /run/secrets/simplex_frontend_db_password)
export CRAWLERBOT_PW SCRAPER_PW FRONTEND_PW

# Pass secrets through environment variables read with psql \getenv; never
# place password values in the psql process arguments.
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname postgres <<'SQL'
\getenv crawlerbot_pw CRAWLERBOT_PW
\getenv scraper_pw SCRAPER_PW
\getenv frontend_pw FRONTEND_PW
CREATE ROLE crawlerbot LOGIN PASSWORD :'crawlerbot_pw';
CREATE ROLE simplex_scraper LOGIN PASSWORD :'scraper_pw';
CREATE ROLE simplex_frontend LOGIN PASSWORD :'frontend_pw';
CREATE DATABASE crawlerbot OWNER crawlerbot;
CREATE DATABASE simplex_scraper OWNER simplex_scraper;
CREATE DATABASE simplex_frontend OWNER simplex_frontend;
REVOKE ALL ON DATABASE crawlerbot FROM PUBLIC;
REVOKE ALL ON DATABASE simplex_scraper FROM PUBLIC;
REVOKE ALL ON DATABASE simplex_frontend FROM PUBLIC;
GRANT CONNECT ON DATABASE crawlerbot TO crawlerbot;
GRANT CONNECT ON DATABASE simplex_scraper TO simplex_scraper;
GRANT CONNECT ON DATABASE simplex_frontend TO simplex_frontend;
SQL

# Lock each database's public schema to its owning role so migrations and
# application objects stay isolated per component. PostgreSQL 15+ removes
# CREATE from PUBLIC but still grants USAGE; revoking ALL and transferring
# ownership to the component role closes that gap.
for pair in "crawlerbot:crawlerbot" "simplex_scraper:simplex_scraper" "simplex_frontend:simplex_frontend"; do
	db="${pair%%:*}"
	role="${pair##*:}"
	psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$db" -c \
		"REVOKE ALL ON SCHEMA public FROM PUBLIC; ALTER SCHEMA public OWNER TO $role; GRANT ALL ON SCHEMA public TO $role;" >/dev/null
done

# Fail initialization unless all application roles actually store SCRAM-SHA-256
# verifiers (the compose command sets password_encryption=scram-sha-256).
verifiers=$(psql -tA --username "$POSTGRES_USER" --dbname postgres -c \
	"SELECT count(*) FROM pg_authid WHERE rolname IN ('crawlerbot','simplex_scraper','simplex_frontend') AND rolpassword LIKE 'SCRAM-SHA-256$%';")
if [ "$verifiers" != "3" ]; then
	echo "ERROR: expected SCRAM-SHA-256 verifiers for all application roles" >&2
	exit 1
fi
