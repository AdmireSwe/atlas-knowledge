# ATLAS Knowledge

ATLAS Knowledge is an open-source retrieval-augmented generation (RAG) platform in development. Its goal is to let teams index their own documents, retrieve evidence within a workspace’s access rules, and evaluate how retrieval decisions affect answers and citations.

**Current status — M1 document indexing.** The API parses documents, publishes versioned sections and chunks to PostgreSQL, and serves the active or a historical publication within an authorized scope. The browser remains a development status page. Retrieval is scheduled for M2. [Milestones and dependencies](specs/roadmap.md)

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

The API returns `{"status":"ok"}`. Open the status page at `http://127.0.0.1:5173` or the OpenAPI contract at `http://127.0.0.1:8173/openapi.json`. To point the Vite development proxy at a different API, set `ATLAS_API_ORIGIN` when starting Vite. These two processes run without a database or model credentials. [Example HTTP requests](examples/health.http)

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

## Project guide

| For | Start here |
| --- | --- |
| Product scope, system boundaries and integration contracts | [Requirements](specs/requirements.md) · [Architecture](specs/architecture.md) · [Decision records](docs/adr/) |
| Milestone verification and parallel engineering work | [Acceptance criteria](specs/acceptance-criteria.md) · [Roadmap](specs/roadmap.md) · [Engineering instructions](AGENTS.md) |
| Reproducing the tests and submitting a change | [Contributing](CONTRIBUTING.md) · [CI workflow](.github/workflows/ci.yml) |
| Evaluating labelled data and designing comparisons | [Evaluation protocol](docs/evaluation/methodology.md) · [Development dataset](benchmarks/reading-room-v1/manifest.json) |
| Project history, security reporting and licensing | [Changelog](CHANGELOG.md) · [Security](SECURITY.md) · [Apache 2.0 licence](LICENSE) |
