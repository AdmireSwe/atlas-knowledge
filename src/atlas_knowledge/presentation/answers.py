"""Authenticated reranking and grounded answer endpoints."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from functools import partial
from threading import BoundedSemaphore
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field

from atlas_knowledge.answers import Execution, execute
from atlas_knowledge.application.answering import CrossEncoder, GenerationSettings, Generator
from atlas_knowledge.application.retrieval import SearchResult
from atlas_knowledge.domain.retrieval import AuthorizedScope, Candidate
from atlas_knowledge.infrastructure.generation import get_generator as resolve_generator
from atlas_knowledge.infrastructure.reranking import get_reranker as resolve_reranker
from atlas_knowledge.presentation.access import (
    Authorization,
    Identifier,
    ModelSelection,
    PathId,
    authorize_collections,
)
from atlas_knowledge.presentation.search import (
    PRE_INFERENCE_REJECTION_HEADER,
    ChunkLocator,
    ProviderResolver,
    RetrievalRoute,
    SearchRequest,
    SearchResponse,
    chunk_locator,
    encode_search,
    get_provider,
    retrieve,
)


class RerankRequest(SearchRequest):
    reranker_profile: Identifier
    rerank_depth: int = Field(default=10, ge=1, le=32)

    def model_selection(self) -> ModelSelection:
        return (*super().model_selection(), ("reranking", self.reranker_profile))


class AnswerRequest(SearchRequest):
    generation_profile: Identifier
    reranker_profile: Identifier | None = None
    rerank_depth: int = Field(default=10, ge=1, le=32)
    max_passages: int = Field(default=5, ge=1, le=16)
    max_context_chars: int = Field(default=12000, ge=1, le=32768)
    max_output_tokens: int = Field(default=384, ge=1, le=2048)
    temperature: float = Field(default=0.0, ge=0.0, le=2.0, allow_inf_nan=False)

    def model_selection(self) -> ModelSelection:
        models = super().model_selection()
        if self.reranker_profile:
            models += (("reranking", self.reranker_profile),)
        return (*models, ("generation", self.generation_profile))


class SourceSpan(ChunkLocator):
    section_ordinal: int
    page: int | None
    start: int
    end: int


def source_span(candidate: Candidate, start: int, end: int) -> SourceSpan:
    return SourceSpan(
        **chunk_locator(candidate).model_dump(),
        section_ordinal=candidate.section_ordinal,
        page=candidate.page,
        start=start,
        end=end,
    )


class RerankedSource(SourceSpan):
    rank: int
    score: float
    retrieval_rank: int
    retrieval_score: float


class EvidenceReference(SourceSpan):
    evidence_id: str


class CitationResponse(EvidenceReference):
    quote: str


class ClaimResponse(BaseModel):
    text: str
    citations: list[CitationResponse]
    support_judgement: Literal["not_assessed"] = "not_assessed"


class ModelResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    provider: str
    model: str
    revision: str


class UsageResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    input_tokens: int | None
    output_tokens: int | None
    cached_input_tokens: int | None


class RerankConfiguration(BaseModel):
    reranker_profile: str | None
    reranker: ModelResponse | None
    max_pair_tokens: int | None
    rerank_depth: int
    reranked_count: int


class AnswerConfiguration(RerankConfiguration):
    generation_profile: str
    generator: ModelResponse | None
    max_passages: int
    max_context_chars: int
    max_output_tokens: int
    temperature: float
    evidence_passages: int
    evidence_documents: int
    evidence_chars: int
    prompt_revision: str | None


class RerankResponse(BaseModel):
    configuration: RerankConfiguration
    retrieval: SearchResponse
    reranked: list[RerankedSource]
    latency_ms: dict[str, float]


class AnswerResponse(RerankResponse):
    configuration: AnswerConfiguration
    status: Literal["answered", "insufficient_evidence"]
    claims: list[ClaimResponse]
    evidence: list[EvidenceReference]
    usage: UsageResponse


type GeneratorResolver = Callable[[str], Generator]
type RerankerResolver = Callable[[str], CrossEncoder]


def get_generator() -> GeneratorResolver:
    return resolve_generator


def get_reranker() -> RerankerResolver:
    return resolve_reranker


inference_slots = BoundedSemaphore(2)


@contextmanager
def inference_context(
    workspace_id: str,
    request: SearchRequest,
    authorization: Authorization,
    provider_for: ProviderResolver,
) -> Iterator[tuple[Callable[[], SearchResult], Callable[[], AuthorizedScope]]]:
    refresh = partial(
        authorize_collections,
        workspace_id,
        request.collections,
        authorization,
        models=request.model_selection(),
    )
    scope = refresh()
    if not inference_slots.acquire(blocking=False):
        raise HTTPException(
            429,
            "Inference capacity is in use.",
            headers={"Retry-After": "1", PRE_INFERENCE_REJECTION_HEADER: "1"},
        )
    try:
        yield partial(retrieve, request, scope, refresh, provider_for), refresh
    finally:
        inference_slots.release()


def ranking_response(result: Execution, request: RerankRequest | AnswerRequest) -> RerankResponse:
    reranked = []
    for item in result.reranked:
        c = item.hit.candidate
        reranked.append(
            RerankedSource(
                **source_span(c, c.start, c.end).model_dump(),
                rank=item.rank,
                score=item.score,
                retrieval_rank=item.retrieval_rank,
                retrieval_score=item.hit.score,
            )
        )
    return RerankResponse(
        configuration=RerankConfiguration(
            reranker_profile=request.reranker_profile,
            reranker=ModelResponse.model_validate(result.reranker) if result.reranker else None,
            max_pair_tokens=result.max_pair_tokens,
            rerank_depth=request.rerank_depth,
            reranked_count=len(reranked),
        ),
        retrieval=encode_search(result.retrieval, request.query, request.embedding_profile),
        reranked=reranked,
        latency_ms=result.latency_ms,
    )


router = APIRouter(
    prefix="/api/v1/workspaces/{workspace_id}",
    tags=["grounded inference"],
    route_class=RetrievalRoute,
    responses={
        401: {"description": "A valid bearer credential is required"},
        403: {"description": "Access to the requested sources is denied or changed"},
        409: {"description": "The selected embedding index is incomplete"},
        413: {"description": "The request exceeds the byte limit"},
        429: {"description": "Inference capacity is in use"},
        502: {"description": "The model returned an invalid response"},
        503: {"description": "A configured model provider or storage is unavailable"},
        504: {"description": "Inference timed out"},
    },
)


@router.post("/rerank")
def rerank_documents(
    workspace_id: PathId,
    request: RerankRequest,
    authorization: Authorization,
    provider_for: Annotated[ProviderResolver, Depends(get_provider)],
    reranker_for: Annotated[RerankerResolver, Depends(get_reranker)],
    response: Response,
) -> RerankResponse:
    """Rescore an authorized retrieval prefix and preserve the original scores and ranks."""
    with inference_context(workspace_id, request, authorization, provider_for) as (lookup, refresh):
        result = execute(
            request.query,
            lookup,
            refresh,
            encoder=reranker_for(request.reranker_profile),
            generator=None,
            rerank_depth=request.rerank_depth,
        )
    response.headers["Cache-Control"] = "no-store"
    return ranking_response(result, request)


@router.post("/answers")
def answer_question(
    workspace_id: PathId,
    request: AnswerRequest,
    authorization: Authorization,
    provider_for: Annotated[ProviderResolver, Depends(get_provider)],
    generator_for: Annotated[GeneratorResolver, Depends(get_generator)],
    reranker_for: Annotated[RerankerResolver, Depends(get_reranker)],
    response: Response,
) -> AnswerResponse:
    """Answer from a bounded set of passages and return claim-level source references."""
    with inference_context(workspace_id, request, authorization, provider_for) as (lookup, refresh):
        encoder = reranker_for(request.reranker_profile) if request.reranker_profile else None
        result = execute(
            request.query,
            lookup,
            refresh,
            encoder=encoder,
            generator=generator_for(request.generation_profile),
            rerank_depth=request.rerank_depth,
            max_passages=request.max_passages,
            max_context_chars=request.max_context_chars,
            settings=GenerationSettings(request.max_output_tokens, request.temperature),
        )
    if result.answer is None:
        raise RuntimeError("The answering pipeline did not return an outcome.")
    ranking = ranking_response(result, request)
    config = AnswerConfiguration(
        **ranking.configuration.model_dump(),
        generation_profile=request.generation_profile,
        generator=ModelResponse.model_validate(result.generator) if result.generator else None,
        max_passages=request.max_passages,
        max_context_chars=request.max_context_chars,
        max_output_tokens=request.max_output_tokens,
        temperature=request.temperature,
        evidence_passages=len(result.evidence),
        evidence_documents=len({e.candidate.document_id for e in result.evidence}),
        evidence_chars=sum(len(e.text) for e in result.evidence),
        prompt_revision=result.prompt_revision,
    )
    evidence = [
        EvidenceReference(
            **source_span(
                e.candidate, e.candidate.start, e.candidate.start + len(e.text)
            ).model_dump(),
            evidence_id=e.evidence_id,
        )
        for e in result.evidence
    ]
    claims = [
        ClaimResponse(
            text=claim.text,
            citations=[
                CitationResponse(
                    **source_span(c.candidate, c.start, c.end).model_dump(),
                    evidence_id=c.evidence_id,
                    quote=c.quote,
                )
                for c in claim.citations
            ],
        )
        for claim in result.answer.claims
    ]
    response.headers["Cache-Control"] = "no-store"
    return AnswerResponse(
        configuration=config,
        retrieval=ranking.retrieval,
        reranked=ranking.reranked,
        latency_ms=ranking.latency_ms,
        status=result.answer.status,
        claims=claims,
        evidence=evidence,
        usage=UsageResponse.model_validate(result.usage),
    )
