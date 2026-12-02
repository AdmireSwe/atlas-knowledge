"""Rescore only the authorized retrieval prefix, retaining its original provenance and rank."""

import math

from atlas_knowledge.application.answering import (
    CrossEncoder,
    InvalidModelOutput,
    ModelIdentity,
    RerankedHit,
)
from atlas_knowledge.domain.retrieval import RankedHit

MAX_PAIRS = 32
MAX_QUERY_CHARS = 4096
MAX_PASSAGE_CHARS = 8192


def rerank(
    encoder: CrossEncoder, query: str, hits: tuple[RankedHit, ...], depth: int
) -> tuple[RerankedHit, ...]:
    if type(depth) is not int or not 1 <= depth <= MAX_PAIRS:
        raise ValueError(f"Reranking depth must be between 1 and {MAX_PAIRS}.")
    if not isinstance(query, str) or not query.strip() or len(query) > MAX_QUERY_CHARS:
        raise ValueError("Reranking requires a bounded nonempty query.")
    shortlisted = hits[:depth]
    if not shortlisted:
        return ()
    passages = tuple(hit.candidate.text for hit in shortlisted)
    if any(not text or len(text) > MAX_PASSAGE_CHARS for text in passages):
        raise ValueError("Reranking requires bounded nonempty passages.")
    identity = encoder.identity
    if not isinstance(identity, ModelIdentity) or not all(
        isinstance(value, str) and value.strip() and len(value) <= 256
        for value in (identity.provider, identity.model, identity.revision)
    ):
        raise InvalidModelOutput("Reranker requires a stable model identity.")
    scores = encoder.score(query, passages)
    if (
        encoder.identity != identity
        or not isinstance(scores, tuple)
        or len(scores) != len(passages)
    ):
        raise InvalidModelOutput("Reranker returned incompatible scores or model identity.")
    try:
        if any(type(value) not in (int, float) or not math.isfinite(value) for value in scores):
            raise InvalidModelOutput("Reranker must return one finite numeric score per passage.")
    except OverflowError as error:
        raise InvalidModelOutput("Reranker score is outside the numeric range.") from error
    # Sorting is stable. Equal logits retain the deterministic incoming retrieval order.
    order = sorted(range(len(scores)), key=scores.__getitem__, reverse=True)
    return tuple(
        RerankedHit(shortlisted[index], index + 1, rank, float(scores[index]))
        for rank, index in enumerate(order, start=1)
    )
