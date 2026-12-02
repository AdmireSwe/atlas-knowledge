"""Verify specimen bytes, golden records and provenance independently of ATLAS parsers."""

import hashlib
import json
from pathlib import Path
from typing import TypedDict
from xml.etree import ElementTree
from zipfile import ZipFile

import pytest


class Section(TypedDict):
    ordinal: int
    text: str
    page: int | None
    metadata: dict[str, str]


class Specimen(TypedDict):
    file: str
    media_type: str
    sha256: str


class ValidSpecimen(Specimen):
    sections: list[Section]


class InvalidSpecimen(Specimen):
    error: str


class Manifest(TypedDict):
    schema_version: int
    license: str
    valid: list[ValidSpecimen]
    invalid: list[InvalidSpecimen]


CORPUS = Path(__file__).parent / "parsing"
MANIFEST: Manifest = json.loads((CORPUS / "manifest.json").read_text(encoding="utf-8"))


ALL_CASES: list[Specimen] = [*MANIFEST["valid"], *MANIFEST["invalid"]]


def test_manifest_covers_all_files_and_formats() -> None:
    assert MANIFEST["schema_version"] == 1
    assert MANIFEST["license"] == "Apache-2.0"
    filenames = [case["file"] for case in ALL_CASES]
    assert len(set(filenames)) == len(filenames)
    assert set(filenames) == {p.name for p in CORPUS.iterdir()} - {"README.md", "manifest.json"}
    assert {case["media_type"] for case in MANIFEST["valid"]} == {
        "application/pdf",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "text/markdown",
        "text/html",
        "text/plain",
        "application/json",
    }
    assert {case["error"] for case in MANIFEST["invalid"]} == {
        "malformed",
        "no_text",
        "unsupported",
    }


@pytest.mark.parametrize("case", ALL_CASES, ids=[case["file"] for case in ALL_CASES])
def test_original_bytes_match_manifest(case: Specimen) -> None:
    digest = hashlib.sha256((CORPUS / case["file"]).read_bytes()).hexdigest()
    assert digest == case["sha256"]


@pytest.mark.parametrize("case", MANIFEST["valid"], ids=[c["file"] for c in MANIFEST["valid"]])
def test_golden_records_reference_their_sources(case: ValidSpecimen) -> None:
    sections = case["sections"]
    assert sections
    assert [s["ordinal"] for s in sections] == list(range(len(sections)))
    assert all(s["text"].strip() for s in sections)
    if case["media_type"] == "application/pdf":
        assert [s["page"] for s in sections] == [1, 2]
    else:
        assert all(s["page"] is None for s in sections)
    if case["media_type"] == "application/json":
        data = json.loads((CORPUS / case["file"]).read_text(encoding="utf-8"))
        for section in sections:
            value = data
            pointer = section["metadata"]["json_pointer"]
            assert pointer.startswith("/")
            for component in pointer[1:].split("/"):
                key = component.replace("~1", "/").replace("~0", "~")
                value = value[int(key)] if isinstance(value, list) else value[key]
            assert value == section["text"]
    if case["media_type"] == "text/plain":
        assert [s["text"] for s in sections] == [
            (CORPUS / case["file"]).read_text(encoding="utf-8").strip()
        ]


def test_docx_expectations_match_authored_ooxml() -> None:
    case = next(c for c in MANIFEST["valid"] if c["file"] == "ledger.docx")
    with ZipFile(CORPUS / case["file"]) as docx:
        body = ElementTree.fromstring(docx.read("word/document.xml"))
        properties = ElementTree.fromstring(docx.read("docProps/core.xml"))
    paragraphs = ["".join(p.itertext()).strip() for p in body.findall(".//{*}p")]
    assert paragraphs == [s["text"] for s in case["sections"]]
    for section in case["sections"]:
        assert section["metadata"]["title"] == properties.findtext("{*}title")
        assert section["metadata"]["author"] == properties.findtext("{*}creator")
