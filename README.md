# ATLAS Knowledge

**A self-hosted RAG platform that traces an answer back to the exact passage and document revision it came from.** Publish a collection, compare lexical and vector search, then inspect what the model saw and whether its citations support its claims. The web console, typed Python SDK and CLI share the same scoped API.

[Run the reading-room quickstart](docs/quickstart.md) · [Read the engineering case study](docs/case-study.md) · [Inspect the measured benchmark](benchmarks/results/field-manual-v1/report.md) · [Explore the screenshots](docs/screenshots/workspace/README.md)

[![ATLAS workspace console showing measured retrieval quality and citation support](docs/screenshots/workspace/overview-light.png)](docs/screenshots/workspace/README.md)

## Try the 0.1.0 release candidate

The candidate includes the Python wheel and source distribution, built Linux amd64 service images, a Compose deployment, checksums and a software bill of materials. The quickstart starts an isolated PostgreSQL/pgvector database and publishes three Apache-2.0 reading-room procedures. Its lexical search uses your CPU and requires no model account. Candidate artifacts are available through the reviewed GitHub Actions run ahead of maintainer approval. [Installation, prerequisites and complete commands](docs/quickstart.md) · [Release artifacts and verification](docs/release.md)

Once the client is installed and the demo is running, these commands use its scoped token file to publish the corpus, search it and read the matching revision.

```bash
export ATLAS_API_URL="http://127.0.0.1:${ATLAS_WEB_PORT:-8090}"
export ATLAS_TOKEN_FILE="$ATLAS_STATE_DIR/bootstrap.token"
atlas session
python examples/reading_room_demo.py --workspace example --collection manuals
atlas --json search binder --workspace example --collection manuals
atlas document --workspace example --collection manuals --source periodicals --revision 1
```

The `periodicals` source says to send a serial to the binder after twelve issues. The same client package can recover the exact search hit from its published revision.

```python
import os
from pathlib import Path
from atlas_knowledge.sdk import AtlasClient, SearchRequest

client = AtlasClient(
    os.environ["ATLAS_API_URL"],
    Path(os.environ["ATLAS_TOKEN_FILE"]).read_text().strip(),
)
hit = client.search("example", SearchRequest(collections=["manuals"], query="binder")).hits[0]
document = client.document("example", "manuals", hit.source_key, revision=hit.revision)
print(document.sections[hit.section_ordinal].text[hit.start : hit.end])
```

The SDK also builds embeddings, searches with lexical, semantic or hybrid strategies, reranks, generates cited answers and resolves citations. The CLI provides human-readable output and `--json` for automation. Evaluation discovery and report reads use HTTP. Launching a labelled evaluation uses the designated operator environment with a scoped credential and database login. [SDK reference](docs/sdk.md) · [CLI reference and exit codes](docs/cli.md) · [Operator evaluation guide](docs/evaluation/running.md)

## From a file to a cited answer

| Capability | What you can inspect |
| --- | --- |
| Publish and revise | Ingest text PDF, DOCX body paragraphs, UTF-8 Markdown, HTML, TXT or JSON. Compare revision history, content digests, parser/chunker fingerprints and section-relative offsets. |
| Retrieve and rerank | Inspect lexical and semantic candidates, their scores, the reciprocal rank fusion order and optional cross-encoder scores. Workspace, collection, source and metadata filters constrain the candidate pool. |
| Ask a question | The generator receives bounded passages with evidence IDs. Each accepted citation has a uniquely locatable quote, an immutable revision and a page number when the parser knows it. |
| Compare configurations | Inspect per-query rankings, abstentions, failures, latency, token usage and blind factual-support judgments. Restore the public benchmark snapshot and repeat the measurements. |

[![ATLAS source inspector highlighting the quoted passage in its saved revision](docs/screenshots/workspace/source-inspector.png)](docs/screenshots/workspace/README.md)

## System architecture

```mermaid
flowchart LR
    Client["React console · Python SDK · CLI"] -->|HTTP /api/v1| API["FastAPI and scoped authorization"]
    API --> Parse["Bounded Linux parser and chunker"]
    Parse -->|Atomic publication| DB[("PostgreSQL 17 + pgvector")]
    API --> Rank["Lexical / vector retrieval and rank fusion"]
    DB -->|Eligible passages| Rank
    Rank --> Rescore["Optional TinyBERT reranking"]
    Rank --> Answer["Bounded evidence and citation validation"]
    Rescore --> Answer
    Answer <-->|Allowed profile| Model["Local or remote generator"]
```

The backend is a modular Python 3.12 service using FastAPI, Pydantic and psycopg. PostgreSQL full-text search and pgvector exact cosine search share one transactional source of publication and permission-filtered index state. spaCy static vectors, MiniLM and TinyBERT have reproducible local examples or benchmark runs. Ollama and OpenAI-compatible endpoints are configured by the operator. React, TypeScript and Vite produce the static console. Nginx serves its assets and proxies the API on one origin. [System contracts](specs/architecture.md) · [Architecture decisions](docs/adr/) · [Local model reproduction](docs/evaluation/running.md)

## Measured retrieval and citation quality

**MiniLM retrieved every directly relevant document in its top three, yet only 6 of its 12 answer citations supported the corresponding claim.** The Field Manual study used original synthetic English workshop documents, frozen queries and genuine pretrained models. All six configurations searched the same 24 held-out documents and received 12 questions. The retrieval metrics below are means over the 11 answerable questions. [Benchmark report](benchmarks/results/field-manual-v1/report.md)

| Retrieval and chunking | Recall@3 | Precision@3 | MRR@3 | nDCG@3 |
| --- | ---: | ---: | ---: | ---: |
| Keyword, fixed 400 | 0.000 | 0.000 | 0.000 | 0.000 |
| Static vectors, fixed 400 | 0.727 | 0.333 | 0.636 | 0.675 |
| Hybrid with static vectors, fixed 400 | 0.727 | 0.333 | 0.636 | 0.675 |
| Hybrid with static vectors and TinyBERT, fixed 400 | 0.818 | 0.364 | 0.773 | 0.794 |
| MiniLM, fixed 400 | 1.000 | 0.455 | 0.955 | 0.978 |
| Hybrid with static vectors, word-aware 180 | 0.727 | 0.333 | 0.561 | 0.620 |

The full-question keyword queries matched no chunks. On the development split, searching for the literal terms `AZ-14` and `Woad` ranked the relevant documents first. Across the held-out study, 55 attempts returned cited claims, 12 abstained and five failed the answer validator. Two AI reviewers from the same model family independently assessed 42 unique blinded cases. A third adjudicated their disagreement. Human validation remains outstanding. The second hosted trial reproduced all rankings and answer outcomes. [Development query evidence](benchmarks/results/field-manual-v1/lexical-development.json) · [Machine-readable results](benchmarks/results/field-manual-v1/summary.json) · [Original observations](benchmarks/results/field-manual-v1/evidence.json.gz) · [Restored trial](benchmarks/results/field-manual-v1/reproduction.json.gz) · [Blind ballots](benchmarks/results/field-manual-v1/blind-review.json)

## Performance workload

The Workshop Register workload publishes 384 synthetic documents and times ingestion, chunking, vector construction, index maintenance, retrieval, reranking and grounded generation. It preserves raw request distributions, process resource samples, PostgreSQL relation sizes and the limits fixed before measurement. The test uses a single CPU-hosted API worker and repeated prompts. Hardware, model revision, eligible corpus size and cache state matter when applying these numbers to another deployment. [Protocol, budgets and reproduction commands](benchmarks/performance/README.md)

## Deployment and security

The supplied Linux Compose deployment exposes one loopback web listener. An operator supplies TLS for remote access, keeps bearer secrets and provider configuration private, and maintains database backups. Reader, writer and administrator roles work within explicit workspace and source grants. Model use additionally requires a permitted purpose and profile. The API rechecks access before provider transfers and result delivery. A restricted parser worker handles untrusted files. Scanned PDFs require OCR before ingestion. Uploads are limited to 8 MiB each. [Operator runbook](docs/operations.md) · [Security and private reporting](SECURITY.md) · [Telemetry fields and units](docs/operations/telemetry.md)

## Explore the project

| Goal | Start here |
| --- | --- |
| Run a local, model-enabled browser demonstration | [Demo setup, profiles and screenshot provenance](docs/screenshots/workspace/README.md) |
| Understand the engineering trade-offs | [Case study](docs/case-study.md) · [Design decisions](docs/adr/) |
| Reproduce quality measurements | [Evaluation instructions](docs/evaluation/running.md) · [Metric definitions](docs/evaluation/methodology.md) |
| Build, test and contribute | [Contributing](CONTRIBUTING.md) · [Acceptance criteria](specs/acceptance-criteria.md) · [CI](.github/workflows/ci.yml) |
| Review release scope and licence | [Roadmap](specs/roadmap.md) · [Changelog](CHANGELOG.md) · [Apache 2.0 licence](LICENSE) |
