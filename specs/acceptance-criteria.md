# Acceptance criteria

These are the observable exit conditions. Requirement identifiers refer to the [requirements register](requirements.md). The [roadmap](roadmap.md) owns sequencing and work assignments. Record the revision, commands and outcomes used to close a milestone. A blocked run stays open until a supported environment produces the required evidence.

## M0 — Engineering foundation

| ID | What must be demonstrated | Verification |
| --- | --- | --- |
| M0-01 | A clean checkout installs the editable Python 3.12 package and frontend dependencies from committed locks. The Python distribution and web assets build. | Install with lock enforcement, run Ruff lint and format checks, strict mypy, Pytest, TypeScript checking, Vitest and the Vite production build in CI. Build a wheel and verify the installed API can start. |
| M0-02 | The versioned liveness route returns HTTP 200 and exactly `{"status":"ok"}` while the database and model services are absent. The OpenAPI document describes its typed response. | Call `GET /api/v1/health` through the public FastAPI app and check its JSON and schema. |
| M0-03 | The development web shell identifies the foundation stage and reports the observed API status, including a failed request. | Exercise status handling in Vitest and load the shell in headless Chromium with Playwright against the running API. |
| M0-04 | A fresh development database starts from Compose, supports pgvector and executes PostgreSQL full-text search. | Start an isolated Compose project and execute SQL that asserts a vector distance and a full-text match. Record the result before cleanup. |
| M0-05 | A redistributable, labelled fixture demonstrates how future experiments are specified. The methodology defines the planned comparisons, metrics and evidence required to report a result. | Validate fixture identity and relevance references in the default suite. Review the [evaluation methodology](../docs/evaluation/methodology.md) against EVAL-01. |
| M0-06 | Contributors can trace a product requirement through its milestone, acceptance test and decision record. Repository-wide role instructions, local commands and PR checks are available. | Reconcile the specifications, ADRs, README and workflow with the delivered tree. Run the default checks without paid credentials. Review the change from its base and confirm the original Apache 2.0 licence is preserved. |

**Done when** FND-01 passes M0-01 through M0-06 on the review revision and independent validation has recorded the results.

## M1 — Ingestion and persistent indexing

| ID | What must be demonstrated | Automated tests |
| --- | --- | --- |
| M1-01 | Each supported format produces ordered text with source identity, metadata and page provenance where the format supplies it. Invalid or unsupported input returns an actionable error. | Parse authored PDF, DOCX, Markdown, HTML, TXT and structured fixtures. Assert expected passages, order, provenance and diagnostics. |
| M1-02 | Each chunk resolves to an exact span of parsed text. Repeating a configured strategy on the same input reproduces the same ordered output. | Register distinct chunking configurations and exercise empty sections, boundaries, multibyte text and page changes. |
| M1-03 | Reingestion of an unchanged source and profile is idempotent. Updates publish one complete active revision and preserve revision identity. Failure or a stale concurrent writer leaves readers with a complete committed revision. | Against real PostgreSQL, exercise retries, changed content, a conflicting publish, rollback, scoped source keys and a restart. Read back the stored manifest and chunks. |
| M1-04 | The versioned API accepts scoped ingestion and returns the persisted identity or a documented failure. | Ingest and repeat through HTTP, then resolve the returned version in that workspace and exercise forbidden cross-workspace access. |

**Done when** M1-01 through M1-04 pass for ING-01–03 and IDX-01, and the ingestion portions of API-01 and SEC-01 have passing integration coverage.

## M2 — Retrieval

| ID | What must be demonstrated | Automated tests |
| --- | --- | --- |
| M2-01 | Lexical and semantic queries execute against real indexes and return ranked, attributable, active chunks. A change of embedding model or dimension cannot silently mix incompatible vectors. | Run exact-token and paraphrase queries against a labelled corpus in PostgreSQL. Exercise two embedding profiles, including a dimension mismatch. Use a reproducible local provider or contract fixture for offline tests and identify the provider used. |
| M2-02 | Hybrid retrieval applies the configured reciprocal rank fusion parameters and deterministic tie handling to permitted candidates. Workspace scope, document grants and metadata filters apply to every retrieval strategy before the candidate list is exposed. | Compare fusion with hand-computed rankings, ties and missing candidates. Run each strategy with overlapping tenant vocabulary, denied documents and selective filters. Check returned source identities and ranks through HTTP. |

**Done when** RET-01, RET-02 and the embedding part of PRO-01 pass M2-01 and M2-02, including the retrieval surfaces of API-01 and SEC-01.

## M3 — Reranking, generation and providers

| ID | What must be demonstrated | Automated tests |
| --- | --- | --- |
| M3-01 | A configured cross-encoder reranks authorised candidates. OpenAI-compatible and Ollama adapters implement the generation contract and surface timeout, protocol and unavailable-provider errors. | Verify model-driven reranking on a small candidate set, exercise both wire contracts with local fixtures, and run a separately identified smoke test with real supported model inference. |
| M3-02 | Grounded answers cite retrieved document versions and pages where available. Insufficient evidence yields an explicit outcome. Untrusted instructions inside documents cannot change authorisation or cause a citation to an excluded source. | Exercise a cited answer, missing evidence, malformed references and a document containing instructions. Inspect the context passed to generation, resolve citations back to stored spans and check the response through HTTP. |

**Done when** GEN-01 and the remaining PRO-01 capabilities pass M3-01 and M3-02. Record provider/model revisions and distinguish live from fixture-backed evidence.

## M4 — Evaluation and benchmarks

| ID | What must be demonstrated | Automated tests |
| --- | --- | --- |
| M4-01 | A versioned runner compares keyword, semantic, hybrid and hybrid-plus-reranking configurations on the same explicit judgements. Chunking and embedding profiles are independently selectable. Each run records enough inputs and versions to reproduce it. | Execute the configuration matrix on a small labelled dataset. Compare repeated deterministic runs and confirm a changed model or chunker produces a distinct configuration identity. |
| M4-02 | Reports calculate Recall@K, Precision@K, MRR and nDCG@K according to the evaluation methodology. Groundedness, citation correctness, stage latency, token usage and estimated cost have attributable evidence and explicit missing-data handling. | Check retrieval metrics with hand-worked ranked lists and graded relevance. Verify claim/citation judgements, stage timing, accounting with a versioned price table and unavailable measurements in saved reports. |

**Done when** EVAL-01 passes both M4 gates, a reviewer can reproduce a dated report from its manifest, and each published number is traceable to persisted run evidence.

## M5 — Web interface and administration

| ID | What must be demonstrated | Automated tests |
| --- | --- | --- |
| M5-01 | A user can select a permitted workspace, manage collections and documents, track ingestion revisions, retrieve evidence and follow an answer citation back to its source. | Run browser journeys with a real API and indexed fixture, including an empty collection, failed ingestion, source navigation and a workspace switch. |
| M5-02 | Authorised administrators can manage permitted configuration and inspect evaluation runs. Errors, progress and unavailable measurements are legible, and essential actions work with a keyboard. | Cover configuration validation, role denial at the API boundary, evaluation comparison, keyboard navigation and a failed service request in component and browser suites. |

**Done when** UI-01 passes M5-01 and M5-02 with a built frontend and independently observed end-to-end flows.

## M6 — Security, observability and deployment

| ID | What must be demonstrated | Automated tests |
| --- | --- | --- |
| M6-01 | All data-bearing operations enforce identity, workspace membership, collection scope and document grants. Revocation applies to subsequent reads, retrieval, generation and evaluation. Provider calls receive only permitted context. | Exercise authorised and denied requests across two workspaces and roles, including direct IDs, scoped search, cached paths where used, revocation and untrusted document content. Inspect outbound provider inputs using an instrumented local adapter. |
| M6-02 | A query can be traced across retrieval and generation, including failures. Latencies, token consumption and estimated cost use documented units, provenance and redaction. | Correlate a request to emitted stages, inject a provider timeout, verify missing usage and inspect captured output for seeded private content and secrets. |
| M6-03 | A documented deployment starts from clean storage, applies migrations and survives service restarts. An operator can back up and restore scoped documents and indexes. | Run deployment smoke, migration and restore tests with an isolated database. Check health/readiness and retrieve known authorised evidence after restore. |

**Done when** SEC-01 and OPS-01 pass M6-01 through M6-03 and the security and operations reviews identify the revision and deployment configuration tested.

## M7 — Integration, performance and release

| ID | What must be demonstrated | Automated tests |
| --- | --- | --- |
| M7-01 | Released API, Python SDK and CLI operate against the deployed service and expose documented failures consistently. A user can install the built artifacts and complete the documented example. | In a clean environment install release candidates, ingest a document, query, generate, resolve its citation and run a labelled evaluation using the public SDK and CLI. Exercise compatibility with the last supported public contract when one exists. |
| M7-02 | Performance limits are agreed for a named workload and machine before measurement. Release evidence ties functional results, load metrics and package identities to the release revision. | Run the full integration suite and a repeatable load scenario against that deployment. Archive distributions of stage latency, throughput, errors and resource usage alongside input/configuration digests. Check the agreed limits. |

**Done when** REL-01 and the full API-01 surface pass M7-01 and M7-02, earlier milestone gates still pass, and the reviewed public release links its licence, artifacts, installation instructions and measured evidence.
