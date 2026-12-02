"""Pinned all-MiniLM-L6-v2 inference with masked mean pooling over WordPiece states."""

import hashlib
import threading
from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache
from importlib import import_module
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from time import monotonic
from typing import Any, Literal

from atlas_knowledge.application.embeddings import MAX_BATCH_SIZE
from atlas_knowledge.application.retrieval import EmbeddingUnavailable
from atlas_knowledge.domain.retrieval import EmbeddingBatch, EmbeddingSpace, Vector

MODEL = "sentence-transformers/all-MiniLM-L6-v2"
REVISION = "5641a7880f40ebf4035d05e60c5f9b7a9c272c84"
GRAPH = "model_quint8_avx2.onnx"
GRAPH_SHA256 = "b941bf19f1f1283680f449fa6a7336bb5600bdcd5f84d10ddc5cd72218a0fd21"
TOKENIZER_SHA256 = "be50c3628f2bf5bb5e3a7f17b1f74611b2561a3a27eeab05e5aa30f411572037"
GRAPH_BYTES = 23_046_789
TOKENIZER_BYTES = 466_247
MAX_TOKENS = 256
DIMENSIONS = 384
# Dynamic int8 activation scales depend on all examples in one ONNX forward pass.
# Score one sentence per pass so indexing batches cannot change a document's vector.
_BATCH = 1
_TIMEOUT_SECONDS = 30
_LOCK = threading.Lock()


def _artifact(path: Path, size: int, checksum: str) -> bytes:
    with path.open("rb") as stream:
        raw = stream.read(size + 1)
    if len(raw) != size or hashlib.sha256(raw).hexdigest() != checksum:
        raise EmbeddingUnavailable("MiniLM artifact size or SHA-256 checksum differs from its pin.")
    return raw


@lru_cache(maxsize=1)
def _load(directory: Path) -> tuple[Any, Any]:
    # Hash private snapshots before passing data to either native runtime.
    graph = _artifact(directory / GRAPH, GRAPH_BYTES, GRAPH_SHA256)
    definition = _artifact(directory / "tokenizer.json", TOKENIZER_BYTES, TOKENIZER_SHA256)
    ort = import_module("onnxruntime")
    ort.disable_telemetry_events()
    tokenizer = import_module("tokenizers").Tokenizer.from_str(definition.decode("utf-8"))
    tokenizer.enable_truncation(max_length=MAX_TOKENS)
    tokenizer.enable_padding(direction="right", pad_id=0, pad_token="[PAD]", pad_to_multiple_of=8)
    options = ort.SessionOptions()
    options.intra_op_num_threads = 1
    options.inter_op_num_threads = 1
    options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
    session = ort.InferenceSession(graph, options, providers=["CPUExecutionProvider"])
    if {item.name for item in session.get_inputs()} != {
        "input_ids",
        "attention_mask",
        "token_type_ids",
    } or "last_hidden_state" not in {item.name for item in session.get_outputs()}:
        raise EmbeddingUnavailable("The model graph does not implement the expected token encoder.")
    return tokenizer, session


def _encode(
    tokenizer: Any, session: Any, texts: Sequence[str], deadline: float
) -> tuple[Vector, ...]:
    np = import_module("numpy")
    options = import_module("onnxruntime").RunOptions()
    vectors: list[Vector] = []

    def terminate() -> None:
        options.terminate = True

    timer = threading.Timer(max(0.0, deadline - monotonic()), terminate)
    timer.start()
    try:
        for start in range(0, len(texts), _BATCH):
            rows = tokenizer.encode_batch(list(texts[start : start + _BATCH]))
            mask = np.array([row.attention_mask for row in rows], dtype=np.int64)
            if mask.shape[1] > MAX_TOKENS or monotonic() >= deadline:
                raise EmbeddingUnavailable("MiniLM exceeded the embedding request budget.")
            inputs = {
                "input_ids": np.array([row.ids for row in rows], dtype=np.int64),
                "token_type_ids": np.array([row.type_ids for row in rows], dtype=np.int64),
                "attention_mask": mask,
            }
            hidden = session.run(["last_hidden_state"], inputs, options)[0]
            if hidden.shape != (*mask.shape, DIMENSIONS):
                raise EmbeddingUnavailable("MiniLM returned invalid token embedding dimensions.")
            # Sentence Transformers averages all attended positions, including special tokens.
            # The shared application boundary then L2-normalizes each pooled vector.
            weights = mask.astype(np.float32)
            sums = np.einsum("btd,bt->bd", hidden, weights)
            means = sums / weights.sum(axis=1, keepdims=True)
            if not np.isfinite(means).all():
                raise EmbeddingUnavailable("MiniLM returned nonfinite token embeddings.")
            vectors.extend(tuple(row) for row in means.tolist())
        return tuple(vectors)
    finally:
        timer.cancel()


@dataclass(frozen=True)
class MiniLMEmbeddings:
    space: EmbeddingSpace
    directory: Path

    @classmethod
    def configured(
        cls, model: str, revision: str, dimensions: int, directory: Path
    ) -> "MiniLMEmbeddings":
        if (model, revision, dimensions) != (
            MODEL,
            REVISION,
            DIMENSIONS,
        ) or not directory.is_absolute():
            raise EmbeddingUnavailable("MiniLM model identity, dimensions or directory is invalid.")
        try:
            runtime, tokenizer = version("onnxruntime"), version("tokenizers")
        except PackageNotFoundError as error:
            raise EmbeddingUnavailable(
                "Install the ONNX and tokenizer dependencies in the reranking extra."
            ) from error
        pipeline = f"minilm-quint8-avx2-single-maskmean256-v1/ort@{runtime}/tokenizers@{tokenizer}"
        return cls(EmbeddingSpace(pipeline, model, revision, dimensions), directory)

    def embed(
        self, texts: Sequence[str], *, purpose: Literal["query", "document"]
    ) -> EmbeddingBatch:
        if (
            isinstance(texts, str)
            or not 1 <= len(texts) <= MAX_BATCH_SIZE
            or any(not isinstance(text, str) or not 1 <= len(text) <= 8192 for text in texts)
        ):
            raise EmbeddingUnavailable("MiniLM requires a bounded nonempty batch of text.")
        started = monotonic()
        if not _LOCK.acquire(timeout=_TIMEOUT_SECONDS):
            raise EmbeddingUnavailable("The local MiniLM encoder is busy.")
        try:
            tokenizer, session = _load(self.directory)
            return EmbeddingBatch(
                self.space, _encode(tokenizer, session, texts, started + _TIMEOUT_SECONDS)
            )
        except EmbeddingUnavailable:
            raise
        except Exception as error:
            # Native ONNX status exceptions do not share a narrower Python base class.
            raise EmbeddingUnavailable(
                "The local MiniLM embedding runtime or model is unavailable."
            ) from error
        finally:
            _LOCK.release()
