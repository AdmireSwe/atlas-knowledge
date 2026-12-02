"""Versioned contracts shared by corpus preparation, execution and reporting."""

import hashlib
import json
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

Alias = Annotated[str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.~-]{0,62}$")]
Split = Literal["development", "held_out"]
Method = Literal["lexical", "semantic", "hybrid", "hybrid_rerank"]


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class Document(Record):
    title: str
    family: str
    split: Split
    text: str


class Question(Record):
    text: str
    family: str
    split: Split
    kind: str
    judgments: dict[str, int]
    evidence: dict[str, str]


class Corpus(Record):
    dataset_id: str
    revision: int
    license: str
    provenance: str
    digest: str
    documents: dict[str, Document]
    queries: dict[str, Question]


class Chunking(Record):
    strategy: Literal["fixed", "word"]
    size: int = Field(ge=1, le=8192)
    overlap: int = Field(ge=0)

    @model_validator(mode="after")
    def check_overlap(self) -> Self:
        if self.overlap >= self.size:
            raise ValueError("Chunk overlap must be smaller than its size.")
        return self


class Variant(Record):
    name: Alias
    method: Method
    chunking: Alias
    embedding: Alias | None = None
    reranker: Alias | None = None

    @model_validator(mode="after")
    def check_models(self) -> Self:
        if (self.method != "lexical") != (self.embedding is not None):
            raise ValueError("Select an embedding profile for semantic and hybrid methods only.")
        if (self.method == "hybrid_rerank") != (self.reranker is not None):
            raise ValueError("Select a reranker for the reranked hybrid method only.")
        return self


class Matrix(Record):
    schema_version: Literal[1]
    dataset_digest: str
    k: int = Field(ge=1, le=32)
    depth: int = Field(ge=1, le=32)
    rrf_k: int = Field(ge=1, le=10000)
    max_passages: int = Field(ge=1, le=16)
    max_context_chars: int = Field(ge=1, le=32768)
    max_output_tokens: int = Field(ge=1, le=2048)
    generator: Alias
    chunkers: dict[Alias, Chunking] = Field(min_length=1, max_length=16)
    variants: list[Variant] = Field(min_length=1, max_length=64)

    @model_validator(mode="after")
    def check_comparisons(self) -> Self:
        if self.k > self.depth:
            raise ValueError("The scoring cutoff must fit the retrieval depth.")
        if len({v.name for v in self.variants}) != len(self.variants):
            raise ValueError("Variant names must be distinct.")
        if set(self.chunkers) != {v.chunking for v in self.variants}:
            raise ValueError("Every declared chunking profile must participate in the matrix.")
        return self


def digest(value: object) -> str:
    data = json.dumps(
        value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    )
    return hashlib.sha256(data.encode("utf-8")).hexdigest()
