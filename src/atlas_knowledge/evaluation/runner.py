"""Run frozen comparisons serially through the public ingestion, index and answer routes."""

import hashlib
import platform
import re
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from importlib.metadata import version
from typing import Any, Protocol
from urllib.error import URLError
from urllib.parse import urlencode
from uuid import uuid4

import psycopg
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials
from psycopg import sql
from pydantic import ValidationError

from atlas_knowledge.application.grounding import PROMPT_REVISION
from atlas_knowledge.evaluation.contracts import Chunking, Corpus, Matrix, Split, Variant, digest
from atlas_knowledge.evaluation.validation import (
    EvaluationIntegrityError,
    Json,
    checked_result,
    require,
)
from atlas_knowledge.infrastructure.embeddings import get_provider
from atlas_knowledge.infrastructure.generation import get_generator
from atlas_knowledge.infrastructure.reranking import get_reranker
from atlas_knowledge.presentation.access import ID_PATTERN, ModelSelection, authorize_collections
from atlas_knowledge.presentation.responses import DocumentResponse
from atlas_knowledge.presentation.search import (
    PRE_INFERENCE_REJECTION_HEADER,
    BuildResponse,
    SpaceResponse,
)


class ApiResponse(Protocol):
    @property
    def status_code(self) -> int: ...
    def json(self) -> Any: ...


class ApiClient(Protocol):
    def request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str],
        json: object = None,
        content: bytes | None = None,
        follow_redirects: bool = False,
    ) -> ApiResponse: ...


def collection_plan(corpus: Corpus, matrix: Matrix, split: Split) -> dict[str, str]:
    return {
        key: f"eval-{key}-{digest([corpus.digest, split, chunk.model_dump()])[:20]}"
        for key, chunk in sorted(matrix.chunkers.items())
    }


def configured_models(matrix: Matrix) -> Json:
    embeddings = {
        alias: SpaceResponse.model_validate(get_provider(alias).space).model_dump()
        for alias in sorted({v.embedding for v in matrix.variants if v.embedding})
    }
    rerankers = {
        alias: asdict(get_reranker(alias).identity)
        for alias in sorted({v.reranker for v in matrix.variants if v.reranker})
    }
    return {
        "embeddings": embeddings,
        "rerankers": rerankers,
        "generators": {matrix.generator: asdict(get_generator(matrix.generator).identity)},
    }


@dataclass
class _Response:
    status: int | None
    body: Json
    wall_ms: float
    error: str | None


class _Session:
    def __init__(
        self,
        client: ApiClient,
        token: str,
        workspace: str,
        collections: list[str],
        sources: set[str],
    ):
        self.client, self.token, self.workspace = client, token, workspace
        self.collections, self.sources = collections, sources

    def authorize(self, collections: list[str] | None = None, models: ModelSelection = ()) -> None:
        auth = HTTPAuthorizationCredentials(scheme="Bearer", credentials=self.token)
        try:
            scope = authorize_collections(
                self.workspace, collections or self.collections, auth, models=models, write=True
            )
        except HTTPException:
            raise EvaluationIntegrityError(
                "Evaluation credentials do not grant the required scope."
            ) from None
        require(
            all(g.sources is not None and set(g.sources) == self.sources for g in scope.grants),
            "Each collection needs a grant restricted to exactly the frozen source keys.",
        )

    def call(
        self, method: str, path: str, *, payload: Json | None = None, data: bytes | None = None
    ) -> _Response:
        self.authorize()
        headers = {"Authorization": "Bearer " + self.token}
        if data is not None:
            headers["Content-Type"] = "text/plain"
        start = time.perf_counter()
        try:
            result = self.client.request(
                method, path, headers=headers, json=payload, content=data, follow_redirects=False
            )
        except Exception as error:
            cause = error.reason if isinstance(error, URLError) else error.__cause__
            timed_out = any(
                isinstance(exc, TimeoutError) or "Timeout" in type(exc).__name__
                for exc in (error, cause)
            )
            return _Response(
                None,
                {},
                (time.perf_counter() - start) * 1000,
                "client_timeout" if timed_out else "client_transport_error",
            )
        elapsed = (time.perf_counter() - start) * 1000
        if result.status_code in {401, 403}:
            raise EvaluationIntegrityError("Evaluation access was denied during execution.")
        try:
            body = result.json()
        except ValueError:
            body = None
        if result.status_code == 200:
            require(isinstance(body, dict), "Successful API response is not a JSON object.")
            return _Response(200, body, elapsed, None)
        # Never retain submitted values, validation requests, free-form errors or upstream bodies.
        safe_codes = {
            "embedding_unavailable",
            "embedding_timeout",
            "storage_unavailable",
            "incomplete_index",
            "revision_conflict",
            "invalid_model_output",
            "provider_unavailable",
            "inference_timeout",
            "document_not_found",
        }
        code = body.get("code") if isinstance(body, dict) else None
        code = (
            code if isinstance(code, str) and code in safe_codes else f"http_{result.status_code}"
        )
        # A gateway or middleware can return the same status after the provider has run.
        # Only the API's own pre-inference rejection identifies a definitely skipped call.
        if (
            path.endswith("/answers")
            and getattr(result, "headers", {}).get(PRE_INFERENCE_REJECTION_HEADER) == "1"
        ):
            code = {
                413: "answer_request_too_large",
                422: "answer_request_invalid",
                429: "answer_capacity_exhausted",
            }.get(result.status_code, code)
        return _Response(result.status_code, body if isinstance(body, dict) else {}, elapsed, code)


def _inventory(
    conn: psycopg.Connection[Any], workspace: str, *, lock: bool = False
) -> dict[tuple[str, str], Json]:
    query: sql.SQL | sql.Composed = sql.SQL("""SELECT d.collection_id,d.source_key,d.id,
                         d.active_revision,p.representation_id,
                         v.id,v.digest,r.profile_fingerprint FROM atlas_document d
        JOIN atlas_publication p ON p.document_id=d.id AND p.revision=d.active_revision
        JOIN atlas_representation r ON r.id=p.representation_id
        JOIN atlas_content_version v ON v.id=r.content_version_id WHERE d.workspace_id=%s""")
    if lock:
        query += sql.SQL(" FOR SHARE OF d")
    return {
        (c, k): {
            "document_id": str(doc),
            "revision": rev,
            "representation_id": str(rep),
            "version_id": str(ver),
            "digest": sha,
            "profile_fingerprint": fp,
        }
        for c, k, doc, rev, rep, ver, sha, fp in conn.execute(query, (workspace,))
    }


def _check_document(
    raw: Json, workspace: str, collection: str, key: str, text: str, chunking: Chunking
) -> Json:
    record = DocumentResponse.model_validate(raw).model_dump(mode="json")
    require(
        (
            record["workspace_id"],
            record["collection_id"],
            record["source_key"],
            record["revision"],
            record["media_type"],
        )
        == (workspace, collection, key, 1, "text/plain")
        and record["digest"] == hashlib.sha256(text.encode()).hexdigest(),
        "The published identity or source digest differs from the frozen corpus.",
    )
    profile = record["profile"]
    require(
        profile["parser_id"] == "text"
        and profile["chunker_id"] == chunking.strategy
        and profile["configuration"]
        == {
            "media_type": "text/plain",
            "chunking": {"size": chunking.size, "overlap": chunking.overlap},
        },
        "Published parser or chunking configuration differs from the matrix.",
    )
    original = text.removeprefix("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    offset = 0
    for ordinal, section in enumerate(record["sections"]):
        value = section["text"]
        start = original.find(value, offset)
        require(
            bool(value)
            and start >= offset
            and not original[offset:start].strip()
            and section["ordinal"] == ordinal
            and section["metadata"] == {}
            and section["page"] is None,
            "Published section differs from source text.",
        )
        offset = start + len(value)
    require(
        not original[offset:].strip() and bool(record["chunks"]), "The active text is incomplete."
    )
    for chunk in record["chunks"]:
        idx = chunk["section_ordinal"]
        require(0 <= idx < len(record["sections"]), "Unknown section in publication.")
        value = record["sections"][idx]["text"]
        require(
            0 <= chunk["start"] < chunk["end"] <= len(value)
            and value[chunk["start"] : chunk["end"]] == chunk["text"],
            "Published chunk does not match its stored section span.",
        )
    return record


def _request(matrix: Matrix, variant: Variant, question: str, collection: str) -> Json:
    req = {
        "query": question,
        "collections": [collection],
        "strategy": "hybrid" if variant.reranker else variant.method,
        "limit": matrix.depth,
        "lexical_depth": matrix.depth,
        "semantic_depth": matrix.depth,
        "rrf_k": matrix.rrf_k,
        "embedding_profile": variant.embedding,
        "reranker_profile": variant.reranker,
        "generation_profile": matrix.generator,
        "rerank_depth": matrix.depth,
        "max_passages": matrix.max_passages,
        "max_context_chars": matrix.max_context_chars,
        "max_output_tokens": matrix.max_output_tokens,
        "temperature": 0.0,
    }
    return req


def _failure_trace(
    response: _Response, models: Json, matrix: Matrix, variant: Variant
) -> Json | None:
    trace = response.body.get("trace")
    if not isinstance(trace, dict):
        return None
    stage = trace.get("stage")
    require(stage in {"generation", "reranking"}, "Unknown stage in failure trace.")
    model = trace.get("model")
    if model is not None:
        expected = (
            models["generators"][matrix.generator]
            if stage == "generation"
            else models["rerankers"].get(variant.reranker)
        )
        require(model == expected, "The model in a failure trace differs from its profile.")
    timings = trace.get("latency_ms", {})
    require(
        isinstance(timings, dict)
        and set(timings) <= {"retrieval", "reranking", "generation", "total"}
        and all(type(v) in (float, int) and 0 <= v < float("inf") for v in timings.values()),
        "Invalid failure timings.",
    )
    usage = trace.get("usage", {})
    keys = {"input_tokens", "output_tokens", "cached_input_tokens"}
    require(
        isinstance(usage, dict)
        and set(usage) == keys
        and all(v is None or type(v) is int and v >= 0 for v in usage.values()),
        "Invalid token counts on an inference failure.",
    )
    space = trace.get("embedding_space")
    tokens = trace.get("embedding_tokens")
    require(
        space == models["embeddings"].get(variant.embedding)
        and (tokens is None or (type(tokens) is int and tokens >= 0 and space is not None)),
        "Invalid embedding identity or input tokens in the failure trace.",
    )
    return {
        "stage": stage,
        "model": model,
        "latency_ms": timings,
        "usage": usage,
        "embedding_space": space,
        "embedding_tokens": tokens,
    }


def _observation(
    session: _Session,
    base: str,
    corpus: Corpus,
    matrix: Matrix,
    variant: Variant,
    qid: str,
    collection: str,
    docs: Json,
    models: Json,
) -> Json:
    request = _request(matrix, variant, corpus.queries[qid].text, collection)
    answer = session.call("POST", base + "/answers", payload=request)
    row: Json = {
        "variant": variant.name,
        "query_id": qid,
        "http_status": answer.status,
        "wall_ms": answer.wall_ms,
        "response": None,
        "error_code": answer.error,
        "failure_trace": None,
        "retrieval_probe": None,
        "probe_error_code": None,
        "probe_wall_ms": None,
    }

    def validate(body: Json, kind: str) -> Json:
        try:
            return checked_result(
                body,
                kind,
                publications=docs,
                workspace=session.workspace,
                collection=collection,
                request=request,
                variant=variant,
                matrix=matrix,
                models=models,
            )
        except (ValidationError, KeyError, IndexError, TypeError):
            raise EvaluationIntegrityError(
                "Malformed ranking or answer evidence in successful response."
            ) from None

    if answer.error is None:
        row["response"] = validate(answer.body, "answers")
    else:
        row["failure_trace"] = _failure_trace(answer, models, matrix, variant)
        kind = "rerank" if variant.reranker else "search"
        keep = {
            "collections",
            "query",
            "strategy",
            "limit",
            "lexical_depth",
            "semantic_depth",
            "rrf_k",
            "embedding_profile",
        }
        if variant.reranker:
            keep.update({"reranker_profile", "rerank_depth"})
        probe = session.call("POST", base + "/" + kind, payload={k: request[k] for k in keep})
        row.update(probe_error_code=probe.error, probe_wall_ms=probe.wall_ms)
        if probe.error is None:
            ranked = validate(probe.body, kind)
            row["retrieval_probe"] = {
                "retrieval": ranked.get("retrieval", ranked),
                "reranked": ranked.get("reranked"),
                "wall_ms": probe.wall_ms,
            }
    return row


def run_matrix(
    corpus: Corpus,
    matrix: Matrix,
    split: Split,
    *,
    workspace_id: str,
    dsn: str,
    token: str,
    client: ApiClient,
    environment: Json,
    expected_models: Json | None = None,
    progress: Callable[[str], None] | None = None,
) -> Json:
    """Use a dedicated workspace. Reuse verified immutable revisions on an exact replay."""
    from atlas_knowledge.infrastructure.storage.connection import transaction

    require(
        matrix.dataset_digest == corpus.digest and split in ("development", "held_out"),
        "Dataset/matrix digest or split is invalid.",
    )
    require(
        workspace_id.startswith("eval-") and re.fullmatch(ID_PATTERN, workspace_id) is not None,
        "Select a dedicated eval- workspace.",
    )
    sources = {key: doc for key, doc in corpus.documents.items() if doc.split == split}
    qids = sorted(key for key, q in corpus.queries.items() if q.split == split)
    require(
        bool(sources and qids) and all(re.fullmatch(ID_PATTERN, k) for k in sources),
        "The selected split has invalid or absent sources/questions.",
    )
    require(
        all(set(corpus.queries[k].judgments) == set(sources) for k in qids),
        "Queries must judge exactly the selected eligible corpus.",
    )
    plan = collection_plan(corpus, matrix, split)
    collection_ids = sorted(plan.values())
    planned = {(cid, k) for cid in collection_ids for k in sources}
    hashes = {k: hashlib.sha256(d.text.encode()).hexdigest() for k, d in sources.items()}
    started = datetime.now(UTC).isoformat()
    session = _Session(client, token, workspace_id, collection_ids, set(sources))
    session.authorize()
    for variant in matrix.variants:
        selection: ModelSelection = (("generation", matrix.generator),)
        if variant.embedding:
            selection += (("embedding", variant.embedding),)
        if variant.reranker:
            selection += (("reranking", variant.reranker),)
        session.authorize([plan[variant.chunking]], selection)
    models = configured_models(matrix) if expected_models is None else expected_models
    base = f"/api/v1/workspaces/{workspace_id}"
    with transaction(dsn) as conn:
        initial = _inventory(conn, workspace_id)
        require(
            initial.keys() <= planned
            and all(
                v["revision"] == 1 and v["digest"] == hashes[key] for (_, key), v in initial.items()
            ),
            "The workspace already contains off-corpus or changed publications.",
        )
        database = conn.execute(
            """SELECT current_setting('server_version'),extversion
               FROM pg_extension WHERE extname='vector'"""
        ).fetchone()
        require(database is not None, "PostgreSQL pgvector is required.")
        assert database is not None
    publications: Json = {}
    indexing: list[Json] = []
    for alias, cid in plan.items():
        chunk = matrix.chunkers[alias]
        docs = {}
        for key, doc in sorted(sources.items()):
            uri = f"{base}/collections/{cid}/documents/{key}"
            query = urlencode({"expected_revision": 0, **chunk.model_dump()})
            # Even an existing publication must have identical bytes and the requested profile.
            # The M1 conditional PUT accepts exact replays and rejects a conflicting revision.
            posted = session.call("PUT", uri + "?" + query, data=doc.text.encode())
            require(posted.error is None, "Could not establish the identical evaluation corpus.")
            got = session.call("GET", uri + "/revisions/1")
            require(got.error is None, "Could not read the frozen publication.")
            docs[key] = _check_document(got.body, workspace_id, cid, key, doc.text, chunk)
            indexing.append(
                {
                    "stage": "ingestion",
                    "collection_id": cid,
                    "source_key": key,
                    "chunking": alias,
                    "wall_ms": posted.wall_ms,
                    "http_status": posted.status,
                    "error_code": None,
                    "reused": (cid, key) in initial,
                    "usage": None,
                    "estimated_cost": None,
                }
            )
        publications[cid] = docs
    with transaction(dsn) as conn:
        frozen = _inventory(conn, workspace_id)
    require(frozen.keys() == planned, "Published source inventory differs from the corpus.")
    for (cid, key), identity in frozen.items():
        doc = publications[cid][key]
        require(
            all(doc[k] == identity[k] for k in ("document_id", "version_id", "revision", "digest"))
            and doc["profile"]["fingerprint"] == identity["profile_fingerprint"],
            "Active publication differs from the validated revision.",
        )
        doc["representation_id"] = identity["representation_id"]
    spaces = sorted({(v.chunking, v.embedding) for v in matrix.variants if v.embedding is not None})
    for alias, embedding in spaces:
        cid = plan[alias]
        for key, doc in sorted(publications[cid].items()):
            call = session.call(
                "POST",
                f"{base}/collections/{cid}/documents/{key}/embeddings",
                payload={"expected_revision": doc["revision"], "embedding_profile": embedding},
            )
            build = None
            if call.error is None:
                build = BuildResponse.model_validate(call.body).model_dump(mode="json")
                require(
                    build["embedding_space"] == models["embeddings"][embedding]
                    and all(
                        build[k] == doc[k]
                        for k in (
                            "workspace_id",
                            "collection_id",
                            "source_key",
                            "revision",
                            "representation_id",
                        )
                    )
                    and build["chunk_count"] == len(doc["chunks"])
                    and build["embedding_profile"] == embedding,
                    "Derived embedding index differs from its frozen representation or space.",
                )
                require(
                    build["inferred_chunks"] is not None
                    and build["inferred_chunks"] <= build["chunk_count"]
                    and (
                        build["inferred_chunks"] > 0
                        or build["reused"]
                        and build["embedding_tokens"] == 0
                    ),
                    "Embedding build inference counts do not match its stored result.",
                )
            tokens = build["embedding_tokens"] if build else None
            indexing.append(
                {
                    "stage": "embedding",
                    "collection_id": cid,
                    "source_key": key,
                    "chunking": alias,
                    "embedding_profile": embedding,
                    "wall_ms": call.wall_ms,
                    "http_status": call.status,
                    "error_code": call.error,
                    "response": build,
                    "reused": build["reused"] if build else None,
                    "embedding_tokens": tokens,
                    "usage": {"input_tokens": tokens} if tokens is not None else None,
                    "estimated_cost": None,
                }
            )
    observations = []
    # Hold row-level shared locks on only these M1 source handles until all query responses are
    # checked. Exact source grants exclude new handles even if another writer inserts one.
    with transaction(dsn) as conn:
        require(
            _inventory(conn, workspace_id, lock=True) == frozen,
            "The corpus changed during index construction.",
        )
        for variant in matrix.variants:
            cid = plan[variant.chunking]
            for qid in qids:
                observation = _observation(
                    session, base, corpus, matrix, variant, qid, cid, publications[cid], models
                )
                observations.append(observation)
                if progress:
                    progress(
                        f"{variant.name}/{qid} {observation['http_status']} "
                        f"({observation['wall_ms']:.0f} ms)"
                    )
        session.authorize()
        require(
            _inventory(conn, workspace_id) == frozen, "The workspace changed during evaluation."
        )
    matrix_digest = digest(matrix.model_dump())
    profiles = {
        alias: sorted({v["profile"]["fingerprint"] for v in publications[cid].values()})
        for alias, cid in plan.items()
    }
    require(
        all(len(values) == 1 for values in profiles.values()),
        "Parser or chunker identity changed within a variant.",
    )
    effective = {
        "matrix_digest": matrix_digest,
        "models": models,
        "index_profiles": profiles,
        "prompt_revision": PROMPT_REVISION,
        "split": split,
    }
    return {
        "schema_version": 1,
        "run_id": str(uuid4()),
        "workspace_id": workspace_id,
        "collections": collection_ids,
        "dataset_id": corpus.dataset_id,
        "dataset_revision": corpus.revision,
        "dataset_digest": corpus.digest,
        "dataset_license": corpus.license,
        "judgment_provenance": corpus.provenance,
        "matrix_digest": matrix_digest,
        "config_digest": digest(effective),
        "effective_configuration": effective,
        "matrix": matrix.model_dump(),
        "models": models,
        "split": split,
        "started_at": started,
        "finished_at": datetime.now(UTC).isoformat(),
        "status": "completed_with_errors"
        if any(r["error_code"] for r in [*observations, *indexing])
        else "complete",
        "environment": {
            **environment,
            "python": platform.python_version(),
            "machine": platform.machine(),
            "postgresql": database[0],
            "pgvector": database[1],
            "atlas_knowledge": version("atlas-knowledge"),
        },
        "execution": {
            "concurrency": 1,
            "repetitions": 1,
            "warmup_queries": 0,
            "query_order": qids,
            "variant_order": [v.name for v in matrix.variants],
            "cache_policy": "No forced cache flush",
        },
        "publications": publications,
        "indexing": indexing,
        "observations": observations,
    }
