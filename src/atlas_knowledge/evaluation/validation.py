"""Verify provider identities and every source locator before archiving evaluation evidence."""

import math
from typing import Any

from atlas_knowledge.application.grounding import PROMPT_REVISION
from atlas_knowledge.evaluation.contracts import Matrix, Variant
from atlas_knowledge.presentation.answers import AnswerResponse, RerankResponse
from atlas_knowledge.presentation.search import SearchResponse

type Json = dict[str, Any]


class EvaluationIntegrityError(ValueError):
    """The observed request, scope, model or publication differs from the frozen experiment."""


def require(condition: bool, message: str) -> None:
    if not condition:
        raise EvaluationIntegrityError(message)


def locator(row: Json, publications: Json, workspace: str, collection: str) -> tuple[Json, Json]:
    require(
        row["workspace_id"] == workspace and row["collection_id"] == collection,
        "A ranking or citation escaped the evaluation scope.",
    )
    doc = publications.get(row["source_key"])
    require(doc is not None, "A ranking or citation contains an unlisted source.")
    assert doc is not None
    require(
        all(
            row[key] == doc[key]
            for key in ("document_id", "version_id", "revision", "representation_id", "digest")
        ),
        "A ranking or citation references a different publication.",
    )
    require(row["profile_fingerprint"] == doc["profile"]["fingerprint"], "Index profile changed.")
    ordinal = row["chunk_ordinal"]
    require(type(ordinal) is int and 0 <= ordinal < len(doc["chunks"]), "Unknown chunk ordinal.")
    chunk = doc["chunks"][ordinal]
    section = doc["sections"][chunk["section_ordinal"]]
    if "section_ordinal" in row:
        require(
            row["section_ordinal"] == chunk["section_ordinal"]
            and row["page"] == section["page"]
            and chunk["start"] <= row["start"] < row["end"] <= chunk["end"],
            "A locator has invalid section, page or offsets.",
        )
        if "evidence_id" not in row:
            require(
                (row["start"], row["end"]) == (chunk["start"], chunk["end"]),
                "A ranked passage is not the published chunk span.",
            )
    if "text" in row:
        require(
            row["text"] == chunk["text"] and row["metadata"] == section["metadata"],
            "A ranked passage differs from its stored text or metadata.",
        )
    return chunk, section


def _key(row: Json) -> tuple[str, int]:
    return row["representation_id"], row["chunk_ordinal"]


def checked_result(
    body: Json,
    kind: str,
    *,
    publications: Json,
    workspace: str,
    collection: str,
    request: Json,
    variant: Variant,
    matrix: Matrix,
    models: Json,
) -> Json:
    if kind == "answers":
        result = AnswerResponse.model_validate(body).model_dump(mode="json")
    elif kind == "rerank":
        result = RerankResponse.model_validate(body).model_dump(mode="json")
    else:
        result = SearchResponse.model_validate(body).model_dump(mode="json")
    retrieval = result if kind == "search" else result["retrieval"]
    config = retrieval["configuration"]
    require(
        config["workspace_id"] == workspace
        and config["metadata"] == {}
        and config["embedding_profile"] == variant.embedding
        and all(
            config[k] == request[k]
            for k in (
                "collections",
                "query",
                "strategy",
                "limit",
                "lexical_depth",
                "semantic_depth",
                "rrf_k",
            )
        ),
        "The effective retrieval configuration differs from the requested comparison.",
    )
    space = models["embeddings"].get(variant.embedding)
    require(config["embedding_space"] == space, "The embedding space changed during evaluation.")
    require(
        space is not None or retrieval["embedding_tokens"] is None,
        "An embedding token count is missing its model identity.",
    )
    hits = retrieval["hits"]
    lexical, semantic = retrieval["inputs"]["lexical"], retrieval["inputs"]["semantic"]
    total_chunks = sum(len(doc["chunks"]) for doc in publications.values())
    require(
        (not lexical or config["strategy"] != "semantic")
        and len(semantic) == (min(total_chunks, matrix.depth) if space else 0),
        "The candidate inputs do not cover the expected strategy and eligible corpus.",
    )
    reranked = result.get("reranked", [])
    for stage in [lexical, semantic, hits, reranked]:
        require(
            len(stage) <= matrix.depth and len({_key(r) for r in stage}) == len(stage),
            "Ranking has duplicate candidates or exceeds its candidate depth.",
        )
        for rank, row in enumerate(stage, 1):
            locator(row, publications, workspace, collection)
            require(row["rank"] == rank and math.isfinite(row["score"]), "Invalid rank or score.")
    lexical_ranks = {_key(row): row["rank"] for row in lexical}
    semantic_ranks = {_key(row): row["rank"] for row in semantic}
    candidates = lexical_ranks.keys() | semantic_ranks.keys()
    require(
        len(hits) == min(len(candidates), config["limit"])
        and all(
            _key(row) in candidates
            and row["lexical_rank"] == lexical_ranks.get(_key(row))
            and row["semantic_rank"] == semantic_ranks.get(_key(row))
            for row in hits
        ),
        "Final retrieval hits must resolve to their recorded candidate ranks.",
    )
    if kind == "search":
        return result
    pipeline = result["configuration"]
    require(
        pipeline["reranker_profile"] == variant.reranker
        and pipeline["rerank_depth"] == matrix.depth
        and pipeline["reranked_count"] == len(reranked),
        "Reranker configuration changed.",
    )
    expected_reranker = models["rerankers"].get(variant.reranker)
    if reranked or pipeline["reranker"] is not None:
        require(pipeline["reranker"] == expected_reranker, "Reranker identity changed.")
    require(len(reranked) == (len(hits) if variant.reranker else 0), "Reranked candidates missing.")
    for row in reranked:
        index = row["retrieval_rank"] - 1
        require(
            0 <= index < len(hits)
            and _key(hits[index]) == _key(row)
            and row["retrieval_score"] == hits[index]["score"],
            "Rerank provenance changed.",
        )
    if kind == "rerank":
        return result
    require(
        pipeline["generation_profile"] == matrix.generator
        and pipeline["temperature"] == 0.0
        and all(
            pipeline[k] == request[k]
            for k in ("max_passages", "max_context_chars", "max_output_tokens")
        ),
        "The effective answer configuration differs from the comparison.",
    )
    evidence: dict[str, Json] = {}
    ranks = {_key(row): row["rank"] for row in (reranked or hits)}
    last_rank = 0
    for index, row in enumerate(result["evidence"], 1):
        chunk, _ = locator(row, publications, workspace, collection)
        require(
            row["evidence_id"] == f"E{index}"
            and ranks.get(_key(row), 0) > last_rank
            and row["start"] == chunk["start"],
            "Generation received a passage outside the ranked prefix.",
        )
        last_rank = ranks[_key(row)]
        evidence[row["evidence_id"]] = row
    require(
        pipeline["evidence_passages"] == len(evidence)
        and len(evidence) <= matrix.max_passages
        and pipeline["evidence_chars"] == sum(e["end"] - e["start"] for e in evidence.values())
        and pipeline["evidence_chars"] <= matrix.max_context_chars
        and pipeline["evidence_documents"] == len({e["document_id"] for e in evidence.values()}),
        "Recorded evidence totals do not match the supplied passages.",
    )
    if evidence or pipeline["generator"] is not None:
        require(
            pipeline["generator"] == models["generators"][matrix.generator]
            and pipeline["prompt_revision"] == PROMPT_REVISION,
            "Generator or prompt identity changed.",
        )
    for claim in result["claims"]:
        for citation in claim["citations"]:
            _, section = locator(citation, publications, workspace, collection)
            ev = evidence.get(citation["evidence_id"])
            require(
                ev is not None
                and _key(ev) == _key(citation)
                and ev["start"] <= citation["start"] < citation["end"] <= ev["end"]
                and section["text"][citation["start"] : citation["end"]] == citation["quote"],
                "A citation does not resolve to the supplied evidence.",
            )
    return result
