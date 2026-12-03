# Try ATLAS with a reading-room collection

Start a local ATLAS instance, install its released Python client and publish three short, fictional library procedures. By the end you can search for the person who receives a set of periodicals and inspect the exact text that matched. This walkthrough uses PostgreSQL full-text search and runs entirely on your machine after installation. A GPU, model download and provider account are optional.

Use Bash on Linux x86-64, Python 3.12 with `venv` and pip, Docker Engine with Compose 2.23.1 or later, and enough space for the candidate images and a new database volume. The Python installer needs a package index, mirror or cache for the hashed runtime dependencies. The release includes the built database, API and web images. Use the same terminal for the commands below.

## Get the candidate

Download the **0.1.0 Linux amd64** artifact from the release-candidate Actions run for the commit under review. Until maintainers approve publication, the PR and its CI run identify the candidate. With GitHub CLI access, use the run ID and full 40-character commit printed in the PR.

```bash
gh run download "$RUN_ID" --repo AdmireSwe/atlas-knowledge \
  --name "atlas-knowledge-0.1.0-linux-amd64-$CANDIDATE_SHA" --dir atlas-artifacts
cd atlas-artifacts
sha256sum SHA256SUMS
sha256sum --check SHA256SUMS
```

Compare the digest of `SHA256SUMS` with the digest supplied by the reviewed CI run or release record. The `--check` command verifies the downloaded files against that manifest. Use an empty directory for each candidate. The release guide describes the asset inventory, SBOM, source build and approval procedure. [Release guide](release.md)

## Install the client and start the service

From the artifact directory, create a private working directory and install the wheel. The `atlas` command and `atlas_knowledge.sdk` import come from the same package.

```bash
export ATLAS_DEMO_DIR="$PWD/reading-room-demo"
(umask 077; mkdir "$ATLAS_DEMO_DIR")
python3.12 -m venv "$ATLAS_DEMO_DIR/client"
source "$ATLAS_DEMO_DIR/client/bin/activate"
python -m pip install --require-hashes -r requirements-runtime.txt
python -m pip install --no-deps ./atlas_knowledge-0.1.0-py3-none-any.whl

docker load -i atlas-knowledge-0.1.0-images.tar.gz
tar -xzf atlas-knowledge-0.1.0-deployment.tar.gz -C "$ATLAS_DEMO_DIR"
cd "$ATLAS_DEMO_DIR/atlas-knowledge-0.1.0"
source deployment/release.env
export ATLAS_STATE_DIR="$ATLAS_DEMO_DIR/state"
export COMPOSE_PROJECT_NAME="atlas-reading-room-$(python -c 'from uuid import uuid4; print(uuid4().hex[:12])')"
export ATLAS_WEB_PORT=8090
python deployment/init.py "$ATLAS_STATE_DIR"
compose=(docker compose -f deployment/production.yaml)
"${compose[@]}" up --no-build --pull never -d --wait --wait-timeout 180
```

Use a free loopback port if 8090 is occupied. The installer provisions a scoped administrator credential and runs checksum-verified database migrations. Keep the state directory and the Compose project name together for restarts. [Operator runbook](operations.md)

## Publish and search three sources

The example uses the initial `example` workspace and `manuals` collection. The client reads its bearer from a private file. The bundled fixture contains the original texts, small relevance judgments and SHA-256 manifest under the Apache 2.0 licence.

```bash
export ATLAS_API_URL="http://127.0.0.1:$ATLAS_WEB_PORT"
export ATLAS_TOKEN_FILE="$ATLAS_STATE_DIR/bootstrap.token"
atlas session
python examples/reading_room_demo.py --workspace example --collection manuals
atlas documents --workspace example --collection manuals
atlas --json search binder --workspace example --collection manuals
atlas document --workspace example --collection manuals --source periodicals --revision 1
```

The example verifies the corpus digest and publishes `hold-shelf`, `pickup-desk` and `periodicals`. The search for `binder` finds the instruction “Send a serial to the binder after twelve issues have accumulated.” On a fresh database the source is at revision 1. Repeating the same uploads preserves their revision. A different upload needs the active revision as its expected value. [Corpus and judgments](../benchmarks/reading-room-v1/manifest.json) · [Executable example](../examples/reading_room_demo.py)

Open the loopback address in a browser. Choose **Connect workspace**, enter the token from the private bootstrap file, then open **Documents → periodicals → Source text**. The inspector also shows the chunks, metadata and revision history. The public benchmark overview is available before sign-in. [Workspace gallery](screenshots/workspace/README.md)

## Read the result from Python

Run this script in the activated environment after publishing the collection. Offsets count Unicode code points within the parsed section. Keeping the revision from the result lets a later reader recover that passage after a new upload.

```python
import os
from pathlib import Path
from atlas_knowledge.sdk import AtlasClient, SearchRequest

client = AtlasClient(
    os.environ["ATLAS_API_URL"],
    Path(os.environ["ATLAS_TOKEN_FILE"]).read_text().strip(),
)
request = SearchRequest(collections=["manuals"], query="binder", strategy="lexical")
hit = client.search("example", request).hits[0]
document = client.document("example", "manuals", hit.source_key, revision=hit.revision)
print(hit.source_key, hit.revision)
print(document.sections[hit.section_ordinal].text[hit.start : hit.end])
```

## Add a model or inspect an evaluation

Lexical search is ready at startup. Semantic search needs an operator-provisioned embedding profile, a matching grant and an index for each eligible current publication. Cited answers need a generation profile. The runbook covers local Ollama and OpenAI-compatible endpoints, allowlists, credentials and model identities. The development examples show pinned local pretrained retrieval, reranking and generation. [Operator model setup](operations.md#identities-and-model-configuration) · [Pretrained retrieval](../examples/local_retrieval.py) · [Pretrained reranking](../examples/local_reranking.py) · [Pretrained generation](../examples/local_generation.py)

After the operator grants both profiles, set `ATLAS_EMBEDDING_PROFILE` and `ATLAS_GENERATION_PROFILE` to their configured aliases. On the freshly published collection, build vectors for each revision and ask a natural-language question. For an answer containing a cited claim, the last command resolves its recorded quotation through the historical source route.

```bash
for source in hold-shelf pickup-desk periodicals; do
  atlas index --workspace example --collection manuals --source "$source" \
    --embedding-profile "$ATLAS_EMBEDDING_PROFILE" --expected-revision 1
done
atlas --json ask 'How many issues must accumulate before a serial goes for binding?' \
  --workspace example --collection manuals --strategy hybrid \
  --embedding-profile "$ATLAS_EMBEDDING_PROFILE" \
  --generation-profile "$ATLAS_GENERATION_PROFILE" > answer.json
atlas citation answer.json
```

A model can abstain with insufficient evidence. The server verifies the quotation’s provenance. Factual support still needs review. `atlas evaluations list --workspace example` reads permitted runs. Launching a labelled evaluation requires a trusted operator, a dedicated `eval-` workspace, the exact split’s source and model grants, a database login and a frozen dataset. The CLI and SDK guides cover launch parameters and error handling. [CLI reference](cli.md) · [SDK reference](sdk.md) · [Evaluation reproduction](evaluation/running.md)

## Stop the demo

```bash
"${compose[@]}" down
```

The database volume and private operator files persist. To resume, use the same release directory, `ATLAS_STATE_DIR`, `COMPOSE_PROJECT_NAME`, `ATLAS_WEB_PORT` and image settings, then run the same Compose `up` command. The runbook covers backups and restoration with fresh database credentials. [Backup and restore](operations.md)
