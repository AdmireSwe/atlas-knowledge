"""Verify publication, persisted fixture vectors and hybrid evidence in a new process."""

import argparse
import hashlib
import json
import os
import secrets
from collections.abc import Sequence
from pathlib import Path
from typing import Literal

from fastapi.testclient import TestClient

from atlas_knowledge.domain.retrieval import EmbeddingBatch, EmbeddingSpace
from atlas_knowledge.presentation.search import get_provider

WORKSPACE = "90000000-0000-0000-0000-000000000001"
COLLECTION = "90000000-0000-0000-0000-000000000002"
DOCUMENT = f"/api/v1/workspaces/{WORKSPACE}/collections/{COLLECTION}/documents/restart-probe"
SEARCH = f"/api/v1/workspaces/{WORKSPACE}/search"
FIRST_PASSAGE = "An archival note about the observatory."


class ProbeProvider:
    """Two hand-labelled directions solely for the persistence test."""

    space = EmbeddingSpace("test-only", "restart-probe", "1", 2)

    def __init__(self, *, allow_build: bool) -> None:
        self.allow_build = allow_build

    def embed(
        self, texts: Sequence[str], *, purpose: Literal["query", "document"]
    ) -> EmbeddingBatch:
        assert self.allow_build or purpose == "query", "Document embeddings must survive restart."
        vectors = tuple((1.0, 0.0) if "observatory" in text else (0.0, 1.0) for text in texts)
        return EmbeddingBatch(self.space, vectors)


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

    providers = {"restart-fixture": ProbeProvider(allow_build=args.phase == "write")}
    app.dependency_overrides[get_provider] = lambda: providers.__getitem__
    with TestClient(app, headers={"Authorization": f"Bearer {token}"}) as client:
        if args.phase == "write":
            text = f"{FIRST_PASSAGE} Receipt {secrets.token_hex(8)}."
            response = client.put(
                DOCUMENT,
                content=text.encode(),
                headers={"Content-Type": "text/plain"},
                params={"strategy": "fixed", "size": len(FIRST_PASSAGE), "overlap": 0},
            )
            response.raise_for_status()
            assert response.json()["revision"] == 1
            build = client.post(
                f"{DOCUMENT}/embeddings",
                json={"expected_revision": 1, "embedding_profile": "restart-fixture"},
            )
            build.raise_for_status()
            assert build.json()["chunk_count"] == 2 and not build.json()["reused"]

        current = client.get(DOCUMENT)
        current.raise_for_status()
        historical = client.get(f"{DOCUMENT}/revisions/1")
        historical.raise_for_status()
        snapshot = current.json()
        assert historical.json() == snapshot
        search = client.post(
            SEARCH,
            json={
                "query": "observatory",
                "collections": [COLLECTION],
                "strategy": "hybrid",
                "embedding_profile": "restart-fixture",
                "limit": 2,
            },
        )
        search.raise_for_status()
        ranking = search.json()
        assert [row["chunk_ordinal"] for row in ranking["inputs"]["lexical"]] == [0]
        assert [row["chunk_ordinal"] for row in ranking["inputs"]["semantic"]] == [0, 1]
        assert [row["chunk_ordinal"] for row in ranking["hits"]] == [0, 1]
        assert all(hit["document_id"] == snapshot["document_id"] for hit in ranking["hits"])
        assert [hit["text"] for hit in ranking["hits"]] == [c["text"] for c in snapshot["chunks"]]
        evidence = {"publication": snapshot, "hybrid": ranking}

        if args.phase == "write":
            assert snapshot["revision"] == 1
            assert snapshot["document_id"] and snapshot["version_id"]
            assert snapshot["digest"] == hashlib.sha256(text.encode()).hexdigest()
            assert snapshot["sections"][0]["text"] == text
            assert snapshot["chunks"]
            for chunk in snapshot["chunks"]:
                section = snapshot["sections"][chunk["section_ordinal"]]["text"]
                assert chunk["text"] and chunk["text"] == section[chunk["start"] : chunk["end"]]
            state.write_text(json.dumps(evidence), encoding="utf-8")
            print("Saved publication, chunk spans and hybrid ranking evidence before recreation.")
        else:
            assert evidence == json.loads(state.read_text(encoding="utf-8")), (
                "The persisted publication or hybrid ranking changed across database recreation."
            )
            print("Recovered the identical publication and hybrid evidence from persisted vectors.")


if __name__ == "__main__":
    main()
