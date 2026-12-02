"""Recompute evaluation tables from immutable pipeline observations and separate reviews."""

from collections import defaultdict
from collections.abc import Mapping
from typing import Any

from .accounting import account_usage, summarize_execution
from .contracts import Corpus, Matrix, digest
from .metrics import retrieval_metrics
from .support import answer_metrics, blind_tasks, tasks_for_answer

type Object = dict[str, Any]

_INGRESS_REJECTIONS = {
    (413, "answer_request_too_large"),
    (422, "answer_request_invalid"),
    (429, "answer_capacity_exhausted"),
}


def _observations(raw: Object, corpus: Corpus, matrix: Matrix) -> dict[tuple[str, str], Object]:
    if raw["dataset_digest"] != corpus.digest or matrix.dataset_digest != corpus.digest:
        raise ValueError("The dataset differs from the frozen evaluation manifest.")
    if raw["matrix_digest"] != digest(matrix.model_dump(mode="json")):
        raise ValueError("The matrix differs from the evaluation manifest.")
    split = raw["split"]
    expected = {
        (v.name, q) for v in matrix.variants for q, x in corpus.queries.items() if x.split == split
    }
    observed = {(row["variant"], row["query_id"]): row for row in raw["observations"]}
    if not expected or expected != observed.keys() or len(raw["observations"]) != len(observed):
        raise ValueError("A matrix cell is missing, duplicated or outside the selected split.")
    return observed


def _ranking(response: Object, reranked: bool) -> list[str]:
    hits = response["reranked"] if reranked else response["retrieval"]["hits"]
    return [item["source_key"] for item in hits]


def review_packet(raw: Object, corpus: Corpus) -> list[Object]:
    cells = _observations(raw, corpus, Matrix.model_validate(raw["matrix"]))
    tasks = []
    for (_, query_id), row in cells.items():
        if row["http_status"] == 200:
            tasks.extend(tasks_for_answer(corpus.queries[query_id].text, row["response"]))
    return blind_tasks(tasks)


def _status(row: Object) -> str:
    if row["http_status"] == 200:
        return "ok"
    if row["http_status"] in (408, 504) or row.get("error_code") in (
        "client_timeout",
        "embedding_timeout",
    ):
        return "timeout"
    return "error"


def _model_identity(space: Object | None) -> Object | None:
    if space is None:
        return None
    return {key: space[key] for key in ("provider", "model", "revision")}


def _generation_applicable(row: Object, trace: Object, rejected_before_retrieval: bool) -> bool:
    """Include the original answer attempt whenever generator work could have been billed."""
    usage = trace.get("usage") or {}
    if (
        trace.get("stage") == "generation"
        or "generation" in trace.get("latency_ms", {})
        or any(
            usage.get(key) is not None
            for key in ("input_tokens", "cached_input_tokens", "output_tokens")
        )
    ):
        return True
    if row["http_status"] == 200:
        # M3 short-circuits only when it has no evidence. A model can also return an abstention.
        return not (trace.get("status") == "insufficient_evidence" and trace.get("evidence") == [])
    if rejected_before_retrieval or trace.get("stage") == "reranking":
        return False
    # These ATLAS errors identify a request rejection or a failure before generation.
    # A generic HTTP or transport error can also occur after the generator accepted work.
    return (row["http_status"], row.get("error_code")) not in {
        (409, "incomplete_index"),
        (503, "embedding_unavailable"),
        (503, "embedding_timeout"),
        (503, "storage_unavailable"),
    }


def _index_costs(raw: Object, card: Object | None) -> Object:
    attempts = []
    reused = 0
    for row in raw["indexing"]:
        cached = row.get("reused") is True
        build = row.get("response") or {}
        inferred = build.get("inferred_chunks")
        inference_ran = inferred > 0 if inferred is not None else not cached
        reused += int(cached)
        attempts.append(
            {
                "phase": "indexing",
                "status": _status(row),
                "wall_ms": row["wall_ms"],
                "latency_ms": {row["stage"]: row["wall_ms"]},
                "generation_applicable": False,
                "embedding_applicable": row["stage"] == "embedding" and inference_ran,
                "embedding_model": _model_identity(
                    (row.get("response") or {}).get("embedding_space")
                ),
                "embedding_tokens": (row.get("response") or {}).get("embedding_tokens"),
                "usage": row.get("usage"),
            }
        )
    return {**summarize_execution(attempts, card)["indexing"], "reused": reused}


def build_report(
    raw: Object, corpus: Corpus, labels: Object | None = None, rate_card: Object | None = None
) -> Object:
    matrix = Matrix.model_validate(raw["matrix"])
    cells = _observations(raw, corpus, matrix)
    labels = labels or {}
    variants: Object = {}
    per_query = []
    queries = {k: v for k, v in corpus.queries.items() if v.split == raw["split"]}
    for variant in matrix.variants:
        by_metric: dict[str, list[float]] = defaultdict(list)
        measured = 0
        attempts = []
        probes = []
        answers = []
        for query_id, question in queries.items():
            row = cells[(variant.name, query_id)]
            success = row["http_status"] == 200
            answer = row["response"] if success else {}
            status = _status(row)
            rankings = answer if success else row.get("retrieval_probe")
            answerable = 2 in question.judgments.values()
            documents = None
            scores = None
            if rankings is not None:
                documents = _ranking(rankings, variant.method == "hybrid_rerank")
                scores = retrieval_metrics(documents, question.judgments, matrix.k)
                if answerable:
                    measured += 1
                    for key, value in scores.items():
                        if value is not None:
                            by_metric[key].append(value)
            tasks = tasks_for_answer(question.text, answer) if success else []
            assessment = {
                "answerable": answerable,
                "status": answer.get("status", status),
                "tasks": tasks,
            }
            answers.append(assessment)
            trace = answer if success else (row.get("failure_trace") or {})
            rejected_before_retrieval = (
                row["http_status"],
                row.get("error_code"),
            ) in _INGRESS_REJECTIONS
            attempts.append(
                {
                    "phase": "query",
                    "status": status,
                    "wall_ms": row["wall_ms"],
                    "latency_ms": trace.get("latency_ms", {}),
                    "usage": trace.get("usage"),
                    "model": answer.get("configuration", {}).get("generator")
                    or (trace.get("model") if trace.get("stage") == "generation" else None),
                    "embedding_tokens": (
                        answer.get("retrieval", {}).get("embedding_tokens")
                        if success
                        else trace.get("embedding_tokens")
                    ),
                    "embedding_model": _model_identity(
                        raw.get("models", {}).get("embeddings", {}).get(variant.embedding)
                    ),
                    "generation_applicable": _generation_applicable(
                        row, trace, rejected_before_retrieval
                    ),
                    "embedding_applicable": variant.embedding is not None
                    and not rejected_before_retrieval,
                }
            )
            probe_accounting = None
            if row.get("probe_wall_ms") is not None:
                probe_result = (row.get("retrieval_probe") or {}).get("retrieval", {})
                probe_error = row.get("probe_error_code")
                probe = {
                    "phase": "query",
                    "status": "ok"
                    if not probe_error
                    else (
                        "timeout"
                        if probe_error
                        in (
                            "client_timeout",
                            "inference_timeout",
                            "embedding_timeout",
                            "http_408",
                            "http_504",
                        )
                        else "error"
                    ),
                    "wall_ms": row["probe_wall_ms"],
                    "latency_ms": {},
                    "generation_applicable": False,
                    "embedding_applicable": variant.embedding is not None,
                    "embedding_tokens": probe_result.get("embedding_tokens"),
                    "embedding_model": attempts[-1]["embedding_model"],
                }
                probes.append(probe)
                probe_accounting = account_usage(probe, rate_card)
            per_query.append(
                {
                    "variant": variant.name,
                    "query_id": query_id,
                    "question": question.text,
                    "kind": question.kind,
                    "answerable": answerable,
                    "judgments": question.judgments,
                    "expected_excerpts": question.evidence,
                    "http_status": row["http_status"],
                    "error_code": row.get("error_code"),
                    "ranked_sources": documents,
                    "retrieval": scores,
                    "answer_status": assessment["status"],
                    "query_accounting": account_usage(attempts[-1], rate_card),
                    "probe_accounting": probe_accounting,
                    "wall_ms": row["wall_ms"],
                    "latency_ms": trace.get("latency_ms", {}),
                    "retrieval_source": "answer"
                    if success
                    else ("probe" if rankings is not None else None),
                    "assessments": [
                        {"task_id": t["task_id"], "label": labels.get(t["task_id"])} for t in tasks
                    ],
                    "answer_metrics": answer_metrics([assessment], labels),
                }
            )
        total = sum(2 in q.judgments.values() for q in queries.values())
        macro = {
            key: sum(by_metric[key]) / total if measured == total and total else None
            for key in ("recall_at_k", "precision_at_k", "mrr_at_k", "ndcg_at_k")
        }
        variants[variant.name] = {
            "retrieval": macro,
            "answerable_queries": total,
            "retrieval_queries_measured": measured,
            "answer": answer_metrics(answers, labels),
            "execution": summarize_execution(attempts, rate_card),
            "retrieval_probes": summarize_execution(probes, rate_card)["query"],
        }
    return {
        "schema_version": 1,
        "dataset_digest": corpus.digest,
        "config_digest": raw["config_digest"],
        "matrix_digest": raw["matrix_digest"],
        "observations_digest": digest(raw["observations"]),
        "split": raw["split"],
        "k": matrix.k,
        "variants": variants,
        "indexing": _index_costs(raw, rate_card),
        "queries": per_query,
        "review_labels_digest": digest(labels),
        "rate_card_digest": digest(rate_card) if rate_card else None,
    }


def retrieval_table(report: Mapping[str, Any]) -> str:
    k = report["k"]
    rows = [
        f"| Method | Recall@{k} | Precision@{k} | MRR@{k} | nDCG@{k} | Measured / answerable |",
        "| --- | ---: | ---: | ---: | ---: | ---: |",
    ]
    for name, result in report["variants"].items():
        metrics = result["retrieval"]
        fields = [
            metrics[key] for key in ("recall_at_k", "precision_at_k", "mrr_at_k", "ndcg_at_k")
        ]
        values = " | ".join("unknown" if x is None else f"{x:.3f}" for x in fields)
        rows.append(
            f"| {name} | {values} | {result['retrieval_queries_measured']} / "
            f"{result['answerable_queries']} |"
        )
    return "\n".join(rows)


def _shown(value: object, digits: int = 3) -> str:
    if isinstance(value, int | float):
        return f"{value:.{digits}f}"
    return "unknown" if value is None else str(value)


def markdown_report(report: Object) -> str:
    """Render the retrieval, support and operational measures of the saved report."""
    lines = [
        "# Evaluation results",
        "",
        f"Split `{report['split']}`. Configuration `{report['config_digest']}`.",
        "",
        retrieval_table(report),
        "",
        "| Method | Groundedness | Citation correctness | Supporting citation coverage "
        "| Answer coverage | Correct abstention |",
        "| --- | ---: | ---: | ---: | ---: | ---: |",
    ]
    for name, result in report["variants"].items():
        rates = result["answer"]
        values = [
            _shown(rates[k]["value"])
            for k in (
                "groundedness",
                "citation_correctness",
                "supporting_citation_coverage",
                "answer_coverage",
                "correct_abstention",
            )
        ]
        lines.append("| " + " | ".join([name, *values]) + " |")
    lines.extend(
        [
            "",
            "| Method | Errors / attempts | Timeouts | Wall p50 / p95 (ms) "
            "| Retrieval plus rerank p50 / p95 (ms) | Generation p50 / p95 (ms) |",
            "| --- | ---: | ---: | ---: | ---: | ---: |",
        ]
    )
    for name, result in report["variants"].items():
        phase = result["execution"]["query"]
        times = phase["latency_ms"]
        values = [
            f"{_shown(times[k]['p50'], 1)} / {_shown(times[k]['p95'], 1)}"
            for k in ("wall", "retrieval_including_reranking", "generation")
        ]
        lines.append(
            "| "
            + " | ".join(
                [name, f"{phase['errors']} / {phase['attempts']}", str(phase["timeouts"]), *values]
            )
            + " |"
        )
    lines.extend(
        [
            "",
            "The machine-readable report includes the per-query numerators, denominators, "
            "missing measurements, stage sample counts and separately accounted indexing work.",
        ]
    )
    return "\n".join(lines) + "\n"
