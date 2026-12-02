# ATLAS Knowledge

ATLAS Knowledge is an open-source retrieval-augmented generation (RAG) platform in development. Its goal is to let teams index their own documents, retrieve evidence within a workspace’s access rules, and evaluate how retrieval decisions affect answers and citations.

**Current status — M0 engineering foundation.** You can run the Python API, view its live status in a browser, start a local PostgreSQL database with pgvector, and validate a labelled evaluation dataset. Document ingestion begins in M1, search in M2, and grounded answers in M3. The roadmap tracks the remaining milestones through public release. [Milestones and dependencies](specs/roadmap.md)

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

The named volume retains the database after shutdown. For a disposable check of vector search, full-text search and persistence, run `./scripts/check-database.sh`. The script provisions its own database and credentials.

## Project guide

| For | Start here |
| --- | --- |
| Product scope, system boundaries and integration contracts | [Requirements](specs/requirements.md) · [Architecture](specs/architecture.md) · [Decision records](docs/adr/) |
| Milestone verification and parallel engineering work | [Acceptance criteria](specs/acceptance-criteria.md) · [Roadmap](specs/roadmap.md) · [Engineering instructions](AGENTS.md) |
| Reproducing the tests and submitting a change | [Contributing](CONTRIBUTING.md) · [CI workflow](.github/workflows/ci.yml) |
| Evaluating labelled data and designing comparisons | [Evaluation protocol](docs/evaluation/methodology.md) · [Development dataset](benchmarks/reading-room-v1/manifest.json) |
| Project history, security reporting and licensing | [Changelog](CHANGELOG.md) · [Security](SECURITY.md) · [Apache 2.0 licence](LICENSE) |
