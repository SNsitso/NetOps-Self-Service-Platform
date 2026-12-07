#!/bin/sh
# One-shot job: create or upgrade the Temporal schema in PostgreSQL.
# Databases and the `temporal` user already exist (docker/postgres/init), so we skip
# `temporal-sql-tool create` (least privilege: the temporal user cannot CREATE DATABASE).
# Idempotent: safe to run at every `docker compose up`.
set -eu

: "${POSTGRES_SEEDS:?POSTGRES_SEEDS is required}"
: "${POSTGRES_USER:?POSTGRES_USER is required}"
: "${SQL_PASSWORD:?SQL_PASSWORD is required}"

SCHEMA_DIR=/etc/temporal/schema/postgresql/v12

for db in temporal temporal_visibility; do
  case "$db" in
    temporal) dir="$SCHEMA_DIR/temporal/versioned" ;;
    *)        dir="$SCHEMA_DIR/visibility/versioned" ;;
  esac
  echo "==> $db: versioning tables"
  temporal-sql-tool --plugin postgres12 --ep "$POSTGRES_SEEDS" -p "${DB_PORT:-5432}" \
    -u "$POSTGRES_USER" --db "$db" setup-schema -v 0.0
  echo "==> $db: apply pending migrations"
  temporal-sql-tool --plugin postgres12 --ep "$POSTGRES_SEEDS" -p "${DB_PORT:-5432}" \
    -u "$POSTGRES_USER" --db "$db" update-schema -d "$dir"
done

echo "Temporal schema is up to date"
