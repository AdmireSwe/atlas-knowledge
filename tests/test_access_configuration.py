"""Access checks at generation dispatch must also finish on invalid operator configuration."""

import os
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials

from atlas_knowledge.presentation.access import MAX_ACCESS_FILE_BYTES, resolve_credential


@pytest.mark.parametrize("kind", ["oversized", "fifo"])
def test_access_file_fails_closed(
    kind: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = tmp_path / "access"
    if kind == "fifo":
        os.mkfifo(config)
    else:
        with config.open("wb") as stream:
            stream.truncate(MAX_ACCESS_FILE_BYTES + 1)
    monkeypatch.setenv("ATLAS_ACCESS_FILE", str(config))
    with pytest.raises(HTTPException) as raised:
        resolve_credential(HTTPAuthorizationCredentials(scheme="Bearer", credentials="local"))
    assert raised.value.status_code == 503
