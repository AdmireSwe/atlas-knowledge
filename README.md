# ATLAS Knowledge

ATLAS Knowledge is an open-source retrieval-augmented generation (RAG) platform in development. Its goal is to let teams index their own documents, retrieve evidence within a workspace’s access rules, and evaluate how retrieval decisions affect answers and citations.

**Workspace console.** Explore the measured public benchmark, or connect a bearer credential to manage authorized documents, run retrieval and cited answers, inspect historical passages and compare saved evaluations. The console supports light and dark themes. [Workspace screenshot gallery](docs/screenshots/workspace/README.md) · [Evaluation guide](docs/evaluation/running.md) · [Milestones](specs/roadmap.md)

[![ATLAS workspace overview with Field Manual retrieval and citation metrics](docs/screenshots/workspace/overview-light.png)](docs/screenshots/workspace/README.md)

**Self-hosted deployment.** The M6 deployment runs the API, web client and PostgreSQL/pgvector with scoped bearer credentials, structured operational events, readiness checks and a tested recovery command. The web console uses the same scoped credentials as the API. [Operator runbook](docs/operations.md) · [Telemetry fields and units](docs/operations/telemetry.md) · [Milestones](specs/roadmap.md)

## Measured retrieval and answer quality

Field Manual has 36 synthetic documents and 18 questions. All six methods ran on the same 24 held-out documents and 12 questions. The retrieval metrics below average the 11 answerable questions. MiniLM found every directly relevant document in its top three. The keyword search returned no matches for the full questions, so fusion preserved the static-vector ordering.

| Retrieval and chunking | Recall@3 | Precision@3 | MRR@3 | nDCG@3 |
| --- | ---: | ---: | ---: | ---: |
| Keyword, fixed 400 | 0.000 | 0.000 | 0.000 | 0.000 |
| Static vectors, fixed 400 | 0.727 | 0.333 | 0.636 | 0.675 |
| Hybrid with static vectors, fixed 400 | 0.727 | 0.333 | 0.636 | 0.675 |
| Hybrid with static vectors and TinyBERT, fixed 400 | 0.818 | 0.364 | 0.773 | 0.794 |
| MiniLM, fixed 400 | 1.000 | 0.455 | 0.955 | 0.978 |
| Hybrid with static vectors, word-aware 180 | 0.727 | 0.333 | 0.561 | 0.620 |

The CPU-served Qwen2.5 0.5B generator produced 55 claim-and-citation occurrences across 72 attempts. Two independent AI reviewers from the same model family graded 42 distinct blinded cases. No human verified these judgments. Of MiniLM’s 12 answers, 6 had a supporting citation. The fresh runner reproduced all rankings and answer outcomes, including five invalid model outputs. The report identifies the failed queries and shows where retrieval and generation diverged. [Benchmark report](benchmarks/results/field-manual-v1/report.md) · [Machine-readable results](benchmarks/results/field-manual-v1/summary.json) · [Cold-trial evidence](benchmarks/results/field-manual-v1/evidence.json.gz) · [Restored-trial evidence](benchmarks/results/field-manual-v1/reproduction.json.gz) · [Blind ballots and adjudication](benchmarks/results/field-manual-v1/blind-review.json) · [Reproduction instructions](docs/evaluation/running.md)

## Run the API and web client

Install Python 3.12, uv 0.13.9, Node.js 24 and npm. From the repository root, start the API in one terminal.

```sh
uv sync --locked
uv run --locked uvicorn atlas_knowledge.api:app --host 127.0.0.1 --port 8173
```

In a second terminal, check the API and start the web client.

```sh
curl -fsS http://127.0.0.1:8173/api/v1/health
cd frontend
npm ci
npm run dev -- --host 127.0.0.1 --port 5173 --strictPort
```

The API returns `{"status":"ok"}`. Open the workspace console at `http://127.0.0.1:5173` or the OpenAPI contract at `http://127.0.0.1:8173/openapi.json`. To point the Vite development proxy at a different API, set `ATLAS_API_ORIGIN` when starting Vite. These two processes run without a database or model credentials. [Example HTTP requests](examples/health.http)

The overview reads the public Field Manual release directly from the API and works without a credential. For private data, migrate the database and configure a credential as described below, then choose **Connect workspace**. The access token stays in tab memory. A reload or sign-out clears it. Credentials with the `reader` role inspect sources and evaluations. A `writer` can also publish documents and build indexes. An `admin` with a current grant can register display names for granted workspaces and collections and change workspace defaults in Settings. Operators provision new scopes and provider endpoints outside the console. [Workspace contracts](specs/architecture.md#m5-workspace-contracts)

For an isolated demonstration with sample documents and the two measured M4 trials, run `./scripts/check-workspace-web.sh --serve` after installing the frontend dependencies. This starts PostgreSQL, the API, a loopback model fixture and the built client. The launch output identifies the local credential file. [Demonstration and screenshots](docs/screenshots/workspace/README.md)

## Run the local database

With Docker Engine and Compose 2.23.1 or later available, copy `.env.example` to `.env` and set `ATLAS_DB_PASSWORD` to a locally generated value before the first start. PostgreSQL uses it when initializing the data volume. Set `ATLAS_DB_PORT` to override the default loopback port of 5432.

```sh
docker compose --env-file .env -f deployment/compose.yaml up -d --wait
docker compose --env-file .env -f deployment/compose.yaml exec db psql -U atlas -d atlas -c "SELECT extversion FROM pg_extension WHERE extname = 'vector';"
docker compose --env-file .env -f deployment/compose.yaml down
```

The named volume retains the database after shutdown. For a disposable check of database capabilities, document indexing and persistence, run `./scripts/check-database.sh`. The script provisions its own database and credentials.

## Ingest and inspect a document

Use Linux for the ingestion service. Start the development database as above and leave it running. Stop the liveness-only API process if it is still running. In that terminal, load the trusted local Compose settings and migrate the database. This example assumes a hex-generated local database password.

```sh
. ./.env
export ATLAS_DATABASE_URL="postgresql://atlas:${ATLAS_DB_PASSWORD}@127.0.0.1:${ATLAS_DB_PORT:-5432}/atlas"
uv run --locked python -m atlas_knowledge.infrastructure.storage.migrate
```

Generate a local bearer credential and a private grant file. The shell keeps the token for the client requests below and exports the grant file path to the API process. The example grants access to the `manuals` collection of the `demo` workspace.

```sh
token=$(openssl rand -hex 32)
digest=$(printf '%s' "$token" | sha256sum | cut -d' ' -f1)
export ATLAS_ACCESS_FILE=$(mktemp)
printf '{"credentials":[{"sha256":"%s","principal":"local-editor","grants":[{"workspace_id":"demo","collection_id":"manuals"}]}]}\n' "$digest" > "$ATLAS_ACCESS_FILE"
uv run --locked uvicorn atlas_knowledge.api:app --host 127.0.0.1 --port 8173 &
```

Once the API reports startup, use the same terminal to write a document and read its persisted text and chunk spans. Repeating the PUT with the same bytes and index profile returns the same publication. To replace it, pass the current revision as `?expected_revision=1`. A stale update returns HTTP 409.

```sh
document=http://127.0.0.1:8173/api/v1/workspaces/demo/collections/manuals/documents/overview
curl --fail-with-body -X PUT -H "Authorization: Bearer $token" -H "Content-Type: text/markdown" --data-binary @README.md "$document"
curl --fail-with-body -H "Authorization: Bearer $token" "$document/revisions/1"
```

Uploads support text PDFs, DOCX body paragraphs, and UTF-8 Markdown, HTML, TXT and JSON objects or arrays. A scan without extractable text requires OCR before upload. PDF sections carry physical page numbers. DOCX sections have no page number because pagination depends on layout. Uploads are limited to 8 MiB each. [Parser budgets](src/atlas_knowledge/infrastructure/parsing/limits.py)

The OpenAPI document describes the upload formats, chunking parameters and returned fields. The [indexing contract](specs/architecture.md#m1-indexing-contracts) defines version identity and offset semantics.

## Search the indexed collection

The migration indexes existing publications for lexical search. Using the local API and bearer credential above, search the active document and inspect its ranking evidence.

```sh
search_url=http://127.0.0.1:8173/api/v1/workspaces/demo/search
curl --fail-with-body -H "Authorization: Bearer $token" -H "Content-Type: application/json" \
  --data '{"collections":["manuals"],"query":"retrieval","strategy":"lexical","limit":5}' "$search_url"
```

For semantic or hybrid search, configure a profile in the operator-owned JSON file named by `ATLAS_EMBEDDING_PROFILES_FILE`. This example reads a secret from the server environment and expects an OpenAI-compatible endpoint whose response identifies the configured immutable deployment. Replace the URL, model, revision and dimensions with your provider’s values.

```json
{"profiles":{"manuals-v1":{
  "kind":"openai-compatible","base_url":"https://embeddings.example.org/v1",
  "api_key_env":"EMBEDDING_API_KEY","model":"manuals-encoder",
  "revision":"manuals-encoder-2026-01","dimensions":768
}}}
```

Ollama profiles use `"kind":"ollama"`, the server root as `base_url`, the installed model tag, its full manifest SHA-256 as `revision`, and the model's dimensions. Keep the tag bound to that digest while serving requests. Remote endpoints require HTTPS outside loopback. Restart the API if you change its environment. Build embeddings for each eligible active publication before searching that space. A revision conflict requests a fresh read of the active revision. An incomplete index yields HTTP 409.

```sh
curl --fail-with-body -H "Authorization: Bearer $token" -H "Content-Type: application/json" \
  --data '{"embedding_profile":"manuals-v1","expected_revision":1}' "$document/embeddings"
curl --fail-with-body -H "Authorization: Bearer $token" -H "Content-Type: application/json" \
  --data '{"collections":["manuals"],"query":"knowledge search","strategy":"hybrid","embedding_profile":"manuals-v1","lexical_depth":30,"semantic_depth":30,"rrf_k":60,"limit":5}' \
  "$search_url" > retrieval-result.json
```

The response contains the effective settings, authorized inputs to ranking, individual ranks and scores, and the final hits. Each hit carries the source, content version, publication revision, representation, chunk ordinal, page and Unicode span. Keep exported evidence under the same access policy as its source documents. Use `metadata` for exact section-metadata matches, for example `{"metadata":{"title":"Workshop ledger"}}`. [Index design and reproducibility](docs/adr/0005-retrieval-indexes.md)

### Reproduce a pretrained local model run

Download the official `en_core_web_md-3.8.0-py3-none-any.whl` release, then run the example from the checkout. It verifies the model digest, starts an isolated PostgreSQL database and Uvicorn, embeds the labelled workshop corpus, and prints lexical, semantic and hybrid results. The model wheel is MIT-licensed. The trained Explosion Vectors it uses are published under CC0. [Official model wheel](https://github.com/explosion/spacy-models/releases/download/en_core_web_md-3.8.0/en_core_web_md-3.8.0-py3-none-any.whl) · [Local example](examples/local_retrieval.py)

```sh
uv run --locked --extra local-embeddings python examples/local_retrieval.py /absolute/path/to/en_core_web_md-3.8.0-py3-none-any.whl
```

## Generate a cited answer

Set `ATLAS_GENERATION_PROFILES_FILE` in the API process. For an OpenAI-compatible endpoint, use an operator-controlled profile such as the following. Replace the example deployment and URL. The deployment must stay bound to the same weights and support native JSON-schema output.

```json
{"profiles":{"manuals-chat":{
  "kind":"openai-compatible","base_url":"https://models.example.org/v1",
  "api_key_env":"GENERATION_API_KEY","model":"manuals-instruct",
  "revision":"manuals-instruct-2026-01","timeout_seconds":60
}}}
```

For Ollama, set `kind` to `ollama`, `base_url` to the server root, `model` to the installed tag and `revision` to its full manifest SHA-256. A local server can use loopback HTTP. Keep the tag bound to that digest throughout inference.

```sh
curl --fail-with-body -H "Authorization: Bearer $token" -H "Content-Type: application/json" \
  --data '{"collections":["manuals"],"query":"Which retrieval strategies does ATLAS support?","generation_profile":"manuals-chat"}' \
  http://127.0.0.1:8173/api/v1/workspaces/demo/answers
```

The `claims` array is the answer. Each citation identifies the exact quote, document version, publication revision, page when known, and section offsets. Open the document's `/revisions/{revision}` route to inspect the source. A valid quotation establishes where the quoted text occurs. Whether it supports the claim requires a separate judgment.

To enable reranking, download the pinned FlashRank TinyBERT archive, export its absolute path as `ATLAS_RERANKER_MODEL_FILE`, and start the API with `uv run --locked --extra reranking uvicorn atlas_knowledge.api:app`. Add `"reranker_profile":"tinybert","rerank_depth":10` to the answer request. To inspect just the reranking stage, send the search and reranker fields to `POST /api/v1/workspaces/{workspace_id}/rerank`. The example prints the original positions and measured logits. The published FlashRank model archive is distributed separately under CC BY-SA 4.0. [Pinned model archive](https://huggingface.co/prithivida/flashrank/resolve/4ff30d6163a07ff49500df0cb461bcace1394493/ms-marco-TinyBERT-L-2-v2.zip) · [Cross-encoder example](examples/local_reranking.py)

The local generation example runs a pinned Qwen2.5 0.5B model through llama.cpp and the OpenAI-compatible adapter using a small public passage. It checks the generated claim, quotation and character offsets. [Pretrained generation example](examples/local_generation.py)

## Project guide

| For | Start here |
| --- | --- |
| Product scope, system boundaries and integration contracts | [Requirements](specs/requirements.md) · [Architecture](specs/architecture.md) · [Decision records](docs/adr/) |
| Milestone verification and parallel engineering work | [Acceptance criteria](specs/acceptance-criteria.md) · [Roadmap](specs/roadmap.md) · [Engineering instructions](AGENTS.md) |
| Reproducing the tests and submitting a change | [Contributing](CONTRIBUTING.md) · [CI workflow](.github/workflows/ci.yml) |
| Evaluating labelled data and designing comparisons | [Evaluation protocol](docs/evaluation/methodology.md) · [Development dataset](benchmarks/reading-room-v1/manifest.json) |
| Project history, security reporting and licensing | [Changelog](CHANGELOG.md) · [Security](SECURITY.md) · [Apache 2.0 licence](LICENSE) |
