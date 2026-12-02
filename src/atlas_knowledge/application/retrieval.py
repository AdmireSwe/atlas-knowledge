"""Stable ports for query embeddings and a consistent view of active candidates."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Literal, Protocol

from atlas_knowledge.domain.fusion import rank_candidates
from atlas_knowledge.domain.retrieval import (
    AuthorizedScope,
    Candidate,
    EmbeddingBatch,
    EmbeddingSpace,
    RankedHit,
    SearchSettings,
    Vector,
)


class EmbeddingProvider(Protocol):
    @property
    def space(self) -> EmbeddingSpace: ...

    def embed(
        self, texts: Sequence[str], *, purpose: Literal["query", "document"]
    ) -> EmbeddingBatch: ...


@dataclass(frozen=True, slots=True)
class CandidateReader:
    """Candidate functions bound to the same storage snapshot."""

    lexical: Callable[[AuthorizedScope, dict[str, str], str, int], tuple[Candidate, ...]]
    semantic: Callable[
        [AuthorizedScope, dict[str, str], EmbeddingSpace, Vector, int], tuple[Candidate, ...]
    ]


class IncompleteIndex(Exception):
    """Eligible active chunks have no complete index for the requested embedding space."""


class EmbeddingUnavailable(Exception):
    """A configured provider is unavailable or emitted an incompatible response."""


class EmbeddingTimeout(EmbeddingUnavailable):
    """Embedding inference exceeded its time budget."""


@dataclass(frozen=True, slots=True)
class SearchResult:
    scope: AuthorizedScope
    settings: SearchSettings
    metadata: dict[str, str]
    space: EmbeddingSpace | None
    lexical: tuple[Candidate, ...]
    semantic: tuple[Candidate, ...]
    hits: tuple[RankedHit, ...]
    embedding_tokens: int | None = None


def rank_snapshot(
    reader: CandidateReader,
    scope: AuthorizedScope,
    metadata: dict[str, str],
    query: str,
    settings: SearchSettings,
    space: EmbeddingSpace | None,
    vector: Vector | None,
    embedding_tokens: int | None = None,
) -> SearchResult:
    words: tuple[Candidate, ...] = ()
    vectors: tuple[Candidate, ...] = ()
    if settings.strategy in {"lexical", "hybrid"}:
        words = reader.lexical(scope, metadata, query, settings.lexical_depth)
    if settings.strategy in {"semantic", "hybrid"}:
        if space is None or vector is None:
            raise EmbeddingUnavailable("A query vector and matching space are required.")
        vectors = reader.semantic(scope, metadata, space, vector, settings.semantic_depth)
    return SearchResult(
        scope,
        settings,
        dict(metadata),
        space,
        words,
        vectors,
        rank_candidates(settings, words, vectors),
        embedding_tokens,
    )
