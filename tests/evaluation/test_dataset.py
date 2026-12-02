"""Integrity, split isolation and label semantics of a frozen evaluation corpus."""

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from atlas_knowledge.evaluation.dataset import load_corpus

FIELD_MANUAL = Path(__file__).parents[2] / "benchmarks" / "field-manual-v1"


def put(path: Path, data: object) -> None:
    path.write_text(json.dumps(data), encoding="utf-8")


def seal(directory: Path) -> None:
    manifest = json.loads((directory / "manifest.json").read_bytes())
    for name in manifest["sha256"]:
        manifest["sha256"][name] = hashlib.sha256((directory / name).read_bytes()).hexdigest()
    put(directory / "manifest.json", manifest)


@pytest.fixture
def dataset(tmp_path: Path) -> Path:
    docs = {
        "a": {"title": "Notes", "split": "development", "family": "notes", "text": "Red ink."},
        "b": {"title": "Forms", "split": "held_out", "family": "forms", "text": "Blue ink."},
    }
    questions = {
        "qa": {
            "text": "What ink marks a note?",
            "family": "notes",
            "split": "development",
            "kind": "exact",
            "judgments": {"a": 2},
            "evidence": {"a": "Red ink"},
        },
        "qb": {
            "text": "What is the price?",
            "family": "forms",
            "split": "held_out",
            "kind": "unanswerable",
            "judgments": {"b": 1},
            "evidence": {},
        },
    }
    put(tmp_path / "corpus.json", docs)
    put(tmp_path / "queries.json", questions)
    put(
        tmp_path / "manifest.json",
        {
            "schema_version": 2,
            "dataset_id": "test",
            "revision": 1,
            "license": "Apache-2.0",
            "provenance": "Original synthetic test material",
            "sha256": {"corpus.json": "", "queries.json": ""},
        },
    )
    seal(tmp_path)
    return tmp_path


def test_frozen_corpus_and_independent_ballots() -> None:
    data = load_corpus(FIELD_MANUAL)
    assert data.digest == "b3f309c09efc2ce6f301af3a67c026a9078422c489c1b728d997134b15ad6a85"
    assert (len(data.documents), len(data.queries)) == (36, 18)
    reviews = json.loads((FIELD_MANUAL / "review.json").read_bytes())
    agreements = binary_agreements = pairs = 0
    disagreements: set[tuple[str, str]] = set()
    for qid, query in data.queries.items():
        first = reviews["author_ballot"][qid]
        second = reviews["independent_ballot"][qid]
        for doc, final in query.judgments.items():
            a = next((g for g in (1, 2) if doc in first[str(g)]), 0)
            b = next((g for g in (1, 2) if doc in second[str(g)]), 0)
            pairs += 1
            agreements += a == b
            binary_agreements += (a == 2) == (b == 2)
            if a != b:
                disagreements.add((qid, doc))
            else:
                assert a == final
    assert (agreements, binary_agreements, pairs) == (355, 360, 360)
    assert disagreements == {(x["query_id"], x["document_id"]) for x in reviews["adjudication"]}
    for x in reviews["adjudication"]:
        assert data.queries[x["query_id"]].judgments[x["document_id"]] == x["final_grade"]


def test_exact_bytes_and_manifest_metadata_are_pinned(dataset: Path) -> None:
    path = dataset / "manifest.json"
    initial = load_corpus(path)
    assert initial == load_corpus(dataset)
    (dataset / "queries.json").write_bytes((dataset / "queries.json").read_bytes() + b"\n")
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        load_corpus(dataset)
    seal(dataset)
    resealed = load_corpus(dataset)
    assert resealed.digest != initial.digest
    manifest = json.loads(path.read_bytes())
    manifest["revision"] += 1
    put(path, manifest)
    assert load_corpus(path).digest != resealed.digest


@pytest.mark.parametrize(
    ("name", "record", "field", "value", "error"),
    [
        ("queries", "qa", "judgments", {}, "every document"),
        ("queries", "qa", "judgments", {"a": 2, "b": 0}, "every document"),
        ("queries", "qa", "judgments", {"typo": 0}, "every document"),
        ("queries", "qa", "judgments", {"a": True}, "integer"),
        ("queries", "qa", "judgments", {"a": 3}, "grade outside"),
        ("queries", "qa", "evidence", {}, "excerpt for each"),
        ("queries", "qa", "evidence", {"a": "Made-up evidence"}, "absent"),
        ("queries", "qb", "evidence", {"b": "Blue ink"}, "excerpt for each"),
        ("queries", "qb", "judgments", {"b": 2}, "unanswerable"),
        ("queries", "qb", "family", "notes", "crosses split"),
        ("corpus", "b", "family", "notes", "crosses split"),
        ("corpus", "b", "text", " RED   INK. ", "Duplicate document"),
        ("queries", "qb", "text", "WHAT INK MARKS A NOTE?", "Duplicate question"),
    ],
)
def test_invalid_content_even_with_matching_hashes(
    dataset: Path, name: str, record: str, field: str, value: Any, error: str
) -> None:
    path = dataset / f"{name}.json"
    raw = json.loads(path.read_bytes())
    raw[record][field] = value
    put(path, raw)
    seal(dataset)
    with pytest.raises(ValueError, match=error):
        load_corpus(dataset)


def test_duplicate_ids_are_rejected_before_decoding(dataset: Path) -> None:
    path = dataset / "corpus.json"
    path.write_bytes(b'{"a":{},"a":{}}')
    seal(dataset)
    with pytest.raises(ValueError, match="Duplicate JSON key"):
        load_corpus(dataset)


def test_unexpected_manifest_member_and_empty_provenance(dataset: Path) -> None:
    path = dataset / "manifest.json"
    manifest = json.loads(path.read_bytes())
    manifest["sha256"]["../unknown"] = "0" * 64
    put(path, manifest)
    with pytest.raises(ValueError, match="sha256 must cover"):
        load_corpus(dataset)
    del manifest["sha256"]["../unknown"]
    manifest["provenance"] = "  "
    put(path, manifest)
    with pytest.raises(ValueError, match="provenance"):
        load_corpus(dataset)
