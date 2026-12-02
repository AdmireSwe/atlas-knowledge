#!/usr/bin/env bash
# Assemble one read-only candidate from the exact committed tree, without publishing it.
set -euo pipefail
shopt -s nullglob
[[ $# == 1 ]] || { echo "Usage: scripts/build-release.sh EMPTY_OUTPUT_DIRECTORY" >&2; exit 2; }
repo=$(git -C "$(dirname "$0")" rev-parse --show-toplevel)
cd "$repo"
if [[ -n $(git status --porcelain --untracked-files=normal) ]]; then
    echo "Build a candidate from a clean checkout." >&2
    exit 1
fi
out=$(realpath -m "$1")
if [[ $out == "$repo" || $out == "$repo"/* || -e $out && ! -d $out ]]; then
    echo "Choose an empty artifact directory outside the checkout." >&2
    exit 2
fi
mkdir -p "$out"
[[ -z $(ls -A "$out") ]] || { echo "Artifact directory must be empty." >&2; exit 2; }
scratch=$(mktemp -d)
stage=$(mktemp -d "$(dirname "$out")/.atlas-candidate-XXXXXXXX")
web_container=''
cleanup() {
    if [[ -n "$web_container" ]]; then docker rm -v "$web_container" >/dev/null || true; fi
    rm -rf -- "$scratch" "$stage"
}
trap cleanup EXIT
revision=$(git rev-parse HEAD)
export SOURCE_DATE_EPOCH
SOURCE_DATE_EPOCH=$(git show -s --format=%ct "$revision")
version=$(python3 -c 'import tomllib; print(tomllib.load(open("pyproject.toml","rb"))["project"]["version"])')
slug=atlas-knowledge-$version
[[ $(uv --version) == 'uv 0.13.9 '* || $(uv --version) == 'uv 0.13.9' ]] || {
    echo 'Install the release build tool uv 0.13.9.' >&2; exit 2
}
git archive --format=tar --prefix="$slug/" "$revision" | gzip -n > "$stage/$slug-source.tar.gz"
tar -xzf "$stage/$slug-source.tar.gz" -C "$scratch"
src="$scratch/$slug"
cd "$src"
# uv's default build creates an sdist, then builds its wheel from that archive.
uv lock --check
uv build --out-dir "$stage"
rm -f -- "$stage/.gitignore"
uv build --out-dir "$scratch/repeat"
cmp "$stage/atlas_knowledge-$version.tar.gz" "$scratch/repeat/atlas_knowledge-$version.tar.gz"
cmp "$stage/atlas_knowledge-$version-py3-none-any.whl" "$scratch/repeat/atlas_knowledge-$version-py3-none-any.whl"
uv export --locked --no-header --no-dev --no-emit-project -o "$stage/requirements-runtime.txt"
uv export --locked --no-dev --all-extras --format cyclonedx1.5 > "$stage/python.cdx.json"
(cd frontend && npm sbom --package-lock-only --include=dev --include=peer --sbom-format=cyclonedx) > "$stage/web-dependencies.cdx.json"

# Ship the original operator scripts, public corpus and model-free examples together.
bundle="$scratch/operator/$slug"
mkdir -p "$bundle/docs" "$bundle/benchmarks"
cp -R deployment examples "$bundle/"
cp -R benchmarks/reading-room-v1 "$bundle/benchmarks/"
cp -R docs/operations docs/operations.md docs/quickstart.md docs/cli.md docs/sdk.md docs/release.md "$bundle/docs/"
cp LICENSE uv.lock "$bundle/"
cat > "$bundle/deployment/release.env" <<EOF
export ATLAS_API_IMAGE=atlas-knowledge-api:$version
export ATLAS_DB_IMAGE=atlas-knowledge-db:$version
export ATLAS_WEB_IMAGE=atlas-knowledge-web:$version
EOF
archive() {
    tar --sort=name --mtime="@$SOURCE_DATE_EPOCH" --owner=0 --group=0 --numeric-owner \
        --mode='u+rwX,go+rX,go-w' -C "$1" -cf - "$2" | gzip -n > "$3"
}
archive "$scratch/operator" "$slug" "$stage/$slug-deployment.tar.gz"

image_refs=()
scanner='aquasec/trivy:0.77.0@sha256:6c905f47039ccead7e05e9c452b9a880e02d5a410d7eb6b70fa71fd9f7f54a36'
trust=()
if [[ -n ${ATLAS_BUILD_CA_FILE:-} ]]; then trust=(--secret "id=build_ca,src=$ATLAS_BUILD_CA_FILE"); fi
for role in db api web; do
    tag="atlas-knowledge-$role:$version"
    image_refs+=("$tag")
    docker buildx build --platform linux/amd64 --load --provenance=false \
        --build-arg "SOURCE_DATE_EPOCH=$SOURCE_DATE_EPOCH" \
        --label "org.opencontainers.image.revision=$revision" \
        --label "org.opencontainers.image.version=$version" \
        "${trust[@]}" --file "deployment/$role.Dockerfile" --tag "$tag" .
    docker image save --output "$scratch/image.tar" "$tag"
    chmod 0444 "$scratch/image.tar"
    docker run --rm --network none --cap-drop ALL --security-opt no-new-privileges \
        -v "$scratch/image.tar:/image.tar:ro" "$scanner" image --offline-scan --skip-version-check \
        --format cyclonedx --input /image.tar > "$stage/image-$role.cdx.json"
    rm -f -- "$scratch/image.tar"
done
web_container=$(docker create "atlas-knowledge-web:$version")
web_dir="$scratch/$slug-web"
mkdir "$web_dir"
docker cp "$web_container:/usr/share/nginx/html/." "$web_dir/"
docker rm -v "$web_container" >/dev/null
web_container=''
test -s "$web_dir/index.html"
test -s "$web_dir/third-party-notices.txt"
archive "$scratch" "$slug-web" "$stage/$slug-web.tar.gz"
docker image save "${image_refs[@]}" | gzip -n > "$stage/$slug-images.tar.gz"
python3 scripts/release_manifest.py build "$stage" "$revision"
(cd "$stage" && sha256sum -- * > "$scratch/SHA256SUMS")
mv "$scratch/SHA256SUMS" "$stage/"
mv -T "$stage" "$out"
echo "Prepared ATLAS Knowledge $version at revision $revision in $out."
