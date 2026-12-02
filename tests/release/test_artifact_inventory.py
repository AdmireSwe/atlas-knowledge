"""Reject mixed revisions, image inventories and incomplete candidate directories."""

import json
import runpy
import subprocess
from pathlib import Path
from typing import Any

import pytest

release = runpy.run_path(str(Path(__file__).resolve().parents[2] / "scripts/release_manifest.py"))
REVISION = "a" * 40
IMAGE = "sha256:" + "1" * 64


def test_unlisted_or_missing_artifacts_fail_before_hashing(tmp_path: Path) -> None:
    for name in release["filenames"]("0.1.0"):
        (tmp_path / name).touch()
    unexpected = tmp_path / "private.env"
    unexpected.touch()
    with pytest.raises(ValueError, match="artifact set"):
        release["inventory"](tmp_path, "0.1.0", REVISION)
    unexpected.unlink()
    (tmp_path / "python.cdx.json").unlink()
    with pytest.raises(ValueError, match="artifact set"):
        release["inventory"](tmp_path, "0.1.0", REVISION)


def test_image_digest_and_revision_must_match(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    inspected = {
        "Id": IMAGE,
        "Os": "linux",
        "Architecture": "amd64",
        "Config": {
            "Labels": {
                "org.opencontainers.image.revision": REVISION,
                "org.opencontainers.image.version": "0.1.0",
            }
        },
    }

    def inspect(command: list[str]) -> bytes:
        assert command == ["docker", "image", "inspect", "atlas-knowledge-api:0.1.0"]
        return json.dumps([inspected]).encode()

    monkeypatch.setattr(subprocess, "check_output", inspect)
    props: dict[str, Any] = {"name": "aquasecurity:trivy:ImageID", "value": IMAGE}
    bom = {"metadata": {"component": {"properties": [props]}}}
    path = tmp_path / "image-api.cdx.json"
    path.write_text(json.dumps(bom))
    assert release["image_record"](tmp_path, "api", "0.1.0", REVISION)["config_digest"] == IMAGE
    with pytest.raises(ValueError, match="source labels"):
        release["image_record"](tmp_path, "api", "0.1.0", "b" * 40)
    props["value"] = "sha256:" + "2" * 64
    path.write_text(json.dumps(bom))
    with pytest.raises(ValueError, match="inventory"):
        release["image_record"](tmp_path, "api", "0.1.0", REVISION)
