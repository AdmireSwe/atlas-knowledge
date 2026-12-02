"""Document-level retrieval metrics for an explicitly judged, eligible corpus."""

import math
from collections.abc import Mapping, Sequence


def retrieval_metrics(
    ranking: Sequence[str], judgments: Mapping[str, int], k: int, *, complete: bool = False
) -> dict[str, float | None]:
    """Accept the actual ordered chunk->document mapping; keep each first document hit."""
    if type(k) is not int or k < 1:
        raise ValueError("K must be a positive integer.")
    if any(type(grade) is not int or grade not in (0, 1, 2) for grade in judgments.values()):
        raise ValueError("Expected integer grades from 0 to 2.")
    documents = list(dict.fromkeys(ranking))
    if any(doc not in judgments for doc in documents):
        raise ValueError("A ranked document is missing its judgment.")
    if complete and set(documents) != set(judgments):
        raise ValueError("A complete ranking must cover the entire judged corpus.")

    grades = [judgments[doc] for doc in documents]
    head = grades[:k]
    relevant = sum(grade == 2 for grade in judgments.values())
    retrieved = head.count(2)
    rr_scope = grades if complete else head
    reciprocal = next((1.0 / rank for rank, grade in enumerate(rr_scope, 1) if grade == 2), 0.0)

    def dcg(values: Sequence[int]) -> float:
        return math.fsum(
            (2**grade - 1) / math.log2(rank + 1) for rank, grade in enumerate(values, 1)
        )

    ideal = dcg(sorted(judgments.values(), reverse=True)[:k])
    return {
        "recall_at_k": retrieved / relevant if relevant else None,
        "precision_at_k": retrieved / k,
        "mrr" if complete else "mrr_at_k": reciprocal if relevant else None,
        "ndcg_at_k": dcg(head) / ideal if ideal else None,
    }
