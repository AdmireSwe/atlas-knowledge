#!/usr/bin/env bash
# Exercise only this run's database, including initialization and named-volume reuse.
set -euo pipefail

repo_root=$(cd -- "$(dirname -- "$0")/.." && pwd)
cd "$repo_root"
project="atlas-smoke-$(python3 -c 'from uuid import uuid4; print(uuid4().hex)')"
ATLAS_DB_PASSWORD=$(python3 -c 'import secrets; print(secrets.token_hex(32))')
export ATLAS_DB_PASSWORD
if [[ "${GITHUB_ACTIONS:-}" == true ]]; then
    printf '::add-mask::%s\n' "$ATLAS_DB_PASSWORD"
fi
export ATLAS_DB_PORT=0
compose=(docker compose --env-file /dev/null -p "$project" -f "$repo_root/deployment/compose.yaml")
scratch_dir=$(mktemp -d)

cleanup() {
    rm -rf -- "$scratch_dir"
    "${compose[@]}" down --volumes
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

psql_db() {
    "${compose[@]}" exec -T db sh -ec '
        export PGPASSWORD="$POSTGRES_PASSWORD"
        exec psql -X -v ON_ERROR_STOP=1 -h 127.0.0.1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" "$@"
    ' sh "$@"
}

start_db() {
    if ! "${compose[@]}" up -d --wait --wait-timeout 120 "$@"; then
        "${compose[@]}" logs --tail 40 db >&2
        return 1
    fi
    # Docker can assign a different ephemeral host port on each recreation.
    local address
    address=$("${compose[@]}" port db 5432)
    if [[ "$address" != 127.0.0.1:* ]]; then
        echo "Expected a loopback-only database port, got $address" >&2
        return 1
    fi
    export ATLAS_DATABASE_URL="postgresql://atlas:${ATLAS_DB_PASSWORD}@${address}/atlas"
    export ATLAS_TEST_DATABASE_URL="$ATLAS_DATABASE_URL"
}

uv sync --locked
"${compose[@]}" config --quiet
start_db
psql_db <<'SQL'
CREATE TABLE smoke_document (id text PRIMARY KEY, title text, embedding vector(2));
INSERT INTO smoke_document VALUES
    ('alpha', 'weather forecasting', '[0,3]'),
    ('beta', 'harbour navigation', '[1,0]');
DO $$
BEGIN
    IF ('[0,0]'::vector <-> '[3,4]'::vector) <> 5 THEN
        RAISE EXCEPTION 'Unexpected Euclidean distance';
    END IF;
    IF (SELECT id FROM smoke_document ORDER BY embedding <-> '[1,0]' LIMIT 1)
            IS DISTINCT FROM 'beta' THEN
        RAISE EXCEPTION 'Unexpected nearest vector';
    END IF;
    IF (SELECT array_agg(id) FROM smoke_document
        WHERE to_tsvector('english', title) @@ plainto_tsquery('english', 'forecast'))
            IS DISTINCT FROM ARRAY['alpha'] THEN
        RAISE EXCEPTION 'Unexpected full-text match';
    END IF;
END;
$$;
SQL

uv run --locked python -m atlas_knowledge.infrastructure.storage.migrate
# Running each suite explicitly makes a missing or empty suite a failing gate.
uv run --locked python scripts/check-required-tests.py tests/storage
uv run --locked python scripts/check-required-tests.py tests/integration
uv run --locked python tests/integration/persistence_probe.py write "$scratch_dir/publication.json"

start_db --force-recreate
row_count=$(psql_db -Atc 'SELECT count(*) FROM smoke_document')
[[ "$row_count" == 2 ]] || { echo "Database rows did not survive recreation" >&2; exit 1; }
echo "Verified pgvector, full-text search, and data volume persistence."
uv run --locked python tests/integration/persistence_probe.py verify "$scratch_dir/publication.json"
