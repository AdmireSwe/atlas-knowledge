"""Private Linux worker. Document bytes travel over stdin and bounded JSON over stdout."""

import json
import resource
import sys
from collections.abc import Iterator

from atlas_knowledge.application.indexing import DocumentLimitExceeded, MalformedDocument

from .limits import (
    CPU_SECONDS,
    MAX_INPUT_BYTES,
    MAX_OUTPUT_BYTES,
    MAX_SECTIONS,
    MEMORY_BYTES,
    EncryptedPdf,
    WorkerExit,
)
from .text import Passage, html_text, json_text, plain_text


def _read(name: str, payload: bytes) -> Iterator[Passage]:
    if name == "text":
        return plain_text(payload)
    if name == "json":
        return json_text(payload)
    if name in {"html", "markdown"}:
        return html_text(payload, markdown=name == "markdown")
    from .binary import docx_text, pdf_text

    if name == "pdf":
        return pdf_text(payload)
    if name == "docx":
        return docx_text(payload)
    raise RuntimeError("Unknown worker format.")


def _local_only(event: str, args: tuple[object, ...]) -> None:
    # Readers consume bytes. They have no reason to resolve hosts or launch external decoders.
    if event.startswith("socket.") or event in {
        "subprocess.Popen",
        "os.system",
        "os.posix_spawn",
        "os.exec",
        "os.fork",
        "os.forkpty",
    }:
        raise MalformedDocument("The document requires an unsupported external operation.")


def _cap(kind: int, soft: int, hard: int) -> None:
    inherited_soft, inherited_hard = resource.getrlimit(kind)
    if inherited_hard != resource.RLIM_INFINITY:
        hard = min(inherited_hard, hard)
    if inherited_soft != resource.RLIM_INFINITY:
        soft = min(inherited_soft, soft)
    resource.setrlimit(kind, (min(soft, hard), hard))


def main() -> int:
    _cap(resource.RLIMIT_CORE, 0, 0)
    _cap(resource.RLIMIT_CPU, CPU_SECONDS, CPU_SECONDS + 1)
    _cap(resource.RLIMIT_AS, MEMORY_BYTES, MEMORY_BYTES)
    _cap(resource.RLIMIT_FSIZE, MAX_OUTPUT_BYTES, MAX_OUTPUT_BYTES)
    sys.addaudithook(_local_only)
    try:
        data = sys.stdin.buffer.read(MAX_INPUT_BYTES + 1)
        if len(data) > MAX_INPUT_BYTES:
            raise DocumentLimitExceeded("Document exceeds the input limit.")
        output = sys.stdout.buffer
        output.write(b"[")
        count = 0
        size = 2  # Include JSON list delimiters.
        for text, page, metadata in _read(sys.argv[1], data):
            text = text.strip()
            if not text:
                continue
            if "\x00" in text or any("\x00" in value for value in metadata.values()):
                raise MalformedDocument("Text and metadata must be free of null characters.")
            row = json.dumps([text, page, metadata], ensure_ascii=False, separators=(",", ":"))
            encoded = row.encode("utf-8")
            size += len(encoded) + int(count > 0)
            if count >= MAX_SECTIONS or size > MAX_OUTPUT_BYTES:
                raise DocumentLimitExceeded("Too many sections or extracted bytes.")
            if count:
                output.write(b",")
            output.write(encoded)
            count += 1
        output.write(b"]")
        output.flush()
        return 0 if count else WorkerExit.EMPTY
    except (MemoryError, RecursionError, DocumentLimitExceeded):
        return WorkerExit.LIMIT
    except EncryptedPdf:
        return WorkerExit.ENCRYPTED
    except ValueError:
        # Includes invalid encodings, malformed structures and unsupported extracted characters.
        return WorkerExit.MALFORMED


if __name__ == "__main__":
    sys.exit(main())
