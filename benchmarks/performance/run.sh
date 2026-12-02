#!/usr/bin/env bash
# Requires the digest-verified model provisioning used by the public evaluation job.
set -euo pipefail
umask 077
cd "$(dirname "$0")/../.."
: "${ATLAS_BENCHMARK_SERVER_PID:?Source the benchmark models.env first}"
out=${1:?Supply an empty evidence directory}
mkdir -p "$out"
out=$(realpath "$out")
[[ -z $(ls -A "$out") ]]
scratch=$(mktemp -d)
project=atlas-perf-$(python -c 'from uuid import uuid4; print(uuid4().hex)')
compose=(docker compose --env-file /dev/null -p "$project" -f deployment/compose.yaml)
cleanup() {
  "${compose[@]}" down -v
  docker image rm "$project-migrator" >/dev/null 2>&1 || true
  rm -rf "$scratch"
}
trap cleanup EXIT
mkdir "$scratch/secrets" "$scratch/wheels"
for name in db_password api_db_password evaluator_db_password; do
  python -c 'import secrets; print(secrets.token_hex(32))' > "$scratch/secrets/$name"
done
# The enclosing private temp directory is mode 0700. The mounted secret files
# must also be readable by the production migrator's container UID.
chmod 0555 "$scratch/secrets"
chmod 0444 "$scratch"/secrets/*
export ATLAS_DB_PORT=0
ATLAS_DB_PASSWORD=$(< "$scratch/secrets/db_password")
export ATLAS_DB_PASSWORD
"${compose[@]}" up -d --wait --wait-timeout 120
address=$("${compose[@]}" port db 5432)
[[ $address == 127.0.0.1:* ]]
db=$("${compose[@]}" ps -q db)
docker build -q -f deployment/api.Dockerfile -t "$project-migrator" . >/dev/null
docker run --rm --network "container:$db" -v "$scratch/secrets:/run/secrets:ro" \
  -e 'ATLAS_DATABASE_URL=host=127.0.0.1 dbname=atlas user=atlas connect_timeout=5' "$project-migrator" install
ATLAS_PERF_ADMIN_DSN="postgresql://atlas:${ATLAS_DB_PASSWORD}@${address}/atlas"
ATLAS_DATABASE_URL="postgresql://atlas_api:$(< "$scratch/secrets/api_db_password")@${address}/atlas"
export ATLAS_DATABASE_URL ATLAS_PERF_ADMIN_DSN
unset ATLAS_DB_PASSWORD
# Compose interpolates the DB password on all invocations, including cleanup.
# Restore this variable only for the job-owned project's tear down.
cleanup() {
  ATLAS_DB_PASSWORD=$(< "$scratch/secrets/db_password") "${compose[@]}" down -v
  docker image rm "$project-migrator" >/dev/null 2>&1 || true
  chmod 0700 "$scratch/secrets"
  rm -rf "$scratch"
}
uv build --wheel --out-dir "$scratch/wheels"
uv export --locked --no-dev --no-emit-project --extra local-embeddings --extra reranking \
  --output-file "$scratch/runtime.txt" > /dev/null
uv venv --python 3.12 "$scratch/install"
python_bin="$scratch/install/bin/python"
uv pip sync --require-hashes --python "$python_bin" "$scratch/runtime.txt"
wheel=$(realpath "$scratch"/wheels/*.whl)
uv pip install --no-deps --python "$python_bin" "$wheel"
dbpid=$(docker inspect -f '{{.State.Pid}}' "$db")
"$python_bin" benchmarks/performance/measure.py "$out" "$wheel" "$dbpid"
"$python_bin" benchmarks/performance/report.py "$out/raw.json.gz" --check-summary "$out/summary.json"
