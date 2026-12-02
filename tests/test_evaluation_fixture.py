"""Exercise the same fixture-validation command that contributors and CI use."""

import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "benchmarks" / "reading-room-v1"


def check(folder: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "check-evaluation.py"), str(folder)],
        capture_output=True,
        text=True,
        check=False,
    )


def replace_queries(folder: Path, content: str) -> None:
    queries = folder / "queries.json"
    queries.write_text(content, encoding="utf-8")
    manifest = folder / "manifest.json"
    metadata = json.loads(manifest.read_text(encoding="utf-8"))
    metadata["sha256"]["queries.json"] = hashlib.sha256(queries.read_bytes()).hexdigest()
    manifest.write_text(json.dumps(metadata), encoding="utf-8")


def test_shipped_fixture_is_consistent() -> None:
    result = check(FIXTURE)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(
    ("old", "new", "error"),
    [
        ('"pickup-desk": 1', '"missing-doc": 1', "must judge every document"),
        ('"pickup-desk": 1', '"pickup-desk": true', "grade must be 0, 1 or 2"),
        ('"hold-shelf": 2', '"hold-shelf": 2, "hold-shelf": 2', "duplicate JSON key"),
        (
            "through two open days after its arrival notice",
            "missing excerpt",
            "missing from source",
        ),
    ],
)
def test_invalid_labels_fail_even_with_matching_hashes(
    tmp_path: Path, old: str, new: str, error: str
) -> None:
    folder = shutil.copytree(FIXTURE, tmp_path / "fixture")
    queries = folder / "queries.json"
    original = queries.read_text(encoding="utf-8")
    assert old in original
    replace_queries(folder, original.replace(old, new, 1))

    result = check(folder)
    assert result.returncode == 1
    assert error in result.stderr


def test_corpus_change_requires_an_updated_manifest(tmp_path: Path) -> None:
    folder = shutil.copytree(FIXTURE, tmp_path / "fixture")
    with (folder / "corpus.json").open("ab") as corpus:
        corpus.write(b"\n")
    result = check(folder)
    assert result.returncode == 1
    assert "corpus.json SHA-256 mismatch" in result.stderr


def test_unanswerable_query_has_no_reference_excerpts(tmp_path: Path) -> None:
    folder = shutil.copytree(FIXTURE, tmp_path / "fixture")
    documents = json.loads((folder / "corpus.json").read_text(encoding="utf-8"))
    query = {
        "question": "When was the reading room built?",
        "judgments": dict.fromkeys(documents, 0),
        "evidence": {},
    }
    replace_queries(folder, json.dumps({"year-built": query}))
    result = check(folder)
    assert result.returncode == 0, result.stderr


def test_nonstandard_json_number_is_rejected(tmp_path: Path) -> None:
    folder = shutil.copytree(FIXTURE, tmp_path / "fixture")
    manifest = folder / "manifest.json"
    original = manifest.read_text(encoding="utf-8")
    manifest.write_text(original.replace("{", '{"invalid": NaN,', 1), encoding="utf-8")
    result = check(folder)
    assert result.returncode == 1
    assert "NaN is not a valid JSON number" in result.stderr
