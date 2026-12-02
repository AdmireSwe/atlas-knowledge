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
# Rootless engines map the container root to the unprivileged user owning these private files.
scanner_user="$(id -u):$(id -g)"
if [[ "$(docker info --format '{{json .SecurityOptions}}')" == *name=rootless* ]]; then
    scanner_user=0:0
fi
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
status=0
"${scan[@]}" fs "${flags[@]}" --include-dev-deps /input || status=1
for image in "$@"; do
    docker image save --output "$scan_dir/input/image.tar" "$image"
    printf 'Scanning %s\n' "$image"
    "${scan[@]}" image "${flags[@]}" --input /input/image.tar || status=1
    rm -f -- "$scan_dir/input/image.tar"
done
exit "$status"
