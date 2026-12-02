#!/usr/bin/env bash
# Restore only into an empty isolated project and let the release migrator apply grants.
set -euo pipefail
: "${COMPOSE_PROJECT_NAME:?Choose the empty destination Compose project}"
[[ $# == 1 && -f "$1" ]] || { echo "Usage: restore.sh EXISTING_ARCHIVE" >&2; exit 2; }
compose=(docker compose -f "$(dirname -- "$0")/production.yaml")
if [[ -n $("${compose[@]}" ps --status running -q api web) ]]; then
    echo "Restore requires a destination with the API and web stopped." >&2
    exit 1
fi
"${compose[@]}" up -d --wait --wait-timeout 120 db
relations=$("${compose[@]}" exec -T db psql -X -At -v ON_ERROR_STOP=1 -U postgres -d atlas -c "
    SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
    WHERE n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'")
[[ "$relations" == 0 ]] || { echo "Restore requires an empty database." >&2; exit 1; }
# COPY and statement errors from a damaged dump can include private row values.
if ! "${compose[@]}" exec -T db pg_restore -U postgres -d atlas \
    --single-transaction --exit-on-error --no-acl --no-owner --no-comments < "$1" 2>/dev/null; then
    echo "PostgreSQL restore failed. Check the archive integrity and server version." >&2
    exit 1
fi
echo "Database restored. Start the stack to validate migrations and apply target credentials."
