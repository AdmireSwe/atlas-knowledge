"""Registry of document adapters that run inside a bounded worker."""

import json
import signal
import subprocess
import sys
from dataclasses import dataclass
from importlib.metadata import version
from tempfile import TemporaryFile

from atlas_knowledge.application.indexing import (
    DocumentLimitExceeded,
    DocumentParser,
    MalformedDocument,
    NoExtractableText,
    ParserUnavailable,
    UnsupportedMediaType,
)
from atlas_knowledge.domain.documents import IngestSource, ParsedSection

from .limits import MAX_INPUT_BYTES as MAX_INPUT_BYTES
from .limits import MAX_OUTPUT_BYTES, MAX_SECTIONS, WALL_SECONDS, WorkerExit

_FORMATS = {
    "text/plain": ("text", None),
    "text/markdown": ("markdown", "markdown-it-py"),
    "text/html": ("html", None),
    "application/json": ("json", None),
    "application/pdf": ("pdf", "pypdf"),
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": (
        "docx",
        "defusedxml",
    ),
}
SUPPORTED_MEDIA_TYPES = frozenset(_FORMATS)


@dataclass(frozen=True, slots=True)
class _IsolatedParser:
    parser_id: str
    version: str
    media_types: frozenset[str]

    def parse(self, source: IngestSource) -> tuple[ParsedSection, ...]:
        if source.media_type not in self.media_types:
            raise UnsupportedMediaType("The selected parser cannot read this media type.")
        if len(source.payload) > MAX_INPUT_BYTES:
            raise DocumentLimitExceeded("Document exceeds the upload byte limit.")
        try:
            wire = _run_worker(self.parser_id, source.payload)
        except OSError as exc:
            raise ParserUnavailable("Could not start or communicate with the parser.") from exc
        try:
            return _sections(wire)
        except (ValueError, RecursionError) as exc:
            raise ParserUnavailable("Worker produced invalid section data.") from exc


def _run_worker(name: str, data: bytes) -> bytes:
    if sys.platform != "linux":
        raise ParserUnavailable("Document ingestion requires Linux parser resource limits.")
    # Only the registered format is an argument. Document bytes travel over stdin.
    with TemporaryFile() as output:
        try:
            result = subprocess.run(
                [sys.executable, "-I", "-m", f"{__name__}.worker", name],
                input=data,
                stdout=output,
                stderr=subprocess.DEVNULL,
                cwd="/",
                env={},
                timeout=WALL_SECONDS,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise DocumentLimitExceeded("Parsing exceeded the elapsed time limit.") from exc
        if result.returncode in {
            WorkerExit.LIMIT,
            -signal.SIGXCPU,
            -signal.SIGKILL,
            -signal.SIGXFSZ,
        }:
            raise DocumentLimitExceeded("Document exceeds the parser resource limits.")
        if result.returncode == WorkerExit.ENCRYPTED:
            raise MalformedDocument("Decrypt the PDF before uploading it.")
        if result.returncode == WorkerExit.MALFORMED:
            raise MalformedDocument(f"Invalid or unreadable {name} document.")
        if result.returncode == WorkerExit.EMPTY:
            raise NoExtractableText("The document contains no indexable text.")
        if result.returncode:
            raise ParserUnavailable("Document parser worker failed.")
        output.seek(0)
        payload = output.read(MAX_OUTPUT_BYTES + 1)
    if len(payload) > MAX_OUTPUT_BYTES:
        raise DocumentLimitExceeded("Parsed output exceeds the byte limit.")
    return payload


def _sections(payload: bytes) -> tuple[ParsedSection, ...]:
    rows = json.loads(payload)
    if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_SECTIONS:
        raise ParserUnavailable("Invalid parser section count.")
    sections: list[ParsedSection] = []
    for ordinal, row in enumerate(rows):
        if not isinstance(row, list) or len(row) != 3:
            raise ParserUnavailable("Invalid parser section record.")
        text, page, metadata = row
        if not isinstance(text, str) or not text.strip() or not isinstance(metadata, dict):
            raise ParserUnavailable("Invalid parser section fields.")
        if not all(isinstance(v, str) for v in metadata.values()) or set(metadata) - {
            "title",
            "author",
            "json_pointer",
        }:
            raise ParserUnavailable("Invalid parser metadata fields.")
        sections.append(ParsedSection(ordinal, text, page, metadata))
    return tuple(sections)


def get_parser(media_type: str) -> DocumentParser:
    try:
        name, dependency = _FORMATS[media_type]
    except KeyError:
        raise UnsupportedMediaType("No parser is registered for this media type.") from None
    runtime = ".".join(map(str, sys.version_info[:3]))
    parser_version = f"1+python.{runtime}"
    if dependency:
        parser_version += f".{dependency}.{version(dependency)}"
    return _IsolatedParser(name, parser_version, frozenset({media_type}))
