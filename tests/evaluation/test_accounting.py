"""Arithmetic oracles for measured latency, token consumption and attributable costs."""

import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from atlas_knowledge.evaluation.accounting import account_usage, summarize_execution

type Row = dict[str, Any]
CARD = Path(__file__).parents[2] / "benchmarks/rate-cards/openai-2025-04-14.json"


def attempt() -> tuple[Row, Row]:
    card = json.loads(CARD.read_text())
    row = {
        "phase": "query",
        "status": "ok",
        "usage": {"input_tokens": 100, "cached_input_tokens": 25, "output_tokens": 20},
        "model": card["rates"][0]["model"],
        "wall_ms": 100,
        "latency_ms": {"retrieval": 20, "reranking": 10, "generation": 60},
        "embedding_applicable": False,
    }
    return row, card


def test_historical_pricing_does_not_double_count_cache_or_apply_to_other_deployments() -> None:
    row, card = attempt()
    data = account_usage(row, card)
    assert Decimal(data["generation_cost"]) == Decimal("0.0000645")  # 75*.40 + 25*.10 + 20*1.60
    assert data["tokens"]["embedding_tokens"] is None
    assert account_usage(row)["generation_cost"] is None
    local = {**row, "model": {**row["model"], "provider": "openai-compatible@local"}}
    assert account_usage(local, card)["generation_cost"] is None
    row["usage"]["cached_input_tokens"] = None
    assert account_usage(row, card)["generation_cost"] is None


def test_stages_and_timeouts_include_partial_failures_without_imputed_zero_samples() -> None:
    row, card = attempt()
    timeout = {
        **row,
        "status": "timeout",
        "latency_ms": {"retrieval": 20, "generation": 400},
        "usage": None,
        "wall_ms": 500,
    }
    err = {**row, "status": "error", "latency_ms": {}, "usage": None, "wall_ms": 10}
    out = summarize_execution([row, timeout, err], card)["query"]
    assert out["errors"] == 2 and out["timeouts"] == 1 and out["successes"] == 1
    assert out["error_rate"] == 2 / 3 and out["timeout_rate"] == 1 / 3
    assert out["latency_ms"]["wall"] == {"n": 3, "p50": 100, "p95": pytest.approx(460)}
    assert out["latency_ms"]["retrieval_including_reranking"] == {
        "n": 2,
        "p50": 25,
        "p95": pytest.approx(29.5),
    }
    assert out["successful_latency_ms"]["generation"] == {"n": 1, "p50": 60, "p95": 60}
    assert out["tokens"]["input_tokens"] == {
        "known": 1,
        "unknown": 2,
        "known_sum": 100,
        "total": None,
    }
    assert out["generation_cost"]["total"] is None
    assert Decimal(out["generation_cost"]["known_sum"]) == Decimal("0.0000645")


def test_phase_separation_and_known_vs_missing_embedding_costs() -> None:
    row, card = attempt()
    emb_id = {"provider": "fixture", "model": "embedded", "revision": "pinned"}
    card["rates"].append({"model": emb_id, "embedding": "1.00"})
    index = {
        "phase": "indexing",
        "status": "ok",
        "embedding_tokens": 2000,
        "embedding_model": {**emb_id, "dimensions": 384, "fingerprint": "index-space-id"},
    }
    query = {**row, "embedding_applicable": True, "embedding_model": emb_id, "embedding_tokens": 25}
    summary = summarize_execution([index, query], card)
    assert Decimal(summary["indexing"]["total_cost"]["total"]) == Decimal(".002")
    assert Decimal(summary["query"]["total_cost"]["total"]) == Decimal(".0000895")
    query["embedding_tokens"] = None
    summary = summarize_execution([query], card)
    assert summary["query"]["total_cost"]["total"] is None
    assert summary["indexing"]["latency_ms"]["wall"] == {"n": 0, "p50": None, "p95": None}
    assert summary["indexing"]["error_rate"] is None


@pytest.mark.parametrize("value", [-1, True, 0.5, 200])
def test_invalid_cache_accounting_rejected(value: object) -> None:
    row, card = attempt()
    row["usage"]["cached_input_tokens"] = value
    with pytest.raises(ValueError):
        account_usage(row, card)
