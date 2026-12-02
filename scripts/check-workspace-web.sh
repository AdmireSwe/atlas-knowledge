#!/usr/bin/env bash
# Build the UI, restore only the published index in a new disposable database and run Chromium.
set -euo pipefail
umask 077
cd "$(dirname "$0")/.."
project="atlas-workspace-$(python -c 'from uuid import uuid4; print(uuid4().hex)')"
scratch_dir=$(mktemp -d)
export ATLAS_DB_PORT=0
export ATLAS_ENVIRONMENT=production ATLAS_MAX_IN_FLIGHT=12
# The fixture supplies every model endpoint and credential policy in its private directory.
unset ATLAS_RERANKER_MODEL_FILE ATLAS_RATE_CARD_FILE
ATLAS_DB_PASSWORD=$(python -c 'import secrets; print(secrets.token_hex(32))')
export ATLAS_DB_PASSWORD
compose=(docker compose --env-file /dev/null -p "$project" -f deployment/compose.yaml)
cleanup(){
    "${compose[@]}" down --volumes
    rm -rf -- "$scratch_dir"
}
trap cleanup EXIT
(cd frontend && npm run build)
study=benchmarks/results/field-manual-v1
(cd "$study" && sha256sum --strict --check public-index.sha256)
"${compose[@]}" up -d --wait --wait-timeout 120
address=$("${compose[@]}" port db 5432)
[[ "$address" == 127.0.0.1:* ]]
export ATLAS_DATABASE_URL="postgresql://atlas:${ATLAS_DB_PASSWORD}@${address}/atlas"
"${compose[@]}" exec -T db pg_restore -U atlas -d atlas --clean --if-exists --no-owner --exit-on-error < "$study/public-index.dump"
uv run --locked python -m atlas_knowledge.infrastructure.storage.migrate
uv run --locked python frontend/e2e/workspace/launch.py --scratch "$scratch_dir" "$@"
