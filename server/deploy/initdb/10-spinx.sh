#!/bin/sh
# Runs once, as the postgres superuser, when the data volume is first created.
# - spinx_owner owns the database and its tables; migrations (spinx-admin migrate) use it.
# - spinx_app is what the API uses: read and write rows, nothing else. Migration 0001 also takes
#   away its right to change or delete audit_log rows.
# - The extensions need a superuser, so they are created here, not by the migrations.
set -eu
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname postgres \
  -v owner_pw="$SPINX_OWNER_PASSWORD" -v app_pw="$SPINX_APP_PASSWORD" <<'SQL'
CREATE ROLE spinx_owner LOGIN PASSWORD :'owner_pw';
CREATE ROLE spinx_app LOGIN PASSWORD :'app_pw';
CREATE DATABASE spinx OWNER spinx_owner;
REVOKE ALL ON DATABASE spinx FROM PUBLIC;
GRANT CONNECT ON DATABASE spinx TO spinx_app;
\connect spinx
CREATE EXTENSION IF NOT EXISTS citext;
CREATE EXTENSION IF NOT EXISTS unaccent;
CREATE EXTENSION IF NOT EXISTS vector;
REVOKE ALL ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO spinx_app;
ALTER DEFAULT PRIVILEGES FOR ROLE spinx_owner IN SCHEMA public
  GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO spinx_app;
ALTER DEFAULT PRIVILEGES FOR ROLE spinx_owner IN SCHEMA public
  GRANT USAGE, SELECT ON SEQUENCES TO spinx_app;
SQL
