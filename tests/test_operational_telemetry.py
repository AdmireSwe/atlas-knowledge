"""Operational metadata stays bounded and private on both ordinary and failing requests."""

import hashlib
import json
import logging
from pathlib import Path
from typing import Never
from uuid import UUID

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from atlas_knowledge.api import app
from atlas_knowledge.telemetry import install_telemetry, validate_rate_card_file


def test_http_diagnostics_omit_input_and_unhandled_error(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    api = FastAPI()

    @api.get("/samples/{name}", response_model=None)
    def failure(name: str) -> Never:
        raise ValueError(f"private-exception {name}")

    install_telemetry(api)
    logger = logging.getLogger("atlas.operations")
    monkeypatch.setattr(logger, "handlers", [caplog.handler])
    with TestClient(api) as client:
        response = client.get(
            "/samples/private-path?private-query",
            headers={
                "Authorization": "Bearer private-token",
                "X-Execution-ID": "private-execution",
            },
        )
    assert response.status_code == 500
    UUID(response.headers["X-Correlation-ID"])
    UUID(response.headers["X-Execution-ID"])
    (record,) = (r.getMessage() for r in caplog.records if r.name == logger.name)
    assert "private-" not in record and "private-" not in response.text
    event = json.loads(record)
    assert event["route"] == "/samples/{name}" and event["error_code"] == "internal_error"
    assert event["execution_id"] == response.headers["X-Execution-ID"]
    assert all(v is None for v in event["stage_latency_ms"].values())


def test_metrics_require_admin_and_return_process_counters(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    policy = tmp_path / "access.json"
    policy.write_text(
        json.dumps(
            {
                "credentials": [
                    {
                        "sha256": hashlib.sha256(token.encode()).hexdigest(),
                        "role": role,
                        "principal": role,
                        "grants": [],
                    }
                    for token, role in [("test-reader", "reader"), ("test-admin", "admin")]
                ]
            }
        )
    )
    monkeypatch.setenv("ATLAS_ACCESS_FILE", str(policy))
    path = "/api/v1/admin/metrics"
    with TestClient(app) as client:
        assert client.get(path).status_code == 401
        assert client.get(path, headers={"Authorization": "Bearer test-reader"}).status_code == 403
        response = client.get(path, headers={"Authorization": "Bearer test-admin"})
        metrics = response.json()
        assert response.status_code == 200 and metrics["active_requests"] >= 1
        assert (
            metrics["completed_requests"]["401"] >= 1 and metrics["completed_requests"]["403"] >= 1
        )
        assert metrics["process_cpu_seconds"] >= 0 and metrics["process_peak_rss_bytes"] > 0
        assert response.headers["Cache-Control"] == "no-store"
        policy.write_text('{"credentials":[]}')
        assert client.get(path, headers={"Authorization": "Bearer test-admin"}).status_code == 401


def test_malformed_rate_card_fails_preflight(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    card = tmp_path / "rates.json"
    monkeypatch.setenv("ATLAS_RATE_CARD_FILE", str(card))
    for bad in (b'{"source": "private-sentinel"}', b"[]", b"not-json"):
        card.write_bytes(bad)
        with pytest.raises(ValueError, match="Invalid operational rate card"):
            validate_rate_card_file()


def test_index_and_query_embedding_batches_have_distinct_attribution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from collections.abc import Sequence
    from typing import Literal

    from atlas_knowledge.application.embeddings import validated_embedding_batch
    from atlas_knowledge.domain.retrieval import EmbeddingBatch, EmbeddingSpace

    class FixtureProvider:
        space = EmbeddingSpace("local-fixture", "test-model", "1", 2)

        def embed(
            self, texts: Sequence[str], *, purpose: Literal["query", "document"]
        ) -> EmbeddingBatch:
            tokens = 4 if purpose == "document" else None
            return EmbeddingBatch(self.space, ((1.0, 0.0),), tokens)

    card = tmp_path / "rates.json"
    card.write_text(
        json.dumps(
            {
                "as_of": "2026-11-19",
                "currency": "EUR",
                "unit": "million_tokens",
                "source": "fixture",
                "rates": [
                    {
                        "model": {
                            "provider": "local-fixture",
                            "model": "test-model",
                            "revision": "1",
                        },
                        "embedding": "0.5",
                    }
                ],
            }
        )
    )
    monkeypatch.setenv("ATLAS_RATE_CARD_FILE", str(card))
    logger = logging.getLogger("atlas.operations")
    monkeypatch.setattr(logger, "handlers", [caplog.handler])
    api = FastAPI()
    install_telemetry(api)

    @api.get("/run")
    def run() -> None:
        provider = FixtureProvider()
        validated_embedding_batch(provider, ["sensitive passage"], purpose="document")
        validated_embedding_batch(provider, ["private question"], purpose="query")

    with TestClient(api) as client:
        response = client.get("/run")
    assert response.status_code == 200
    records = [json.loads(r.getMessage()) for r in caplog.records if r.name == logger.name]
    index, query, complete = records
    assert index["stage"] == "index_embedding" and index["estimated_cost"] == "0.000002"
    assert index["currency"] == "EUR" and index["tokens"]["embedding_tokens"] == 4
    assert query["stage"] == "query_embedding" and query["estimated_cost"] is None
    assert (
        query["tokens"]["embedding_tokens"] is None
        and query["model_sha256"] == index["model_sha256"]
    )
    assert complete["execution_id"] == query["execution_id"] == index["execution_id"]
    assert "sensitive passage" not in str(records) and "private question" not in str(records)
