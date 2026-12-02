"""Measure TinyBERT's actual ordering on three labelled passages about geography.

The pretrained artifact is Prithiviraj Damodaran's FlashRank distribution of the MS MARCO
TinyBERT cross-encoder, licensed under CC BY-SA 4.0. Download the original archive separately.
The production worker verifies its SHA-256 before loading the tokenizer and ONNX graph.

Model and licence: https://huggingface.co/prithivida/flashrank
"""

import argparse
import hashlib
import json
import os
from dataclasses import asdict
from pathlib import Path
from uuid import UUID

from atlas_knowledge.application.reranking import rerank
from atlas_knowledge.domain.retrieval import Candidate, RankedHit
from atlas_knowledge.infrastructure.reranking import MODEL_URL, get_reranker


def _hit(rank: int, source: str, text: str) -> RankedHit:
    # The input order is a declared fixture. Only the cross-encoder scores are measured.
    identity = UUID(int=rank)
    candidate = Candidate(
        workspace_id="demo",
        collection_id="geography",
        source_key=source,
        document_id=identity,
        content_version_id=identity,
        revision=1,
        representation_id=identity,
        chunk_ordinal=0,
        section_ordinal=0,
        start=0,
        end=len(text),
        page=None,
        text=text,
        metadata={},
        digest=hashlib.sha256(text.encode()).hexdigest(),
        profile_fingerprint="fixture",
        score=1 / rank,
    )
    return RankedHit(candidate, candidate.score, rank, None)


def main() -> None:
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument(
        "--model-archive",
        required=True,
        type=Path,
        help=f"Verified FlashRank archive (CC BY-SA 4.0) from {MODEL_URL}",
    )
    args = cli.parse_args()
    os.environ["ATLAS_RERANKER_MODEL_FILE"] = str(args.model_archive.resolve())
    encoder = get_reranker("tinybert")
    query = "What is the capital city of France?"
    hits = (
        _hit(1, "mountains", "The mountain trail has a wooden footbridge."),
        _hit(2, "france", "Paris is the capital city of France."),
        _hit(3, "crops", "Wheat and barley grow in the northern fields."),
    )
    ranked = rerank(encoder, query, hits, depth=len(hits))
    if ranked[0].hit.candidate.source_key != "france" or ranked[0].score <= ranked[1].score:
        raise RuntimeError("The live classifier did not place the labelled answer first.")
    print(
        json.dumps(
            {
                "query": query,
                "model": asdict(encoder.identity),
                "max_pair_tokens": encoder.max_pair_tokens,
                "results": [
                    {
                        "source": r.hit.candidate.source_key,
                        "retrieval_rank": r.retrieval_rank,
                        "rank": r.rank,
                        "logit": r.score,
                    }
                    for r in ranked
                ],
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
