"""Location resolution, independent factual support and blind adjudication."""

from copy import deepcopy
from typing import Any

import pytest

from atlas_knowledge.evaluation.support import (
    RUBRIC_VERSION,
    adjudicate,
    answer_metrics,
    blind_tasks,
    tasks_for_answer,
)

type Row = dict[str, Any]


def response() -> Row:
    # The source mentions Tuesday but explicitly says the door is shut.
    text = "🚪 Closed on Tuesday. Internal suffix."
    locator = {
        "workspace_id": "private-workspace",
        "collection_id": "variant-x",
        "source_key": "door",
        "document_id": "doc-1",
        "version_id": "v1",
        "revision": 2,
        "representation_id": "rep-1",
        "chunk_ordinal": 3,
        "digest": "bytes",
        "profile_fingerprint": "profile",
        "section_ordinal": 1,
        "page": 3,
        "start": 5,
    }
    prefix = "🚪 Closed on Tuesday."
    ref = {**locator, "end": 5 + len(prefix), "evidence_id": "E1"}
    citation = {
        **ref,
        "start": 7,
        "end": 7 + len("Closed on Tuesday"),
        "quote": "Closed on Tuesday",
    }
    return {
        "status": "answered",
        "configuration": {"generator": {"model": "hidden-model"}},
        "claims": [{"text": "The door opens on Tuesday.", "citations": [citation]}],
        "evidence": [ref],
        "retrieval": {"hits": [{**locator, "end": 5 + len(text), "text": text, "rank": 1}]},
    }


def review(task: Row, reviewer: str, verdict: str, *, citation: str | None = None) -> Row:
    return {
        "reviewer_id": reviewer,
        "reviewer_kind": "ai",
        "model": "test fixture",
        "method": "authored synthetic reviewer envelopes for contract test",
        "rubric_version": RUBRIC_VERSION,
        "labels": {
            task["task_id"]: {
                "claim": verdict,
                "citations": [citation or verdict],
                "rationale": "Manual test oracle.",
            }
        },
    }


def test_blind_output_deduplicates_visible_tasks_and_keeps_real_locations_separate() -> None:
    raw = response()
    (task,) = tasks_for_answer("Is the door open?", raw)
    alternate = deepcopy(raw)
    for loc in [
        alternate["claims"][0]["citations"][0],
        alternate["evidence"][0],
        alternate["retrieval"]["hits"][0],
    ]:
        loc.update(
            workspace_id="elsewhere", collection_id="other-variant", representation_id="other"
        )
    (same,) = tasks_for_answer("Is the door open?", alternate)
    packet = blind_tasks([task, same])
    assert len(packet) == 1
    assert packet[0]["blind"] == {
        "question": "Is the door open?",
        "claim": "The door opens on Tuesday.",
        "passages": ["🚪 Closed on Tuesday."],
        "citations": [{"passage": 0, "quote": "Closed on Tuesday"}],
    }
    assert task["locations"] != same["locations"]
    assert task["locations"]["citations"][0]["location_valid"] is True


def test_grounding_is_independent_from_a_valid_quote_and_failures_remain_in_denominators() -> None:
    tasks = tasks_for_answer("Is it open?", response())
    outcome = {"answerable": True, "status": "answered", "tasks": tasks}
    rows = [
        outcome,
        {"answerable": True, "status": "error", "tasks": []},
        {"answerable": False, "status": "insufficient_evidence", "tasks": []},
        {"answerable": False, "status": "timeout", "tasks": []},
    ]
    unresolved = answer_metrics(rows, {})
    assert unresolved["groundedness"]["value"] is None
    assert unresolved["groundedness"]["unknown"] == 1
    assert unresolved["citation_location_validity"]["value"] == 1
    labels = adjudicate(
        tasks, [review(tasks[0], "alpha", "contradicted"), review(tasks[0], "beta", "contradicted")]
    )
    result = answer_metrics(rows, labels["labels"])
    assert result["citation_location_validity"]["value"] == 1
    assert result["citation_correctness"]["value"] == result["groundedness"]["value"] == 0
    assert result["supporting_citation_coverage"]["value"] == 0
    assert result["claim_labels"] == {"contradicted": 1}
    assert result["citation_labels"] == {"contradicted": 1}
    assert result["answer_coverage"]["value"] == result["correct_abstention"]["value"] == 0.5
    assert result["correct_abstention_among_successes"]["value"] == 1
    assert result["errors"] == 2 and result["timeouts"] == 1


@pytest.mark.parametrize(
    "change",
    [
        {"version_id": "wrong"},
        {"page": 19},
        {"end": 12},
        {"quote": "Tuesday night"},
        {"evidence_id": "other"},
    ],
)
def test_wrong_citation_locator_never_earns_correctness(change: Row) -> None:
    raw = response()
    raw["claims"][0]["citations"][0].update(change)
    tasks = tasks_for_answer("When?", raw)
    labels = review(tasks[0], "fixture", "supported")["labels"]
    out = answer_metrics([{"answerable": True, "status": "answered", "tasks": tasks}], labels)
    assert out["groundedness"]["value"] == 1
    assert out["citation_location_validity"]["value"] == out["citation_correctness"]["value"] == 0


def test_conflict_requires_third_independent_adjudication_and_missing_review_stays_unknown() -> (
    None
):
    tasks = tasks_for_answer("When?", response())
    a = review(tasks[0], "a", "unsupported")
    b = review(tasks[0], "b", "contradicted", citation="unsupported")
    result = adjudicate(tasks, [a, b])
    assert not result["labels"] and result["unresolved"] == [tasks[0]["task_id"]]
    assert result["agreement"] == {
        "paired_claims": 1,
        "matched_claims": 0,
        "paired_citations": 1,
        "matched_citations": 1,
    }
    with pytest.raises(ValueError, match="distinct"):
        adjudicate(tasks, [a, b], a)
    with pytest.raises(ValueError, match="distinct"):
        adjudicate(tasks, [a, a])
    final = adjudicate(tasks, [a, b], review(tasks[0], "c", "contradicted"))
    assert final["labels"][tasks[0]["task_id"]]["resolution"] == "adjudicated"
    b["labels"].clear()
    assert not adjudicate(tasks, [a, b], review(tasks[0], "c", "contradicted"))["labels"]


def test_corrupt_evidence_and_unreviewed_tasks_cannot_be_substituted() -> None:
    raw = response()
    task = tasks_for_answer("When?", raw)[0]
    task["blind"]["claim"] = "Substitution"
    with pytest.raises(ValueError, match="identity"):
        blind_tasks([task])
    raw["evidence"][0]["end"] += 100
    with pytest.raises(ValueError, match="retrieved span"):
        tasks_for_answer("When?", raw)
    assert tasks_for_answer("When?", {"status": "insufficient_evidence", "claims": []}) == []
    assert answer_metrics([], {})["citation_correctness"]["value"] is None
