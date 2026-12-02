"""Integrity checks for the installed operator's source-archive provenance."""

import hashlib
import io
import tarfile
from importlib.metadata import version
from pathlib import Path

import pytest

from atlas_knowledge.sdk import EvaluationError
from atlas_knowledge.sdk.operator import _release_environment


def archive_for_package(target: Path, changed: bool) -> str:
    root = Path(__file__).resolve().parents[2]
    prefix = f"atlas-knowledge-{version('atlas-knowledge')}"
    with tarfile.open(target, "w:gz", pax_headers={"comment": "a" * 40}) as archive:
        archive.add(root / "uv.lock", arcname=prefix + "/uv.lock")
        for path in sorted((root / "src/atlas_knowledge").rglob("*")):
            if not path.is_file() or "__pycache__" in path.parts:
                continue
            name = prefix + "/" + path.relative_to(root).as_posix()
            if changed and path.name == "api.py":
                data = b"# Other package\n"
                meta = tarfile.TarInfo(name)
                meta.size = len(data)
                archive.addfile(meta, io.BytesIO(data))
            else:
                archive.add(path, arcname=name)
    return hashlib.sha256(target.read_bytes()).hexdigest()


def test_verified_release_archive_matches_installed_code_and_records_lock(tmp_path: Path) -> None:
    target = tmp_path / "release-source.tar.gz"
    digest = archive_for_package(target, False)
    evidence = _release_environment(target, digest)
    assert evidence["code_revision"] == "a" * 40 and evidence["code_dirty"] is False
    assert evidence["source_archive_sha256"] == digest
    assert (
        evidence["uv_lock_sha256"]
        == hashlib.sha256(
            (Path(__file__).resolve().parents[2] / "uv.lock").read_bytes()
        ).hexdigest()
    )
    with pytest.raises(EvaluationError, match="checksum mismatch"):
        _release_environment(target, "f" * 64)


def test_authenticated_source_archive_rejects_mismatched_installed_code(tmp_path: Path) -> None:
    target = tmp_path / "release-source.tar.gz"
    digest = archive_for_package(target, True)
    with pytest.raises(EvaluationError, match="Installed package differs"):
        _release_environment(target, digest)
