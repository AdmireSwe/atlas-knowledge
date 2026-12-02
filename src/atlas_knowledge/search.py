"""Compose model inference with an authorized PostgreSQL retrieval snapshot."""

from collections.abc import Callable
from functools import partial

import psycopg

from atlas_knowledge.application.embeddings import validated_embedding_batch
from atlas_knowledge.application.indexing import StorageUnavailable
from atlas_knowledge.application.retrieval import (
    CandidateReader,
    EmbeddingProvider,
    EmbeddingUnavailable,
    SearchResult,
    rank_snapshot,
)
from atlas_knowledge.domain.retrieval import AuthorizedScope, SearchSettings
from atlas_knowledge.infrastructure.retrieval.lexical import lexical as lexical
from atlas_knowledge.infrastructure.retrieval.semantic import semantic
from atlas_knowledge.infrastructure.storage.connection import transaction


def search(
    dsn: str,
    scope: AuthorizedScope,
    metadata: dict[str, str],
    query: str,
    settings: SearchSettings,
    provider: EmbeddingProvider | None,
    refresh_scope: Callable[[], AuthorizedScope],
) -> SearchResult:
    """Return candidate evidence and final hits from one database visibility snapshot."""
    space = None
    vector = None
    embedding_tokens = None
    if settings.strategy in {"semantic", "hybrid"}:
        if provider is None:
            raise EmbeddingUnavailable("Select an embedding profile for semantic retrieval.")
        space = provider.space
        batch = validated_embedding_batch(provider, (query,), purpose="query")
        (vector,) = batch.vectors
        embedding_tokens = batch.input_tokens
        if provider.space != space:
            raise EmbeddingUnavailable("Provider identity changed while embedding the query.")
        # Inference can outlive a policy change. Resolve grants again before reading documents.
        scope = refresh_scope()

    try:
        with transaction(dsn, read_snapshot=True) as conn:
            reader = CandidateReader(partial(lexical, conn), partial(semantic, conn))
            return rank_snapshot(
                reader, scope, metadata, query, settings, space, vector, embedding_tokens
            )
    except psycopg.Error as error:
        raise StorageUnavailable("The retrieval index is unavailable.") from error
