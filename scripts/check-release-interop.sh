#!/usr/bin/env bash
# Install and exercise exactly one local, unpublished candidate with isolated private state.
set -euo pipefail
umask 077
[[ $# == 2 ]] || { echo "Usage: check-release-interop.sh ARTIFACT_DIRECTORY EVIDENCE_DIRECTORY" >&2; exit 2; }
repo=$(git -C "$(dirname "$0")" rev-parse --show-toplevel)
out=$(realpath "$1")
evidence=$(realpath -m "$2")
slug=atlas-knowledge-0.1.0
scratch=$(mktemp -d)
export RELEASE_SCRATCH="$scratch"
export RELEASE_REVISION
RELEASE_REVISION=$(git -C "$repo" rev-parse HEAD)
export RELEASE_ARCHIVE="$out/$slug-source.tar.gz"
export RELEASE_SOURCE_SHA
RELEASE_SOURCE_SHA=$(python3 - "$out/RELEASE.json" "$RELEASE_ARCHIVE" "$RELEASE_REVISION" <<'PY'
import json, sys
from pathlib import Path
manifest = json.loads(Path(sys.argv[1]).read_bytes())
if manifest["revision"] != sys.argv[3]:
    raise SystemExit("The candidate revision differs from the release check.")
print(manifest["artifacts"][Path(sys.argv[2]).name]["sha256"])
PY
)
(cd "$out" && sha256sum --strict --check SHA256SUMS >/dev/null)
[[ $evidence != "$out" && $evidence != "$out"/* && $evidence != "$repo" && $evidence != "$repo"/* ]] || {
    echo 'Choose an independent evidence directory outside the checkout and artifact directory.' >&2
    exit 2
}
mkdir -p "$evidence"
[[ ! -e "$evidence/interop.json" && ! -e "$evidence/release-browser.png" ]] || {
    echo 'Use a fresh evidence destination.' >&2; exit 2
}
mkdir -p "$scratch/bundle" "$scratch/data" "$scratch/share" "$scratch/probe" "$scratch/web-evidence"
tar -xzf "$out/$slug-deployment.tar.gz" -C "$scratch/bundle"
tar -xzf "$RELEASE_ARCHIVE" -C "$scratch/data" "$slug/benchmarks/field-manual-v1" "$slug/pyproject.toml" "$slug/uv.lock"
bundle="$scratch/bundle/$slug"
# shellcheck source=/dev/null
source "$bundle/deployment/release.env"
for image in "$ATLAS_API_IMAGE" "$ATLAS_DB_IMAGE" "$ATLAS_WEB_IMAGE"; do
    [[ $(docker image inspect -f '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$image") == "$RELEASE_REVISION" ]]
done
cp "$repo"/tests/release_interop/{probe.py,configure.py,browser.cjs,matrix.json} "$scratch/probe/"
cp "$repo"/frontend/e2e/workspace/providers.py "$repo"/tests/release_interop/provider.py "$scratch/share/"
chmod 755 "$scratch/share"
chmod 444 "$scratch/share/"*.py
# Mount only test-provider code into the service. It has no host network listener.
cat > "$scratch/interop.yaml" <<'YAML'
services:
  api:
    volumes:
      - type: bind
        source: ${RELEASE_SCRATCH}/share
        target: /opt/release-fixture
        read_only: true
        bind: {create_host_path: false}
YAML
project=$(python3 -c 'from uuid import uuid4; print("atlas-interop-"+uuid4().hex)')
source_project="$project-source"
restore_project="$project-restore"
compose=(docker compose --env-file /dev/null -f "$bundle/deployment/production.yaml" -f "$bundle/deployment/evaluation.yaml" -f "$scratch/interop.yaml")
pid=''
cleanup() {
    if [[ -n $pid ]]; then kill "$pid" 2>/dev/null || true; wait "$pid" 2>/dev/null || true; fi
    for target in source restore; do
        if [[ -d "$scratch/$target" ]]; then
            COMPOSE_PROJECT_NAME="$project-$target" ATLAS_STATE_DIR="$scratch/$target" "${compose[@]}" down -v >/dev/null || true
        fi
    done
    rm -rf -- "$scratch"
}
trap cleanup EXIT
export ATLAS_ENVIRONMENT=production ATLAS_REQUESTS_PER_MINUTE=600 ATLAS_MAX_IN_FLIGHT=12
unset ATLAS_TOKEN ATLAS_TOKEN_FILE ATLAS_EVAL_TOKEN ATLAS_DATABASE_URL ATLAS_RERANKER_MODEL_FILE ATLAS_RATE_CARD_FILE PGPASSWORD PYTHONPATH PYTHONHOME
export XDG_CONFIG_HOME="$scratch/client-config"
cd "$scratch/probe"
uv venv --python 3.12 "$scratch/venv"
py="$scratch/venv/bin/python"
wheel="$out/atlas_knowledge-0.1.0-py3-none-any.whl"
uv pip install --python "$py" --require-hashes -r "$out/requirements-runtime.txt"
uv pip install --python "$py" --no-deps "$wheel"
uv pip check --python "$py"
export RELEASE_DATASET="$scratch/data/$slug/benchmarks/field-manual-v1" RELEASE_MATRIX="$scratch/probe/matrix.json"
export ATLAS_STATE_DIR="$scratch/source" COMPOSE_PROJECT_NAME="$source_project"
"$py" -I "$bundle/deployment/init.py" "$ATLAS_STATE_DIR"
"$py" -I configure.py "$ATLAS_STATE_DIR" "$RELEASE_DATASET" "$RELEASE_MATRIX"
free_port() {
    "$py" -I -c 'import socket
with socket.socket() as s:
    s.bind(("127.0.0.1",0))
    print(s.getsockname()[1])'
}
start_stack() {
    ATLAS_WEB_PORT=$(free_port); export ATLAS_WEB_PORT
    "${compose[@]}" up --no-build --pull never -d --wait --wait-timeout 180
    address=$("${compose[@]}" port web 8080)
    [[ "$address" == 127.0.0.1:* ]]
    export RELEASE_ORIGIN="http://$address"
    curl --noproxy '*' -fsS "$RELEASE_ORIGIN/api/v1/ready" | "$py" -I -c 'import json,sys; assert json.load(sys.stdin)=={"status":"ready"}'
}
start_stack
"${compose[@]}" exec -T -d api python /opt/release-fixture/provider.py
# Wait for the loopback socket inside its private namespace, without submitting any inference.
"${compose[@]}" exec -T api python -c 'import socket,time
for i in range(50):
    try:
        socket.create_connection(("127.0.0.1",8186),.25).close()
        break
    except OSError:
        time.sleep(.1)
else:
    raise SystemExit("The local model fixture did not start.")'
"$py" -I probe.py lifecycle
export ATLAS_ACCESS_FILE="$ATLAS_STATE_DIR/config/access.json"
export ATLAS_GENERATION_PROFILES_FILE="$ATLAS_STATE_DIR/config/generation.json"
export ATLAS_EMBEDDING_PROFILES_FILE="$ATLAS_STATE_DIR/config/embeddings.json"
export ATLAS_PROVIDER_ENDPOINTS_FILE="$ATLAS_STATE_DIR/config/endpoints.json"
db=$("${compose[@]}" port db 5432)
[[ "$db" == 127.0.0.1:* ]]
ATLAS_DATABASE_URL="host=127.0.0.1 port=${db##*:} dbname=atlas user=atlas_evaluator" \
    PGPASSWORD="$(< "$ATLAS_STATE_DIR/db-evaluator")" "$py" -I probe.py evaluations
NODE_PATH="$repo/frontend/node_modules" node browser.cjs "$RELEASE_ORIGIN" "$ATLAS_STATE_DIR" "$py" "$scratch/web-evidence"
"$bundle/deployment/backup.sh" "$scratch/private.dump"
# Two installed-wheel API processes have their own bounded request windows and runtime role.
start_local() {
    local rpm=$1
    local port
    port=$(free_port)
    ATLAS_REQUESTS_PER_MINUTE="$rpm" ATLAS_DATABASE_URL="host=127.0.0.1 port=${db##*:} dbname=atlas user=atlas_api" \
        PGPASSWORD="$(< "$ATLAS_STATE_DIR/db-api")" "$py" -I -m uvicorn atlas_knowledge.api:app \
        --host 127.0.0.1 --port "$port" --no-access-log > "$scratch/local-api.log" 2>&1 &
    pid=$!
    export RELEASE_ORIGIN="http://127.0.0.1:$port"
    for _ in {1..100}; do
        if curl --noproxy '*' -fsS "$RELEASE_ORIGIN/api/v1/health" >/dev/null 2>&1; then return; fi
        kill -0 "$pid"
        sleep 0.1
    done
    echo "The installed-wheel API failed to become live." >&2; return 1
}
stop_local() {
    kill "$pid"; wait "$pid" || [[ $? == 143 ]]; pid=''
}
start_local 1
"$py" -I probe.py limit
stop_local
export RELEASE_ORIGIN="http://$address"
"$py" -I probe.py rotate
"${compose[@]}" logs --no-color api web db > "$scratch/service.log"
"$py" -I probe.py logs
export ATLAS_STATE_DIR="$scratch/restore" COMPOSE_PROJECT_NAME="$restore_project"
"$py" -I "$bundle/deployment/init.py" "$ATLAS_STATE_DIR"
for item in access endpoints embeddings generation; do
    install -m 0444 "$scratch/source/config/$item.json" "$ATLAS_STATE_DIR/config/$item.json"
done
cp "$scratch/source/"*.token "$ATLAS_STATE_DIR/"
if cmp -s "$scratch/source/db-admin" "$ATLAS_STATE_DIR/db-admin"; then exit 1; fi
"$bundle/deployment/restore.sh" "$scratch/private.dump"
start_stack
"$py" -I probe.py historical reports
# Complete the optional pretrained model path under a valid post-restore writer credential.
export ATLAS_RERANKER_MODEL_FILE="${ATLAS_RELEASE_RERANKER_ARCHIVE:?Supply the pinned TinyBERT archive for required reranking}"
printf '%s  %s\n' 752eddf1c5ece3c5e6115e9ab52eb3b16436bbf9b3a091cbb62b5b8eadc47105 "$ATLAS_RERANKER_MODEL_FILE" | sha256sum --check --strict
uv export --locked --project "$scratch/data/$slug" --no-dev --extra reranking --no-emit-project \
    --no-header --output-file "$scratch/reranking-requirements.txt" >/dev/null
uv pip install --python "$py" --require-hashes -r "$scratch/reranking-requirements.txt"
db=$("${compose[@]}" port db 5432)
[[ "$db" == 127.0.0.1:* ]]
# The bootstrap administrator has the same narrow museum data grant and a separate valid token.
export ATLAS_ACCESS_FILE="$ATLAS_STATE_DIR/config/access.json"
export ATLAS_GENERATION_PROFILES_FILE="$ATLAS_STATE_DIR/config/generation.json"
export ATLAS_EMBEDDING_PROFILES_FILE="$ATLAS_STATE_DIR/config/embeddings.json"
export ATLAS_PROVIDER_ENDPOINTS_FILE="$ATLAS_STATE_DIR/config/endpoints.json"
start_local 240
"$py" -I probe.py rank
stop_local
cp "$scratch/web-evidence/release-browser.png" "$evidence/"
"$py" -I - "$evidence/interop.json" "$wheel" "$out/RELEASE.json" "$scratch/runs.json" <<'PY'
import hashlib, json, os, platform, sys
from datetime import datetime, timezone
from pathlib import Path
result = {
    "schema_version": 1, "revision": os.environ["RELEASE_REVISION"], "version": "0.1.0",
    "completed_utc": datetime.now(timezone.utc).isoformat(), "python": platform.python_version(),
    "wheel_sha256": hashlib.sha256(Path(sys.argv[2]).read_bytes()).hexdigest(),
    "source_sha256": os.environ["RELEASE_SOURCE_SHA"],
    "release_manifest_sha256": hashlib.sha256(Path(sys.argv[3]).read_bytes()).hexdigest(),
    "browser_png_sha256": hashlib.sha256(Path(sys.argv[1]).with_name("release-browser.png").read_bytes()).hexdigest(),
    "evaluation": {"split":"development","eligible_documents":12,"queries":6,"variants":2,
                   "observations_per_run":12,"run_ids":json.loads(Path(sys.argv[4]).read_bytes())},
    "provider_evidence": {"generation":"loopback extractive HTTP fixture",
                          "embedding":"loopback token-hash fixture, 24 dimensions",
                          "reranking":"pinned pretrained ms-marco-TinyBERT-L-2-v2"},
    "passed": ["installed-wheel", "installed-cli", "release-images", "v1-authorization",
               "documents-indexes-strategies", "grounded-answers", "historical-citations",
               "sdk-cli-labelled-evaluation", "chromium-session-revocation", "credential-lifecycle",
               "malformed-input", "provider-failure", "timeout", "rate-limit", "diagnostic-redaction",
               "backup-independent-restore", "installed-pretrained-reranking"],
}
Path(sys.argv[1]).write_text(json.dumps(result, indent=2)+"\n")
PY
echo "Passed deployed release interoperability and independent restore for $RELEASE_REVISION."
