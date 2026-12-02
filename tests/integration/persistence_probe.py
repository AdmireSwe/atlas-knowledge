"""Publish before a database restart and verify the same publication from a new process."""

import argparse
import hashlib
import json
import os
import secrets
from pathlib import Path

from fastapi.testclient import TestClient

WORKSPACE = "90000000-0000-0000-0000-000000000001"
COLLECTION = "90000000-0000-0000-0000-000000000002"
DOCUMENT = f"/api/v1/workspaces/{WORKSPACE}/collections/{COLLECTION}/documents/restart-probe"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("write", "verify"))
    parser.add_argument("state", type=Path)
    args = parser.parse_args()
    state: Path = args.state

    token = secrets.token_urlsafe(32)
    credential = {
        "sha256": hashlib.sha256(token.encode()).hexdigest(),
        "principal": "persistence-probe",
        "grants": [{"workspace_id": WORKSPACE, "collection_id": COLLECTION}],
    }
    access_file = state.with_name("probe-access.json")
    access_file.write_text(json.dumps({"credentials": [credential]}), encoding="utf-8")
    os.environ["ATLAS_ACCESS_FILE"] = str(access_file)
    from atlas_knowledge.api import app

    with TestClient(app, headers={"Authorization": f"Bearer {token}"}) as client:
        if args.phase == "write":
            text = f"An archival note about the observatory. Receipt {secrets.token_hex(8)}."
            response = client.put(
                DOCUMENT, content=text.encode(), headers={"Content-Type": "text/plain"}
            )
            response.raise_for_status()
            assert response.json()["revision"] == 1

        current = client.get(DOCUMENT)
        current.raise_for_status()
        historical = client.get(f"{DOCUMENT}/revisions/1")
        historical.raise_for_status()
        snapshot = current.json()
        assert historical.json() == snapshot

        if args.phase == "write":
            assert snapshot["revision"] == 1
            assert snapshot["document_id"] and snapshot["version_id"]
            assert snapshot["digest"] == hashlib.sha256(text.encode()).hexdigest()
            assert snapshot["sections"][0]["text"] == text
            assert snapshot["chunks"]
            for chunk in snapshot["chunks"]:
                section = snapshot["sections"][chunk["section_ordinal"]]["text"]
                assert chunk["text"] and chunk["text"] == section[chunk["start"] : chunk["end"]]
            state.write_text(json.dumps(snapshot), encoding="utf-8")
            print("Saved the published revision, sections and chunk spans before recreation.")
        else:
            assert snapshot == json.loads(state.read_text(encoding="utf-8")), (
                "The persisted publication changed across database recreation."
            )
            print("Recovered the identical active and historical publication after recreation.")


if __name__ == "__main__":
    main()
