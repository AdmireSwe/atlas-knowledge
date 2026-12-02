"""Fixed mathematical examples derived independently of the evaluation implementation."""

from decimal import Decimal

import pytest

from atlas_knowledge.evaluation.accounting import summarize_execution
from atlas_knowledge.evaluation.metrics import retrieval_metrics


def test_graded_top_k_with_a_score_tie_in_the_supplied_order() -> None:
    labels = {"a": 2, "b": 2, "c": 1, "d": 0, "e": 0}
    # d and c tied on the retrieval score. Their established order is d then c;
    # neither is binary-relevant. The first grade-2 document is at rank three.
    result = retrieval_metrics(["d", "c", "a", "a", "e", "b"], labels, k=3)
    assert result["recall_at_k"] == 1 / 2
    assert result["precision_at_k"] == 1 / 3
    assert result["mrr_at_k"] == 1 / 3
    assert "mrr" not in result
    # (1/log2(3) + 3/2) / (3 + 3/log2(3) + 1/2), computed to 16 digits.
    assert result["ndcg_at_k"] == pytest.approx(0.3951442658987155, rel=1e-14)


def test_deduplicate_document_versions_before_cutoff_and_pad_missing_ranks() -> None:
    # First two chunks come from one version. The other version must occupy rank two.
    ranked = ["notice:v1", "notice:v1", "manual:v3"]
    judgments = {"notice:v1": 0, "manual:v3": 2}
    for cutoff, precision in ((2, 1 / 2), (5, 1 / 5)):
        scores = retrieval_metrics(ranked, judgments, cutoff)
        assert scores["precision_at_k"] == precision
        assert scores["recall_at_k"] == 1.0 and scores["mrr_at_k"] == 1 / 2
        assert scores["ndcg_at_k"] == pytest.approx(0.6309297535714574)


def test_complete_reciprocal_rank_looks_beyond_k() -> None:
    ranking = ["d", "c", "a", "b"]
    judgments = {"d": 0, "c": 1, "a": 0, "b": 2}
    complete = retrieval_metrics(ranking, judgments, k=2, complete=True)
    truncated = retrieval_metrics(ranking, judgments, k=2)
    assert complete["mrr"] == 1 / 4 and "mrr_at_k" not in complete
    assert truncated["mrr_at_k"] == 0.0 and "mrr" not in truncated
    for metrics in (complete, truncated):
        assert metrics["precision_at_k"] == metrics["recall_at_k"] == 0.0
        # The grade-1 hit at rank 2 contributes discounted gain even with zero binary recall.
        assert metrics["ndcg_at_k"] == pytest.approx(0.17376534287144, rel=1e-14)


def test_claiming_complete_without_all_judged_documents_is_invalid() -> None:
    with pytest.raises(ValueError):
        retrieval_metrics(["a", "a"], {"a": 2, "b": 0}, k=1, complete=True)


def test_unknown_judgment_rejected_even_beyond_requested_cutoff() -> None:
    with pytest.raises(ValueError):
        retrieval_metrics(["known", "unjudged"], {"known": 2}, k=1)


def test_empty_results_for_answerable_question() -> None:
    result = retrieval_metrics([], {"somewhere": 2}, k=2)
    assert result == {"recall_at_k": 0, "precision_at_k": 0, "mrr_at_k": 0, "ndcg_at_k": 0}


@pytest.mark.parametrize(("grade", "ndcg"), [(0, None), (1, 1.0)])
def test_unanswerable_questions_preserve_defined_denominators(
    grade: int, ndcg: float | None
) -> None:
    result = retrieval_metrics(["related"], {"related": grade}, k=3)
    assert result["recall_at_k"] is None and result["mrr_at_k"] is None
    assert result["precision_at_k"] == 0
    assert result["ndcg_at_k"] == ndcg


def test_timeouts_cost_and_usage_have_separate_denominators() -> None:
    model = {"provider": "example", "model": "golden", "revision": "1"}
    # Invented test rates by design. They must never price a published run.
    card = {
        "as_of": "2026-01-01",
        "source": "Synthetic arithmetic test",
        "unit": "million_tokens",
        "currency": "USD",
        "rates": [{"model": model, "input": "2", "cached_input": "1", "output": "5"}],
    }
    common = {"phase": "query", "generation_applicable": True, "embedding_applicable": False}
    attempts = [
        {
            **common,
            "status": "ok",
            "wall_ms": 10,
            "model": model,
            "latency_ms": {"retrieval": 2, "reranking": 1, "generation": 4},
            "usage": {"input_tokens": 120, "cached_input_tokens": 20, "output_tokens": 8},
        },
        {
            **common,
            "status": "timeout",
            "wall_ms": 50,
            "model": model,
            "latency_ms": {"retrieval": 3, "generation": 40},
            "usage": None,
        },
        {
            **common,
            "status": "error",
            "wall_ms": 20,
            "model": model,
            "latency_ms": {"retrieval": 5},
            "generation_applicable": False,
        },
    ]
    report = summarize_execution(attempts, card)
    query = report["query"]
    assert (query["attempts"], query["successes"], query["errors"], query["timeouts"]) == (
        3,
        1,
        2,
        1,
    )
    assert query["error_rate"] == 2 / 3 and query["timeout_rate"] == 1 / 3
    # Inclusive interpolation at 1.9 in the sorted wall times [10, 20, 50].
    assert query["latency_ms"]["wall"] == {"n": 3, "p50": 20, "p95": 47}
    assert query["successful_latency_ms"]["wall"] == {"n": 1, "p50": 10, "p95": 10}
    assert query["latency_ms"]["retrieval_including_reranking"]["p50"] == 3
    assert query["tokens"]["input_tokens"] == {
        "known_sum": 120,
        "known": 1,
        "unknown": 1,
        "total": None,
    }
    # (100 * 2 + 20 * 1 + 8 * 5) / 1_000_000. One earlier attempt timed out with unknown usage.
    assert Decimal(query["generation_cost"]["known_sum"]) == Decimal("0.00026")
    assert query["generation_cost"]["total"] is None
    assert report["indexing"]["attempts"] == 0
    unpriced = summarize_execution(attempts[:1], None)["query"]
    assert unpriced["generation_cost"]["known_sum"] is None
    assert unpriced["tokens"]["input_tokens"]["total"] == 120


def test_factual_support_requires_more_than_a_valid_reference() -> None:
    from atlas_knowledge.evaluation.support import answer_metrics

    # A two-clause claim may have one supportive citation in isolation and still conflict
    # with another supplied passage. Quote validity, citation correctness and groundedness
    # consequently use different counts. A syntactically valid reference to a related
    # topic is insufficient in the second claim. An unreviewed valid quote stays unknown.
    tasks = [
        {"task_id": key, "locations": {"citations": [{"location_valid": True}]}}
        for key in ("conflicted", "topic", "pending")
    ]
    rows = [
        {"answerable": True, "status": "answered", "tasks": tasks},
        {"answerable": True, "status": "timeout", "tasks": []},
        {"answerable": False, "status": "insufficient_evidence", "tasks": []},
        {"answerable": False, "status": "error", "tasks": []},
    ]
    result = answer_metrics(
        rows,
        {
            "conflicted": {"claim": "contradicted", "citations": ["supported"]},
            "topic": {"claim": "unsupported", "citations": ["unsupported"]},
        },
    )
    assert result["citation_location_validity"]["value"] == 1
    assert result["groundedness"] == {
        "numerator": 0,
        "denominator": 3,
        "unknown": 1,
        "value": None,
        "among_assessed": 0,
    }
    assert result["citation_correctness"] == {
        "numerator": 1,
        "denominator": 3,
        "unknown": 1,
        "value": None,
        "among_assessed": 1 / 2,
    }
    assert result["supporting_citation_coverage"] == result["citation_correctness"]
    assert result["correct_abstention"]["value"] == result["answer_coverage"]["value"] == 1 / 2
    assert result["correct_abstention_among_successes"]["value"] == 1
    assert result["answer_coverage_among_successes"]["value"] == 1
    assert (result["attempts"], result["errors"], result["timeouts"]) == (4, 2, 1)
