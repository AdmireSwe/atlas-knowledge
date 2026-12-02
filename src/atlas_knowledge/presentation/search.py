"""Authenticated v1 search and document embedding endpoints."""

import asyncio
import json
import os
from collections.abc import Callable, Coroutine
from dataclasses import replace
from functools import partial
from threading import BoundedSemaphore
from typing import Annotated, Any, Self
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator
from starlette.types import Message

from atlas_knowledge.application.answering import AccessChanged
from atlas_knowledge.application.observation import measured
from atlas_knowledge.application.retrieval import EmbeddingProvider, SearchResult
from atlas_knowledge.domain.documents import Scope
from atlas_knowledge.domain.retrieval import (
    AuthorizedScope,
    Candidate,
    SearchSettings,
    Strategy,
)
from atlas_knowledge.infrastructure.embeddings import get_provider as resolve_provider
from atlas_knowledge.infrastructure.embeddings.remote import RemoteEmbeddings
from atlas_knowledge.infrastructure.retrieval.semantic import build_index
from atlas_knowledge.presentation.access import (
    Authorization,
    Identifier,
    ModelSelection,
    PathId,
    authorize_collections,
    check_document,
)
from atlas_knowledge.search import search


def valid_text(value: str) -> str:
    if "\x00" in value or not value.strip():
        raise ValueError("Text must contain content and be free of null characters.")
    value.encode("utf-8")
    return value


def metadata_text(value: str) -> str:
    if "\x00" in value:
        raise ValueError("Metadata values must be free of null characters.")
    value.encode("utf-8")
    return value


QueryText = Annotated[str, Field(min_length=1, max_length=4096), AfterValidator(valid_text)]
MetadataKey = Annotated[str, Field(min_length=1, max_length=128), AfterValidator(valid_text)]
MetadataValue = Annotated[str, Field(max_length=2048), AfterValidator(metadata_text)]


class SearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    collections: list[Identifier] = Field(min_length=1, max_length=64)
    query: QueryText
    strategy: Strategy = "lexical"
    limit: int = Field(default=10, ge=1, le=100)
    lexical_depth: int = Field(default=50, ge=1, le=500)
    semantic_depth: int = Field(default=50, ge=1, le=500)
    rrf_k: int = Field(default=60, ge=1, le=10000)
    metadata: dict[MetadataKey, MetadataValue] = Field(default_factory=dict, max_length=32)
    embedding_profile: Identifier | None = None

    def model_selection(self) -> ModelSelection:
        if self.strategy != "lexical" and self.embedding_profile is not None:
            return (("embedding", self.embedding_profile),)
        return ()

    @model_validator(mode="after")
    def check_selection(self) -> Self:
        if len(set(self.collections)) != len(self.collections):
            raise ValueError("Select each collection only once.")
        if self.strategy != "lexical" and self.embedding_profile is None:
            raise ValueError("Semantic and hybrid search require an embedding profile.")
        return self


class BuildRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    embedding_profile: Identifier
    expected_revision: int = Field(ge=1, le=2**63 - 1)


class SpaceResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    provider: str
    model: str
    revision: str
    dimensions: int
    fingerprint: str


class BuildResponse(BaseModel):
    workspace_id: str
    collection_id: str
    source_key: str
    revision: int
    representation_id: UUID
    embedding_profile: str
    embedding_space: SpaceResponse
    chunk_count: int
    reused: bool
    embedding_tokens: int | None = Field(default=None, ge=0, strict=True)
    inferred_chunks: int | None = Field(default=None, ge=0, strict=True)


class ChunkLocator(BaseModel):
    workspace_id: str
    collection_id: str
    source_key: str
    document_id: UUID
    version_id: UUID
    revision: int
    representation_id: UUID
    chunk_ordinal: int
    digest: str
    profile_fingerprint: str


def chunk_locator(candidate: Candidate) -> ChunkLocator:
    return ChunkLocator(
        workspace_id=candidate.workspace_id,
        collection_id=candidate.collection_id,
        source_key=candidate.source_key,
        document_id=candidate.document_id,
        version_id=candidate.content_version_id,
        revision=candidate.revision,
        representation_id=candidate.representation_id,
        chunk_ordinal=candidate.chunk_ordinal,
        digest=candidate.digest,
        profile_fingerprint=candidate.profile_fingerprint,
    )


class RankedSource(ChunkLocator):
    rank: int
    score: float

    @classmethod
    def from_candidate(cls, candidate: Candidate, rank: int, score: float) -> Self:
        return cls(**chunk_locator(candidate).model_dump(), rank=rank, score=score)


class SearchHit(RankedSource):
    section_ordinal: int
    start: int
    end: int
    page: int | None
    text: str
    metadata: dict[str, object]
    lexical_rank: int | None
    semantic_rank: int | None


class RankedInputs(BaseModel):
    lexical: list[RankedSource]
    semantic: list[RankedSource]


class SearchConfiguration(BaseModel):
    query: str
    scoring: dict[str, dict[str, str]]
    workspace_id: str
    collections: list[str]
    metadata: dict[str, str]
    strategy: Strategy
    limit: int
    lexical_depth: int
    semantic_depth: int
    rrf_k: int
    embedding_profile: str | None
    embedding_space: SpaceResponse | None


class SearchResponse(BaseModel):
    configuration: SearchConfiguration
    inputs: RankedInputs
    hits: list[SearchHit]
    embedding_tokens: int | None = Field(default=None, ge=0, strict=True)


def scoring_methods(strategy: Strategy) -> dict[str, dict[str, str]]:
    methods = {}
    if strategy in {"lexical", "hybrid"}:
        methods["lexical"] = {
            "configuration": "pg_catalog.simple",
            "query_parser": "plainto_tsquery",
            "ranker": "ts_rank_cd",
        }
    if strategy in {"semantic", "hybrid"}:
        methods["semantic"] = {"measure": "cosine_similarity", "score": "1 - cosine_distance"}
    if strategy == "hybrid":
        methods["fusion"] = {
            "method": "reciprocal_rank_fusion",
            "formula": "sum(1 / (rrf_k + rank))",
        }
    return methods


def encode_search(result: SearchResult, query: str, alias: str | None) -> SearchResponse:
    settings = result.settings
    config = SearchConfiguration(
        query=query,
        scoring=scoring_methods(settings.strategy),
        workspace_id=result.scope.workspace_id,
        collections=[grant.collection_id for grant in result.scope.grants],
        metadata=result.metadata,
        strategy=settings.strategy,
        limit=settings.limit,
        lexical_depth=settings.lexical_depth,
        semantic_depth=settings.semantic_depth,
        rrf_k=settings.rrf_k,
        embedding_profile=alias if result.space is not None else None,
        embedding_space=SpaceResponse.model_validate(result.space) if result.space else None,
    )

    def ranked(candidates: tuple[Candidate, ...]) -> list[RankedSource]:
        return [
            RankedSource.from_candidate(c, rank, c.score) for rank, c in enumerate(candidates, 1)
        ]

    hits = []
    for rank, hit in enumerate(result.hits, 1):
        candidate = hit.candidate
        identity = RankedSource.from_candidate(candidate, rank, hit.score)
        hits.append(
            SearchHit(
                **identity.model_dump(),
                section_ordinal=candidate.section_ordinal,
                start=candidate.start,
                end=candidate.end,
                page=candidate.page,
                text=candidate.text,
                metadata=dict(candidate.metadata),
                lexical_rank=hit.lexical_rank,
                semantic_rank=hit.semantic_rank,
            )
        )
    return SearchResponse(
        configuration=config,
        inputs=RankedInputs(lexical=ranked(result.lexical), semantic=ranked(result.semantic)),
        hits=hits,
        embedding_tokens=result.embedding_tokens,
    )


type ProviderResolver = Callable[[str], EmbeddingProvider]


def get_provider() -> ProviderResolver:
    """Supply the operator's profile resolver; tests can override this FastAPI dependency."""
    return resolve_provider


def database_url() -> str:
    dsn = os.getenv("ATLAS_DATABASE_URL")
    if not dsn:
        raise HTTPException(503, "Document storage is not configured.")
    return dsn


MAX_REQUEST_BYTES = 1024 * 1024
PRE_INFERENCE_REJECTION_HEADER = "X-Atlas-Pre-Inference-Rejection"
build_slots = BoundedSemaphore(2)


class RetrievalRoute(APIRoute):
    """Bound JSON before decoding and report validation locations without submitted values."""

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        downstream = super().get_route_handler()

        async def handle(request: Request) -> Response:
            declared = request.headers.get("content-length")
            if declared is not None:
                try:
                    length = int(declared)
                except ValueError:
                    raise HTTPException(400, "Invalid Content-Length.") from None
                if length < 0:
                    raise HTTPException(400, "Invalid Content-Length.")
                if length > MAX_REQUEST_BYTES:
                    raise HTTPException(
                        413,
                        "Retrieval request exceeds the byte limit.",
                        headers={PRE_INFERENCE_REJECTION_HEADER: "1"},
                    )
            size = 0
            deadline = asyncio.get_running_loop().time() + 30

            async def receive() -> Message:
                nonlocal size
                try:
                    async with asyncio.timeout_at(deadline):
                        message = await request.receive()
                except TimeoutError:
                    raise HTTPException(408, "Retrieval request body timed out.") from None
                size += len(message.get("body", b""))
                if size > MAX_REQUEST_BYTES:
                    raise HTTPException(
                        413,
                        "Retrieval request exceeds the byte limit.",
                        headers={PRE_INFERENCE_REJECTION_HEADER: "1"},
                    )
                return message

            try:
                return await downstream(Request(request.scope, receive))
            except RequestValidationError as exc:
                errors = [
                    {"loc": error["loc"], "type": error["type"], "msg": error["msg"]}
                    for error in exc.errors()
                ]
                # Invalid Unicode can occur in rejected JSON keys. Escape it safely on the wire.
                return Response(
                    json.dumps({"detail": errors}),
                    status_code=422,
                    media_type="application/json",
                    headers={"Cache-Control": "no-store", PRE_INFERENCE_REJECTION_HEADER: "1"},
                )

        return handle


router = APIRouter(
    route_class=RetrievalRoute,
    prefix="/api/v1/workspaces/{workspace_id}",
    tags=["retrieval"],
    responses={
        401: {"description": "A valid bearer credential is required"},
        403: {"description": "Requested scope is outside the credential's grant"},
        413: {"description": "Retrieval request exceeds the byte limit"},
        503: {"description": "Embedding provider or index storage unavailable"},
    },
)


@measured("retrieval")
def retrieve(
    request: SearchRequest,
    scope: AuthorizedScope,
    refresh_scope: Callable[[], AuthorizedScope],
    provider_for: ProviderResolver,
) -> SearchResult:
    """Use the same effective search configuration for retrieval, reranking and answers."""
    settings = SearchSettings(
        request.strategy,
        request.limit,
        request.lexical_depth,
        request.semantic_depth,
        request.rrf_k,
    )
    dsn = database_url()
    provider = None
    if settings.strategy != "lexical" and request.embedding_profile is not None:
        provider = provider_for(request.embedding_profile)

        def before_send() -> None:
            refresh_scope()

        before_send()
        if isinstance(provider, RemoteEmbeddings):
            provider = replace(provider, before_send=before_send)
    return search(dsn, scope, request.metadata, request.query, settings, provider, refresh_scope)


@router.post("/search", responses={409: {"description": "Selected embedding index is incomplete"}})
def run_search(
    workspace_id: PathId,
    request: SearchRequest,
    authorization: Authorization,
    provider_for: Annotated[ProviderResolver, Depends(get_provider)],
    response: Response,
) -> SearchResponse:
    """Rank eligible active chunks and return the evidence used by each selected stage."""

    refresh_scope = partial(
        authorize_collections,
        workspace_id,
        request.collections,
        authorization,
        models=request.model_selection(),
    )
    result = retrieve(request, refresh_scope(), refresh_scope, provider_for)
    if result.scope != refresh_scope():
        raise AccessChanged("The source grants changed during retrieval.")
    response.headers["Cache-Control"] = "no-store"
    return encode_search(result, request.query, request.embedding_profile)


@router.post(
    "/collections/{collection_id}/documents/{source_key}/embeddings",
    responses={
        404: {"description": "No current document"},
        409: {"description": "The active document revision changed"},
        429: {"description": "All embedding build slots are in use"},
    },
)
def index_embeddings(
    workspace_id: PathId,
    collection_id: PathId,
    source_key: PathId,
    request: BuildRequest,
    authorization: Authorization,
    provider_for: Annotated[ProviderResolver, Depends(get_provider)],
    response: Response,
) -> BuildResponse:
    """Index the requested active document revision in one configured embedding space."""

    def check_access() -> None:
        check_document(
            workspace_id,
            collection_id,
            source_key,
            authorization,
            write=True,
            models=(("embedding", request.embedding_profile),),
        )

    check_access()
    dsn = database_url()
    if not build_slots.acquire(blocking=False):
        raise HTTPException(
            429, "Embedding build capacity is in use.", headers={"Retry-After": "1"}
        )
    try:
        provider = provider_for(request.embedding_profile)
        if isinstance(provider, RemoteEmbeddings):
            provider = replace(provider, before_send=check_access)
        result = build_index(
            dsn,
            Scope(workspace_id, collection_id),
            source_key,
            request.expected_revision,
            provider,
            check_access,
        )
    finally:
        build_slots.release()
    check_access()
    response.headers["Cache-Control"] = "no-store"
    return BuildResponse(
        workspace_id=workspace_id,
        collection_id=collection_id,
        source_key=source_key,
        revision=result.revision,
        representation_id=result.representation_id,
        embedding_profile=request.embedding_profile,
        embedding_space=SpaceResponse.model_validate(result.space),
        chunk_count=result.chunk_count,
        reused=result.reused,
        embedding_tokens=result.embedding_tokens,
        inferred_chunks=result.inferred_chunks,
    )
