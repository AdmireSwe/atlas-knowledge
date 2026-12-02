#!/usr/bin/env bash
# Scan the lockfiles and the images actually built for this revision.
set -euo pipefail
cd "$(dirname "$0")/.."
scanner='aquasec/trivy:0.77.0@sha256:6c905f47039ccead7e05e9c452b9a880e02d5a410d7eb6b70fa71fd9f7f54a36'
scan_dir=$(mktemp -d)
trap 'rm -rf -- "$scan_dir"' EXIT
mkdir -p "$scan_dir/input/frontend" "$scan_dir/cache"
cp uv.lock pyproject.toml "$scan_dir/input/"
cp frontend/package{,-lock}.json "$scan_dir/input/frontend/"
# Inspect the mount's actual owner inside this engine's UID namespace.
scanner_user=$(docker run --rm --cap-drop ALL --security-opt no-new-privileges \
    -v "$scan_dir/cache:/cache:ro" --entrypoint stat "$scanner" -c '%u:%g' /cache)
trust=()
if [[ -n "${ATLAS_SCAN_CA_BUNDLE:-}" ]]; then
    trust=(-v "$ATLAS_SCAN_CA_BUNDLE:/run/scan-ca.pem:ro" -e SSL_CERT_FILE=/run/scan-ca.pem)
fi
# Supply the layers read-only without exposing the Docker socket to the scanner.
scan=(docker run --rm --cap-drop ALL --security-opt no-new-privileges -u "$scanner_user" "${trust[@]}"
      -e TRIVY_DB_REPOSITORY=ghcr.io/aquasecurity/trivy-db:2
      -v "$scan_dir/input:/input:ro" -v "$scan_dir/cache:/cache"
      "$scanner" --cache-dir /cache)
flags=(--scanners vuln --severity HIGH,CRITICAL --ignore-unfixed --exit-code 1)
# Candidate builds keep a second, unfiltered inventory alongside the existing blocking gate.
report_dir=${ATLAS_SECURITY_REPORT_DIR:-}
if [[ -n "$report_dir" ]]; then
    mkdir -p -- "$report_dir"
fi
inventory() {
    [[ -n "$report_dir" ]] || return 0
    local name=$1 target=$2 identity=$3 kind=$4
    shift 4
    local raw="$scan_dir/$name.json"
    "${scan[@]}" "$kind" --scanners vuln --format json "$@" > "$raw"
    python3 scripts/release_advisories.py "$raw" "$report_dir/$name.json" \
        "$(git rev-parse HEAD)" "$scanner" "$target" "$identity" "$scan_dir/cache/db/metadata.json"
    gzip -n -c "$raw" > "$report_dir/$name.trivy.json.gz"
}

status=0
"${scan[@]}" fs "${flags[@]}" --include-dev-deps /input || status=1
inventory dependencies "Python and npm lockfiles (including development)" \
    "$(git rev-parse HEAD^{tree})" fs --include-dev-deps /input
image_number=0
for image in "$@"; do
    docker image save --output "$scan_dir/input/image.tar" "$image"
    printf 'Scanning %s\n' "$image"
    "${scan[@]}" image "${flags[@]}" --input /input/image.tar || status=1
    image_number=$((image_number + 1))
    inventory "image-$image_number" "$image" "$(docker image inspect -f '{{.Id}}' "$image")" \
        image --input /input/image.tar
    rm -f -- "$scan_dir/input/image.tar"
done
exit "$status"
