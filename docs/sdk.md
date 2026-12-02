# Python SDK

The `atlas-knowledge` wheel includes the synchronous `atlas_knowledge.sdk` client for Python 3.12. Install the wheel from the approved release bundle after checking its SHA-256. A running ATLAS service and a scoped bearer are sufficient for ordinary operations. A separate operator workflow runs labelled evaluations with access to local storage and policy.

```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install /path/to/atlas_knowledge-0.1.0-py3-none-any.whl
.venv/bin/python examples/sdk_quickstart.py --workspace example --collection manuals
```

The example prompts for the bearer without echoing it, or reads `ATLAS_TOKEN` from the process environment. Its original public note and lexical query run on the default model-free deployment. The example needs writer access. The production bootstrap assigns workspace `example` and collection `manuals`. [Deployment guide](operations.md)

## Publish and retrieve

```python
from getpass import getpass
from atlas_knowledge.sdk import AtlasClient, SearchRequest

client = AtlasClient("http://127.0.0.1:8090", getpass("ATLAS bearer: "), timeout=30)
session = client.session()
workspace = session.workspaces[0]
collection = workspace.collections[0]
publication = client.ingest(
    workspace.id,
    collection.id,
    "orientation-card",
    "The orientation mark is blue.".encode(),
    media_type="text/plain",
)
results = client.search(
    workspace.id,
    SearchRequest(collections=[collection.id], query="orientation mark", limit=3),
)
for hit in results.hits:
    print(hit.rank, hit.score, hit.source_key, hit.revision, hit.text)
```

`session()`, `workspaces()` and `collections(workspace)` read current grants. `settings(workspace, collection=...)` returns defaults and model aliases visible in that scope. `documents(workspace, collection, limit=50, cursor=None)`, `revisions(workspace, collection, source_key, limit=50, cursor=None)` and `evaluations(workspace, limit=50, cursor=None)` return pages. Pass the returned `next_cursor` unchanged, and stop at `None`.

`ingest` accepts bytes of UTF-8 plain text, Markdown, HTML, JSON, PDF or DOCX with the corresponding media type. Supply `strategy="word"` or `"fixed"`, chunk `size` and `overlap` as needed. New sources use `expected_revision=0`. To edit an existing source, read the current `document(workspace, collection, source_key)`, inspect it, and submit its revision as `expected_revision`. Exact active bytes and indexing configuration reuse the current publication. A changed publication with a stale revision raises `ConflictError`. After a transport failure during a write, inspect the current publication or index state before deciding whether to submit another request.

## Models and immutable citations

Install, configure and authorize the model profiles on the service first. The following example uses names selected by an operator. Semantic and hybrid search require a complete matching embedding index for eligible sources in the selected collections. [Provider configuration](operations.md#identities-and-model-configuration)

```python
from atlas_knowledge.sdk import AnswerRequest, RerankRequest, SearchRequest

build = client.build_index(
    workspace.id,
    collection.id,
    publication.source_key,
    expected_revision=publication.revision,
    embedding_profile="embed",
)
search = SearchRequest(
    collections=[collection.id],
    query="What color is the orientation mark?",
    strategy="hybrid",
    embedding_profile=build.embedding_profile,
)
ranked = client.rerank(workspace.id, RerankRequest(**search.model_dump(), reranker_profile="pairs"))
answer = client.answer(
    workspace.id,
    AnswerRequest(
        **search.model_dump(),
        generation_profile="answer",
        reranker_profile="pairs",
    ),
)
for claim in answer.claims:
    for citation in claim.citations:
        resolved = client.resolve_citation(citation)
        print(citation.source_key, citation.revision, citation.page, resolved.quote)
```

Request fields follow the v1 JSON body. They include exact string metadata filters, candidate depths, reciprocal-rank fusion parameters and generation budgets. Use `strategy="semantic"` for vector-only retrieval. Typed responses preserve original candidate lists, retrieval and reranked scores, status, claims, citation coordinates and any returned usage. A successful answer can report `insufficient_evidence`. Missing provider token counts are `None`. Serialize public Pydantic response models with `.model_dump(mode="json")` or `.model_dump_json()`. List helpers return Python lists of models.

`document(..., revision=n)` reads an immutable historical publication. `resolve_citation(citation)` checks that revision against the catalog representation, document and version IDs, digest, indexing profile, section, chunk, page, code-point offsets and verbatim quote. It returns `ResolvedCitation(citation, quote, section_text)`. Both reads use the caller's current credentials.

## Labelled evaluations

Readers with current grants for every source in a run can discover and read persisted reports over HTTP.

```python
page = client.evaluations(workspace.id, limit=20)
for entry in page.runs:
    run = client.evaluation(workspace.id, entry.run_id)
    print(run.run_id, run.status, run.report["variants"])
```

A trusted operator executes a study on the deployment host. The `run_evaluation` method calls the existing runner, submits ingestion, indexing and query operations to the loopback API, validates its provenance and persists the new run using the evaluator DB login. The `eval-` workspace, source-restricted writer grants, dataset split, matrix and operator provider configuration must agree with the service. The default bootstrap grant alone cannot execute this workflow. [Evaluation instructions](evaluation/running.md) · [Evaluator DB setup](operations.md#private-m4-evaluation-runner)

```python
import os
from pathlib import Path

run = client.run_evaluation(
    "eval-study",
    dataset=Path("benchmarks/field-manual-v1"),
    matrix=Path("benchmarks/field-manual-v1/matrix.json"),
    split="development",
    dsn=os.environ["ATLAS_DATABASE_URL"],
    checkout=Path("/path/to/version-matched/checkout"),
)
print(run.run_id, run.status)
```

For an installed wheel or sdist, replace `checkout` with `source_archive=Path("/path/to/release-source.tar.gz")` and `source_sha256=...` from the independently verified release checksums. The runner reads the Git archive's recorded commit, compares the installed package files and reads the matching lockfile. Only this local workflow needs an evaluator DB login and matching model access. The existing `python -m atlas_knowledge.evaluation` entry point also supports private review and adjudication. [Evaluation protocol](evaluation/methodology.md)

Operator study requests start at most eight times per second per run. The production Nginx gateway allows ten starts per second per peer with a burst allowance of 30. The API also enforces a per-peer minute limit. Set the trusted operator's `ATLAS_REQUESTS_PER_MINUTE` to match the server if you changed that limit. The runner uses the lower of eight requests per second and the configured per-minute rate divided by 60, defaulting to four per second when the setting is absent. Other clients on the same peer share capacity. A 429 remains visible. Each request is sent once.

The archive records the effective spacing in `environment.operator_min_request_interval_s`. Client observation wall times include any wait before dispatch. Server timings measure the work after admission. The frozen public benchmarks keep their own measurement schedules.

## Transport and exceptions

Give `AtlasClient` a service origin. HTTPS uses the system trust store. Plain HTTP is restricted to loopback. The client connects directly, sends the bearer only to that origin and never follows redirects or automatically retries requests. The ordinary network timeout is a per-request deadline from above zero through 120 seconds, default 60. Uploads are limited to 8 MiB and JSON responses to 32 MiB. The trusted evaluation runner applies a per-call network timeout while its full matrix may run considerably longer.

| Exception | Meaning |
| --- | --- |
| `AuthenticationError` / `AuthorizationError` | Authentication failed or a current grant or role does not permit the operation. |
| `NotFoundError` / `ConflictError` | The scoped record is absent or the required revision/index state changed. |
| `InvalidInputError` | Local transport/path/upload validation or an HTTP input rejection. Directly constructing a request with invalid fields raises Pydantic `ValidationError`. |
| `AtlasTimeoutError` / `RateLimitError` | The client, API or model timed out, or the service signalled a request or capacity limit. |
| `ProviderError` | A provider failed or returned invalid output. |
| `TransportError` / `ProtocolError` | Connection failure or an invalid, redirected, oversized or inconsistent response. |
| `EvaluationError` | The trusted operator workflow failed input, provenance, execution or persistence checks. |

Catch `AtlasError` for all client service and transport errors. It exposes `status`, an allowlisted server `code` and parsed `retry_after` seconds, each optional. Error messages omit raw HTTP bodies, headers, upstream diagnostics and submitted document text. Treat successful responses and source text as private data according to their workspace grants.
