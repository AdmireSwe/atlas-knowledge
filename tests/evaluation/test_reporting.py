"""Integrity checks for the aggregate and the local operator client."""

import json
import threading
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import pytest

from atlas_knowledge.evaluation.contracts import Matrix, digest
from atlas_knowledge.evaluation.dataset import load_corpus
from atlas_knowledge.evaluation.report import build_report
from atlas_knowledge.evaluation.runtime import LocalAPI


@pytest.mark.parametrize(
    ("http_status", "error", "trace", "empty_evidence", "applicable"),
    [
        (500, "http_500", None, None, True),
        (502, "invalid_model_output", None, None, True),
        (403, "http_403", None, None, True),
        (429, "http_429", None, None, True),
        (422, "http_422", None, None, True),
        (413, "http_413", None, None, True),
        (503, "provider_unavailable", None, None, True),
        (None, "client_transport_error", None, None, True),
        (None, "client_timeout", None, None, True),
        (502, "incomplete_index", None, None, True),
        (502, "invalid_model_output", {"stage": "generation"}, None, True),
        (502, "invalid_model_output", {"stage": "reranking"}, None, False),
        (409, "incomplete_index", None, None, False),
        (503, "embedding_unavailable", None, None, False),
        (503, "embedding_timeout", None, None, False),
        (503, "storage_unavailable", None, None, False),
        (413, "answer_request_too_large", None, None, False),
        (422, "answer_request_invalid", None, None, False),
        (429, "answer_capacity_exhausted", None, None, False),
        (200, None, None, True, False),
        (200, None, None, False, True),
    ],
)
def test_missing_generation_usage_cannot_erase_a_possible_paid_request(
    http_status: int | None,
    error: str | None,
    trace: dict[str, Any] | None,
    empty_evidence: bool | None,
    applicable: bool,
) -> None:
    base = Path(__file__).parents[2] / "benchmarks"
    corpus = load_corpus(base / "field-manual-v1")
    matrix = Matrix.model_validate_json((base / "field-manual-v1/matrix.json").read_bytes())
    card = json.loads((base / "rate-cards/openai-2025-04-14.json").read_text())
    generator = card["rates"][0]["model"]
    queries = [key for key, question in corpus.queries.items() if question.split == "development"]
    observations: list[dict[str, Any]] = [
        {
            "variant": variant.name,
            "query_id": key,
            "http_status": 429,
            "error_code": "answer_capacity_exhausted",
            "response": None,
            "wall_ms": 3.0,
        }
        for variant in matrix.variants
        for key in queries
    ]
    lexical = [r for r in observations if r["variant"] == "lexical"]
    # A paid, metered generation with invalid final output must still enter the subtotal.
    lexical[0].update(
        http_status=502,
        error_code="invalid_model_output",
        failure_trace={
            "stage": "generation",
            "model": generator,
            "usage": {"input_tokens": 100, "cached_input_tokens": 25, "output_tokens": 20},
        },
    )
    target = lexical[1]
    target.update(http_status=http_status, error_code=error, failure_trace=trace)
    if http_status == 200:
        target["response"] = {
            "status": "insufficient_evidence",
            "claims": [],
            "evidence": [] if empty_evidence else [{"evidence_id": "E1"}],
            "configuration": {"generator": generator},
            "retrieval": {"hits": []},
        }
    else:
        target.update(
            probe_wall_ms=1.0,
            probe_error_code=None,
            retrieval_probe={"retrieval": {"hits": []}, "reranked": None},
        )
    semantic = [r for r in observations if r["variant"] == "semantic-static"]
    semantic[0].update(
        {**target, "variant": "semantic-static", "query_id": semantic[0]["query_id"]}
    )
    for row, probe_error in zip(semantic[1:3], ("http_408", "http_504"), strict=True):
        row.update(probe_wall_ms=10.0, probe_error_code=probe_error, retrieval_probe=None)
    report = build_report(
        {
            "matrix": matrix.model_dump(),
            "matrix_digest": digest(matrix.model_dump()),
            "config_digest": "test",
            "dataset_digest": corpus.digest,
            "split": "development",
            "observations": observations,
            "indexing": [],
        },
        corpus,
        rate_card=card,
    )
    summary = report["variants"]["lexical"]["execution"]["query"]
    for field, measured in (
        ("input_tokens", 100),
        ("cached_input_tokens", 25),
        ("output_tokens", 20),
    ):
        assert summary["tokens"][field] == {
            "known_sum": measured,
            "known": 1,
            "unknown": int(applicable),
            "total": None if applicable else measured,
        }
    for field in ("generation_cost", "total_cost"):
        cost = summary[field]
        assert (cost["known"], cost["unknown"]) == (1, int(applicable))
        assert Decimal(cost["known_sum"]) == Decimal("0.0000645")
        assert cost["total"] == (None if applicable else cost["known_sum"])
    row = next(
        r
        for r in report["queries"]
        if (r["variant"], r["query_id"]) == ("lexical", target["query_id"])
    )
    assert row["query_accounting"]["generation_cost"] is None
    probes = report["variants"]["lexical"]["retrieval_probes"]
    assert probes["attempts"] == int(http_status != 200)
    assert probes["generation_cost"]["known"] == probes["generation_cost"]["unknown"] == 0
    vec = report["variants"]["semantic-static"]
    early_rejection = error in (
        "answer_request_too_large",
        "answer_request_invalid",
        "answer_capacity_exhausted",
    )
    assert vec["execution"]["query"]["tokens"]["embedding_tokens"]["unknown"] == int(
        not early_rejection
    )
    diagnostic = vec["retrieval_probes"]
    assert diagnostic["timeouts"] == 2 and diagnostic["errors"] == 2
    assert diagnostic["tokens"]["embedding_tokens"]["unknown"] == diagnostic["attempts"]
    assert diagnostic["generation_cost"]["unknown"] == 0


def test_server_error_keeps_a_query_and_ranking_probe() -> None:
    base = Path(__file__).parents[2] / "benchmarks/field-manual-v1"
    matrix = Matrix.model_validate_json((base / "matrix.json").read_bytes())
    corpus = load_corpus(base)
    queries = {k: q for k, q in corpus.queries.items() if q.split == "held_out"}
    observations: list[dict[str, Any]] = []
    for v in matrix.variants:
        for qid, q in queries.items():
            items = [{"source_key": key} for key, grade in q.judgments.items() if grade == 2]
            observations.append(
                {
                    "variant": v.name,
                    "query_id": qid,
                    "response": None,
                    "http_status": 504,
                    "wall_ms": 100.0,
                    "error_code": "inference_timeout",
                    "failure_trace": {"stage": "generation", "latency_ms": {"generation": 99}},
                    "retrieval_probe": {
                        "retrieval": {"hits": items},
                        "reranked": items if v.reranker else None,
                    },
                }
            )
    raw = {
        "matrix": matrix.model_dump(),
        "matrix_digest": digest(matrix.model_dump()),
        "config_digest": "unit",
        "dataset_digest": corpus.digest,
        "split": "held_out",
        "observations": observations,
        "indexing": [],
    }
    report = build_report(raw, corpus)
    result = report["variants"]["lexical"]
    assert result["retrieval"]["recall_at_k"] == 1
    assert result["answer"]["answer_coverage"]["value"] == 0
    assert result["execution"]["query"]["timeouts"] == len(queries)
    assert result["execution"]["query"]["tokens"]["output_tokens"]["total"] is None
    observations[0]["retrieval_probe"] = None
    if 2 not in queries[observations[0]["query_id"]].judgments.values():
        next(r for r in observations if 2 in queries[r["query_id"]].judgments.values())[
            "retrieval_probe"
        ] = None
    assert build_report(raw, corpus)["variants"]["lexical"]["retrieval"]["recall_at_k"] is None
    observations.append(observations[0])
    with pytest.raises(ValueError, match="cell"):
        build_report(raw, corpus)


def test_loopback_api_ignores_outbound_proxy_configuration(monkeypatch: pytest.MonkeyPatch) -> None:
    received = []

    class LocalRoute(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            received.append(self.path)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"ok":true}')

        def log_message(self, fmt: str, *args: object) -> None:
            pass

    monkeypatch.setenv("http_proxy", "http://127.0.0.1:1")
    monkeypatch.setenv("no_proxy", "")
    with HTTPServer(("127.0.0.1", 0), LocalRoute) as server:
        worker = threading.Thread(target=server.serve_forever)
        worker.start()
        try:
            api = LocalAPI(f"http://127.0.0.1:{server.server_port}")
            assert api.request(
                "GET", "/local", headers={"Authorization": "Bearer example"}
            ).json() == {"ok": True}
            assert received == ["/local"]
        finally:
            server.shutdown()
            worker.join()
