#!/usr/bin/env bash
# Postgres state-reconciliation bootstrap.
#
# Runs on every `docker compose up` (init-container pattern) — unlike scripts in
# /docker-entrypoint-initdb.d/, which only execute on first-time volume init.
#
# Responsibility:
#   1. Create telemetry roles if missing (first-deploy path).
#   2. Unconditionally `ALTER ROLE … WITH PASSWORD …` to keep postgres in sync
#      with the current values of TELEMETRY_USER_PASSWORD / TELEMETRY_READER_PASSWORD
#      in the compose environment. Rotating passwords in .env is enough — no
#      manual psql intervention.
#   3. Create the telemetry database if missing + grant privileges (idempotent).
#
# Connects as the postgres superuser (POSTGRES_USER / POSTGRES_PASSWORD from
# the compose environment). The superuser password itself is NOT managed here
# (chicken-and-egg: bootstrap needs to authenticate before it can change it).
# Superuser rotation remains a manual `ALTER USER` operation.

set -euo pipefail

: "${POSTGRES_HOST:?POSTGRES_HOST must be set}"
: "${POSTGRES_USER:?POSTGRES_USER must be set}"
: "${POSTGRES_PASSWORD:?POSTGRES_PASSWORD must be set}"
: "${TELEMETRY_USER_PASSWORD:?TELEMETRY_USER_PASSWORD must be set}"
: "${TELEMETRY_READER_PASSWORD:?TELEMETRY_READER_PASSWORD must be set}"
# T-WD-013, ADR-034 — task-workspace-service owns its own database
# (database-per-service per ADR-010, mirrors the telemetry pattern).
: "${TASK_WORKSPACE_USER_PASSWORD:?TASK_WORKSPACE_USER_PASSWORD must be set}"
# ADR-041 — authz-service owns its own database (database-per-service,
# same precedent as telemetry / task-workspace).
: "${AUTHZ_USER_PASSWORD:?AUTHZ_USER_PASSWORD must be set}"

export PGPASSWORD="$POSTGRES_PASSWORD"

# Wait until postgres accepts TCP connections before the first psql.
# `depends_on: condition: service_healthy` is NOT sufficient on a first-time
# volume init: the postgres image runs a temporary server bound to the unix
# socket only while it executes the initdb scripts, and the healthcheck's
# `pg_isready` over that socket reports healthy BEFORE the real server starts
# listening on 0.0.0.0. Without this wait the first psql over TCP hits
# "connection refused" and `set -e` aborts the whole bootstrap — a fresh-install
# race that leaves state-service (which gates on this init container) unable to
# start (found on the 2026-07-23 test-stand deploy). `pg_isready --host` probes
# TCP specifically, so it only succeeds once the real server is up.
echo "[bootstrap] Waiting for postgres to accept TCP connections..."
for attempt in $(seq 1 60); do
    if pg_isready --host "$POSTGRES_HOST" --username "$POSTGRES_USER" \
        --dbname postgres >/dev/null 2>&1; then
        break
    fi
    if [[ "$attempt" == 60 ]]; then
        echo "[bootstrap] postgres did not accept TCP connections within 120s" >&2
        exit 1
    fi
    sleep 2
done

run_psql() {
    local db="$1"
    local sql="$2"
    psql -v ON_ERROR_STOP=1 \
        --host "$POSTGRES_HOST" \
        --username "$POSTGRES_USER" \
        --dbname "$db" <<< "$sql"
}

echo "[bootstrap] Reconciling telemetry roles..."
run_psql postgres "$(cat <<SQL
DO \$\$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'telemetry_user') THEN
        CREATE ROLE telemetry_user WITH LOGIN PASSWORD '${TELEMETRY_USER_PASSWORD}';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'telemetry_reader') THEN
        CREATE ROLE telemetry_reader WITH LOGIN PASSWORD '${TELEMETRY_READER_PASSWORD}';
    END IF;
END
\$\$;

ALTER ROLE telemetry_user   WITH LOGIN PASSWORD '${TELEMETRY_USER_PASSWORD}';
ALTER ROLE telemetry_reader WITH LOGIN PASSWORD '${TELEMETRY_READER_PASSWORD}';
SQL
)"

echo "[bootstrap] Ensuring telemetry database exists..."
run_psql postgres "$(cat <<'SQL'
SELECT 'CREATE DATABASE telemetry OWNER telemetry_user'
WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'telemetry')\gexec
SQL
)"

echo "[bootstrap] Applying privileges on telemetry database..."
run_psql telemetry "$(cat <<'SQL'
GRANT CONNECT ON DATABASE telemetry TO telemetry_user;
GRANT ALL PRIVILEGES ON SCHEMA public TO telemetry_user;

GRANT CONNECT ON DATABASE telemetry TO telemetry_reader;
GRANT USAGE ON SCHEMA public TO telemetry_reader;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO telemetry_reader;
ALTER DEFAULT PRIVILEGES IN SCHEMA public
    GRANT SELECT ON TABLES TO telemetry_reader;
SQL
)"

echo "[bootstrap] Reconciling task-workspace role (T-WD-013)..."
run_psql postgres "$(cat <<SQL
DO \$\$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'task_workspace_user') THEN
        CREATE ROLE task_workspace_user WITH LOGIN PASSWORD '${TASK_WORKSPACE_USER_PASSWORD}';
    END IF;
END
\$\$;

ALTER ROLE task_workspace_user WITH LOGIN PASSWORD '${TASK_WORKSPACE_USER_PASSWORD}';
SQL
)"

echo "[bootstrap] Ensuring task-workspace database exists..."
run_psql postgres "$(cat <<'SQL'
SELECT 'CREATE DATABASE ai_council_task_workspace OWNER task_workspace_user'
WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'ai_council_task_workspace')\gexec
SQL
)"

echo "[bootstrap] Applying privileges on task-workspace database..."
run_psql ai_council_task_workspace "$(cat <<'SQL'
GRANT CONNECT ON DATABASE ai_council_task_workspace TO task_workspace_user;
GRANT ALL PRIVILEGES ON SCHEMA public TO task_workspace_user;
SQL
)"

echo "[bootstrap] Reconciling authz role (ADR-041)..."
run_psql postgres "$(cat <<SQL
DO \$\$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authz_user') THEN
        CREATE ROLE authz_user WITH LOGIN PASSWORD '${AUTHZ_USER_PASSWORD}';
    END IF;
END
\$\$;

ALTER ROLE authz_user WITH LOGIN PASSWORD '${AUTHZ_USER_PASSWORD}';
SQL
)"

echo "[bootstrap] Ensuring authz database exists..."
run_psql postgres "$(cat <<'SQL'
SELECT 'CREATE DATABASE ai_council_authz OWNER authz_user'
WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'ai_council_authz')\gexec
SQL
)"

echo "[bootstrap] Applying privileges on authz database..."
run_psql ai_council_authz "$(cat <<'SQL'
GRANT CONNECT ON DATABASE ai_council_authz TO authz_user;
GRANT ALL PRIVILEGES ON SCHEMA public TO authz_user;
SQL
)"

echo "[bootstrap] Done — telemetry + task-workspace + authz roles, databases, and privileges are in sync with .env."
