# Architecture

The M0 runtime has three parts. The Python package serves a liveness endpoint at `GET /api/v1/health` with the response `{"status":"ok"}`. It can answer before a database or model is configured. The React development shell requests that endpoint to display availability. A separate local Compose service provides PostgreSQL and pgvector for development and integration checks. M1 adds the document endpoints and transactional store described below. M2 adds lexical and semantic indexes, scoped search and rank fusion. M3 adds reranking and cited answers over the same authorized search results. M4 measures these pipelines and persists source-protected evaluation evidence.

## Boundaries and dependencies

One Python distribution contains the backend. The composition root selects concrete adapters and injects them into application services. Presentation and infrastructure depend on application contracts, application depends on domain types, and domain code has no framework or database imports. Add directories as their first behavior ships.

| Boundary | Ownership and independently testable behavior |
| --- | --- |
| Domain | Source and version identity, provenance, immutable chunk spans, chunking policy, fusion rules and authorization policy. Pure functions can be exercised with small values. |
| Application | Ingestion, indexing, retrieval, reranking, generation and evaluation use cases. This layer owns the callable ports, sequencing, validation of provider outputs and transaction boundaries. |
| Infrastructure | File-format parsers, PostgreSQL migrations and stores, lexical/vector query execution, model-provider clients, trace sinks and clocks. Each adapter can be tested against its external format or service. |
| Presentation | FastAPI validates wire schemas and maps application errors to HTTP responses. The web UI, Python SDK and CLI are clients of this versioned HTTP boundary. Clients need no database credentials. |

Keep v1 wire models separate from internal types. Clients tolerate additive response fields. Breaking changes require a new API version and migration instructions. Use request-scoped authorization context and trace identity across the application. An embedder, reranker or generator gets only the inputs the specific use case has already authorized.

## M1 indexing contracts

The architect owns the shared value types in `src/atlas_knowledge/domain/documents.py` and port definitions in `src/atlas_knowledge/application/indexing.py`. These contracts let parser, chunker and storage work proceed against the same examples before integration.

| Value | Meaning |
| --- | --- |
| `IngestSource` | `workspace_id`, `collection_id`, stable caller-supplied `source_key`, validated `media_type`, and `payload: bytes`. Workspace and collection identifiers are server-validated. The application computes SHA-256 over the original bytes. |
| `ParsedSection` | `ordinal: int`, `text: str`, optional `page: int`, and JSON-object `metadata`. Ordinals start at zero and follow reading order. Pages count from one when known. A paginated parser splits sections at page boundaries. A JSON parser accepts objects and arrays and records the originating JSON Pointer with each section. |
| `ChunkDraft` | `section_ordinal: int`, `start: int`, `end: int`, and `text: str`. Offsets count Unicode code points in the emitted section, start inclusive and end exclusive. Each nonempty span must equal `section.text[start:end]`. Configured overlaps are permitted. |
| `IndexProfile` | Parser and chunker IDs, immutable implementation versions and canonical JSON configuration. The profile fingerprint is the SHA-256 of this UTF-8 JSON with sorted object keys, compact separators, literal Unicode and finite numbers. M2 adds the embedding-space identity to derived vector indexes. |
| `IndexSnapshot` | Workspace, collection and source key, document and content-version IDs, index profile, and monotonically increasing published revision for concurrency checks. |

1. **Parse.** `parse(source) → ordered sections` in `infrastructure/parsing/`. The adapter declares its media types and version. Report unsupported formats, malformed content and documents with no extractable text distinctly. Persist only validated parser metadata. The indexer derives identity, ownership and ACL fields from trusted application inputs.
2. **Chunk.** `chunk(sections, configuration) → ordered drafts` in `domain/chunking/`. Validate strategy parameters before processing. The same sections and profile produce identical spans in the same order. A draft inherits its section's page and source metadata.
3. **Publish.** `IndexStore.publish(scope, source_key, digest, profile, sections, chunks, expected_revision, *, media_type) → IndexSnapshot` in `infrastructure/storage/`. Scope contains workspace and collection. The initial expected revision is zero. In one database transaction, validate references, write the immutable version or index representation as needed, and switch the current pointer. If the identical digest and profile are already current, return that snapshot, including on retry. For a different desired state, reject a stale revision with a conflict. Callers must re-read the current state before retrying a conflicting update.

The first appearance of a distinct content digest within a document creates an immutable content version. Returning to previously published bytes creates a new publication revision pointing to their original content version. Reprocessing that version under a different profile selects or creates its corresponding index representation. Readers resolve one published snapshot per source and workspace. Identical bytes under distinct source keys keep distinct document handles and ACLs. Store-level reuse must respect tenant boundaries and must not expose another document's existence. Failed publication leaves readers on the last complete snapshot.

## M1 HTTP and access boundary

A document is addressed at `/api/v1/workspaces/{workspace_id}/collections/{collection_id}/documents/{source_key}`. PUT accepts the original document bytes and its media type in Content-Type. The caller supplies `expected_revision` (defaults to zero for creation) and can select a chunking configuration. The response identifies the publication revision, document, content version and profile. GET reads the active publication. GET on `/revisions/{revision}` under the document address reads that immutable publication, including its sections, metadata, chunk spans and original digest. A missing publication returns 404, a stale write 409, an unsupported media type 415, a limit violation 413 and malformed or empty extracted content 422.

M1 authenticates opaque bearer credentials against an operator-managed file of SHA-256 token digests. Each credential binds a named principal to explicit workspace and collection grants. A grant can restrict access to a list of source keys. Grants cover both read and ingestion in M1. Match the requested scope and source before reading the body, parsing, or looking up any publication, including historical reads. Return 401 for a missing or invalid credential and 403 for a valid credential outside its grant. Scope and source identity come from the authorized route. Document content and request headers cannot supply grants. [M1 access and parser isolation decision](../docs/adr/0004-ingestion-boundaries.md)

## Retrieval, providers and grounded answers

The application accepts a principal, workspace, collections, query, filters and retrieval profile. Authorization resolves a mandatory scope, and **both** lexical and vector candidate queries enforce it before ranking or candidate limits. Server-side identity checks also apply when fetching passages, opening citations, reading traces or running evaluation. Cache keys, if introduced, must account for visibility and index revision.

The lexical adapter uses PostgreSQL full-text ranking. The vector adapter embeds the query in the same embedding space as the selected index. Reject incompatible dimensions or model revisions before similarity search. Each adapter returns ordered chunk IDs and source-version locators. Hybrid fusion sums `1 / (c + rank)` over lists containing a chunk, using one-based rank, a configured positive `c` and stable document ID then chunk ID as tie-breakers. Record the input lists, parameters and selected index profile with the trace, under the same access policy as the query.

Embedding, reranking and generation are separate application ports. An embedding response carries the model/revision identity, ordered numeric vectors and optional usage. A cross-encoder scores query–passage pairs drawn from the bounded candidate set. A generator takes the question and explicitly delimited, untrusted evidence with server-assigned reference IDs. It returns an answer and cited IDs. Validate those IDs against the supplied passages and resolve document version, span and available page server-side. Handle missing evidence and provider failure as distinct outcomes. Source text cannot grant permissions, supply credentials or invoke tools. Validate timeouts, capability declarations and permitted provider endpoints at the adapter boundary.

## M2 retrieval contracts

A workspace search selects one or more collections. The access policy resolves each requested collection to the union of the principal's source grants inside that workspace. An unrestricted grant covers all sources in its collection. A denied collection fails the request. Both candidate lists apply that visibility and exact section-metadata filters inside PostgreSQL before ranking and limiting. Lexical retrieval covers every active M1 chunk, including publications that predate M2. A semantic or hybrid search requires complete embeddings for the eligible active chunks in the selected space. Missing coverage returns an explicit conflict.

A document embedding build takes its expected active revision and an operator-defined profile alias. Embed the stored chunk text in bounded batches outside the database transaction. Check authorization at provider boundaries and lock and recheck the active publication before committing new vectors. A concurrent change of revision invalidates the build, including when a source changes back to previously seen bytes. New publications never search an obsolete representation. Previously completed embeddings may be reused for the same immutable representation and embedding space.

An embedding space identifies the provider, model, revision and vector dimension. Validate the returned space, batch ordering, count and numeric values. Require finite, nonzero float32 vectors and normalize them for cosine scoring. Hybrid retrieval reads both candidate lists and their coverage in one repeatable-read transaction. The response exposes effective settings, separate input ranks and scores, final ranks, and authorized source/version/revision/representation/chunk locators. A locator resolves the page, section and Unicode span through the M1 historical read endpoint. [Retrieval index decision](../docs/adr/0005-retrieval-indexes.md)

## M3 inference contracts

A v1 rerank or answer request carries M2 search settings. The server obtains the candidates through ordinary scoped retrieval. Model profiles are server-managed aliases. A joint query–passage cross-encoder can rescore a bounded prefix. Preserve the retrieval lists, previous positions and scores, model logits and effective depths. For a finite tie in model score, retain incoming retrieval order. A successful answer response includes stage durations in milliseconds, prompt revision, model identities, decoding parameters and provider-reported token counts. A missing count is null.

The server gives each admitted passage a request-local evidence ID and sends its bounded text in a data message. The model may return `answered` with individually cited claims, or `insufficient_evidence` with an empty claims list. A citation supplies an evidence ID and a unique verbatim quote within the admitted passage. The server resolves the ID and offsets against its immutable retrieval snapshot. The existing grant-protected historical publication route exposes the original section, page when available, and Unicode span for independent verification. Claims carry `support_judgement: "not_assessed"`. The [evidence and inference decision](../docs/adr/0006-grounded-inference.md) describes the trust boundary and failure semantics.

## Measurement and evaluation

An evaluation run calls the same authorized retrieval and generation use cases as an interactive request. Record corpus, judgments, index and model revisions, configuration, per-query rankings, citations and stage durations. Contrasting chunkers or embedding spaces requires distinct index representations of the same versioned corpus. Correlate token counts with the reporting provider and cost estimates with a versioned price table. Preserve missing measurements as unknown. Metric definitions, scoring units and dataset conventions are specified in the [evaluation protocol](../docs/evaluation/methodology.md).

An evaluation snapshots the split's declared source publications in dedicated collections. The runner drives the v1 endpoints on loopback with an exact source-scoped credential. Each matrix cell records its full retrieval and generation response or an explicit failure. After a generation failure a separately timed retrieval probe can recover the ranking on the same corpus. The requested matrix and its effective model and index profiles have separate content digests. The reporting layer groups chunks by source document, applies independent support labels to exact claim and citation occurrences, and keeps missing usage or prices unknown.

The operator CLI creates an immutable PostgreSQL run. A subsequent review creates a new run linked to its original evidence. Reading a result through `GET /api/v1/workspaces/{workspace_id}/evaluations/{run_id}` requires current grants for the full judged source pool, including documents absent from the returned rankings. Public study jobs create isolated databases containing only the version-controlled redistributable corpus. [Evaluation decision](../docs/adr/0007-evaluation.md) · [Running evaluations](../docs/evaluation/running.md)

## Decision records

- [Backend boundaries and stack](../docs/adr/0001-modular-monolith.md)
- [PostgreSQL index and visibility](../docs/adr/0002-postgresql-index.md)
- [Clients and development tooling](../docs/adr/0003-clients-and-tooling.md)
- [Credentials and document processing](../docs/adr/0004-ingestion-boundaries.md)
- [Retrieval indexes and model identity](../docs/adr/0005-retrieval-indexes.md)
- [Bounded inference and citation resolution](../docs/adr/0006-grounded-inference.md)
- [Frozen evaluations and access to run evidence](../docs/adr/0007-evaluation.md)

## M5 workspace contracts

The browser uses the versioned HTTP APIs. `GET /api/v1/session` returns the principal, role and visible workspace/collection IDs and names. Each workspace carries write/administration capabilities and an opaque credential-specific scope revision. The client discards private results on a workspace or grant change. A credential remains in tab memory. Only the theme preference persists across reloads.

Document and revision catalogs are paginated under the existing collection document route. The workspace evaluation catalog applies the full M4 run grant before limiting the page. Content and citation spans are fetched from the existing immutable revision endpoint. Ingestion and semantic indexing are separate operations whose completion is confirmed by their API responses. Display-name writes require administration and an existing grant. Workspace defaults use an expected revision and refer only to operator-configured aliases. The existing document, research and evaluation APIs enforce authorization for every request. The public benchmark endpoint serves a release asset checked byte-for-byte against the committed Field Manual summary. [Management decision](../docs/adr/0009-workspace-console.md)

## M6 operational API and M5 client contract

Use the existing bearer authorization header on all workspace operations. The server resolves the principal, workspace grants, source grants and allowed model profiles. Clients may select permitted aliases. A reader can inspect and query its granted sources, a writer can also ingest and index them, and access to operational metrics requires an administrator. Changes to the policy apply to subsequent authorization checks. Handle 401 (credential required, expired or revoked), 403 (scope, role or provider denied), 404 (unavailable or concealed record) and 429 (honor Retry-After). A persisted evaluation is visible only to a caller still authorized for every evaluated source. Treat a historical citation or URL as a locator requiring fresh authorization on use.

The liveness endpoint remains `GET /api/v1/health`. `GET /api/v1/ready` returns 200 when configured policy and storage are usable and 503 when unavailable. Providers are optional and readiness makes no inference requests. `GET /api/v1/admin/metrics` exposes aggregate operational measurements. The API issues `X-Correlation-ID` and `X-Execution-ID` for diagnostics, including failed requests. Keep bearer credentials outside URLs and caches. The M5 client must discard displayed or cached workspace data on principal or workspace changes and exercise these contracts against the integrated API before M7. [Operational decision](../docs/adr/0008-self-hosted-operations.md)

The console uses session discovery, catalog browsing, collection labels and settings. The settings API must filter configured aliases and saved defaults by the caller’s effective source, collection and model-purpose grants. When provider grants alone change, the session scope revision must invalidate cached settings, queries and answers. Persisting a default requires a scoped administrator and must never increase a user's provider access. M6’s deployer grants label and default writes only to the API role when its release includes the verified workspace migration. Exercise the workspace journeys and the denial and restore checks on the same revision. [Workspace management decision](../docs/adr/0009-workspace-console.md)

## M7 client and release contracts

The public Python SDK and CLI use the versioned HTTP API and the service's current grants. Ordinary clients require a service origin and scoped bearer. They use bounded requests, expose typed failures and leave retries of state-changing operations to the caller. A historical citation is resolved through its authorized, immutable source revision. Evaluation discovery and report reads use HTTP. Starting a persisted evaluation uses the trusted operator interface, a scoped evaluation credential, and a separate database identity. [Evaluation decision](../docs/adr/0007-evaluation.md)

Version 0.1.0 is packaged once per candidate revision. The source archive carries the Git revision, and the release manifest identifies its artifacts and images. Functional, advisory and performance evidence identify the revision they exercised. Measurements describe the named workload and machine class. Publication requires a separate maintainer decision. [Release procedure](../docs/release.md) · [Performance protocol](../benchmarks/performance/README.md)
