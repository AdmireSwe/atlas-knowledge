"""Access checks precede storage lookup and parsing for all document routes."""

import hashlib
import json
import secrets
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from atlas_knowledge.api import app

DOC = "/api/v1/workspaces/example/collections/manuals/documents/overview"


def test_unconfigured_document_service_keeps_health_available(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("ATLAS_ACCESS_FILE", raising=False)
    monkeypatch.delenv("ATLAS_DATABASE_URL", raising=False)
    with TestClient(app) as client:
        assert client.get("/api/v1/health").json() == {"status": "ok"}
        response = client.get(DOC)
        assert response.status_code == 401
        assert response.headers["WWW-Authenticate"] == "Bearer"
        assert client.get(DOC, headers={"Authorization": "Bearer example"}).status_code == 503


def test_invalid_grant_file_fails_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    token = secrets.token_hex(32)
    digest = hashlib.sha256(token.encode()).hexdigest()
    path = tmp_path / "access.json"
    monkeypatch.setenv("ATLAS_ACCESS_FILE", str(path))
    monkeypatch.delenv("ATLAS_DATABASE_URL", raising=False)
    grant = {"workspace_id": "example", "collection_id": "manuals"}
    record = {"principal": "reader", "sha256": digest, "grants": [grant]}
    with TestClient(app, headers={"Authorization": f"Bearer {token}"}) as client:
        assert client.get(DOC).status_code == 503
        path.write_text("{")
        assert client.get(DOC).status_code == 503
        path.write_text(json.dumps({"credentials": [record, record]}))
        assert client.get(DOC).status_code == 503
        path.write_text(
            json.dumps({"credentials": [{**record, "grants": [{**grant, "source": "oops"}]}]})
        )
        assert client.get(DOC).status_code == 503
        path.write_text(
            json.dumps({"credentials": [{**record, "grants": [{**grant, "sources": []}]}]})
        )
        assert client.put(DOC, content=b"ignored").status_code == 403
