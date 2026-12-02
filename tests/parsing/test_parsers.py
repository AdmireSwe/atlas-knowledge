import io
import json
from pathlib import Path
from typing import TypedDict
from zipfile import ZipFile

import pytest
from pypdf import PdfWriter

from atlas_knowledge.application.indexing import (
    DocumentLimitExceeded,
    MalformedDocument,
    NoExtractableText,
    ParserUnavailable,
    UnsupportedMediaType,
)
from atlas_knowledge.domain.documents import IngestSource, ParsedSection
from atlas_knowledge.infrastructure.parsing import (
    MAX_INPUT_BYTES,
    SUPPORTED_MEDIA_TYPES,
    get_parser,
)
from atlas_knowledge.infrastructure.parsing.limits import (
    MAX_JSON_DEPTH,
    MAX_OUTPUT_BYTES,
    MAX_SECTIONS,
)

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "parsing"
MANIFEST = json.loads((FIXTURES / "manifest.json").read_text())
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


class Section(TypedDict):
    text: str
    page: int | None
    ordinal: int
    metadata: dict[str, str]


class Specimen(TypedDict):
    file: str
    media_type: str
    sections: list[Section]
    error: str


def parse(mime: str, data: bytes) -> tuple[ParsedSection, ...]:
    return get_parser(mime).parse(IngestSource("workshop", "tools", "guide", mime, data))


@pytest.mark.parametrize("case", MANIFEST["valid"], ids=[c["file"] for c in MANIFEST["valid"]])
def test_approved_parsing_golden(case: Specimen) -> None:
    sections = parse(case["media_type"], (FIXTURES / case["file"]).read_bytes())
    for actual, expected in zip(sections, case["sections"], strict=True):
        assert (actual.text, actual.page, actual.ordinal) == (
            expected["text"],
            expected["page"],
            expected["ordinal"],
        )
        assert expected["metadata"].items() <= actual.metadata.items()


@pytest.mark.parametrize("case", MANIFEST["invalid"], ids=[c["file"] for c in MANIFEST["invalid"]])
def test_approved_parsing_error(case: Specimen) -> None:
    errors = {
        "malformed": MalformedDocument,
        "unsupported": UnsupportedMediaType,
        "no_text": NoExtractableText,
    }
    with pytest.raises(errors[case["error"]]):
        parse(case["media_type"], (FIXTURES / case["file"]).read_bytes())


def test_registry_matches_approved_formats() -> None:
    assert SUPPORTED_MEDIA_TYPES == {row["media_type"] for row in MANIFEST["valid"]}
    source = IngestSource("w", "c", "k", "application/json", b"{}")
    with pytest.raises(UnsupportedMediaType):
        get_parser("text/plain").parse(source)


def test_upload_limit() -> None:
    with pytest.raises(DocumentLimitExceeded):
        parse("text/plain", b"x" * (MAX_INPUT_BYTES + 1))


def test_extracted_output_limit_includes_repeated_metadata() -> None:
    title = b"A" * (MAX_OUTPUT_BYTES // 4)
    html = b"<title>" + title + b"</title>" + b"<p>small body</p>" * 5
    assert len(html) < MAX_INPUT_BYTES
    with pytest.raises(DocumentLimitExceeded):
        parse("text/html", html)


def test_section_limit() -> None:
    with pytest.raises(DocumentLimitExceeded):
        parse("text/plain", b"hi\n\n" * (MAX_SECTIONS + 1))


def test_json_depth_limit() -> None:
    depth = MAX_JSON_DEPTH + 1
    with pytest.raises(DocumentLimitExceeded):
        parse("application/json", b"[" * depth + b'"value"' + b"]" * depth)


@pytest.mark.parametrize("payload", [b'"scalar"', b'{"key":1,"key":2}', b"[NaN]"])
def test_invalid_structured_data(payload: bytes) -> None:
    with pytest.raises(MalformedDocument):
        parse("application/json", payload)


def test_html_excludes_nonvisible_and_collects_inline_words() -> None:
    page = (
        b"<body><p>Two <b>visible</b> words.</p><script>hidden</script>"
        b"<style>.test{}</style><p hidden>hidden</p><p>Next block.</p></body>"
    )
    assert [s.text for s in parse("text/html", page)] == ["Two visible words.", "Next block."]


def test_json_numbers_keep_source_precision() -> None:
    sections = parse("application/json", b'[true,null,0.123456789012345678901,"tail"]')
    assert [s.text for s in sections] == ["true", "0.123456789012345678901", "tail"]
    assert [s.metadata["json_pointer"] for s in sections] == ["/0", "/2", "/3"]


def test_encrypted_pdf_reports_remediation() -> None:
    stream = io.BytesIO()
    writer = PdfWriter()
    writer.add_blank_page(20, 20)
    writer.encrypt("fictional-example", algorithm="RC4-128")
    writer.write(stream)
    with pytest.raises(MalformedDocument, match="Decrypt"):
        parse("application/pdf", stream.getvalue())


def test_image_free_blank_pdf_has_no_extractable_text() -> None:
    stream = io.BytesIO()
    writer = PdfWriter()
    writer.add_blank_page(20, 20)
    writer.write(stream)
    with pytest.raises(NoExtractableText):
        parse("application/pdf", stream.getvalue())


def test_nested_word_paragraphs_and_alternate_renderings_emit_once() -> None:
    body = b"""<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"
       xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"><w:body>
       <w:p><w:r><w:t>Map heading.</w:t></w:r>
       <mc:AlternateContent><mc:Choice Requires="wps"><w:txbxContent>
       <w:p><w:r><w:t>Map inset.</w:t></w:r></w:p></w:txbxContent></mc:Choice>
       <mc:Fallback><w:txbxContent><w:p><w:r><w:t>Map inset.</w:t></w:r></w:p>
       </w:txbxContent></mc:Fallback></mc:AlternateContent>
       <w:r><w:t>Map footer.</w:t></w:r></w:p></w:body></w:document>"""
    stream = io.BytesIO()
    with ZipFile(FIXTURES / "ledger.docx") as src, ZipFile(stream, "w") as dst:
        for path in src.namelist():
            dst.writestr(path, body if path == "word/document.xml" else src.read(path))
    assert [s.text for s in parse(DOCX, stream.getvalue())] == [
        "Map heading.",
        "Map inset.",
        "Map footer.",
    ]


def test_missing_worker_reports_unavailability(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sys.executable", "/nonexistent/atlas-python")
    with pytest.raises(ParserUnavailable):
        parse("text/plain", b"Hello")


def test_oversized_docx_member_directory() -> None:
    from atlas_knowledge.infrastructure.parsing.limits import MAX_ARCHIVE_ENTRIES

    stream = io.BytesIO()
    with ZipFile(stream, "w") as archive:
        for number in range(MAX_ARCHIVE_ENTRIES + 1):
            archive.writestr(f"materials/{number}.txt", b"record")
    with pytest.raises(DocumentLimitExceeded):
        parse(DOCX, stream.getvalue())


def test_worker_deadline_exhaustion(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("atlas_knowledge.infrastructure.parsing.WALL_SECONDS", 0.001)
    with pytest.raises(DocumentLimitExceeded, match="time"):
        parse("text/plain", b"Ordinary reading-room record.")


def test_kernel_filter_allows_stdio_and_denies_files_and_sockets(tmp_path: Path) -> None:
    import subprocess
    import sys

    sample = tmp_path / "ordinary-sibling-file"
    sample.write_text("fixture")
    probe = """
import os
import socket
import sys
from atlas_knowledge.infrastructure.parsing.sandbox import restrict_worker
restrict_worker()
try:
    open(sys.argv[1], 'rb').close()
except PermissionError:
    pass
else:
    raise RuntimeError('File open unexpectedly succeeded.')
try:
    socket.socket().close()
except PermissionError:
    pass
else:
    raise RuntimeError('Socket creation unexpectedly succeeded.')
os.write(1, os.read(0, 64))
"""
    result = subprocess.run(
        [sys.executable, "-I", "-c", probe, str(sample)],
        input=b"stdio works",
        cwd="/",
        env={},
        capture_output=True,
        check=True,
        timeout=5,
    )
    assert result.stdout == b"stdio works"
