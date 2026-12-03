# How ATLAS ties an answer to a document revision

A question in the Field Manual study asks for the departure and arrival seals on a travelling quilt. MiniLM ranked the two relevant records first and second. The local generator answered with only the departure seal. The retriever had found everything it needed. Inspecting the ranked inputs, the quoted text and the answer separately showed where the information was lost. [Query h11 and recorded observations](../benchmarks/results/field-manual-v1/evidence.json.gz) · [Study report](../benchmarks/results/field-manual-v1/report.md)

That distinction shapes ATLAS. A team indexing changing documents needs to answer three questions about a result. Which documents could this person read? Which revision and passage reached the model? Does the passage actually support what it said?

## Publish one consistent revision

An upload has a caller-selected source key inside a workspace and collection. The service hashes the original bytes, parses sections and derives chunks with offsets in Unicode code points. A new interpretation of the same bytes can produce a different representation because the parser version, chunker version or configuration changed. Each published revision identifies the content version and representation together.

PostgreSQL writes the immutable rows and changes the active revision pointer in one transaction. An identical request for the current bytes and profile is idempotent. A different upload carrying a stale expected revision receives HTTP 409. A reader who follows an older citation gets the stored sections from the cited publication, even after the source has been revised. The store retains the input digest and parsed representation. Operators archive input files separately when they need to reproduce parsing. [Indexing contract](../specs/architecture.md#m1-indexing-contracts) · [Database decision](adr/0002-postgresql-index.md)

A modular Python service keeps scope checks, publication identity and evidence capture on one request path. The alternatives included separate search stores and retrieval microservices. Those would require coordination to keep two indexes and their permission views consistent during an update. One PostgreSQL store provides a transactional boundary and both search implementations. Large exact-vector scans and contention with ingestion are costs of that choice. [Service decision](adr/0001-modular-monolith.md) · [Retrieval index decision](adr/0005-retrieval-indexes.md)

## Rank only eligible passages

ATLAS applies workspace, collection, source and metadata restrictions before selecting candidates. PostgreSQL full-text search provides the lexical ranking. The semantic path compares a query vector with eligible stored vectors from the configured embedding space. The space identifies the pinned model and dimensions. Publishing documents and building embeddings are separate operations. Incomplete eligible vector coverage yields an explicit conflict.

Hybrid search combines the two ranked lists by reciprocal rank fusion. This uses rank positions, so a PostgreSQL lexical score and a cosine similarity can contribute without a shared score scale. A local TinyBERT cross-encoder can then score a bounded prefix of query–passage pairs. The response retains the original ranks, final order and source locators, making a change such as the weaving glossary moving into first place inspectable. [Retrieval architecture](../specs/architecture.md#retrieval-providers-and-grounded-answers) · [Field Manual ranking examples](../benchmarks/results/field-manual-v1/report.md)

## Resolve a quote, then judge the claim

The generation layer fits exact passage prefixes into a character budget and assigns evidence IDs. It sends fixed instructions separately from the question and untrusted passage text. Each returned claim supplies one or more evidence IDs and quotations. The server validates the response shape, requires a uniquely locatable quotation in its cited passage, and maps it back to its document revision, section, page when available, and half-open character interval. Invalid output, insufficient evidence and provider failure have distinct outcomes. [Grounded inference decision](adr/0006-grounded-inference.md)

[![Workspace source inspector highlighting a returned citation in its historical source](screenshots/workspace/source-inspector.png)](screenshots/workspace/README.md)

The Field Manual comparison froze the corpus, judgments, chunking profiles and candidate depths before evaluation. Six configurations received the same 12 held-out questions, including one deliberately unanswerable question. Exact model revisions, original ranks, errors, prompt revisions and usage travel with the run. A second hosted runner restored the same public index snapshot so score ties had the same immutable IDs. It reproduced every ranking and answer outcome. [Frozen protocol](../benchmarks/field-manual-v1/protocol.json) · [Retrial archive](../benchmarks/results/field-manual-v1/reproduction.json.gz)

| Question about the evidence | Observed outcome |
| --- | --- |
| Did the search retrieve relevant documents? | MiniLM reached Recall@3 of 1.000 and nDCG@3 of 0.978 across the 11 answerable queries. |
| Did reranking help the static hybrid? | TinyBERT raised nDCG@3 from 0.675 to 0.794. It moved the weaving glossary up for one query and missed both quilt records in its top three for another. |
| Could a reader locate the text? | All 55 emitted citations resolved to the quoted text in the recorded revision. |
| Did the cited text support its claim? | The reviewers judged 25 of the 55 linked quotations supportive. Considering all supplied passages, they judged 42 of the 55 claims supported. |
| What happened to the remaining requests? | Across 72 attempts the service recorded 12 abstentions and 5 invalid model outputs. All 5 vector-based variants answered the unanswerable fare question. |

The full-question lexical variant returned no candidates. PostgreSQL's `plainto_tsquery` with the `simple` configuration required all question terms to match within a chunk. A separate development-only check ranked the correct document first for each of the literal searches `AZ-14` and `Woad`. This suggests a focused next experiment on query formulation using development data. The held-out study remains unchanged. [Development comparison](../benchmarks/results/field-manual-v1/lexical-development.json) · [Metrics, numerators and denominators](../benchmarks/results/field-manual-v1/report.md)

## Where the trust boundary sits

An operator issues bearer credentials with roles, workspace and document grants, and permitted model aliases for each purpose. Authorization also covers original candidate lists, historical reads and every document in a saved evaluation's judged pool. The service rechecks grants before external model transfers and before returning results. Revocation controls future disclosure. Information already delivered to a provider remains in that provider's custody. The browser keeps the bearer in tab memory and invalidates private state when scope changes. [Security model](../SECURITY.md) · [Deployment and credential policy](operations.md)

The self-hosted stack presents the web client and API on one origin. A dedicated migration role installs the schema and grants the runtime API its limited database privileges. Recovery tests restore a separate database under different passwords and check historical source identities, workspace settings, permitted writes and restricted metrics through the proxy. The operator controls the host, TLS termination, secrets and backups. [Operations decision](adr/0008-self-hosted-operations.md) · [Recovery gate](../scripts/check-deployment.sh)

## Review and next experiments

Codex agents worked on separate backend, client, evaluation and release packages. Other agent sessions exercised installed software and public behavior, including stale updates, historical Unicode citations, denied access, malformed generations and restored databases. Code review, measured tests and factual-support judgments provide different kinds of evidence. The Field Manual corpus and relevance labels were AI-authored. Two independent GPT-6-family reviewers scored 42 distinct blinded claim/citation cases and a third adjudicated their disagreement. Shared model-family bias and the absence of independent human labels limit the study. [Engineering review process](../AGENTS.md) · [Corpus provenance and relevance ballots](../benchmarks/field-manual-v1/README.md) · [Factual-support ballots and adjudication](../benchmarks/results/field-manual-v1/blind-review.json)

The next quality study would need real documents, more unanswerable and multi-source questions, and human judgments for completeness as well as support. In the 384-document Workshop Register run, four clients achieved 32.06 semantic searches/s at p95 94.62 ms. A sequential hybrid search with TinyBERT reached p95 371.31 ms, including 314.98 ms inside the cross-encoder. This makes bounded reranking depth a material latency decision. The CPU generator reached p95 2,831.88 ms across six warm answers to one repeated question. That small sample and possible prompt-cache reuse limit inference about other requests. Approximate vector indexes or additional workers would need measurements of both ranking quality and filtered latency on the intended corpus. [Measured timings and resource use](../benchmarks/performance/results/README.md) · [Performance protocol](../benchmarks/performance/README.md) · [Evaluation methodology](evaluation/methodology.md)
