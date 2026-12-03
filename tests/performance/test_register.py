"""Known percentile arithmetic, content identity, schedules and failure/capacity semantics."""

import hashlib
import json
import runpy
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2] / "benchmarks/performance"
CORPUS = runpy.run_path(str(ROOT / "corpus.py"))
REPORT = runpy.run_path(str(ROOT / "report.py"))
CFG = json.loads((ROOT / "workload.json").read_bytes())


def test_public_load_corpus_matches_the_committed_pre_measurement_protocol() -> None:
    docs = [CORPUS["document"](i) for i in range(CFG["documents"])]
    assert len({k for k, body in docs}) == len({body for k, body in docs}) == 384
    assert sum(len(body) for k, body in docs) == 390161
    assert sum(len(body.split(b"\n\n")) for k, body in docs) == 2299
    assert CORPUS["corpus_digest"]() == CFG["corpus_sha256"]
    assert (
        hashlib.sha256((ROOT / "workload.json").read_bytes()).hexdigest()
        == REPORT["FROZEN_MANIFEST"]
    )
    assert len({CORPUS["query"](i) for i in range(16)}) == 8


def test_percentiles_use_sorted_linear_interpolation_and_reject_invalid_latencies() -> None:
    assert REPORT["distribution"]([10, 0, 20]) == {"n": 3, "p50": 10, "p95": 19, "p99": 19.8}
    for samples in ([], [float("nan")], [float("inf")], [-1]):
        with pytest.raises(ValueError):
            REPORT["distribution"](samples)


def observations() -> dict[str, Any]:
    """Test-only invented observations. No benchmark or model speed is inferred by this test."""
    row = {"status": 200, "valid": True, "wall_ms": 10.0, "stage_ms": {}}
    expected = {"ingest-c2": (1, 384), "embed-c2": (1, 384)}
    expected.update(
        {f"{s}-c{c}": (3, 16) for s in ("lexical", "semantic", "hybrid") for c in (1, 4)}
    )
    expected.update({"rerank-c1": (3, 4), "answer-c1": (3, 2)})
    batches: dict[str, list[dict[str, Any]]] = {
        cell: [
            {"seconds": 1.0, "requests": [{**row, "index": j * n + i} for i in range(n)]}
            for j in range(rounds)
        ]
        for cell, (rounds, n) in expected.items()
    }
    for i, emb in enumerate(batches["embed-c2"][0]["requests"]):
        emb["inferred_chunks"] = 6 if i else 1
    return {
        "corpus_sha256": CFG["corpus_sha256"],
        "manifest_sha256": REPORT["FROZEN_MANIFEST"],
        "environment": {
            "code_dirty": False,
            "code_revision": "a" * 40,
            "wheel_sha256": "b" * 64,
            "architecture": "x86_64",
            "db_image": CFG["database"],
            "models": {
                k: CFG[m]["sha256"]
                for k, m in (
                    ("spacy_sha256", "embedding"),
                    ("tinybert_sha256", "reranker"),
                    ("qwen_weights_sha256", "generator"),
                )
            },
        },
        "batches": batches,
        "warmups": {c: [row] for c in expected if c not in ("ingest-c2", "embed-c2")},
        "chunk_rounds": [{"chunks": 2299, "seconds": 0.01} for _ in range(5)],
        "gin_rebuild_ms": [2, 1, 3],
        "database": {
            "counts": {"documents": 384, "chunks": 2299, "embeddings": 2299},
            "database_bytes": 1000,
            "indexes": {"atlas_chunk_lexical_gin": 30},
            "tables": {"atlas_chunk_embedding": 120},
        },
        "resources": [
            {
                "monotonic_s": i * 2,
                "trees": {
                    n: {"cpu_seconds": i, "rss_bytes": 12} for n in ("api", "generator", "db")
                },
            }
            for i in range(4)
        ],
        "probes": {
            "admitted": {"status": 200},
            "limited": {"status": 429, "code": "request_limit", "retry_after": "60"},
            "timeout": {"status": 504, "code": "inference_timeout"},
        },
    }


def test_gate_counts_every_attempt_and_keeps_intentional_faults_separate() -> None:
    raw = observations()
    assert REPORT["summarize"](raw, CFG)["passed"]
    answer = raw["batches"]["answer-c1"][0]["requests"]
    answer[0].update(status=502, code="invalid_model_output", valid=False, wall_ms=1000)
    summary = REPORT["summarize"](raw, CFG)
    assert summary["passed"] and summary["cells"]["answer-c1"]["errors"] == 1
    assert summary["cells"]["answer-c1"]["wall_ms"]["n"] == 6
    assert summary["cells"]["answer-c1"]["success_rps"] == pytest.approx(5 / 3)
    answer[1].update(status=504, code="inference_timeout", valid=False)
    assert REPORT["summarize"](raw, CFG)["checks"]["answer-c1_errors"] is False
    raw["batches"]["hybrid-c4"][1]["requests"].pop()
    assert REPORT["summarize"](raw, CFG)["checks"]["hybrid-c4_schedule"] is False
    raw["probes"]["limited"]["retry_after"] = "0"
    assert REPORT["summarize"](raw, CFG)["checks"]["rate_limit_probe"] is False
