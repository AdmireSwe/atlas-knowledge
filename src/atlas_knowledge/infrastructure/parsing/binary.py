"""Local PDF pages and WordprocessingML body paragraphs."""

import io
import struct
import zlib
from collections.abc import Iterator
from urllib.parse import unquote
from xml.etree.ElementTree import Element
from zipfile import BadZipFile, ZipFile

from atlas_knowledge.application.indexing import DocumentLimitExceeded, MalformedDocument

from .limits import MAX_ARCHIVE_BYTES, MAX_ARCHIVE_ENTRIES, MAX_SECTIONS, EncryptedPdf
from .text import Passage


def pdf_text(payload: bytes) -> Iterator[Passage]:
    from pypdf import PdfReader
    from pypdf.errors import DependencyError, LimitReachedError, PyPdfError

    try:
        reader = PdfReader(io.BytesIO(payload))
        if reader.is_encrypted:
            raise EncryptedPdf("The document requires decryption before upload.")
        if len(reader.pages) > MAX_SECTIONS:
            raise DocumentLimitExceeded("Too many PDF pages.")
        metadata: dict[str, str] = {}
        info = reader.metadata
        if info is not None:
            for key, value in (("title", info.title), ("author", info.author)):
                if isinstance(value, str) and value.strip():
                    metadata[key] = value
        for number, page in enumerate(reader.pages, start=1):
            yield page.extract_text(), number, metadata
    except LimitReachedError as exc:
        raise DocumentLimitExceeded("PDF decoding exceeded a library limit.") from exc
    except DependencyError as exc:
        if "cryptography" in str(exc):
            raise EncryptedPdf("The document requires decryption before upload.") from exc
        raise
    except (
        PyPdfError,
        KeyError,
        TypeError,
        IndexError,
        OSError,
        ArithmeticError,
        EOFError,
        struct.error,
        zlib.error,
    ) as exc:
        raise MalformedDocument("Invalid PDF structure.") from exc


def _xml(archive: ZipFile, path: str) -> Element:
    from defusedxml.ElementTree import fromstring

    try:
        with archive.open(path) as member:
            raw = member.read(MAX_ARCHIVE_BYTES + 1)
    except (KeyError, RuntimeError, NotImplementedError) as exc:
        raise MalformedDocument("Required OOXML part is missing or unreadable.") from exc
    if len(raw) > MAX_ARCHIVE_BYTES:
        raise DocumentLimitExceeded("OOXML part exceeds the expansion limit.")
    return fromstring(raw, forbid_dtd=True)


_RELS = "{http://schemas.openxmlformats.org/package/2006/relationships}"
_MAIN_RELS = {
    "http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument",
    "http://purl.oclc.org/ooxml/officeDocument/relationships/officeDocument",
}
_CORE_REL = "http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties"
_CONTENT_TYPES = "{http://schemas.openxmlformats.org/package/2006/content-types}"
_DOCX_CONTENT = "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"
_WORD = (
    "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}",
    "{http://purl.oclc.org/ooxml/wordprocessingml/main}",
)


def _document_parts(archive: ZipFile) -> tuple[str, str | None]:
    if len(archive.infolist()) > MAX_ARCHIVE_ENTRIES:
        raise DocumentLimitExceeded("Too many OOXML archive entries.")
    if sum(info.file_size for info in archive.infolist()) > MAX_ARCHIVE_BYTES:
        raise DocumentLimitExceeded("OOXML archive exceeds the expansion limit.")
    if len(set(archive.namelist())) != len(archive.infolist()):
        raise MalformedDocument("Ambiguous OOXML part names.")
    relationships = _xml(archive, "_rels/.rels")
    main: str | None = None
    core: str | None = None
    for rel in relationships.findall(_RELS + "Relationship"):
        kind = rel.get("Type", "")
        if kind not in _MAIN_RELS and kind != _CORE_REL:
            continue
        # Open only internal package members with canonical part names. Never resolve a URL.
        target = unquote(rel.get("Target", "")).removeprefix("/")
        if (
            rel.get("TargetMode", "Internal") != "Internal"
            or ":" in target
            or "\\" in target
            or any(segment in {"", ".", ".."} for segment in target.split("/"))
        ):
            raise MalformedDocument("Invalid OOXML relationship target.")
        if kind in _MAIN_RELS:
            if main is not None:
                raise MalformedDocument("Ambiguous OOXML document part.")
            main = target
        else:
            core = target
    types = _xml(archive, "[Content_Types].xml")
    if main is None:
        raise MalformedDocument("Package has no DOCX main document part.")
    override = next(
        (
            entry.get("ContentType")
            for entry in types.findall(_CONTENT_TYPES + "Override")
            if unquote(entry.get("PartName", "")) == "/" + main
        ),
        None,
    )
    extension = main.rpartition(".")[2].lower()
    default = next(
        (
            entry.get("ContentType")
            for entry in types.findall(_CONTENT_TYPES + "Default")
            if entry.get("Extension", "").lower() == extension
        ),
        None,
    )
    if (override or default) != _DOCX_CONTENT:
        raise MalformedDocument("Invalid DOCX main part content type.")
    return main, core


def docx_text(payload: bytes) -> Iterator[Passage]:
    from xml.etree.ElementTree import ParseError

    from defusedxml.common import DefusedXmlException

    try:
        with ZipFile(io.BytesIO(payload)) as archive:
            main, core = _document_parts(archive)
            metadata: dict[str, str] = {}
            if core is not None:
                props = _xml(archive, core)
                for key, tag in (("title", "title"), ("author", "creator")):
                    value = props.findtext("{http://purl.org/dc/elements/1.1/}" + tag)
                    if value and value.strip():
                        metadata[key] = value.strip()
            document = _xml(archive, main)
            namespace = next((ns for ns in _WORD if document.tag == ns + "document"), None)
            if namespace is None or (body := document.find(namespace + "body")) is None:
                raise MalformedDocument("WordprocessingML document body is missing.")
            pieces: list[str] = []
            for run in _word_runs(body, namespace):
                if run is None:
                    if pieces:
                        yield "".join(pieces), None, metadata
                        pieces.clear()
                else:
                    pieces.append(run)
    except (BadZipFile, ParseError, DefusedXmlException, zlib.error, EOFError, struct.error) as exc:
        raise MalformedDocument("Invalid DOCX archive or XML.") from exc


_MC = "{http://schemas.openxmlformats.org/markup-compatibility/2006}"


def _word_runs(node: Element, ns: str, in_paragraph: bool = False) -> Iterator[str | None]:
    """Emit visible runs in document order. None marks a paragraph boundary."""
    if node.tag in {ns + "del", ns + "moveFrom"}:
        return
    if node.tag == _MC + "AlternateContent":
        # The fallback is the representation intended for readers without extension support.
        branch = node.find(_MC + "Fallback")
        if branch is None:
            branch = node.find(_MC + "Choice")
        if branch is not None:
            yield from _word_runs(branch, ns, in_paragraph)
        return
    paragraph = node.tag == ns + "p"
    if paragraph:
        yield None
    if in_paragraph and node.tag == ns + "t" and node.text:
        yield node.text
    elif in_paragraph and node.tag == ns + "tab":
        yield "\t"
    elif in_paragraph and node.tag in {ns + "br", ns + "cr"}:
        yield "\n"
    for child in node:
        yield from _word_runs(child, ns, paragraph or in_paragraph)
    if paragraph:
        yield None
