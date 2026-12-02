"""Wire adapters for OpenAI-compatible and Ollama embedding services."""

import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Literal, cast

from atlas_knowledge.application.embeddings import input_token_count
from atlas_knowledge.application.retrieval import EmbeddingTimeout, EmbeddingUnavailable
from atlas_knowledge.domain.retrieval import EmbeddingBatch, EmbeddingSpace, Vector
from atlas_knowledge.infrastructure.provider_http import (
    WireFailure,
    WireTimeout,
    check_ollama_digest,
    request_json,
)

MAX_RESPONSE_BYTES = 32 * 1024 * 1024
REQUEST_TIMEOUT = 30.0


@dataclass(frozen=True)
class RemoteEmbeddings:
    space: EmbeddingSpace
    kind: Literal["openai-compatible", "ollama"]
    base_url: str
    api_key_env: str | None
    before_send: Callable[[], None] | None = None
    check_profile: Callable[[], None] | None = None

    def _request(
        self, route: str, body: dict[str, object] | None = None, *, deadline: float
    ) -> dict[str, object]:
        try:
            return request_json(
                self.base_url,
                route,
                body,
                api_key_env=self.api_key_env,
                deadline=deadline,
                before_send=self.before_send,
                check_profile=self.check_profile,
                max_response=MAX_RESPONSE_BYTES,
                max_request=8 * 1024 * 1024,
            )
        except WireTimeout as error:
            raise EmbeddingTimeout("Embedding provider exceeded its deadline.") from error
        except WireFailure as error:
            raise EmbeddingUnavailable(str(error)) from error

    def _check_ollama_digest(self, deadline: float) -> None:
        reply = self._request("/api/tags", deadline=deadline)
        try:
            check_ollama_digest(reply, self.space.model, self.space.revision)
        except WireFailure as error:
            raise EmbeddingUnavailable(str(error)) from error

    def embed(
        self, texts: Sequence[str], *, purpose: Literal["query", "document"]
    ) -> EmbeddingBatch:
        deadline = time.monotonic() + REQUEST_TIMEOUT
        if self.kind == "ollama":
            self._check_ollama_digest(deadline)
            data = self._request(
                "/api/embed",
                {"model": self.space.model, "input": list(texts), "truncate": False},
                deadline=deadline,
            )
            if data.get("model") != self.space.model:
                raise EmbeddingUnavailable("Ollama returned a different model.")
            rows = data.get("embeddings")
            tokens = input_token_count(data.get("prompt_eval_count"))
            self._check_ollama_digest(deadline)
        else:
            # This deployment ID must be pinned by the operator to immutable weights.
            data = self._request(
                "/embeddings",
                {"model": self.space.revision, "input": list(texts), "encoding_format": "float"},
                deadline=deadline,
            )
            if data.get("model") != self.space.revision:
                raise EmbeddingUnavailable("Embedding service returned a different model revision.")
            items = data.get("data")
            if not isinstance(items, list) or len(items) != len(texts):
                raise EmbeddingUnavailable("Embedding service returned an unexpected batch size.")
            by_index: dict[int, object] = {}
            for item in items:
                index = item.get("index") if isinstance(item, dict) else None
                if type(index) is not int or not 0 <= index < len(texts) or index in by_index:
                    raise EmbeddingUnavailable("Embedding service returned invalid input indices.")
                by_index[index] = item.get("embedding")
            rows = [by_index[i] for i in range(len(texts))]
            usage = data.get("usage")
            if usage is not None and not isinstance(usage, dict):
                raise EmbeddingUnavailable("Embedding service returned an invalid usage record.")
            tokens = input_token_count(usage.get("prompt_tokens") if usage is not None else None)
        if not isinstance(rows, list) or len(rows) != len(texts):
            raise EmbeddingUnavailable("Embedding service returned an unexpected batch size.")
        vectors = []
        for row in rows:
            if not isinstance(row, list) or len(row) != self.space.dimensions:
                raise EmbeddingUnavailable("Embedding service returned invalid vector dimensions.")
            # Components are validated and converted to float32 at the shared application boundary.
            vectors.append(cast(Vector, tuple(row)))
        return EmbeddingBatch(self.space, tuple(vectors), tokens)
