# Install or review ATLAS Knowledge 0.1.0

The candidate supports CPython 3.12 and Linux/amd64 production images. The default installation serves a compiled web console, API, PostgreSQL 17 and pgvector on one loopback origin. Lexical retrieval works without model weights or provider credentials. The [quickstart](quickstart.md) uses the redistributable Reading Room corpus. The [operator runbook](operations.md) covers provider setup, scoped credentials, backups and restoring into a fresh environment.

## Obtain the reviewed candidate

Find the **Release candidate** workflow run for the full commit SHA shown in the pull request. The small `atlas-identities-and-interop-SHA` artifact contains the manifest, inventories and interoperability evidence. The larger `atlas-knowledge-0.1.0-linux-amd64-SHA` artifact contains the installable files. Workflow artifacts are retained for 30 days. Download before expiry. Record the authenticated Actions artifact digest. The job summary publishes the SHA-256 digests of the manifest and checksum file for comparison with the downloaded files.

```bash
revision=FULL_40_CHARACTER_CANDIDATE_SHA
run_id=REVIEWED_ACTIONS_RUN_ID
gh run download "$run_id" --repo AdmireSwe/atlas-knowledge \
  -n "atlas-knowledge-0.1.0-linux-amd64-$revision" -D candidate
cd candidate
sha256sum SHA256SUMS
sha256sum --strict --check SHA256SUMS
python3 -c 'import json,sys; assert json.load(open("RELEASE.json"))["revision"] == sys.argv[1]' "$revision"
```

| File | Purpose |
| --- | --- |
| `atlas_knowledge-0.1.0-py3-none-any.whl`, `atlas_knowledge-0.1.0.tar.gz` | Python SDK, CLI, API and operator package. Both ship the Apache license, typed interface and all five SQL migrations. |
| `requirements-runtime.txt` | Default Python dependency versions and hashes from `uv.lock`. |
| `atlas-knowledge-0.1.0-source.tar.gz` | Exact Git tree including source, both dependency locks, public evidence, examples and tests. Its global tar header records the Git commit. |
| `atlas-knowledge-0.1.0-deployment.tar.gz` | Compose manifests, bootstrap, backup and restore, image tags, public corpus, examples and operator documentation. |
| `atlas-knowledge-0.1.0-images.tar.gz` | Offline Docker image transport for the API, database and web server. The API also runs the migration job. |
| `atlas-knowledge-0.1.0-web.tar.gz` | Production static assets copied from the delivered web image with font notices. |
| `RELEASE.json`, `SHA256SUMS` | Full source revision, lock digest, artifact sizes and SHA-256 values, and Docker image config digests. |
| `*.cdx.json` | CycloneDX inventories for Python including optional model libraries, the web dependency lock including build tools, and each scanned final image. The image SBOMs identify the config digest of the scanned image. |

## Install independently

Install the wheel and hash-checked dependencies into a new environment. The first command to install dependencies needs an accessible Python package index, a populated cache or an equivalent local wheel repository. Installing from the sdist also requires its exact build backend `uv_build==0.13.9`.

```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install --require-hashes -r requirements-runtime.txt
.venv/bin/python -m pip install --no-deps ./atlas_knowledge-0.1.0-py3-none-any.whl
.venv/bin/atlas --help
```

The following offline server installation requires Linux/amd64, Docker Engine, Compose and Python 3 on the host. Choose a new private state path under a parent you own. Use a distinct Compose project for each installation.

```bash
docker image load -i atlas-knowledge-0.1.0-images.tar.gz
tar -xzf atlas-knowledge-0.1.0-deployment.tar.gz
cd atlas-knowledge-0.1.0
source deployment/release.env
export COMPOSE_PROJECT_NAME=atlas-first
export ATLAS_STATE_DIR="$(mktemp -d)/state"
python3 deployment/init.py "$ATLAS_STATE_DIR"
docker compose -f deployment/production.yaml up --no-build --pull never -d --wait --wait-timeout 180
curl -fsS http://127.0.0.1:8090/api/v1/ready
```

Compare each loaded image ID with `images.ROLE.config_digest` in the candidate manifest using `docker image inspect --format '{{.Id}}' atlas-knowledge-api:0.1.0` and the corresponding `db` and `web` tags. The bootstrap bearer is stored in `$ATLAS_STATE_DIR/bootstrap.token`. Keep its state directory for subsequent restarts. Additional model weights and optional in-process inference libraries are provisioned separately. [Provider configuration and backup procedure](operations.md)

## Rebuild and qualify a revision

Use a clean checkout of the exact full SHA, uv 0.13.9, CPython 3.12, Node.js 24 with npm, GNU tar/gzip and Docker Engine with Buildx and Compose. Build in an isolated Docker environment because images are given their intended release tags. Build output goes in an empty directory outside the checkout. The build obtains official pinned base images, locked dependencies and Debian packages and can use the operator's PEM trust bundle via `ATLAS_BUILD_CA_FILE`. The built-in SBOM scanner receives saved image layers through a read-only mount.

```bash
git checkout --detach "$revision"
output=$(mktemp -d)
./scripts/build-release.sh "$output"
./scripts/check-release.sh "$output"
```

The build constructs an sdist then builds its wheel, repeats both builds, and requires byte equality. Git supplies the source archive, and the static and operator archives use normalized ordering, permissions and the commit timestamp. The manifest identifies the exact three image builds. Rebuilds can have different inventory timestamps, image metadata or Debian package inputs. Use the reviewed image archive to reproduce a particular deployment.

The release workflow installs the wheel and sdist separately outside the checkout, loads and checks image identities, scans those images, and exercises the installed API, SDK, CLI and browser with a separate restored database. The interoperability gate requires its pinned TinyBERT archive and Chromium. Other required workflows cover the frozen performance workload, the real Field Manual reproduction, source grants and recovery. Match every run's code revision to the reviewed candidate. An advisory inventory records fix availability at scan time. [Interoperability procedure](../tests/release_interop/README.md) · [Performance workload](../benchmarks/performance/README.md) · [Security policy](../SECURITY.md)

## Approve and publish

1. Review the pull request, artifact manifest, small interoperability bundle, scan report and measured performance on the same full commit. Preserve the authenticated artifact digests, the SHA-256 of `SHA256SUMS` and release notes with the approval. Moving to a different commit starts a new qualification.
2. After human approval to merge, confirm that the qualified commit is reachable from protected `main`. If the merge method rewrites history, qualify the exact resulting commit and regenerate the artifacts before tagging.
3. After separate human approval to tag and publish, verify the downloaded files again. An authorized maintainer can create a signed tag with `git tag -s v0.1.0 "$revision" -m 'ATLAS Knowledge 0.1.0'` and push that single tag with `git push origin refs/tags/v0.1.0`.
4. Create a GitHub release draft for that verified tag, attach the unchanged candidate files and final review evidence, then verify the uploaded assets and release notes. The notes should include the measured workload, artifact identities, supported platform and remaining advisories. The approving maintainer publishes that draft.
5. Python-index and container-registry publication each require explicit authorization for the target account. A transfer uses the already reviewed wheel/sdist or images, records the destination digests, and verifies a fresh installation from that destination.

The workflow has read-only repository permissions and writes candidate artifacts to its own Actions run. Tagging, GitHub release publication and registry uploads are maintainer actions.

After both approvals, run these commands from a checkout with the reviewed files in `$asset_dir` and the approved full SHA in `$revision`. The reachability check assumes the protected merge has completed. Set `$review_dir` to a separate directory containing the downloaded final performance, advisory and interoperability evidence as three distinctly named ZIP files.

```bash
set -euo pipefail
git fetch origin main
git merge-base --is-ancestor "$revision" origin/main
(cd "$asset_dir" && sha256sum --strict --check SHA256SUMS)
python3 -c 'import json,sys; assert json.load(open(sys.argv[1]))["revision"] == sys.argv[2]' \
  "$asset_dir/RELEASE.json" "$revision"
git tag -s v0.1.0 "$revision" -m 'ATLAS Knowledge 0.1.0'
git push origin refs/tags/v0.1.0
gh release create v0.1.0 --repo AdmireSwe/atlas-knowledge --verify-tag --draft \
  --title 'ATLAS Knowledge 0.1.0' --notes-file docs/release-notes/0.1.0.md \
  "$asset_dir"/* "$review_dir"/*.zip
verification_dir=$(mktemp -d)
gh release download v0.1.0 --repo AdmireSwe/atlas-knowledge --dir "$verification_dir"
cmp "$asset_dir/SHA256SUMS" "$verification_dir/SHA256SUMS"
(cd "$verification_dir" && sha256sum --strict --check SHA256SUMS)
for evidence in "$review_dir"/*.zip; do cmp "$evidence" "$verification_dir/$(basename "$evidence")"; done
```

In the release draft, replace the candidate's approval text and relative links with the approved release description and permanent links to the tagged documentation. After reviewing the uploaded files and description, the approving maintainer publishes with `gh release edit v0.1.0 --repo AdmireSwe/atlas-knowledge --draft=false`.
