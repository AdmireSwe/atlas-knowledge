# ADR 0002 · One transactional index store

**Status** Accepted for M0. The development database is provisioned in M0. Product schemas and queries land in M1 and M2.

**Context.** Metadata filters and document permissions constrain both candidate lists in a hybrid query. Publishing a new document version must give concurrent readers a consistent view of its contents.

**Decision.** Keep documents, index metadata, access policy, lexical terms and vectors in PostgreSQL. Use native full-text search for lexical retrieval and pgvector for embedding search. Publish revisions with a transaction. Store the identity of the embedding space with each vector representation. The application owns strategy selection, fusion and reranking. Docker Compose provides the local database with the vector extension.

**Consequences.** Version publication and permission filters can use the same transaction model. Operating the system requires a PostgreSQL installation that supports pgvector. Text-search configuration and approximate vector indexes can affect relevance under selective filters. Establish exact-search reference results and measure recall and latency against representative workloads before choosing approximate index parameters.

**Alternatives considered.** A separate vector engine or lexical search service introduces replication lag and duplicates visibility enforcement. Reconsider a specialized service if reproducible evaluation and operational measurements show that PostgreSQL cannot meet a documented requirement.
