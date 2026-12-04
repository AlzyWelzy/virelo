#!/bin/bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Runs once, on first start of an empty data directory.
set -euo pipefail
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
  -v app_password="$VIRELO_DB_APP_PASSWORD" <<'SQL'
CREATE ROLE virelo_app LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS PASSWORD :'app_password';
CREATE DATABASE temporal OWNER virelo;
CREATE DATABASE temporal_visibility OWNER virelo;
\connect virelo
CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pg_trgm;
GRANT CONNECT ON DATABASE virelo TO virelo_app;
GRANT USAGE ON SCHEMA public TO virelo_app;
ALTER DEFAULT PRIVILEGES FOR ROLE virelo IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO virelo_app;
ALTER DEFAULT PRIVILEGES FOR ROLE virelo IN SCHEMA public GRANT USAGE, SELECT ON SEQUENCES TO virelo_app;
ALTER DEFAULT PRIVILEGES FOR ROLE virelo IN SCHEMA public GRANT EXECUTE ON FUNCTIONS TO virelo_app;
SQL
