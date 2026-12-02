"""Independent replay and usage oracles, including cases with unchanged aggregate metrics."""

import copy
import gzip
import json
import runpy
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
VERIFY = runpy.run_path(str(ROOT / "scripts/verify-benchmark.py"))
type Row = dict[str, Any]


def executions() -> tuple[Row, Row]:
    candidate = {
        "rank": 1,
        "score": 0.5,
        "source_key": "a",
        "document_id": "4cd22baf-6594-4306-9cf5-d226bed3bdf0",
        "chunk_ordinal": 0,
        "metadata": {"label": "internal only"},
    }
    retrieval = {
        "inputs": {"lexical": [], "semantic": [candidate.copy()]},
        "hits": [candidate.copy()],
    }
    response = {
        "retrieval": retrieval,
        "reranked": [{**candidate, "retrieval_score": 0.5}],
        "status": "answered",
        "claims": [{"text": "private claim", "citations": [{"quote": "private quotation"}]}],
        "evidence": [{"evidence_id": "E1"}],
    }
    common = {
        "variant": "example",
        "wall_ms": 1.0,
        "error_code": None,
        "probe_error_code": None,
        "probe_wall_ms": None,
        "failure_trace": None,
    }
    cells = [
        {
            **common,
            "query_id": "answer",
            "http_status": 200,
            "response": response,
            "retrieval_probe": None,
        },
        {
            **common,
            "query_id": "failure",
            "http_status": 503,
            "error_code": "provider_unavailable",
            "response": None,
            "failure_trace": {
                "stage": "generation",
                "latency_ms": {"generation": 1},
                "usage": None,
            },
            "probe_wall_ms": 2,
            "retrieval_probe": {"retrieval": copy.deepcopy(retrieval), "reranked": []},
        },
    ]
    first: Row = {
        "run_id": "cold",
        "dataset_digest": "d",
        "matrix_digest": "m",
        "config_digest": "c",
        "split": "held_out",
        "models": {},
        "publications": {},
        "execution": {"variant_order": ["example"], "query_order": ["answer", "failure"]},
        "observations": cells,
    }
    second = copy.deepcopy(first)
    second["run_id"] = "restored"
    second["observations"][0]["wall_ms"] = 3.0
    return first, second


def test_replay_compares_candidate_scores_even_when_outcomes_match(
    capsys: pytest.CaptureFixture[str],
) -> None:
    first, second = executions()
    second["observations"][0]["response"]["retrieval"]["inputs"]["semantic"][0]["score"] += 1e-8
    VERIFY["compare_runs"](first, second, require_equivalent=True)
    text = capsys.readouterr().out
    assert "example/answer ranking.response.inputs.semantic[0].score expected=0.5 actual=" in text
    assert "within score tolerance" in text
    with pytest.raises(ValueError, match="exact comparison"):
        VERIFY["compare_runs"](first, second, require_identical=True)
    second["observations"][1]["retrieval_probe"]["retrieval"]["hits"][0]["score"] -= 1e-4
    with pytest.raises(ValueError, match="permitted score"):
        VERIFY["compare_runs"](first, second, require_equivalent=True)
    assert "example/failure ranking.retrieval_probe.hits[0].score" in capsys.readouterr().out


@pytest.mark.parametrize(("score", "delta"), [(0.0, 5e-8), (100, 7e-5), (-1.0, 1e-7)])
def test_numeric_score_tolerances_are_absolute_and_relative(score: float, delta: float) -> None:
    first, second = executions()
    for run, n in ((first, score), (second, score + delta)):
        run["observations"][0]["response"]["reranked"][0]["retrieval_score"] = n
    VERIFY["compare_runs"](first, second, require_equivalent=True)


def test_tolerance_does_not_apply_to_identity_or_private_text(
    capsys: pytest.CaptureFixture[str],
) -> None:
    first, second = executions()
    entry = second["observations"][0]["response"]
    entry["retrieval"]["hits"][0]["chunk_ordinal"] = 1
    entry["claims"][0]["citations"][0]["quote"] = "different confidential text"
    entry["claims"][0]["text"] = "different confidential claim"
    entry["evidence"][0]["evidence_id"] = "E2"
    entry["reranked"] = []
    second["observations"][1]["failure_trace"]["stage"] = "reranking"
    with pytest.raises(ValueError, match="exact field"):
        VERIFY["compare_runs"](first, second, require_equivalent=True)
    text = capsys.readouterr().out
    assert "example/answer ranking.response.hits[0].chunk_ordinal expected=0 actual=1" in text
    assert "example/answer ranking.response.reranked[0]" in text
    assert "example/failure outcome.failure_trace.stage" in text
    for field in ("claims[0].text", "claims[0].citations[0].quote", "evidence[0].evidence_id"):
        assert "outcome." + field in text
    assert "different confidential" not in text and "private quotation" not in text


def test_duplicate_runs_and_missing_scheduled_cells_are_rejected() -> None:
    first, second = executions()
    with pytest.raises(ValueError, match="execution ID"):
        VERIFY["compare_runs"](first, first)
    with pytest.raises(ValueError, match="observation digests"):
        VERIFY["compare_runs"](first, dict(first, run_id="different"))
    second["observations"].pop()
    with pytest.raises(ValueError, match="executed cell order"):
        VERIFY["compare_runs"](first, second, require_equivalent=True)


@pytest.mark.parametrize(
    ("status", "error", "expected"),
    [
        (500, "http_500", True),
        (502, "http_502", True),
        (403, "access_denied", True),
        (503, "provider_unavailable", True),
        (429, "http_429", True),
        (422, "http_422", True),
        (None, "client_timeout", True),
        (429, "answer_capacity_exhausted", False),
        (422, "answer_request_invalid", False),
        (413, "answer_request_too_large", False),
        (409, "incomplete_index", False),
        (503, "embedding_unavailable", False),
        (503, "embedding_timeout", False),
        (503, "storage_unavailable", False),
        (500, "incomplete_index", True),
    ],
)
def test_untraced_failures_keep_possible_generation_cost_unknown(
    status: int | None, error: str, expected: bool
) -> None:
    row: Row = {
        "response": None,
        "wall_ms": 105,
        "http_status": status,
        "error_code": error,
        "failure_trace": None,
    }
    sample = VERIFY["observations"]([row])[0]
    assert sample["generated"] is expected
    _, applicable = VERIFY["billing"](sample, None, embedded=False)
    assert ("generation_cost" in applicable) is expected
    if expected:
        assert applicable["generation_cost"] is None and applicable["input_tokens"] is None


def test_recorded_usage_supersedes_a_no_charge_status() -> None:
    model = {"provider": "fixture", "model": "meter", "revision": "123"}
    card = {
        "currency": "USD",
        "rates": [{"model": model, "input": "0.4", "cached_input": "0.1", "output": "1.6"}],
    }
    row: Row = {
        "response": None,
        "wall_ms": 105,
        "http_status": 429,
        "error_code": "answer_capacity_exhausted",
        "failure_trace": {
            "stage": "generation",
            "model": model,
            "latency_ms": {},
            "usage": {"input_tokens": 100, "cached_input_tokens": 25, "output_tokens": 20},
        },
    }
    sample = VERIFY["observations"]([row])[0]
    details, _ = VERIFY["billing"](sample, card, embedded=False)
    assert str(details["generation_cost"]) == "0.0000645"
    row["failure_trace"]["stage"] = "reranking"
    row["failure_trace"]["usage"] = {"input_tokens": 0}
    assert VERIFY["observations"]([row])[0]["generated"] is True


def test_standalone_review_requires_equal_ballots_and_archive_digests() -> None:
    study = ROOT / "benchmarks/results/field-manual-v1"
    files = (study / "evidence.json.gz", study / "reproduction.json.gz")
    records = tuple(json.loads(gzip.decompress(p.read_bytes())) for p in files)
    packet = json.loads((study / "blind-review.json").read_text())
    VERIFY["verify_review_file"](packet, records, files)
    ballot = copy.deepcopy(packet)
    first_label = next(iter(ballot["ballots"][0]["labels"].values()))
    first_label["rationale"] = "unrecorded change to a review"
    with pytest.raises(ValueError, match="standalone ballots"):
        VERIFY["verify_review_file"](ballot, records, files)
    packet["provenance"]["archives"]["evidence.json.gz"]["sha256"] = "0" * 64
    with pytest.raises(ValueError, match="standalone review archives"):
        VERIFY["verify_review_file"](packet, records, files)


def test_replay_preserves_tied_order_and_keeps_non_candidate_scores_exact(
    capsys: pytest.CaptureFixture[str],
) -> None:
    first, second = executions()
    for run in (first, second):
        retrieval = run["observations"][0]["response"]["retrieval"]
        retrieval["configuration"] = {"score": 1.0}
        original = retrieval["hits"][0]
        retrieval["hits"].append(
            {**original, "document_id": "6cd22baf-6594-4306-9cf5-d226bed3bdf0", "chunk_ordinal": 4}
        )
    new = second["observations"][0]["response"]["retrieval"]
    new["configuration"]["score"] += 1e-8
    new["hits"].reverse()
    with pytest.raises(ValueError, match="exact field"):
        VERIFY["compare_runs"](first, second, require_equivalent=True)
    text = capsys.readouterr().out
    assert "hits[0].document_id expected=4cd22baf-6594-4306-9cf5-d226bed3bdf0" in text
    assert "hits[1].chunk_ordinal expected=4 actual=0" in text
    assert "configuration.score" in text and "within score tolerance)" not in text


@pytest.mark.parametrize(
    ("http", "code", "excluded"),
    [
        (413, "answer_request_too_large", True),
        (422, "answer_request_invalid", True),
        (429, "answer_capacity_exhausted", True),
        (429, "http_429", False),
        (409, "incomplete_index", False),
    ],
)
def test_pre_dispatch_query_embedding_skip_is_scoped_to_the_original(
    http: int,
    code: str,
    excluded: bool,
) -> None:
    row: Row = {
        "response": None,
        "http_status": http,
        "error_code": code,
        "wall_ms": 1.0,
        "failure_trace": None,
        "probe_error_code": "http_504",
        "probe_wall_ms": 1.0,
        "retrieval_probe": None,
    }
    (original,) = VERIFY["observations"]([row])
    _, charges = VERIFY["billing"](original, None, embedded=True)
    assert ("embedding_cost" not in charges) == excluded
    for timeout in ("http_504", "http_408"):
        row["probe_error_code"] = timeout
        (probe,) = VERIFY["observations"]([row], probe=True)
        assert probe["http_status"] in (408, 504)
        _, fees = VERIFY["billing"](probe, None, embedded=True)
        assert "generation_cost" not in fees and fees["embedding_cost"] is None


def test_stage_digests_and_reranker_original_scores_resolve_to_the_snapshot() -> None:
    data = ROOT / "benchmarks/results/field-manual-v1/evidence.json.gz"
    raw = json.loads(gzip.decompress(data.read_bytes()))
    item = next(r for r in raw["observations"] if (r["response"] or {}).get("reranked"))
    cell = item["variant"] + "/" + item["query_id"]
    result = item["response"]
    VERIFY["verify_rankings"](raw, result, cell)
    bad = copy.deepcopy(result)
    bad["retrieval"]["inputs"]["semantic"][0]["digest"] = "c" * 64
    with pytest.raises(ValueError, match=r"semantic\[0\]\.digest"):
        VERIFY["verify_rankings"](raw, bad, cell)
    bad = copy.deepcopy(result)
    bad["reranked"][0]["retrieval_score"] += 1e-8
    with pytest.raises(ValueError, match="original score"):
        VERIFY["verify_rankings"](raw, bad, cell)
