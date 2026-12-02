"""Model-space identity, visibility and ranked chunk provenance for M2."""

import hashlib
import json
from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from atlas_knowledge.domain.documents import JsonObject

type Strategy = Literal["lexical", "semantic", "hybrid"]
type Vector = tuple[float, ...]


@dataclass(frozen=True, slots=True)
class CollectionGrant:
    collection_id: str
    sources: tuple[str, ...] | None  # None grants all sources in this collection.

    def permits(self, source: str) -> bool:
        return self.sources is None or source in self.sources


@dataclass(frozen=True, slots=True)
class AuthorizedScope:
    workspace_id: str
    grants: tuple[CollectionGrant, ...]


@dataclass(frozen=True, slots=True)
class EmbeddingSpace:
    provider: str
    model: str
    revision: str
    dimensions: int

    def __post_init__(self) -> None:
        if not all(
            isinstance(s, str) and s.strip() and len(s) <= 256 and "\x00" not in s
            for s in (self.provider, self.model, self.revision)
        ):
            raise ValueError("An embedding space requires a bounded provider, model and revision.")
        if type(self.dimensions) is not int or not 1 <= self.dimensions <= 16000:
            raise ValueError("Embedding dimensions must be between 1 and 16000.")

    @property
    def fingerprint(self) -> str:
        data = [self.provider, self.model, self.revision, self.dimensions]
        encoded = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()
        return hashlib.sha256(encoded).hexdigest()


@dataclass(frozen=True, slots=True)
class EmbeddingBatch:
    space: EmbeddingSpace
    vectors: tuple[Vector, ...]
    input_tokens: int | None = None


@dataclass(frozen=True, slots=True)
class Candidate:
    workspace_id: str
    collection_id: str
    source_key: str
    document_id: UUID
    content_version_id: UUID
    revision: int
    representation_id: UUID
    chunk_ordinal: int
    section_ordinal: int
    start: int
    end: int
    page: int | None
    text: str
    metadata: JsonObject
    digest: str
    profile_fingerprint: str
    score: float

    @property
    def key(self) -> tuple[UUID, UUID, int]:
        return self.document_id, self.representation_id, self.chunk_ordinal


@dataclass(frozen=True, slots=True)
class RankedHit:
    candidate: Candidate
    score: float
    lexical_rank: int | None
    semantic_rank: int | None


@dataclass(frozen=True, slots=True)
class SearchSettings:
    strategy: Strategy
    limit: int
    lexical_depth: int
    semantic_depth: int
    rrf_k: int

    def __post_init__(self) -> None:
        if self.strategy not in ("lexical", "semantic", "hybrid"):
            raise ValueError("Unknown search strategy.")
        if any(
            type(n) is not int
            for n in (self.limit, self.lexical_depth, self.semantic_depth, self.rrf_k)
        ):
            raise ValueError(
                "Result limits, candidate depths and the fusion constant must be integers."
            )
        if not 1 <= self.limit <= 100 or not 1 <= self.rrf_k <= 10000:
            raise ValueError("Invalid result limit or fusion constant.")
        for depth in (self.lexical_depth, self.semantic_depth):
            if not 1 <= depth <= 500:
                raise ValueError("Candidate depths must be between 1 and 500.")
