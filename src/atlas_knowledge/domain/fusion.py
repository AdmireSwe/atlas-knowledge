"""Rank already-authorized candidate lists from a consistent index snapshot."""

import json
import math
from collections.abc import Sequence
from dataclasses import replace
from fractions import Fraction
from uuid import UUID

from atlas_knowledge.domain.retrieval import Candidate, RankedHit, SearchSettings

type _ChunkKey = tuple[UUID, UUID, int]


def _record_ranks(
    items: Sequence[Candidate], depth: int, candidates: dict[_ChunkKey, Candidate]
) -> dict[_ChunkKey, int]:
    ranks: dict[_ChunkKey, int] = {}
    for rank, item in enumerate(items[:depth], start=1):
        key = item.key
        if key in ranks:
            raise ValueError("A candidate list contains a duplicate chunk identity.")
        if not math.isfinite(item.score):
            raise ValueError("A candidate score must be finite.")
        previous = candidates.get(key)
        if previous is None:
            candidates[key] = item
        else:
            # Only the retrieval score can vary between two observations of one chunk.
            # JSON distinguishes true from 1, which Python dictionary equality conflates.
            same_fields = previous == replace(
                item, score=previous.score, metadata=previous.metadata
            )
            if not same_fields or json.dumps(previous.metadata, sort_keys=True) != json.dumps(
                item.metadata, sort_keys=True
            ):
                raise ValueError("Candidate lists disagree on the provenance of the same chunk.")
        ranks[key] = rank
    return ranks


def rank_candidates(
    settings: SearchSettings, lexical: Sequence[Candidate], semantic: Sequence[Candidate]
) -> tuple[RankedHit, ...]:
    """Keep source ranks or fuse their bounded prefixes using reciprocal rank fusion."""
    candidates: dict[_ChunkKey, Candidate] = {}
    lexical_ranks = _record_ranks(
        lexical if settings.strategy != "semantic" else (), settings.lexical_depth, candidates
    )
    semantic_ranks = _record_ranks(
        semantic if settings.strategy != "lexical" else (), settings.semantic_depth, candidates
    )
    if settings.strategy != "hybrid":
        return tuple(
            RankedHit(candidate, candidate.score, lexical_ranks.get(key), semantic_ranks.get(key))
            for key, candidate in list(candidates.items())[: settings.limit]
        )

    scored: list[tuple[Fraction, RankedHit]] = []
    for key, candidate in candidates.items():
        lexical_rank = lexical_ranks.get(key)
        semantic_rank = semantic_ranks.get(key)
        score = Fraction(0)
        for rank in (lexical_rank, semantic_rank):
            if rank is not None:
                score += Fraction(1, settings.rrf_k + rank)
        scored.append((score, RankedHit(candidate, float(score), lexical_rank, semantic_rank)))

    # Exact rational comparisons preserve mathematical ties until the public float boundary.
    scored.sort(key=lambda pair: (-pair[0], pair[1].candidate.key))
    return tuple(hit for _, hit in scored[: settings.limit])
