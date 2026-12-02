"""Public HTTP ingestion contract, using a migrated, disposable PostgreSQL database."""

import hashlib
import json
import os
import secrets
from collections.abc import Iterator
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from atlas_knowledge.api import app

CORPUS = Path(__file__).parents[1] / "fixtures" / "parsing"


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    token = secrets.token_urlsafe(32)
    grants = [
        {"workspace_id": "west", "collection_id": "manuals"},
        {"workspace_id": "east", "collection_id": "manuals", "sources": ["visible"]},
    ]
    access = tmp_path / "access.json"
    access.write_text(
        json.dumps(
            {
                "credentials": [
                    {
                        "principal": "editor",
                        "sha256": hashlib.sha256(token.encode()).hexdigest(),
                        "grants": grants,
                    }
                ]
            }
        )
    )
    monkeypatch.setenv("ATLAS_ACCESS_FILE", str(access))
    monkeypatch.setenv("ATLAS_DATABASE_URL", os.environ["ATLAS_TEST_DATABASE_URL"])
    with TestClient(app, headers={"Authorization": f"Bearer {token}"}) as http:
        yield http


def address(source: str, workspace: str = "west", collection: str = "manuals") -> str:
    return f"/api/v1/workspaces/{workspace}/collections/{collection}/documents/{source}"


@pytest.mark.parametrize(
    ("specimen", "media_type"),
    [
        ("shelves.pdf", "application/pdf"),
        ("ledger.docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
        ("storage.md", "text/markdown"),
        ("dial.html", "text/html"),
        ("bell.txt", "text/plain"),
        ("parts.json", "application/json"),
    ],
)
def test_ingest_and_resolve(client: TestClient, specimen: str, media_type: str) -> None:
    url = address(uuid4().hex)
    payload = (CORPUS / specimen).read_bytes()
    headers = {"Content-Type": media_type}
    first = client.put(url, content=payload, headers=headers)
    assert first.status_code == 200, first.text
    published = first.json()
    assert published["revision"] == 1
    assert published["digest"] == hashlib.sha256(payload).hexdigest()
    assert published["media_type"] == media_type
    assert client.put(url, headers=headers, content=payload).json() == published
    current = client.get(url).json()
    assert client.get(url + "/revisions/1").json() == current
    assert current["document_id"] == published["document_id"]
    assert current["version_id"] == published["version_id"]
    assert current["chunks"] and current["sections"]
    for chunk in current["chunks"]:
        section = current["sections"][chunk["section_ordinal"]]
        assert section["text"][chunk["start"] : chunk["end"]] == chunk["text"]


def test_revisions_and_rejection_leave_the_active_document_intact(client: TestClient) -> None:
    url = address(uuid4().hex)
    headers = {"Content-Type": "text/plain"}
    first = client.put(url, headers=headers, content="Original entry.").json()
    original = client.get(url).json()
    changed = client.put(
        url, params={"expected_revision": 1}, headers=headers, content="New entry."
    )
    assert changed.status_code == 200
    second = changed.json()
    assert second["document_id"] == first["document_id"]
    assert second["version_id"] != first["version_id"]
    assert second["revision"] == 2
    assert client.put(url, headers=headers, content="Stale write.").status_code == 409
    assert (
        client.put(
            url + "?expected_revision=2", headers={"Content-Type": "application/json"}, content=b"{"
        ).status_code
        == 422
    )
    assert client.get(url).json()["revision"] == 2
    assert client.get(url + "/revisions/1").json() == original
    assert client.get(url + "/revisions/3").status_code == 404


def test_fail_closed_scope_and_source_grants(client: TestClient) -> None:
    source = uuid4().hex
    url = address(source)
    headers = {"Content-Type": "text/plain"}
    assert client.put(url, headers=headers, content=b"Scoped content.").status_code == 200
    for target in [
        address(source, "east"),
        address(source, collection="other"),
        address(source, "other"),
    ]:
        spoof = {**headers, "X-Workspace-Id": "west", "X-Principal": "editor"}
        assert client.get(target, headers=spoof).status_code == 403
        assert client.get(target + "/revisions/1", headers=spoof).status_code == 403
        assert client.put(target, headers=spoof, content=b"ignore").status_code == 403
    assert client.get(url, headers={"Authorization": "Bearer invalid"}).status_code == 401
    del client.headers["authorization"]
    assert client.put(url, headers=headers, content=b"ignore").status_code == 401
    assert client.get(url + "/revisions/1").status_code == 401


def test_revocation_applies_to_historical_reads(client: TestClient) -> None:
    url = address(uuid4().hex)
    assert client.put(url, headers={"Content-Type": "text/plain"}, content=b"Archive").is_success
    Path(os.environ["ATLAS_ACCESS_FILE"]).write_text('{"credentials":[]}')
    assert client.get(url).status_code == 401
    assert client.get(url + "/revisions/1").status_code == 401


def test_two_principals_with_the_same_source_key(client: TestClient) -> None:
    source = uuid4().hex
    west, east = address(source), address(source, "east")
    token = secrets.token_urlsafe(32)
    access = Path(os.environ["ATLAS_ACCESS_FILE"])
    policy = json.loads(access.read_text())
    policy["credentials"].append(
        {
            "sha256": hashlib.sha256(token.encode()).hexdigest(),
            "principal": "east-editor",
            "grants": [{"workspace_id": "east", "collection_id": "manuals", "sources": [source]}],
        }
    )
    access.write_text(json.dumps(policy))
    west_headers = {"Content-Type": "text/plain"}
    east_headers = {"Content-Type": "text/plain", "Authorization": f"Bearer {token}"}
    assert client.put(west, headers=west_headers, content=b"West room").is_success
    assert client.put(east, headers=east_headers, content=b"East room").is_success
    west_doc, east_doc = client.get(west).json(), client.get(east, headers=east_headers).json()
    assert west_doc["document_id"] != east_doc["document_id"]
    assert west_doc["sections"][0]["text"] == "West room"
    assert east_doc["sections"][0]["text"] == "East room"
    assert client.get(west + "/revisions/1", headers=east_headers).status_code == 403
    assert client.get(east + "/revisions/1").status_code == 403


def test_reindexing_changes_representation_but_preserves_version(client: TestClient) -> None:
    url = address(uuid4().hex)
    headers = {"Content-Type": "text/plain"}
    body = "Clockwork café adjustments.".encode()
    first = client.put(url, headers=headers, content=body).json()
    settings: dict[str, str | int] = {
        "expected_revision": 1,
        "strategy": "word",
        "size": 8,
        "overlap": 1,
    }
    revised = client.put(url, headers=headers, content=body, params=settings)
    assert revised.status_code == 200
    second = revised.json()
    assert second["revision"] == 2 and second["version_id"] == first["version_id"]
    assert second["profile"]["fingerprint"] != first["profile"]["fingerprint"]
    assert len(client.get(url).json()["chunks"]) > len(
        client.get(url + "/revisions/1").json()["chunks"]
    )
    assert client.put(url, headers=headers, content=body, params=settings).json() == second


def test_document_failures_and_streamed_limit(client: TestClient) -> None:
    url = address(uuid4().hex)
    for mime, data, status, code in [
        ("application/octet-stream", b"sample", 415, "unsupported_media_type"),
        ("application/json", b"{", 422, "malformed_document"),
        ("text/plain", b"   ", 422, "no_extractable_text"),
    ]:
        result = client.put(url, headers={"Content-Type": mime}, content=data)
        assert result.status_code == status and result.json()["code"] == code
    headers = {"Content-Type": "text/plain"}
    assert (
        client.put(url, headers=headers, content=b"x", params={"size": 3, "overlap": 3}).status_code
        == 422
    )
    wrong_charset = client.put(
        url,
        headers={"Content-Type": "text/plain; charset=utf-16"},
        content="Encoded text".encode("utf-16"),
    )
    assert wrong_charset.status_code == 415
    from atlas_knowledge.infrastructure.parsing import MAX_INPUT_BYTES

    part = b"x" * (64 * 1024)
    parts = (part for _ in range(MAX_INPUT_BYTES // len(part) + 1))
    response = client.put(url, headers=headers, content=parts)
    assert response.status_code == 413
    assert client.get(url).status_code == 404


def test_chunk_expansion_budget_preserves_the_active_publication(client: TestClient) -> None:
    url = address(uuid4().hex)
    headers = {"Content-Type": "text/plain"}
    assert client.put(url, headers=headers, content=b"Original").is_success
    before = client.get(url).json()
    response = client.put(
        url,
        headers=headers,
        content=b"a" * 9000,
        params={"size": 8192, "overlap": 8191, "expected_revision": 1},
    )
    assert response.status_code == 413
    assert response.json()["code"] == "chunk_limit_exceeded"
    assert client.get(url).json() == before


def test_role_downgrade_before_commit_rolls_back_publication(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from typing import Any

    from atlas_knowledge.domain.documents import IndexSnapshot
    from atlas_knowledge.infrastructure.storage import postgres

    policy = Path(os.environ["ATLAS_ACCESS_FILE"])
    record = json.loads(policy.read_text())
    url = address(uuid4().hex)
    headers = {"Content-Type": "text/plain"}
    assert client.put(url, headers=headers, content="First edition.").status_code == 200
    read = postgres.read_publication

    def downgrade(*args: Any, **kwargs: Any) -> IndexSnapshot:
        snapshot = read(*args, **kwargs)
        record["credentials"][0]["role"] = "reader"
        policy.write_text(json.dumps(record))
        return snapshot

    with monkeypatch.context() as patch:
        patch.setattr(postgres, "read_publication", downgrade)
        result = client.put(url + "?expected_revision=1", headers=headers, content="New edition.")
        assert result.status_code == 403
    original = client.get(url)
    assert original.status_code == 200
    assert original.json()["revision"] == 1
    assert client.get(url + "/revisions/2").status_code == 404
