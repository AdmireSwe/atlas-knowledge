"""Private Linux worker. Document bytes travel over stdin and bounded JSON over stdout."""

import codecs
import json
import resource
import sys
from collections.abc import Iterator
from importlib import import_module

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
from .sandbox import restrict_worker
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


def _preload(name: str) -> None:
    """Load trusted code and codecs before the worker loses access to the filesystem."""
    codecs.lookup("utf-8-sig")
    match name:
        case "markdown":
            import_module("markdown_it")
            import_module("mdurl")
            # URL normalization uses the standard IDNA codec for internationalized hosts.
            codecs.lookup("idna")
        case "pdf":
            import_module(__package__ + ".binary")
            import_module("pypdf.filters")
            import_module("pypdf.xmp")
            for encoding in (
                "utf-16-be",
                "utf-16-le",
                "utf-16",
                "charmap",
                "gb18030",
                "gbk",
                "big5",
                "cp949",
                "cp950",
                "cp936",
                "cp932",
                "shift_jis",
            ):
                codecs.lookup(encoding)
        case "docx":
            import_module(__package__ + ".binary")
            import_module("defusedxml.ElementTree")
            codecs.lookup("cp437")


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
    _cap(resource.RLIMIT_NOFILE, 32, 32)
    _preload(sys.argv[1])
    restrict_worker()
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
