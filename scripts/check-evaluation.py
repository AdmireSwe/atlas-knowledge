"""Verify the integrity and relevance judgments of a version 1 evaluation fixture."""

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Never

DEFAULT_DATASET = Path(__file__).resolve().parents[1] / "benchmarks" / "reading-room-v1"


def unique_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key {key!r}")
        result[key] = value
    return result


def reject_nonfinite(value: str) -> Never:
    raise ValueError(f"{value} is not a valid JSON number")


def mapping(value: object, field: str, *, allow_empty: bool = False) -> dict[str, object]:
    if not isinstance(value, dict):
        raise ValueError(f"{field} must be an object")
    if not value and not allow_empty:
        raise ValueError(f"{field} must be a nonempty object")
    return value


def nonempty_text(value: object, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be nonempty text")
    return value


def read_object(path: Path, expected_digest: object = None) -> dict[str, object]:
    data = path.read_bytes()
    if expected_digest is not None and hashlib.sha256(data).hexdigest() != expected_digest:
        raise ValueError(f"{path.name} SHA-256 mismatch")
    try:
        value = json.loads(
            data.decode("utf-8"), object_pairs_hook=unique_fields, parse_constant=reject_nonfinite
        )
        return mapping(value, path.name)
    except ValueError as exc:
        raise ValueError(f"{path.name}: {exc}") from exc


def validate(folder: Path) -> tuple[int, int]:
    manifest = read_object(folder / "manifest.json")
    version = manifest.get("schema_version")
    if type(version) is not int or version != 1:
        raise ValueError("unsupported schema_version")
    revision = manifest.get("revision")
    if type(revision) is not int or revision < 1:
        raise ValueError("revision must be a positive integer")
    for field in ("dataset_id", "split", "license", "provenance"):
        nonempty_text(manifest.get(field), field)

    hashes = mapping(manifest.get("sha256"), "sha256")
    if hashes.keys() != {"corpus.json", "queries.json"}:
        raise ValueError("sha256 must cover corpus.json and queries.json")
    corpus = read_object(folder / "corpus.json", nonempty_text(hashes["corpus.json"], "sha256"))
    queries = read_object(folder / "queries.json", nonempty_text(hashes["queries.json"], "sha256"))

    texts: dict[str, str] = {}
    for doc_id, item in corpus.items():
        nonempty_text(doc_id, "document ID")
        document = mapping(item, doc_id)
        nonempty_text(document.get("title"), f"{doc_id}.title")
        texts[doc_id] = nonempty_text(document.get("text"), f"{doc_id}.text")

    for query_id, item in queries.items():
        nonempty_text(query_id, "query ID")
        query = mapping(item, query_id)
        nonempty_text(query.get("question"), f"{query_id}.question")
        judgments = mapping(query.get("judgments"), f"{query_id}.judgments")
        if judgments.keys() != texts.keys():
            raise ValueError(f"{query_id} must judge every document in the corpus exactly once")
        for doc_id, grade in judgments.items():
            if type(grade) is not int or grade not in (0, 1, 2):
                raise ValueError(f"{query_id}/{doc_id} grade must be 0, 1 or 2")
        evidence = mapping(query.get("evidence"), f"{query_id}.evidence", allow_empty=True)
        if evidence.keys() != {doc_id for doc_id, grade in judgments.items() if grade == 2}:
            raise ValueError(f"{query_id} requires an excerpt for each directly answering document")
        for doc_id, value in evidence.items():
            excerpt = nonempty_text(value, f"{query_id}/{doc_id}.evidence")
            if excerpt not in texts[doc_id]:
                raise ValueError(f"{query_id}/{doc_id} excerpt missing from source")

    return len(texts), len(queries)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", nargs="?", type=Path, default=DEFAULT_DATASET)
    args = parser.parse_args()
    try:
        documents, queries = validate(args.dataset)
    except (OSError, ValueError) as exc:
        print(f"Invalid evaluation fixture: {exc}", file=sys.stderr)
        return 1
    judgments = documents * queries
    print(f"Validated {documents} documents, {queries} queries and {judgments} judgments.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
