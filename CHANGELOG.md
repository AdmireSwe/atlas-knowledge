# Changelog

## 0.1.0 release candidate

- Added the typed Python SDK and `atlas` CLI for scoped document, retrieval, generation, citation and evaluation workflows. Existing v1 operations are checked against the public M5/M6 wire contract. [SDK](docs/sdk.md) · [CLI](docs/cli.md)
- Added clean installation and interoperability checks for the wheel, source distribution and self-hosted application. Release artifacts include SHA-256 checksums, software inventories and the deployable Linux/amd64 image set. [Release procedure](docs/release.md)
- Added a reproducible 384-document CPU workload with frozen budgets, raw latency and resource samples, and explicit error and rate-limit checks. [Performance protocol](benchmarks/performance/README.md)

- Added the responsive ATLAS workspace console with document publishing and revision inspection, research and model controls, historical citation navigation, measured evaluation comparisons, and role-checked workspace settings. Added scoped session and catalog endpoints and PostgreSQL migration 5. [Application screenshots](docs/screenshots/workspace/README.md)

- Added production reader, writer and administrator roles, expiring and revocable credentials, source-scoped model permissions and confined document parsing. API requests now carry operational IDs, stage timings and attributable usage where measured. The production Compose deployment includes migration, readiness, backup and restore procedures. [Operator runbook](docs/operations.md)

- Added versioned evaluation datasets, configurable comparison runs through the production API, immutable scoped results, blind factual-support review and reproducible reports. Published a six-way comparison of retrieval, chunking, and citation support, including a pinned MiniLM sentence encoder and the existing static-vector baseline. [Field Manual results](benchmarks/results/field-manual-v1/report.md)

- Added v1 reranking and cited-answer endpoints over authorized search results, a pinned local cross-encoder, and schema-constrained OpenAI-compatible and Ollama generation. Responses preserve retrieval evidence and resolve verbatim quotations to immutable publications. Model identities, stage timings and available token counts accompany the result.

- Added authenticated lexical, semantic and hybrid chunk search with per-stage evidence and versioned citations. PostgreSQL migrations backfill lexical terms for existing publications. Document embedding builds are revision-checked and keyed to the selected model space.
- Added OpenAI-compatible and Ollama embedding adapters and an optional pretrained local vector model. The labelled local example runs through the public HTTP API and PostgreSQL.

- Added authenticated six-format ingestion, deterministic chunking and transactional, revision-addressable document indexes in PostgreSQL.

- Established the M0 development environment with a versioned API liveness check, a browser status page and a local PostgreSQL service with pgvector.
- Added the product specifications, architectural decisions, agent responsibilities and acceptance criteria for M0–M7.
- Added a labelled evaluation fixture and the checks for API behaviour, package installation, browser integration and database capabilities.
