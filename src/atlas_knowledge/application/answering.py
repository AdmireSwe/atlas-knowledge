"""Contracts for model inference over request-scoped, authorized retrieval results."""

import math
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal, Protocol

from atlas_knowledge.domain.retrieval import Candidate, EmbeddingSpace, RankedHit


@dataclass(frozen=True, slots=True)
class ModelIdentity:
    provider: str
    model: str
    revision: str


@dataclass(frozen=True, slots=True)
class GenerationSettings:
    max_output_tokens: int = 384
    temperature: float = 0.0

    def __post_init__(self) -> None:
        if type(self.max_output_tokens) is not int or not 1 <= self.max_output_tokens <= 2048:
            raise ValueError("Output token limit must be between 1 and 2048.")
        if (
            type(self.temperature) not in (int, float)
            or not math.isfinite(self.temperature)
            or not 0 <= self.temperature <= 2
        ):
            raise ValueError("Temperature must be a finite number between 0 and 2.")


@dataclass(frozen=True, slots=True)
class Usage:
    input_tokens: int | None = None
    output_tokens: int | None = None
    cached_input_tokens: int | None = None


@dataclass(frozen=True, slots=True)
class GenerationReply:
    content: str
    usage: Usage


class AccessChanged(Exception):
    """Previously retrieved source data is outside the current access policy."""


@dataclass(frozen=True, slots=True)
class FailureTrace:
    stage: Literal["reranking", "generation"]
    model: ModelIdentity | None
    latency_ms: dict[str, float]
    usage: Usage
    embedding_space: EmbeddingSpace | None = None
    embedding_tokens: int | None = None


class InferenceError(Exception):
    """Inference failed. Messages must be safe to return to the requesting principal."""

    trace: FailureTrace | None = None


class InferenceTimeout(InferenceError):
    pass


class ProviderUnavailable(InferenceError):
    pass


class InvalidModelOutput(InferenceError):
    pass


class CrossEncoder(Protocol):
    @property
    def identity(self) -> ModelIdentity: ...

    @property
    def max_pair_tokens(self) -> int: ...

    def score(self, query: str, passages: tuple[str, ...]) -> tuple[float, ...]: ...


class Generator(Protocol):
    @property
    def identity(self) -> ModelIdentity: ...

    def generate(
        self,
        system: str,
        user: str,
        settings: GenerationSettings,
        *,
        before_send: Callable[[], None],
    ) -> GenerationReply: ...


@dataclass(frozen=True, slots=True)
class RerankedHit:
    hit: RankedHit
    retrieval_rank: int
    rank: int
    score: float


@dataclass(frozen=True, slots=True)
class Evidence:
    """The supplied text is an exact prefix of the immutable retrieved chunk."""

    evidence_id: str
    candidate: Candidate
    text: str


@dataclass(frozen=True, slots=True)
class Citation:
    evidence_id: str
    candidate: Candidate
    quote: str
    start: int
    end: int


@dataclass(frozen=True, slots=True)
class Claim:
    text: str
    citations: tuple[Citation, ...]


@dataclass(frozen=True, slots=True)
class Answer:
    status: Literal["answered", "insufficient_evidence"]
    claims: tuple[Claim, ...]


def _count(raw: object) -> int | None:
    if raw is None:
        return None
    if type(raw) is not int or not 0 <= raw <= 2**53 - 1:
        raise InvalidModelOutput("Provider returned an invalid token count.")
    return raw


def validated_usage(
    input_tokens: object, output_tokens: object, cached: object, max_output_tokens: int
) -> Usage:
    usage = Usage(_count(input_tokens), _count(output_tokens), _count(cached))
    if usage.output_tokens is not None and usage.output_tokens > max_output_tokens:
        raise InvalidModelOutput("Provider exceeded the output token limit.")
    if (
        usage.cached_input_tokens is not None
        and usage.input_tokens is not None
        and usage.cached_input_tokens > usage.input_tokens
    ):
        raise InvalidModelOutput("Provider reported inconsistent cached token usage.")
    return usage


def validated_reply(reply: object, max_output_tokens: int) -> GenerationReply:
    """Check a generator's runtime contract before recording usage or resolving citations."""
    if not isinstance(reply, GenerationReply) or not isinstance(reply.content, str):
        raise InvalidModelOutput("Generator returned an invalid answer record.")
    if not isinstance(reply.usage, Usage):
        raise InvalidModelOutput("Generator returned an invalid token usage record.")
    usage = validated_usage(
        reply.usage.input_tokens,
        reply.usage.output_tokens,
        reply.usage.cached_input_tokens,
        max_output_tokens,
    )
    return GenerationReply(reply.content, usage)
