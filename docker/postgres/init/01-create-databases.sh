#!/usr/bin/env bash
# Runs once, on the first start of an empty PostgreSQL volume
# (official image: /docker-entrypoint-initdb.d/). Re-run with `docker compose down -v`.
#
# One dedicated user per consumer (least privilege):
#   netops   -> netops                        (application, schema managed by Alembic)
#   temporal -> temporal, temporal_visibility (schema managed by Temporal tooling)
set -euo pipefail

: "${NETOPS_DB_PASSWORD:?NETOPS_DB_PASSWORD is required}"
: "${TEMPORAL_DB_PASSWORD:?TEMPORAL_DB_PASSWORD is required}"

# Passwords are passed as psql variables and quoted by psql (:'var'),
# never concatenated into the SQL string (no quoting bugs, no SQL injection).
psql -v ON_ERROR_STOP=1 \
     --username "$POSTGRES_USER" --dbname postgres \
     -v netops_password="$NETOPS_DB_PASSWORD" \
     -v temporal_password="$TEMPORAL_DB_PASSWORD" <<-'EOSQL'
	CREATE USER netops WITH PASSWORD :'netops_password';
	CREATE DATABASE netops OWNER netops;
	REVOKE ALL ON DATABASE netops FROM PUBLIC;

	CREATE USER temporal WITH PASSWORD :'temporal_password';
	CREATE DATABASE temporal OWNER temporal;
	CREATE DATABASE temporal_visibility OWNER temporal;
	REVOKE ALL ON DATABASE temporal FROM PUBLIC;
	REVOKE ALL ON DATABASE temporal_visibility FROM PUBLIC;
EOSQL
