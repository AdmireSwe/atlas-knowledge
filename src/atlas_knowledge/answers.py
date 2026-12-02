"""Compose retrieval, reranking and cited answers within a request's access policy."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from itertools import chain
from time import perf_counter
from typing import Literal

from atlas_knowledge.application.answering import (
    AccessChanged,
    Answer,
    CrossEncoder,
    Evidence,
    FailureTrace,
    GenerationSettings,
    Generator,
    InferenceError,
    InvalidModelOutput,
    ModelIdentity,
    RerankedHit,
    Usage,
    validated_reply,
)
from atlas_knowledge.application.citations import parse_answer
from atlas_knowledge.application.grounding import PROMPT_REVISION, build_evidence, build_prompt
from atlas_knowledge.application.observation import measured
from atlas_knowledge.application.reranking import rerank
from atlas_knowledge.application.retrieval import SearchResult
from atlas_knowledge.domain.retrieval import AuthorizedScope

_DEFAULT_SETTINGS = GenerationSettings()


@dataclass(frozen=True, slots=True)
class Execution:
    retrieval: SearchResult
    reranked: tuple[RerankedHit, ...]
    evidence: tuple[Evidence, ...]
    answer: Answer | None
    usage: Usage
    reranker: ModelIdentity | None
    generator: ModelIdentity | None
    max_pair_tokens: int | None
    latency_ms: dict[str, float]
    prompt_revision: str | None


def _check_sources(result: SearchResult, scope: AuthorizedScope) -> None:
    # Raw retrieval inputs are returned too, including candidates outside the reranker depth.
    if scope.workspace_id != result.scope.workspace_id:
        raise AccessChanged("The credential no longer grants access to the retrieved sources.")
    grants = {grant.collection_id: grant for grant in scope.grants}
    candidates = chain(result.lexical, result.semantic, (hit.candidate for hit in result.hits))
    for candidate in candidates:
        grant = grants.get(candidate.collection_id)
        if (
            candidate.workspace_id != scope.workspace_id
            or grant is None
            or not grant.permits(candidate.source_key)
        ):
            raise AccessChanged("The credential no longer grants access to the retrieved sources.")


def _elapsed_ms(start: float) -> float:
    return (perf_counter() - start) * 1000


def execute(
    query: str,
    retrieve: Callable[[], SearchResult],
    refresh_scope: Callable[[], AuthorizedScope],
    *,
    encoder: CrossEncoder | None,
    generator: Generator | None,
    rerank_depth: int = 10,
    max_passages: int = 5,
    max_context_chars: int = 12000,
    settings: GenerationSettings = _DEFAULT_SETTINGS,
) -> Execution:
    """Retain the retrieved snapshot and check current access at every model boundary."""
    started = perf_counter()
    result = retrieve()
    timings = {"retrieval": _elapsed_ms(started)}
    usage = Usage()

    def check_access() -> None:
        _check_sources(result, refresh_scope())

    @contextmanager
    def measure(
        stage: Literal["reranking", "generation"], model: ModelIdentity | None
    ) -> Iterator[None]:
        check_access()
        start = perf_counter()
        try:
            with measured(stage, model) as sample:
                try:
                    yield
                finally:
                    sample.usage = usage
        except InferenceError as error:
            check_access()
            timings[stage] = _elapsed_ms(start)
            error.trace = FailureTrace(
                stage,
                model,
                {**timings, "total": _elapsed_ms(started)},
                usage,
                result.space,
                result.embedding_tokens,
            )
            raise
        timings[stage] = _elapsed_ms(start)
        check_access()

    check_access()
    reranked: tuple[RerankedHit, ...] = ()
    candidates = tuple(hit.candidate for hit in result.hits)
    reranker_id = encoder.identity if encoder else None
    max_pair_tokens = encoder.max_pair_tokens if encoder else None
    if encoder is not None and candidates:
        with measure("reranking", reranker_id):
            reranked = rerank(encoder, query, result.hits, rerank_depth)
            if encoder.identity != reranker_id or encoder.max_pair_tokens != max_pair_tokens:
                raise InvalidModelOutput("Reranker configuration changed during inference.")
        candidates = tuple(item.hit.candidate for item in reranked)

    answer = None
    evidence: tuple[Evidence, ...] = ()
    generator_id = generator.identity if generator else None
    if generator is not None:
        evidence = build_evidence(candidates, max_passages, max_context_chars)
        answer = Answer("insufficient_evidence", ())
        if evidence:
            with measure("generation", generator_id):
                system, user = build_prompt(query, evidence)
                reply = validated_reply(
                    generator.generate(system, user, settings, before_send=check_access),
                    settings.max_output_tokens,
                )
                if generator.identity != generator_id:
                    raise InvalidModelOutput("Generator identity changed during inference.")
                usage = reply.usage
                answer = parse_answer(reply.content, evidence)

    check_access()
    timings["total"] = _elapsed_ms(started)
    return Execution(
        result,
        reranked,
        evidence,
        answer,
        usage,
        reranker_id,
        generator_id,
        max_pair_tokens,
        timings,
        PROMPT_REVISION if generator is not None else None,
    )
