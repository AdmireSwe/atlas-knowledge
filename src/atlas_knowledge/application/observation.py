"""Request-scoped measurement port. Adapters receive counts and identities only."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from time import perf_counter
from typing import Literal

from atlas_knowledge.application.answering import ModelIdentity, Usage
from atlas_knowledge.domain.retrieval import EmbeddingSpace

type StageName = Literal[
    "ingestion", "retrieval", "query_embedding", "index_embedding", "reranking", "generation"
]


@dataclass(slots=True)
class Stage:
    name: StageName
    model: ModelIdentity | EmbeddingSpace | None
    usage: Usage | None = None
    embedding_tokens: int | None = None


stage_sink: ContextVar[Callable[[Stage, float, Exception | None], None] | None] = ContextVar(
    "stage_sink", default=None
)


@contextmanager
def measured(
    name: StageName, model: ModelIdentity | EmbeddingSpace | None = None
) -> Iterator[Stage]:
    sample = Stage(name, model)
    record = stage_sink.get()
    if record is None:
        yield sample
        return
    start = perf_counter()
    try:
        yield sample
    except Exception as error:
        record(sample, (perf_counter() - start) * 1000, error)
        raise
    else:
        record(sample, (perf_counter() - start) * 1000, None)
