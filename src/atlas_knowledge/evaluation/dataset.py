"""Load a digest-pinned document pool and exhaustive same-split relevance judgments."""

import hashlib
import json
import re
import unicodedata
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field

from atlas_knowledge.evaluation.contracts import Corpus, Document, Question, Record, Split, digest

_SHA256 = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
_ID = re.compile(r"[a-zA-Z0-9_~-][a-zA-Z0-9._~-]{0,199}")


class _Manifest(Record):
    schema_version: Literal[2]
    dataset_id: str
    revision: int = Field(ge=1)
    license: str
    provenance: str
    sha256: dict[str, _SHA256]


def _unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
    obj: dict[str, object] = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError(f"Duplicate JSON key {key!r}.")
        obj[key] = value
    return obj


def _invalid_constant(value: str) -> None:
    raise ValueError(f"Invalid JSON number {value}.")


def _read(path: Path, checksum: str | None = None) -> dict[str, object]:
    data = path.read_bytes()
    if checksum is not None and hashlib.sha256(data).hexdigest() != checksum:
        raise ValueError(f"{path.name} SHA-256 mismatch.")
    try:
        obj: object = json.loads(
            data.decode("utf-8"), object_pairs_hook=_unique, parse_constant=_invalid_constant
        )
    except (ValueError, RecursionError) as error:
        raise ValueError(f"Invalid {path.name}: {error}") from error
    if not isinstance(obj, dict) or not obj:
        raise ValueError(f"{path.name} must be a nonempty JSON object.")
    return obj


def _text(value: str, field: str) -> None:
    if not value.strip() or "\x00" in value:
        raise ValueError(f"{field} must be nonempty text without null characters.")
    value.encode("utf-8")


def _identifier(value: str) -> None:
    if _ID.fullmatch(value) is None:
        raise ValueError(f"Invalid dataset record identifier {value!r}.")


def _register_family(families: dict[str, Split], family: str, split: Split) -> None:
    _identifier(family)
    if families.setdefault(family, split) != split:
        raise ValueError(f"Family {family!r} crosses split boundaries.")


def _distinct(text: str, seen: set[str], field: str) -> None:
    _text(text, field)
    normalized = unicodedata.normalize("NFC", " ".join(text.split())).casefold()
    if normalized in seen:
        raise ValueError(f"Duplicate {field} across dataset IDs.")
    seen.add(normalized)


def load_corpus(path: Path) -> Corpus:
    """Load a version-2 directory or its manifest and verify the data before scoring."""
    folder = path.parent if path.name == "manifest.json" else path
    raw = _read(folder / "manifest.json")
    if type(raw.get("schema_version")) is not int:
        raise ValueError("schema_version must be an integer.")
    manifest = _Manifest.model_validate(raw, strict=True)
    _identifier(manifest.dataset_id)
    _text(manifest.license, "license")
    _text(manifest.provenance, "provenance")
    names = set(manifest.sha256)
    if (
        not {"corpus.json", "queries.json"}
        <= names
        <= {"corpus.json", "queries.json", "review.json"}
    ):
        raise ValueError(
            "sha256 must cover corpus.json, queries.json and any declared review.json."
        )
    if "review.json" in names:
        _read(folder / "review.json", manifest.sha256["review.json"])

    documents: dict[str, Document] = {}
    families: dict[str, Split] = {}
    texts: set[str] = set()
    for doc_id, item in _read(folder / "corpus.json", manifest.sha256["corpus.json"]).items():
        _identifier(doc_id)
        doc = Document.model_validate(item, strict=True)
        _text(doc.title, "document title")
        _distinct(doc.text, texts, "document text")
        _register_family(families, doc.family, doc.split)
        documents[doc_id] = doc

    eligible: dict[str, set[str]] = {"development": set(), "held_out": set()}
    for doc_id, doc in documents.items():
        eligible[doc.split].add(doc_id)
    questions: dict[str, Question] = {}
    question_text: set[str] = set()
    for qid, item in _read(folder / "queries.json", manifest.sha256["queries.json"]).items():
        _identifier(qid)
        question = Question.model_validate(item, strict=True)
        _distinct(question.text, question_text, "question text")
        _text(question.kind, "question kind")
        _register_family(families, question.family, question.split)
        if question.judgments.keys() != eligible[question.split]:
            raise ValueError(f"{qid} must judge every document in its split and only that split.")
        if any(grade not in (0, 1, 2) for grade in question.judgments.values()):
            raise ValueError(f"{qid} has a relevance grade outside 0, 1, 2.")
        direct = {key for key, grade in question.judgments.items() if grade == 2}
        if question.kind == "unanswerable" and direct:
            raise ValueError(f"{qid} is unanswerable but has a directly answering document.")
        if question.evidence.keys() != direct:
            raise ValueError(f"{qid} requires exactly one excerpt for each grade-2 document.")
        for doc_id, excerpt in question.evidence.items():
            _text(excerpt, "evidence excerpt")
            if excerpt not in documents[doc_id].text:
                raise ValueError(f"{qid}/{doc_id} excerpt is absent from the source.")
        questions[qid] = question
    for split, pool in eligible.items():
        if not pool or not any(q.split == split for q in questions.values()):
            raise ValueError(f"The {split} split needs documents and queries.")

    return Corpus(
        dataset_id=manifest.dataset_id,
        revision=manifest.revision,
        license=manifest.license,
        provenance=manifest.provenance,
        digest=digest(manifest.model_dump()),
        documents=documents,
        queries=questions,
    )
