"""HTTP bounds, authorization, error mapping and capacity before external inference."""

import hashlib
import json
import secrets
from collections.abc import Iterator
from pathlib import Path
from threading import BoundedSemaphore
from typing import Never

import pytest
from fastapi.testclient import TestClient

from atlas_knowledge.api import app
from atlas_knowledge.application.answering import (
    AccessChanged,
    InferenceTimeout,
    InvalidModelOutput,
    ProviderUnavailable,
)
from atlas_knowledge.presentation import answers

WORKSPACE = "/api/v1/workspaces/study/"
ANSWER = WORKSPACE + "answers"
RERANK = WORKSPACE + "rerank"
QUERY = {"collections": ["archive"], "query": "Where did the expedition start?"}


@pytest.fixture
def http(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    token = secrets.token_urlsafe(32)
    grants = [{"workspace_id": "study", "collection_id": "archive", "sources": ["journal"]}]
    policy = tmp_path / "policy.json"
    policy.write_text(
        json.dumps(
            {
                "credentials": [
                    {
                        "sha256": hashlib.sha256(token.encode()).hexdigest(),
                        "principal": "reader",
                        "grants": grants,
                    }
                ]
            }
        )
    )
    monkeypatch.setenv("ATLAS_ACCESS_FILE", str(policy))
    monkeypatch.delenv("ATLAS_DATABASE_URL", raising=False)

    def unexpected(alias: str) -> Never:
        pytest.fail(f"Model profile {alias} was resolved before access and request checks.")

    for resolver in (answers.get_generator, answers.get_reranker):
        monkeypatch.setitem(app.dependency_overrides, resolver, lambda: unexpected)
    with TestClient(app, headers={"Authorization": f"Bearer {token}"}) as client:
        yield client


@pytest.mark.parametrize(
    ("route", "profile"),
    [(RERANK, {"reranker_profile": "local"}), (ANSWER, {"generation_profile": "local"})],
)
def test_inference_requires_server_grants(
    http: TestClient, route: str, profile: dict[str, str]
) -> None:
    body = {**QUERY, **profile}
    anonymous = http.post(route, json=body, headers={"Authorization": ""})
    assert anonymous.status_code == 401
    assert anonymous.headers["WWW-Authenticate"] == "Bearer"
    denied = http.post(
        route,
        json={**body, "collections": ["archive", "private"]},
        headers={"X-Principal": "owner"},
    )
    assert denied.status_code == 403
    assert http.post(route.replace("/study/", "/other/"), json=body).status_code == 403


@pytest.mark.parametrize(
    ("route", "options"),
    [
        (RERANK, {}),
        (ANSWER, {}),
        (RERANK, {"reranker_profile": "local", "rerank_depth": 33}),
        (RERANK, {"reranker_profile": "local", "generation_profile": "other"}),
        (ANSWER, {"generation_profile": "local", "rerank_depth": 0}),
        (ANSWER, {"generation_profile": "local", "max_passages": 17}),
        (ANSWER, {"generation_profile": "local", "max_context_chars": 0}),
        (ANSWER, {"generation_profile": "local", "max_output_tokens": 2049}),
        (ANSWER, {"generation_profile": "local", "max_output_tokens": True}),
        (ANSWER, {"generation_profile": "local", "temperature": 2.01}),
        (ANSWER, {"generation_profile": "local", "strategy": "hybrid"}),
        (ANSWER, {"generation_profile": "local", "citations": [{"source_key": "private"}]}),
        (ANSWER, {"generation_profile": "local", "system_prompt": "caller supplied"}),
        (ANSWER, {"generation_profile": "https://example.invalid"}),
    ],
)
def test_invalid_inference_requests_are_rejected(
    http: TestClient, route: str, options: dict[str, object]
) -> None:
    response = http.post(route, json={**QUERY, **options})
    assert response.status_code == 422
    assert response.headers["X-Atlas-Pre-Inference-Rejection"] == "1"


@pytest.mark.parametrize("route", [ANSWER, RERANK])
def test_bounded_streaming_body_on_both_routes(http: TestClient, route: str) -> None:
    data = iter([b" " * (512 * 1024), b" " * (512 * 1024), b"{}"])
    response = http.post(route, content=data, headers={"Content-Type": "application/json"})
    assert response.status_code == 413
    assert response.headers["X-Atlas-Pre-Inference-Rejection"] == "1"


@pytest.mark.parametrize(
    ("failure", "status", "code"),
    [
        (InvalidModelOutput, 502, "invalid_model_output"),
        (ProviderUnavailable, 503, "provider_unavailable"),
        (InferenceTimeout, 504, "inference_timeout"),
        (AccessChanged, 403, "access_changed"),
    ],
)
def test_provider_errors_are_distinct_and_redacted(
    http: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    failure: type[Exception],
    status: int,
    code: str,
) -> None:
    def broken(alias: str) -> Never:
        raise failure("provider-internal/private-document/credential")

    monkeypatch.setitem(app.dependency_overrides, answers.get_generator, lambda: broken)
    response = http.post(ANSWER, json={**QUERY, "generation_profile": "local"})
    assert response.status_code == status
    assert response.json()["code"] == code
    assert response.headers["Cache-Control"] == "no-store"
    assert "X-Atlas-Pre-Inference-Rejection" not in response.headers
    assert "private-document" not in response.text


def test_capacity_is_shared_between_both_routes(
    http: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    slots = BoundedSemaphore(1)
    monkeypatch.setattr(answers, "inference_slots", slots)
    with slots:
        for route, profile in ((RERANK, "reranker_profile"), (ANSWER, "generation_profile")):
            response = http.post(route, json={**QUERY, profile: "busy"})
            assert response.status_code == 429
            assert response.headers["Retry-After"] == "1"
            assert response.headers["X-Atlas-Pre-Inference-Rejection"] == "1"
