#!/usr/bin/env bash
# Install and exercise both independent Python distributions and the delivered image set.
set -euo pipefail
[[ $# == 1 ]] || { echo "Usage: scripts/check-release.sh ARTIFACT_DIRECTORY" >&2; exit 2; }
out=$(realpath "$1")
repo=$(git -C "$(dirname "$0")" rev-parse --show-toplevel)
cd "$repo"
revision=$(git rev-parse HEAD)
version=$(python3 -c 'import tomllib; print(tomllib.load(open("pyproject.toml","rb"))["project"]["version"])')
slug=atlas-knowledge-$version
(cd "$out" && sha256sum --check SHA256SUMS)
docker image load -i "$out/$slug-images.tar.gz"
python3 scripts/release_manifest.py verify "$out" "$revision"
docker run --rm --network none --read-only --entrypoint /usr/local/bin/python \
    "atlas-knowledge-api:$version" -I -c \
    'from importlib.util import find_spec; assert all(find_spec(name) is None for name in ("pip", "ensurepip"))'
scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT
cd "$scratch"
unset PYTHONPATH VIRTUAL_ENV
for artifact in "$out/atlas_knowledge-$version-py3-none-any.whl" "$out/atlas_knowledge-$version.tar.gz"; do
    envdir="$scratch/$(basename "$artifact").env"
    uv venv --python 3.12 "$envdir"
    uv pip install --python "$envdir/bin/python" --require-hashes -r "$out/requirements-runtime.txt"
    uv pip install --python "$envdir/bin/python" --no-deps "$artifact"
    uv pip check --python "$envdir/bin/python"
    "$envdir/bin/atlas" --help >/dev/null
    "$envdir/bin/python" -I - "$version" <<'PY'
import importlib.metadata
import importlib.resources
import sys
from pathlib import Path
from atlas_knowledge import sdk

dist = importlib.metadata.distribution("atlas-knowledge")
assert dist.version == sys.argv[1]
assert Path(sdk.__file__).resolve().is_relative_to(Path(sys.prefix).resolve())
assert importlib.resources.files("atlas_knowledge").joinpath("py.typed").is_file()
from atlas_knowledge.infrastructure.storage.migrate import migration_history
assert len(migration_history()) == 5
PY
done
mkdir operator www
tar -xzf "$out/$slug-deployment.tar.gz" -C operator
tar -xzf "$out/$slug-web.tar.gz" -C www
test -s "www/$slug-web/index.html"
cd "operator/$slug"
source deployment/release.env
export ATLAS_STATE_DIR="$scratch/new-state"
python3 deployment/init.py "$ATLAS_STATE_DIR"
docker compose -f deployment/production.yaml config --quiet
test -s benchmarks/reading-room-v1/corpus.json
printf 'Verified both installed distributions, deployment files, production frontend and all three image identities for %s.\n' "$revision"
