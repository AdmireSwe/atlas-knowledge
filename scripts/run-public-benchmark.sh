#!/usr/bin/env bash
# Each invocation owns a new volume that can contain only the frozen public study.
set -euo pipefail
repo=$(cd -- "$(dirname -- "$0")/.." && pwd)
cd "$repo"
output=${1:?Supply an empty directory for public evidence}
mkdir -p "$output"
output=$(realpath "$output")
if [[ -n $(ls -A "$output") ]]; then
    echo "Choose an empty output directory." >&2
    exit 2
fi
project="atlas-benchmark-$(python -c 'from uuid import uuid4; print(uuid4().hex)')"
scratch_dir=$(mktemp -d)
# Use the same ONNX quantization precision policy on both independent x64 runners.
: "${ATLAS_BENCHMARK_TINYBERT_QEMU:?Source the benchmark models.env with its pinned emulator}"
export ATLAS_RERANKER_X64_QUANT_PRECISION=1
export ATLAS_DB_PORT=0
ATLAS_DB_PASSWORD=$(python -c 'import secrets; print(secrets.token_hex(32))')
export ATLAS_DB_PASSWORD
compose=(docker compose --env-file /dev/null -p "$project" -f deployment/compose.yaml)
cleanup() {
  "${compose[@]}" down --volumes
  rm -rf -- "$scratch_dir"
}
trap cleanup EXIT
"${compose[@]}" up -d --wait --wait-timeout 120
address=$("${compose[@]}" port db 5432)
[[ "$address" == 127.0.0.1:* ]]
export ATLAS_DATABASE_URL="postgresql://atlas:${ATLAS_DB_PASSWORD}@${address}/atlas"
mode=cold
if [[ -n ${2:-} ]]; then
  # Restore only the public snapshot from the same verified artifact or reviewed release.
  snapshot=$(realpath "$2")
  (cd "$(dirname "$snapshot")" && sha256sum --check public-index.sha256)
  [[ $(basename "$snapshot") == public-index.dump ]]
  # The target database is owned by this invocation.
  "${compose[@]}" exec -T db pg_restore -U atlas -d atlas --clean --if-exists --no-owner --exit-on-error < "$2"
  mode=restored
fi
uv run --locked --extra local-embeddings --extra reranking python -m atlas_knowledge.infrastructure.storage.migrate
uv run --locked --extra local-embeddings --extra reranking python scripts/public-benchmark.py "$scratch_dir" "$output" "$mode"
# Retain publication IDs used by PostgreSQL's deterministic score tie-breaks.
# The restored trial recomputes all rankings and generations using real HTTP calls.
if [[ "$mode" == cold ]]; then
  "${compose[@]}" exec -T db pg_dump -U atlas -d atlas -Fc --no-owner \
    --exclude-table-data='public.atlas_evaluation*' > "$output/public-index.dump"
  (cd "$output" && sha256sum public-index.dump > public-index.sha256)
fi
