#!/usr/bin/env bash
# Exercise clean installation and recovery in two isolated production Compose projects.
set -euo pipefail
umask 077
cd -- "$(dirname -- "$0")/.."
scratch=$(mktemp -d)
run_id=$(python3 -c 'from uuid import uuid4; print(uuid4().hex)')
source_project="atlas-install-$run_id"
restore_project="atlas-restore-$run_id"
export COMPOSE_PROJECT_NAME="$source_project" ATLAS_STATE_DIR="$scratch/source"
compose=(docker compose -f deployment/production.yaml)
if [[ -n ${ATLAS_BUILD_CA_FILE:-} ]]; then compose+=(-f deployment/build-ca.yaml); fi
cleanup() {
    COMPOSE_PROJECT_NAME="$source_project" ATLAS_STATE_DIR="$scratch/source" "${compose[@]}" down -v
    COMPOSE_PROJECT_NAME="$restore_project" ATLAS_STATE_DIR="$scratch/target" "${compose[@]}" down -v
    rm -rf -- "$scratch"
}
trap cleanup EXIT
python3 deployment/init.py "$scratch/source"
# Reuse the archived access policy only. The new database receives distinct passwords.
python3 deployment/init.py "$scratch/target"
cp --remove-destination "$scratch/source/config/access.json" "$scratch/target/config/access.json"
cp "$scratch/source/bootstrap.token" "$scratch/target/bootstrap.token"
chmod 444 "$scratch/target/config/access.json"
"${compose[@]}" config --quiet
"${compose[@]}" build db api web
start() {
    # RootlessKit's zero-port allocator can collide with unrelated host listeners.
    ATLAS_WEB_PORT=$(python3 -c 'import socket
with socket.socket() as sock:
    sock.bind(("127.0.0.1", 0))
    print(sock.getsockname()[1])')
    export ATLAS_WEB_PORT
    "${compose[@]}" up -d --no-build --wait --wait-timeout 180
    address=$("${compose[@]}" port web 8080)
    [[ "$address" == 127.0.0.1:* ]]
    url="http://$address"
}
probe() {
    python3 deployment/recovery_probe.py "$url" "$ATLAS_STATE_DIR" "$scratch/evidence" "$1"
}
start
probe seed
"${compose[@]}" exec -T db psql -X -U postgres -d atlas -v ON_ERROR_STOP=1 <<'SQL'
SELECT current_setting('server_version') AS postgresql, extversion AS pgvector
FROM pg_extension WHERE extname='vector';
DO $$
BEGIN
    IF has_table_privilege('atlas_api','atlas_schema_migration','INSERT')
       OR has_table_privilege('atlas_api','atlas_evaluation_run','INSERT')
       OR NOT has_table_privilege('atlas_evaluator','atlas_evaluation_run','INSERT')
       OR has_table_privilege('atlas_evaluator','atlas_evaluation_run','UPDATE') THEN
        RAISE EXCEPTION 'Unexpected database role permissions';
    END IF;
END $$;
BEGIN;
SET LOCAL ROLE atlas_evaluator;
SELECT 1 FROM atlas_document FOR SHARE;
ROLLBACK;
SQL
"${compose[@]}" down
start
probe restarted
deployment/backup.sh "$scratch/backup.dump"
probe after_backup
# Nonempty targets must never be overwritten, even with API and web stopped.
"${compose[@]}" stop web api
if deployment/restore.sh "$scratch/backup.dump"; then
    echo "Restore unexpectedly accepted a populated destination." >&2; exit 1
fi
export COMPOSE_PROJECT_NAME="$restore_project" ATLAS_STATE_DIR="$scratch/target"
# Keep the custom-format TOC but remove data at the end of the stream. Any partial
# schema or rows would prevent the subsequent restore into this same destination.
python3 -c 'from pathlib import Path
import sys
archive = Path(sys.argv[1]).read_bytes()
Path(sys.argv[2]).write_bytes(archive[:-128])' "$scratch/backup.dump" "$scratch/damaged.dump"
if deployment/restore.sh "$scratch/damaged.dump"; then
    echo "Restore unexpectedly accepted a damaged archive." >&2; exit 1
fi
deployment/restore.sh "$scratch/backup.dump"
start
probe restored
echo "Verified clean install, independent database credentials, migrations, restart and restore."
