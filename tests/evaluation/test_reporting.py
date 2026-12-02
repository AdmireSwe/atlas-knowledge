"""Integrity checks for the aggregate and the local operator client."""

import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import pytest

from atlas_knowledge.evaluation.contracts import Matrix, digest
from atlas_knowledge.evaluation.dataset import load_corpus
from atlas_knowledge.evaluation.report import build_report
from atlas_knowledge.evaluation.runtime import LocalAPI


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
