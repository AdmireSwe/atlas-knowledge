# Delivery roadmap

Milestone gates are cumulative. A dependency identifies the evidence needed to **finish** the next milestone. Work within it can begin when its own input contract is available. See the [acceptance criteria](acceptance-criteria.md) for test cases and definitions of done, the [architecture](architecture.md) for interface semantics, and the [requirements register](requirements.md) for product scope.

| Milestone | Finish dependencies | Deliverable | Exit gates |
| --- | --- | --- | --- |
| M0 | Initial repository | Engineering harness, specifications, locked development environments and first CI checks | [M0-01–06](acceptance-criteria.md#m0--engineering-foundation) |
| M1 | M0 | Scoped ingestion, parsers, chunking and atomic persistent indexing | [M1-01–04](acceptance-criteria.md#m1--ingestion-and-persistent-indexing) |
| M2 | M1 | Versioned embedding indexes, lexical, semantic and hybrid retrieval | [M2-01–02](acceptance-criteria.md#m2--retrieval) |
| M3 | M2 | Cross-encoder reranking, model adapters and cited answers | [M3-01–02](acceptance-criteria.md#m3--reranking-generation-and-providers) |
| M4 | M3 | Evaluation runner and reproducible comparisons | [M4-01–02](acceptance-criteria.md#m4--evaluation-and-benchmarks) |
| M5 | M4 | Web management, retrieval, configuration and evaluation workflows | [M5-01–02](acceptance-criteria.md#m5--web-interface-and-administration) |
| M6 | M4 | End-to-end authorisation review, telemetry and deploy/restore procedures | [M6-01–03](acceptance-criteria.md#m6--security-observability-and-deployment) |
| M7 | M5 and M6 | Public API/SDK/CLI interoperability, performance evidence and release | [M7-01–02](acceptance-criteria.md#m7--integration-performance-and-release) |

Security controls travel with each data-bearing feature. M6 work can start with the M3 provider boundary. Its exit tests need the live evaluation and reporting surfaces from M4. Before M7, rerun M6 checks against the M5 client and administration paths.

## M1 work packages

Start A, B and C together after M0. These packages share the written [indexing contract](architecture.md#m1-indexing-contracts) and have disjoint write sets. Each can be reviewed and tested on its own branch. The proposed paths below are for M1 work. The integrator owns shared dependency files, public routes and final assembly.

| Package / owner | Inputs and timing | Owned outputs | Independently runnable evidence |
| --- | --- | --- | --- |
| A · Typed contracts / architect | M0, architecture indexing contract | `src/atlas_knowledge/domain/documents.py`, application port declarations in `src/atlas_knowledge/application/indexing.py`, `tests/contracts/` | Pytest value/contract examples cover page/offset conventions, stable identities and publication expectations. Strict mypy accepts small implementations of the ports. |
| B · Parser specimens / test engineer | M0, six supported formats and provenance rules | Redistributable authored files, expected section records and origin notes under `tests/fixtures/parsing/`; fixture checks in `tests/fixtures/test_parser_corpus.py` | Load every manifest entry and check its file digest, expected text, page references where supplied and explicit malformed cases. No parser implementation dependency. |
| C · Storage and concurrency / backend engineer | M0, written atomic publication and scope contract, development PostgreSQL | Migrations and store implementation under `src/atlas_knowledge/infrastructure/storage/`; real-DB tests under `tests/storage/` | Run migration, transaction and two-writer tests against isolated PostgreSQL. Begin with the schema and direct transaction tests; bind the Python adapter when A lands. Covers M1-03. |
| D · Parser implementations / backend engineer | A for port types, B for golden corpus | MIME-specific adapters and registry under `src/atlas_knowledge/infrastructure/parsing/`; `tests/parsing/` | Parse every golden and malformed file through the registry. Compare order, text and available metadata to B. Covers M1-01. |
| E · Chunk strategies / AI and retrieval engineer | A for port types; authored in-memory parsed sections | `src/atlas_knowledge/domain/chunking/`; `tests/chunking/` | Run span and reproducibility tests against synthetic Unicode, multi-section and page-boundary input. No parser or database dependency. Covers M1-02. |
| F · Orchestration and integration / backend integrator | A, C, D and E | Compose parsing, chunking and store publication in the application layer, wire scoped HTTP ingress, update dependency locks centrally, add `tests/integration/` cases | Invoke the public API against a fresh database and validate isolation, retry, rollback and persisted provenance. Independent test engineer runs M1 exits from the integrated revision. |

If a contract changes, the architect updates its single specification and coordinates affected owners before parallel implementations diverge. Tests and fixtures in each package belong to its own directory.

## Subsequent parallel work

| Earliest input | Independent packages and handoff |
| --- | --- |
| Published M1 manifest and access policy | An infrastructure engineer implements PostgreSQL lexical retrieval; the AI engineer implements embedding profiles and semantic retrieval; a test engineer prepares hand-worked rankings and access-control fixtures. The M2 integrator owns rank fusion and the query route. |
| Stable M2 candidate/citation contract | Separate owners implement the cross-encoder, generation-provider adapters and evaluation metric golden cases. Join reranking and generation at M3; retain raw ranked lists for M4 validation. |
| Stable M3 HTTP/trace contracts | The evaluation owner implements the run matrix and reports. The frontend owner can implement document and retrieval flows; evaluation views consume the M4 report contract. The security, operations and performance owners prepare M6 isolation tests, restore rehearsal and workload manifests in separate areas. |
| M5 and M6 integrated | SDK/CLI compatibility tests, load runs and release packaging can run independently against one pinned release candidate. The release reviewer links the evidence to that revision. |
