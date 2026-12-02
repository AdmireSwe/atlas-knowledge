"""Public retrieval validation and grant handling without a database or model."""

import hashlib
import json
import secrets
from collections.abc import Iterator
from pathlib import Path
from threading import BoundedSemaphore

import pytest
from fastapi.security import HTTPAuthorizationCredentials
from fastapi.testclient import TestClient

from atlas_knowledge.api import app
from atlas_knowledge.application.retrieval import EmbeddingProvider
from atlas_knowledge.domain.retrieval import AuthorizedScope, CollectionGrant
from atlas_knowledge.presentation import search
from atlas_knowledge.presentation.access import authorize_collections

SEARCH = "/api/v1/workspaces/example/search"
BUILD = "/api/v1/workspaces/example/collections/logs/documents/a/embeddings"


@pytest.fixture
def token(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    secret = secrets.token_urlsafe(32)
    grants = [
        {"workspace_id": "example", "collection_id": "logs", "sources": ["b"]},
        {"workspace_id": "example", "collection_id": "logs", "sources": ["a", "b"]},
        {"workspace_id": "example", "collection_id": "all", "sources": ["a"]},
        {"workspace_id": "example", "collection_id": "all"},
        {"workspace_id": "other", "collection_id": "logs"},
    ]
    path = tmp_path / "policy.json"
    path.write_text(
        json.dumps(
            {
                "credentials": [
                    {
                        "sha256": hashlib.sha256(secret.encode()).hexdigest(),
                        "principal": "reader",
                        "grants": grants,
                    }
                ]
            }
        )
    )
    monkeypatch.setenv("ATLAS_ACCESS_FILE", str(path))
    return secret


@pytest.fixture
def client(token: str, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    def unexpected_lookup(alias: str) -> EmbeddingProvider:
        pytest.fail(f"The provider resolver was called before validation or authorization: {alias}")

    monkeypatch.setitem(app.dependency_overrides, search.get_provider, lambda: unexpected_lookup)
    monkeypatch.setenv("ATLAS_DATABASE_URL", "postgresql://unused.invalid/atlas")
    with TestClient(app, headers={"Authorization": f"Bearer {token}"}) as http:
        yield http


def test_grants_union_sources_within_requested_workspace(token: str) -> None:
    auth = HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)
    assert authorize_collections("example", ["logs", "all"], auth) == AuthorizedScope(
        "example", (CollectionGrant("logs", ("a", "b")), CollectionGrant("all", None))
    )


@pytest.mark.parametrize(
    "extra",
    [
        {"collections": []},
        {"collections": ["logs", "logs"]},
        {"query": "   "},
        {"query": "q" * 4097},
        {"query": "a\x00b"},
        {"strategy": "hybrid"},
        {"strategy": "semantic"},
        {"limit": True},
        {"lexical_depth": 501},
        {"semantic_depth": 0},
        {"rrf_k": 0},
        {"metadata": {"title": 4}},
        {"metadata": {"key": "bad\x00value"}},
        {"principal": "owner"},
        {"scope": {"sources": ["secret"]}},
        {"base_url": "https://example.invalid"},
        {"embedding_profile": "https://example.invalid"},
    ],
)
def test_invalid_search_is_rejected(client: TestClient, extra: dict[str, object]) -> None:
    body = {"collections": ["logs"], "query": "weather", **extra}
    assert client.post(SEARCH, json=body).status_code == 422


def test_invalid_unicode_yields_json_error(client: TestClient) -> None:
    raw = b'{"query":"\\udc00","collections":["logs"]}'
    response = client.post(SEARCH, content=raw, headers={"Content-Type": "application/json"})
    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["body", "query"]


@pytest.mark.parametrize("route", [SEARCH, BUILD])
def test_limits_declared_and_streamed_json(client: TestClient, route: str) -> None:
    headers = {"Content-Type": "application/json"}
    declared = client.post(
        route, content=b"{}", headers={**headers, "Content-Length": str(1024 * 1024 + 1)}
    )
    assert declared.status_code == 413
    parts = iter([b" " * (512 * 1024), b" " * (512 * 1024), b"{}"])
    streamed = client.post(route, content=parts, headers=headers)
    assert streamed.status_code == 413


def test_scope_and_document_denials_precede_provider_resolution(client: TestClient) -> None:
    body = {"query": "q", "embedding_profile": "private", "strategy": "hybrid"}
    headers = {"X-Workspace": "other", "X-Principal": "owner"}
    assert (
        client.post(
            SEARCH, json={**body, "collections": ["logs", "x"]}, headers=headers
        ).status_code
        == 403
    )
    target = SEARCH.replace("example", "no-grant")
    assert client.post(target, json={**body, "collections": ["logs"]}).status_code == 403
    build = {"expected_revision": 1, "embedding_profile": "private"}
    assert (
        client.post(BUILD.replace("/a/", "/secret/"), json=build, headers=headers).status_code
        == 403
    )
    assert client.post(BUILD, json={"embedding_profile": "private"}).status_code == 422
    assert client.post(BUILD, json={**build, "expected_revision": False}).status_code == 422
    anonymous = {"Authorization": ""}
    response = client.post(SEARCH, json={**body, "collections": ["logs"]}, headers=anonymous)
    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"


def test_build_capacity_checked_before_profile_resolution(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    slots = BoundedSemaphore(1)
    monkeypatch.setattr(search, "build_slots", slots)
    with slots:
        response = client.post(BUILD, json={"expected_revision": 1, "embedding_profile": "local"})
    assert response.status_code == 429
    assert response.headers["Retry-After"] == "1"


def test_unknown_operator_alias_fails_without_exposing_configuration(
    token: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    profiles = tmp_path / "operator-profiles.json"
    private_endpoint = "https://private.example.invalid/v1"
    profiles.write_text(
        json.dumps(
            {
                "profiles": {
                    "operator-only": {
                        "kind": "openai-compatible",
                        "base_url": private_endpoint,
                        "model": "sample",
                        "revision": "immutable",
                        "dimensions": 2,
                    }
                }
            }
        )
    )
    monkeypatch.setenv("ATLAS_EMBEDDING_PROFILES_FILE", str(profiles))
    monkeypatch.setenv("ATLAS_DATABASE_URL", "postgresql://unused.invalid/atlas")
    request = {
        "strategy": "semantic",
        "collections": ["logs"],
        "query": "weather",
        "embedding_profile": "unknown",
    }
    with TestClient(app, headers={"Authorization": f"Bearer {token}"}) as client:
        for response in (
            client.post(SEARCH, json=request),
            client.post(BUILD, json={"embedding_profile": "unknown", "expected_revision": 1}),
        ):
            assert response.status_code == 503
            assert response.json()["code"] == "embedding_unavailable"
            assert "operator-only" not in response.text and private_endpoint not in response.text
