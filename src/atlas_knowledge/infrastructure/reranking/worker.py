"""Private, resource-limited CPU inference over a pinned TinyBERT pair-classification graph."""

import hashlib
import io
import json
import math
import resource
import sys
from importlib import import_module
from pathlib import Path
from zipfile import ZipFile

from atlas_knowledge.application.answering import InvalidModelOutput
from atlas_knowledge.application.reranking import MAX_PAIRS, MAX_PASSAGE_CHARS, MAX_QUERY_CHARS

from . import ARCHIVE_SHA256, MAX_ARCHIVE_BYTES, MAX_REPLY_BYTES, MODEL, PAIR_TOKENS


def _scores(
    path: Path, query: str, passages: list[str], *, x64_quant_precision: bool
) -> list[float]:
    with path.open("rb") as stream:
        raw = stream.read(MAX_ARCHIVE_BYTES + 1)
    if len(raw) > MAX_ARCHIVE_BYTES or hashlib.sha256(raw).hexdigest() != ARCHIVE_SHA256:
        raise ValueError("Reranker archive checksum mismatch.")
    with ZipFile(io.BytesIO(raw)) as archive:
        # Only exact files in a verified immutable archive may reach the native runtimes.
        graph = archive.read(f"{MODEL}/flashrank-TinyBERT-L-2-v2.onnx")
        tokenizer_json = archive.read(f"{MODEL}/tokenizer.json")
    ort = import_module("onnxruntime")
    ort.disable_telemetry_events()
    np = import_module("numpy")
    tok = import_module("tokenizers").Tokenizer.from_str(tokenizer_json.decode())
    tok.enable_truncation(max_length=PAIR_TOKENS, strategy="longest_first")
    tok.enable_padding(pad_id=0, pad_token="[PAD]")
    options = ort.SessionOptions()
    options.intra_op_num_threads = 1
    options.inter_op_num_threads = 1
    options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
    if x64_quant_precision:
        # ORT's unsigned path avoids saturating U8S8 intermediates on x64 without VNNI.
        options.add_session_config_entry("session.x64quantprecision", "1")
    session = ort.InferenceSession(graph, sess_options=options, providers=["CPUExecutionProvider"])
    input_names = {item.name for item in session.get_inputs()}
    if (
        not {"input_ids", "attention_mask"}
        <= input_names
        <= {"input_ids", "attention_mask", "token_type_ids"}
    ):
        raise InvalidModelOutput("Unexpected pair classifier inputs.")
    scores: list[float] = []
    for first in range(0, len(passages), 8):
        batch = [(query, passage) for passage in passages[first : first + 8]]
        encoded = tok.encode_batch(batch)
        tensors = {
            "input_ids": np.array([item.ids for item in encoded], dtype=np.int64),
            "attention_mask": np.array([item.attention_mask for item in encoded], dtype=np.int64),
        }
        if "token_type_ids" in input_names:
            tensors["token_type_ids"] = np.array(
                [item.type_ids for item in encoded], dtype=np.int64
            )
        logits = session.run(None, tensors)[0]
        if logits.shape != (len(batch), 1):
            raise InvalidModelOutput("Unexpected pair classifier output dimensions.")
        scores.extend(float(value) for value in logits[:, 0])
    if not all(math.isfinite(value) for value in scores):
        raise InvalidModelOutput("Invalid pair classifier score.")
    return scores


def main() -> int:
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_CPU, (12, 13))
    resource.setrlimit(resource.RLIMIT_AS, (2 * 1024**3, 2 * 1024**3))
    resource.setrlimit(resource.RLIMIT_FSIZE, (MAX_REPLY_BYTES, MAX_REPLY_BYTES))
    try:
        query, passages = json.loads(sys.stdin.buffer.read(2 * 1024 * 1024 + 1))
        if (
            not isinstance(query, str)
            or not query.strip()
            or len(query) > MAX_QUERY_CHARS
            or not isinstance(passages, list)
            or not 1 <= len(passages) <= MAX_PAIRS
            or any(
                not isinstance(text, str) or not text or len(text) > MAX_PASSAGE_CHARS
                for text in passages
            )
        ):
            raise ValueError("Invalid cross-encoder inputs.")
        scores = _scores(Path(sys.argv[1]), query, passages, x64_quant_precision=sys.argv[2] == "1")
        sys.stdout.write(json.dumps(scores, allow_nan=False))
        return 0
    except InvalidModelOutput:
        return 4
    except (OSError, ValueError, ImportError, RuntimeError, MemoryError):
        return 3


if __name__ == "__main__":
    sys.exit(main())
