"""Load only verified tokenizer and static vector data from the published spaCy model wheel."""

import hashlib
import io
import threading
from collections.abc import Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from functools import lru_cache
from importlib import import_module
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal, Protocol
from zipfile import ZipFile

from atlas_knowledge.application.retrieval import EmbeddingUnavailable
from atlas_knowledge.domain.retrieval import EmbeddingBatch, EmbeddingSpace

MODEL = "en_core_web_md"
REVISION = "5e6329fe3fecedb1d1a02c3ea2172ee0fede6cea6e4aefb6a02d832dba78a310"
WHEEL_BYTES = 33_480_380
_PREFIX = "en_core_web_md/en_core_web_md-3.8.0/"
_LOAD_LOCK = threading.Lock()


class _Doc(Protocol):
    @property
    def vector(self) -> Sequence[float]: ...


class _Tokenizer(Protocol):
    def make_doc(self, text: str) -> _Doc: ...
    def memory_zone(self) -> AbstractContextManager[object]: ...


@lru_cache(maxsize=1)
def _load(wheel_path: Path) -> _Tokenizer:
    try:
        # Parse a private snapshot so the bytes cannot change between hashing and loading.
        with wheel_path.open("rb") as stream:
            wheel = stream.read(WHEEL_BYTES + 1)
        if len(wheel) != WHEEL_BYTES:
            raise EmbeddingUnavailable("Local embedding artifact has an unexpected size.")
        if hashlib.sha256(wheel).hexdigest() != REVISION:
            raise EmbeddingUnavailable("Local embedding artifact checksum mismatch.")
        with (
            ZipFile(io.BytesIO(wheel)) as archive,
            TemporaryDirectory(prefix="atlas-vectors-") as raw,
        ):
            vocab = Path(raw)
            for name in ("vectors", "key2row", "vectors.cfg"):
                (vocab / name).write_bytes(archive.read(_PREFIX + "vocab/" + name))
            spacy = import_module("spacy")
            nlp = spacy.blank("en")
            nlp.tokenizer.from_bytes(archive.read(_PREFIX + "tokenizer"), exclude=["vocab"])
            nlp.vocab.vectors.from_disk(vocab, exclude=["strings"])
            if nlp.vocab.vectors.shape[1] != 300:
                raise EmbeddingUnavailable("Local vocabulary dimensions are incompatible.")
            tokenizer: _Tokenizer = nlp
            return tokenizer
    except (OSError, ImportError) as error:
        raise EmbeddingUnavailable(
            "The optional local embedding runtime or artifact is unavailable."
        ) from error


@dataclass(frozen=True)
class LocalEmbeddings:
    space: EmbeddingSpace
    wheel_path: Path

    @classmethod
    def configured(
        cls, model: str, revision: str, dimensions: int, wheel_path: Path
    ) -> "LocalEmbeddings":
        if (model, revision, dimensions) != (MODEL, REVISION, 300) or not wheel_path.is_absolute():
            raise EmbeddingUnavailable(
                "Local embedding model, revision, dimensions or path is invalid."
            )
        try:
            runtime = version("spacy")
        except PackageNotFoundError as error:
            raise EmbeddingUnavailable(
                "Install the local-embeddings extra to use this profile."
            ) from error
        return cls(
            EmbeddingSpace("spacy-static-mean-v1@" + runtime, MODEL, REVISION, 300), wheel_path
        )

    def embed(
        self, texts: Sequence[str], *, purpose: Literal["query", "document"]
    ) -> EmbeddingBatch:
        # A spaCy Vocab can grow when tokenizing unknown strings. Serialize access and use
        # a memory zone so request text and lexemes are released after pooling.
        with _LOAD_LOCK:
            tokenizer = _load(self.wheel_path)
            with tokenizer.memory_zone():
                vectors = tuple(
                    tuple(float(value) for value in tokenizer.make_doc(text).vector)
                    for text in texts
                )
        return EmbeddingBatch(self.space, vectors)
