# ADR 0001 · A modular Python backend

**Status** Accepted for M0.

**Context.** Ingestion, retrieval, generation and evaluation share document identities, permissions and provenance. The team needs to exercise these behaviors independently while retaining one deployable backend and a traceable request path.

**Decision.** Use a modular monolith on Python 3.12. FastAPI provides the versioned HTTP entry point and OpenAPI schema. Pydantic validates transport data. Application services own typed ports for storage, parsing and model providers. Core ranking and indexing policies stay callable without HTTP or provider clients. Use established, openly licensed parsers and model clients as individual adapters are introduced.

**Consequences.** One process simplifies local operation and integration testing. A long-running ingestion job can contend with interactive traffic. Measure queueing and latency before moving a workload into a separate process. A change to deployment boundaries requires an ADR and must preserve permissions and version semantics.

**Alternatives considered.** Microservices would require cross-service coordination for authorization and revision publication. Adopting an end-to-end RAG framework as the application core would couple index and evaluation semantics to framework-specific objects.
