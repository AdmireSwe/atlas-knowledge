"""M2-02 acceptance checks for scoped candidate rank fusion."""

from collections.abc import Callable
from dataclasses import replace
from uuid import UUID

import pytest

from atlas_knowledge.domain.fusion import rank_candidates
from atlas_knowledge.domain.retrieval import Candidate, SearchSettings, Strategy


def candidate(number: int, score: float = 0.25) -> Candidate:
    return Candidate(
        workspace_id="workspace",
        collection_id="collection",
        source_key=f"source-{number}",
        document_id=UUID(int=number),
        content_version_id=UUID(int=number + 1000),
        revision=1,
        representation_id=UUID(int=number + 2000),
        chunk_ordinal=0,
        section_ordinal=0,
        start=0,
        end=4,
        page=2,
        text="Lamp",
        metadata={"year": 1975, "archived": False},
        digest="a" * 64,
        profile_fingerprint="b" * 64,
        score=score,
    )


def settings(strategy: Strategy = "hybrid") -> SearchSettings:
    return SearchSettings(strategy, limit=50, lexical_depth=50, semantic_depth=50, rrf_k=1)


@pytest.mark.parametrize("strategy", ["lexical", "semantic"])
def test_standalone_strategy_preserves_original_score_rank_and_order(strategy: Strategy) -> None:
    items = [candidate(3, 0.9), candidate(1, 0.1), candidate(2, -0.02)]
    other = [candidate(4)]
    lexical, semantic = (items, other) if strategy == "lexical" else (other, items)
    config = replace(settings(strategy), lexical_depth=2, semantic_depth=2)
    hits = rank_candidates(config, lexical, semantic)
    assert [hit.candidate for hit in hits] == items[:2]
    assert [hit.score for hit in hits] == [0.9, 0.1]
    ranks = [(hit.lexical_rank, hit.semantic_rank) for hit in hits]
    assert ranks == ([(1, None), (2, None)] if strategy == "lexical" else [(None, 1), (None, 2)])
    assert len(rank_candidates(replace(config, limit=1), lexical, semantic)) == 1


def test_hybrid_combines_only_rank_contributions_within_each_depth() -> None:
    a, b, c, d = [candidate(n) for n in range(1, 5)]
    lexical = [a, b, c]
    semantic = [replace(b, score=0.97), c, d, a]
    config = replace(settings(), lexical_depth=2, semantic_depth=3, rrf_k=2)
    hits = rank_candidates(config, lexical, semantic)
    assert [hit.candidate for hit in hits] == [b, a, c, d]
    assert [hit.score for hit in hits] == [7 / 12, 1 / 3, 1 / 4, 1 / 5]
    assert [(hit.lexical_rank, hit.semantic_rank) for hit in hits] == [
        (2, 1),
        (1, None),
        (None, 2),
        (None, 3),
    ]
    assert rank_candidates(replace(config, limit=2), lexical, semantic) == hits[:2]
    assert lexical == [a, b, c] and semantic == [replace(b, score=0.97), c, d, a]


def test_exact_tie_is_ordered_by_stable_chunk_key_before_float_conversion() -> None:
    # k=1: 1/2 + 1/12 == 1/3 + 1/4 == 7/12. Binary addition rounds the first sum higher.
    higher_id, lower_id = candidate(22), candidate(11)
    semantic = [candidate(n) for n in range(30, 41)]
    semantic[2] = lower_id
    semantic[10] = higher_id
    hits = rank_candidates(replace(settings(), limit=2), [higher_id, lower_id], semantic)
    assert [hit.candidate for hit in hits] == [lower_id, higher_id]
    assert [hit.score for hit in hits] == [7 / 12, 7 / 12]
    assert [(hit.lexical_rank, hit.semantic_rank) for hit in hits] == [(2, 3), (1, 11)]


def test_stable_tie_between_two_chunks_of_the_same_document() -> None:
    first = candidate(3)
    second = replace(first, chunk_ordinal=1)
    hits = rank_candidates(settings(), [second], [first])
    assert [hit.candidate for hit in hits] == [first, second]
    assert all(hit.score == 0.5 for hit in hits)
    assert rank_candidates(settings(), [], []) == ()


@pytest.mark.parametrize("strategy", ["lexical", "semantic", "hybrid"])
def test_duplicate_candidates_in_one_list_are_rejected(strategy: Strategy) -> None:
    dupes = [candidate(1), candidate(1, 0.01)]
    with pytest.raises(ValueError, match="duplicate chunk identity"):
        rank_candidates(settings(strategy), dupes, dupes)


@pytest.mark.parametrize("score", [float("inf"), float("-inf"), float("nan")])
def test_nonfinite_raw_scores_are_rejected(score: float) -> None:
    with pytest.raises(ValueError, match="must be finite"):
        rank_candidates(settings(), [], [candidate(1, score)])


def test_metadata_order_does_not_change_identity() -> None:
    item = candidate(5)
    same = replace(item, metadata=dict(reversed(item.metadata.items())), score=0.81)
    (hit,) = rank_candidates(settings(), [item], [same])
    assert (hit.score, hit.lexical_rank, hit.semantic_rank) == (1, 1, 1)


@pytest.mark.parametrize(
    "change",
    [
        lambda value: replace(value, workspace_id="another-workspace"),
        lambda value: replace(value, content_version_id=UUID(int=10)),
        lambda value: replace(value, source_key="another-file"),
        lambda value: replace(value, page=3),
        lambda value: replace(value, text="Desk"),
        lambda value: replace(value, metadata={"year": 1975, "archived": 0}),
    ],
)
def test_observations_of_one_chunk_must_have_identical_provenance(
    change: Callable[[Candidate], Candidate],
) -> None:
    item = candidate(4)
    with pytest.raises(ValueError, match="disagree on the provenance"):
        rank_candidates(settings(), [item], [change(item)])
