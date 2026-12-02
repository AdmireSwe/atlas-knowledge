"""Validate query and document embeddings at the shared application boundary."""

import math
import struct
from collections.abc import Sequence
from typing import Literal

from atlas_knowledge.application.observation import StageName, measured
from atlas_knowledge.application.retrieval import EmbeddingProvider, EmbeddingUnavailable
from atlas_knowledge.domain.retrieval import EmbeddingBatch, Vector

MAX_BATCH_SIZE = 64
MAX_BATCH_BYTES = 1024 * 1024
_FLOAT32 = struct.Struct("!f")


def normalized_vector(values: object, dimensions: int) -> Vector:
    if not isinstance(values, (tuple, list)) or len(values) != dimensions:
        raise EmbeddingUnavailable("Embedding dimensions do not match the configured space.")
    components: list[float] = []
    for value in values:
        if type(value) not in (int, float):
            raise EmbeddingUnavailable("An embedding contains a nonnumeric component.")
        try:
            number = float(_FLOAT32.unpack(_FLOAT32.pack(value))[0])
        except (OverflowError, struct.error) as error:
            raise EmbeddingUnavailable("An embedding exceeds the float32 range.") from error
        if not math.isfinite(number):
            raise EmbeddingUnavailable("An embedding contains a nonfinite component.")
        components.append(number)
    norm = math.hypot(*components)
    if norm == 0:
        raise EmbeddingUnavailable("An embedding has zero length in float32.")
    # Rounding an already normalized float32 vector a second time can perturb tied scores.
    if abs(norm - 1.0) <= 1e-7:
        return tuple(components)
    # Unit vectors keep cosine evaluation stable across the float32 exponent range.
    return tuple(float(_FLOAT32.unpack(_FLOAT32.pack(value / norm))[0]) for value in components)


def input_token_count(value: object) -> int | None:
    if value is not None and (type(value) is not int or value < 0):
        raise EmbeddingUnavailable("Embedding provider returned an invalid input token count.")
    return value


def validated_embedding_batch(
    provider: EmbeddingProvider, texts: Sequence[str], *, purpose: Literal["query", "document"]
) -> EmbeddingBatch:
    if isinstance(texts, str) or not 1 <= len(texts) <= MAX_BATCH_SIZE:
        raise EmbeddingUnavailable("Embedding batch size exceeds supported bounds.")
    inputs = tuple(texts)
    if purpose not in ("query", "document") or any(
        not isinstance(text, str) or not text for text in inputs
    ):
        raise EmbeddingUnavailable("Embedding inputs require text and a supported purpose.")
    try:
        if sum(len(text.encode("utf-8")) for text in inputs) > MAX_BATCH_BYTES:
            raise EmbeddingUnavailable("Embedding batch exceeds the supported byte limit.")
    except UnicodeEncodeError as error:
        raise EmbeddingUnavailable("Embedding inputs require UTF-8 text.") from error
    space = provider.space
    stage: StageName = "query_embedding" if purpose == "query" else "index_embedding"
    with measured(stage, space) as sample:
        batch = provider.embed(inputs, purpose=purpose)
        if not isinstance(batch, EmbeddingBatch) or batch.space != space or provider.space != space:
            raise EmbeddingUnavailable("Provider returned a different embedding space.")
        if not isinstance(batch.vectors, tuple) or len(batch.vectors) != len(inputs):
            raise EmbeddingUnavailable("Provider returned an unexpected number of embeddings.")
        result = EmbeddingBatch(
            space,
            tuple(normalized_vector(vector, space.dimensions) for vector in batch.vectors),
            input_token_count(batch.input_tokens),
        )
        sample.embedding_tokens = result.input_tokens
        return result


def validated_embed(
    provider: EmbeddingProvider, texts: Sequence[str], *, purpose: Literal["query", "document"]
) -> tuple[Vector, ...]:
    return validated_embedding_batch(provider, texts, purpose=purpose).vectors
