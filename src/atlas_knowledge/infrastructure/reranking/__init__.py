"""Operator-configured, checksum-pinned local cross-encoder."""

import json
import math
import os
import platform
import signal
import subprocess
import sys
from dataclasses import dataclass
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from tempfile import TemporaryFile
from threading import BoundedSemaphore
from typing import ClassVar

from atlas_knowledge.application.answering import (
    CrossEncoder,
    InferenceTimeout,
    InvalidModelOutput,
    ModelIdentity,
    ProviderUnavailable,
)
from atlas_knowledge.application.reranking import MAX_PAIRS, MAX_PASSAGE_CHARS, MAX_QUERY_CHARS

MODEL = "ms-marco-TinyBERT-L-2-v2"
UPSTREAM_REVISION = "4ff30d6163a07ff49500df0cb461bcace1394493"
ARCHIVE_SHA256 = "752eddf1c5ece3c5e6115e9ab52eb3b16436bbf9b3a091cbb62b5b8eadc47105"
MODEL_URL = f"https://huggingface.co/prithivida/flashrank/resolve/{UPSTREAM_REVISION}/{MODEL}.zip"
PAIR_TOKENS = 256
MAX_ARCHIVE_BYTES = 4 * 1024 * 1024
MAX_REPLY_BYTES = 4096
WALL_SECONDS = 20
_SLOTS = BoundedSemaphore(2)


@dataclass(frozen=True)
class LocalCrossEncoder:
    identity: ModelIdentity
    archive: Path
    x64_quant_precision: bool = False
    max_pair_tokens: ClassVar[int] = PAIR_TOKENS

    def score(self, query: str, passages: tuple[str, ...]) -> tuple[float, ...]:
        if (
            not query.strip()
            or len(query) > MAX_QUERY_CHARS
            or not 1 <= len(passages) <= MAX_PAIRS
            or any(not text or len(text) > MAX_PASSAGE_CHARS for text in passages)
        ):
            raise ValueError("Reranking request exceeds the supported input bounds.")
        if not _SLOTS.acquire(blocking=False):
            raise ProviderUnavailable("The local reranking workers are busy.")
        try:
            with TemporaryFile() as output:
                result = subprocess.run(
                    [
                        sys.executable,
                        "-I",
                        "-m",
                        __name__ + ".worker",
                        str(self.archive),
                        "1" if self.x64_quant_precision else "0",
                    ],
                    input=json.dumps([query, passages], ensure_ascii=False).encode(),
                    stdout=output,
                    stderr=subprocess.DEVNULL,
                    cwd="/",
                    timeout=WALL_SECONDS,
                    env={
                        "OMP_NUM_THREADS": "1",
                        "OPENBLAS_NUM_THREADS": "1",
                        "MKL_NUM_THREADS": "1",
                        "TOKENIZERS_PARALLELISM": "false",
                    },
                    check=False,
                )
                if result.returncode == -signal.SIGXCPU:
                    raise InferenceTimeout("The local cross-encoder exceeded its CPU budget.")
                if result.returncode == 4:
                    raise InvalidModelOutput("The cross-encoder returned invalid logits.")
                if result.returncode:
                    raise ProviderUnavailable(
                        "The pinned reranker model or runtime is unavailable."
                    )
                output.seek(0)
                data = output.read(MAX_REPLY_BYTES + 1)
        except subprocess.TimeoutExpired as error:
            raise InferenceTimeout("The local cross-encoder exceeded its deadline.") from error
        except OSError as error:
            raise ProviderUnavailable("The cross-encoder worker could not start.") from error
        finally:
            _SLOTS.release()
        if len(data) > MAX_REPLY_BYTES:
            raise InvalidModelOutput("Cross-encoder response exceeds its limit.")
        try:
            values = json.loads(data)
            if (
                not isinstance(values, list)
                or len(values) != len(passages)
                or any(type(value) is not float or not math.isfinite(value) for value in values)
            ):
                raise ValueError("Invalid scores.")
            return tuple(values)
        except (ValueError, RecursionError) as error:
            raise InvalidModelOutput("The cross-encoder returned invalid logits.") from error


def get_reranker(alias: str) -> CrossEncoder:
    filename = os.getenv("ATLAS_RERANKER_MODEL_FILE")
    if alias != "tinybert" or not filename or not Path(filename).is_absolute():
        raise ProviderUnavailable("The requested reranker profile is unavailable.")
    if sys.platform != "linux":
        raise ProviderUnavailable("The local cross-encoder requires a Linux worker.")
    try:
        runtime = version("onnxruntime")
        tokenizer = version("tokenizers")
    except PackageNotFoundError as error:
        raise ProviderUnavailable("Install the reranking extra to run the local model.") from error
    precision = os.getenv("ATLAS_RERANKER_X64_QUANT_PRECISION", "0")
    if precision not in {"0", "1"} or (precision == "1" and platform.machine() != "x86_64"):
        raise ProviderUnavailable("Invalid x64 reranker precision configuration.")
    pipeline = "joint-wordpiece-256-v1"
    if precision == "1":
        pipeline += "/x64-u8u8"
    identity = ModelIdentity(
        f"{pipeline}/onnxruntime-cpu@{runtime}/tokenizers@{tokenizer}",
        MODEL,
        ARCHIVE_SHA256,
    )
    return LocalCrossEncoder(identity, Path(filename), x64_quant_precision=precision == "1")
