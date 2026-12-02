"""Wire adapters for OpenAI-compatible and Ollama embedding services."""

import http.client
import json
import os
import socket
import threading
import time
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal, cast
from urllib.parse import urlsplit

from atlas_knowledge.application.retrieval import EmbeddingUnavailable
from atlas_knowledge.domain.retrieval import EmbeddingBatch, EmbeddingSpace, Vector

MAX_RESPONSE_BYTES = 32 * 1024 * 1024
REQUEST_TIMEOUT = 30.0


@dataclass(frozen=True)
class RemoteEmbeddings:
    space: EmbeddingSpace
    kind: Literal["openai-compatible", "ollama"]
    base_url: str
    api_key_env: str | None

    def _request(
        self, route: str, body: dict[str, object] | None = None, *, deadline: float
    ) -> dict[str, object]:
        url = urlsplit(self.base_url)
        connect = (
            http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection
        )
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise EmbeddingUnavailable("Embedding provider request exceeded its time limit.")
        conn = connect(url.hostname or "", port=url.port, timeout=remaining)
        headers = {"Accept": "application/json", "Content-Type": "application/json"}
        if self.api_key_env:
            credential = os.environ.get(self.api_key_env)
            if not credential:
                raise EmbeddingUnavailable("Embedding provider credential is unavailable.")
            headers["Authorization"] = "Bearer " + credential
        payload = json.dumps(body, ensure_ascii=False).encode() if body is not None else None
        deadline_timer: threading.Timer | None = None
        try:
            conn.connect()
            transport = conn.sock
            if transport is None:
                raise EmbeddingUnavailable("Embedding provider connection failed.")

            # Socket timeouts alone reset when a peer trickles headers or chunk frames.
            # Interrupt the connected transport at the deadline shared by the batch.
            def expire() -> None:
                try:
                    transport.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass  # The response may already have closed this socket.

            deadline_timer = threading.Timer(max(0.0, deadline - time.monotonic()), expire)
            deadline_timer.start()
            conn.request(
                "POST" if body is not None else "GET",
                url.path.rstrip("/") + route,
                body=payload,
                headers=headers,
            )
            response = conn.getresponse()
            if response.status != 200:
                raise EmbeddingUnavailable("Embedding provider returned an unsuccessful status.")
            declared = response.getheader("Content-Length")
            if declared is not None and not 0 <= int(declared) <= MAX_RESPONSE_BYTES:
                raise EmbeddingUnavailable("Embedding provider response exceeds its byte limit.")
            encoded = bytearray()
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise EmbeddingUnavailable(
                        "Embedding provider request exceeded its time limit."
                    )
                part = response.read1(min(65536, MAX_RESPONSE_BYTES + 1 - len(encoded)))
                if not part:
                    break
                encoded.extend(part)
                if len(encoded) > MAX_RESPONSE_BYTES:
                    raise EmbeddingUnavailable(
                        "Embedding provider response exceeds its byte limit."
                    )
            if declared is not None and len(encoded) != int(declared):
                raise EmbeddingUnavailable("Embedding provider response was incomplete.")
            value = json.loads(encoded)
            if not isinstance(value, dict):
                raise EmbeddingUnavailable("Embedding provider did not return a JSON object.")
            return value
        except (
            http.client.HTTPException,
            OSError,
            UnicodeError,
            ValueError,
            RecursionError,
        ) as error:
            raise EmbeddingUnavailable(
                "Embedding provider transport or JSON response failed."
            ) from error
        finally:
            if deadline_timer is not None:
                deadline_timer.cancel()
            conn.close()

    def _check_ollama_digest(self, deadline: float) -> None:
        models = self._request("/api/tags", deadline=deadline).get("models")
        if not isinstance(models, list):
            raise EmbeddingUnavailable("Ollama model inventory is unavailable.")
        matches = [
            item.get("digest")
            for item in models
            if isinstance(item, dict) and item.get("name") == self.space.model
        ]
        if len(matches) != 1 or not isinstance(matches[0], str):
            raise EmbeddingUnavailable("Ollama model is missing or ambiguous.")
        if "sha256:" + matches[0].removeprefix("sha256:") != self.space.revision:
            raise EmbeddingUnavailable("Ollama model digest differs from the configured revision.")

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
        if not isinstance(rows, list) or len(rows) != len(texts):
            raise EmbeddingUnavailable("Embedding service returned an unexpected batch size.")
        vectors = []
        for row in rows:
            if not isinstance(row, list) or len(row) != self.space.dimensions:
                raise EmbeddingUnavailable("Embedding service returned invalid vector dimensions.")
            # Components are validated and converted to float32 at the shared application boundary.
            vectors.append(cast(Vector, tuple(row)))
        return EmbeddingBatch(self.space, tuple(vectors))
