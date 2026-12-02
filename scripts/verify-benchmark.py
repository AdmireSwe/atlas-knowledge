"""Audit a saved evaluation using the original judgments and Python's standard library."""

import argparse
import gzip
import hashlib
import json
import math
import re
from collections import Counter, defaultdict
from decimal import Decimal
from pathlib import Path
from statistics import fmean, median, quantiles
from typing import Any

type Row = dict[str, Any]

SUPPORT_METRICS = (
    "groundedness",
    "citation_correctness",
    "supporting_citation_coverage",
    "citation_location_validity",
    "answer_coverage",
    "correct_abstention",
    "answer_coverage_among_successes",
    "correct_abstention_among_successes",
)


def load(path: Path) -> Row:
    data = gzip.decompress(path.read_bytes()) if path.suffix == ".gz" else path.read_bytes()
    item = json.loads(data)
    if not isinstance(item, dict):
        raise ValueError(f"{path.name}: expected a JSON object")
    return item


def digest(item: object) -> str:
    payload = json.dumps(
        item, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    )
    return hashlib.sha256(payload.encode()).hexdigest()


def check(label: str, actual: object, expected: object) -> None:
    if isinstance(expected, dict) and isinstance(actual, dict):
        if actual.keys() == expected.keys():
            for key, value in expected.items():
                check(f"{label}.{key}", actual[key], value)
            return
    elif isinstance(expected, Decimal) and isinstance(actual, str):
        if Decimal(actual) == expected:
            return
    elif (
        isinstance(expected, float)
        and isinstance(actual, (float, int))
        and not isinstance(actual, bool)
    ):
        if math.isclose(float(actual), expected, rel_tol=1e-10, abs_tol=1e-12):
            return
    elif actual == expected:
        return
    raise ValueError(f"Benchmark audit mismatch at {label}")


def score(ranks: list[str], grades: dict[str, int], k: int) -> Row:
    seen: set[str] = set()
    values = []
    for doc in ranks:
        grade = grades[doc]
        if doc not in seen:
            values.append(grade)
            seen.add(doc)
    top = values[:k]
    relevant = list(grades.values()).count(2)
    gains = [0, 1, 3]
    discounts = [math.log2(i + 2) for i in range(k)]
    actual = sum(gains[g] / d for g, d in zip(top, discounts, strict=False))
    ideal = sum(
        gains[g] / d for g, d in zip(sorted(grades.values(), reverse=True), discounts, strict=False)
    )
    first = next((1.0 / i for i, g in enumerate(top, 1) if g == 2), 0.0)
    return {
        "recall_at_k": top.count(2) / relevant if relevant else None,
        "precision_at_k": top.count(2) / k,
        "mrr_at_k": first if relevant else None,
        "ndcg_at_k": actual / ideal if ideal else None,
    }


def ratio(flags: list[bool | None]) -> Row:
    n, yes, unknown = len(flags), flags.count(True), flags.count(None)
    return {
        "numerator": yes,
        "denominator": n,
        "unknown": unknown,
        "value": yes / n if n and unknown == 0 else None,
        "among_assessed": yes / (n - unknown) if n > unknown else None,
    }


def verify_support(
    question: str, answer: Row, raw: Row, labels: Row, reported_tasks: list[Row]
) -> dict[str, list[bool | None]]:
    """Construct blind task identities and quote locations from immutable publication text."""
    evidence = {}
    for location in answer["evidence"]:
        text = section_span(raw, location)
        evidence[location["evidence_id"]] = (location, text)
    passages = sorted({text for _, text in evidence.values()})
    check("claim count", len(answer["claims"]), len(reported_tasks))
    flags: dict[str, list[bool | None]] = defaultdict(list)
    for claim, task in zip(answer["claims"], reported_tasks, strict=True):
        linked = []
        for cite in claim["citations"]:
            target = evidence.get(cite["evidence_id"])
            idx, valid = None, False
            if target:
                loc, text = target
                idx = passages.index(text)
                start, end = cite["start"] - loc["start"], cite["end"] - loc["start"]
                valid = (
                    0 <= start < end <= len(text)
                    and text[start:end] == cite["quote"]
                    and all(
                        cite[key] == value
                        for key, value in loc.items()
                        if key not in {"start", "end"}
                    )
                )
            linked.append(({"passage": idx, "quote": cite["quote"]}, valid))
        linked.sort(key=lambda pair: (str(pair[0]["passage"]), pair[0]["quote"]))
        packet = {
            "question": question,
            "claim": claim["text"],
            "passages": passages,
            "citations": [c for c, _ in linked],
        }
        key = digest(["atlas-support-v1", packet])
        check("blind task", task["task_id"], key)
        label = labels.get(key)
        check("attached review", task["label"], label)
        flags["groundedness"].append(None if label is None else label["claim"] == "supported")
        supported = []
        for i, (_, valid) in enumerate(linked):
            flags["citation_location_validity"].append(valid)
            result = valid and (None if label is None else label["citations"][i] == "supported")
            flags["citation_correctness"].append(result)
            supported.append(result)
        flags["supporting_citation_coverage"].append(
            True if True in supported else (None if None in supported else False)
        )
    return flags


def candidate_chunk(raw: Row, hit: Row, *, label: str = "locator") -> tuple[Row, Row]:
    doc = raw["publications"].get(hit["collection_id"], {}).get(hit["source_key"])
    if doc is None:
        raise ValueError(f"{label}: candidate is outside the archived source set.")
    for field in (
        "workspace_id",
        "collection_id",
        "source_key",
        "version_id",
        "revision",
        "digest",
        "document_id",
        "representation_id",
    ):
        check(f"{label}.{field}", hit[field], doc[field])
    check(label + ".profile", hit["profile_fingerprint"], doc["profile"]["fingerprint"])
    ordinal = hit["chunk_ordinal"]
    if type(ordinal) is not int or not 0 <= ordinal < len(doc["chunks"]):
        raise ValueError(f"{label}: chunk ordinal is outside its archived representation.")
    return doc, doc["chunks"][ordinal]


def section_span(raw: Row, hit: Row) -> str:
    doc, chunk = candidate_chunk(raw, hit)
    check("locator.section", hit["section_ordinal"], chunk["section_ordinal"])
    section = doc["sections"][hit["section_ordinal"]]
    check("locator.page", hit["page"], section["page"])
    check("locator.span", chunk["start"] == hit["start"] < hit["end"] <= chunk["end"], True)
    check("locator.chunk content", chunk["text"], section["text"][chunk["start"] : chunk["end"]])
    text: str = section["text"]
    return text[hit["start"] : hit["end"]]


def verify_rankings(raw: Row, record: Row, cell: str) -> None:
    retrieval = record["retrieval"]
    for stage, hits in {
        **retrieval["inputs"],
        "final": retrieval["hits"],
        "reranked": record.get("reranked") or [],
    }.items():
        seen = set()
        for rank, hit in enumerate(hits, 1):
            path = f"{cell}.{stage}[{rank - 1}]"
            _, chunk = candidate_chunk(raw, hit, label=path)
            check(path + ".rank", hit["rank"], rank)
            identity = (hit["representation_id"], hit["chunk_ordinal"])
            if identity in seen or not math.isfinite(hit["score"]):
                raise ValueError(f"{path}: duplicate candidate or nonfinite score.")
            seen.add(identity)
            if stage in ("final", "reranked"):
                check(path + ".end", hit["end"], chunk["end"])
                text = section_span(raw, hit)
                if stage == "final":
                    check(path + ".text", hit["text"], text)
                else:
                    origin = hit["retrieval_rank"]
                    if type(origin) is not int or not 1 <= origin <= len(retrieval["hits"]):
                        raise ValueError(
                            f"{path}: reranked candidate names an invalid original rank."
                        )
                    source = retrieval["hits"][origin - 1]
                    check(
                        path + ".origin",
                        (source["representation_id"], source["chunk_ordinal"]),
                        identity,
                    )
                    check(path + ".original score", hit["retrieval_score"] == source["score"], True)


def observations(
    rows: list[Row],
    *,
    indexing: bool = False,
    embedding_model: Row | None = None,
    probe: bool = False,
) -> list[Row]:
    results = []
    for row in rows:
        rec = row.get("response") or row.get("failure_trace") or {}
        times = {row["stage"]: row["wall_ms"]} if indexing else rec.get("latency_ms", {})
        space = embedding_model
        tokens = (
            (rec.get("retrieval") or {}).get("embedding_tokens")
            if row.get("response") is not None
            else rec.get("embedding_tokens")
        )
        has_embedding = False
        if indexing:
            tokens = rec.get("embedding_tokens")
            space = rec.get("embedding_space")
            has_embedding = row["stage"] == "embedding" and (
                rec["inferred_chunks"] > 0
                if rec.get("inferred_chunks") is not None
                else row.get("reused") is not True
            )
        error = row.get("error_code")
        status = row["http_status"]
        wall = row["wall_ms"]
        # Classify definite exclusions, leaving an opaque failure as possibly billed.
        observed_generation = (
            rec.get("stage") == "generation"
            or "generation" in times
            or any(v is not None for v in (rec.get("usage") or {}).values())
        )
        rejected_before_retrieval = (
            (status, error)
            in {
                (413, "answer_request_too_large"),
                (422, "answer_request_invalid"),
                (429, "answer_capacity_exhausted"),
            }
            and not indexing
            and not probe
        )
        before_generation = (
            rec.get("stage") == "reranking"
            or (
                status == 200
                and rec.get("status") == "insufficient_evidence"
                and rec.get("evidence") == []
            )
            or rejected_before_retrieval
            or (status, error)
            in {
                (409, "incomplete_index"),
                (503, "embedding_unavailable"),
                (503, "embedding_timeout"),
                (503, "storage_unavailable"),
            }
        )
        generated = not indexing and (observed_generation or not before_generation)
        if probe:
            if row.get("probe_wall_ms") is None:
                continue
            error = row["probe_error_code"]
            status = (
                408
                if error == "http_408"
                else 504
                if error in ("client_timeout", "inference_timeout", "http_504", "embedding_timeout")
                else (500 if error else 200)
            )
            wall = row["probe_wall_ms"]
            rec = (row.get("retrieval_probe") or {}).get("retrieval", {})
            tokens = rec.get("embedding_tokens")
            times = {}
            generated = False
        results.append(
            {
                "http_status": status,
                "error_code": error,
                "wall_ms": wall,
                "latency_ms": times,
                "usage": rec.get("usage") or {},
                "model": rec.get("configuration", {}).get("generator")
                or (rec.get("model") if rec.get("stage") == "generation" else None),
                "generated": generated,
                "embedded": has_embedding,
                "before_retrieval": rejected_before_retrieval,
                "embedding_tokens": tokens,
                "embedding_model": {key: space[key] for key in ("provider", "model", "revision")}
                if space
                else None,
            }
        )
    return results


def billing(row: Row, card: Row | None, *, embedded: bool) -> tuple[Row, Row]:
    usage = {
        k: row["usage"].get(k) for k in ("input_tokens", "cached_input_tokens", "output_tokens")
    }
    rate: Row = next((r for r in (card or {}).get("rates", []) if r["model"] == row["model"]), {})
    count, cached, out = usage.values()
    generated = None
    if (
        count is not None
        and out is not None
        and rate.get("input") is not None
        and rate.get("output") is not None
    ):
        full = Decimal(rate["input"]) * count + Decimal(rate["output"]) * out
        cache_price = rate.get("cached_input")
        if cached == 0:
            generated = full / 1_000_000
        elif cache_price is not None:
            discount = Decimal(rate["input"]) - Decimal(cache_price)
            if cached is not None or not discount:
                generated = (full - (cached or 0) * discount) / 1_000_000
    usage["embedding_tokens"] = row["embedding_tokens"]
    rate = next(
        (r for r in (card or {}).get("rates", []) if r["model"] == row["embedding_model"]), {}
    )
    vector_fee = None
    if row["embedding_tokens"] is not None and rate.get("embedding") is not None:
        vector_fee = Decimal(rate["embedding"]) * row["embedding_tokens"] / 1_000_000
    detail = {
        "tokens": usage,
        "currency": (card or {}).get("currency"),
        "generation_cost": generated,
        "embedding_cost": vector_fee,
    }
    applicable = {}
    costs = []
    if row["generated"]:
        applicable.update({k: v for k, v in usage.items() if k != "embedding_tokens"})
        applicable["generation_cost"] = generated
        costs.append(generated)
    if embedded and not row["before_retrieval"]:
        applicable.update(embedding_cost=vector_fee, embedding_tokens=row["embedding_tokens"])
        costs.append(vector_fee)
    if costs:
        applicable["total_cost"] = None if None in costs else sum(c for c in costs if c is not None)
    return detail, applicable


def verify_execution(
    name: str, rows: list[Row], reported: Row, card: Row | None, *, embeds_queries: bool = False
) -> None:
    success = [r for r in rows if r["http_status"] == 200]
    errors = len(rows) - len(success)
    timeouts = sum(
        r["http_status"] in (408, 504) or r["error_code"] in ("client_timeout", "embedding_timeout")
        for r in rows
    )
    for key, expectation in (
        ("attempts", len(rows)),
        ("successes", len(success)),
        ("errors", errors),
        ("timeouts", timeouts),
        ("timeout_rate", timeouts / len(rows) if rows else None),
        ("error_rate", errors / len(rows) if rows else None),
        ("currency", (card or {}).get("currency")),
    ):
        check(f"{name}.{key}", reported[key], expectation)
    verify_times(name + ".all", rows, reported["latency_ms"])
    verify_times(name + ".successful", success, reported["successful_latency_ms"])
    samples: dict[str, list[int | Decimal | None]] = defaultdict(list)
    for row in rows:
        _, components = billing(row, card, embedded=embeds_queries or row["embedded"])
        for k, v in components.items():
            samples[k].append(v)
    for key in (
        "input_tokens",
        "cached_input_tokens",
        "output_tokens",
        "embedding_tokens",
        "generation_cost",
        "embedding_cost",
        "total_cost",
    ):
        vals = samples[key]
        present = [val for val in vals if val is not None]
        subtotal = sum(present) if present else None
        actual = reported["tokens"][key] if key.endswith("_tokens") else reported[key]
        check(
            f"{name}.{key}",
            actual,
            {
                "known": len(present),
                "unknown": len(vals) - len(present),
                "known_sum": subtotal,
                "total": subtotal if len(vals) == len(present) else None,
            },
        )


def verify_times(name: str, rows: list[Row], reported: Row) -> None:
    stage_samples: dict[str, list[float]] = defaultdict(list)
    for row in rows:
        stage_samples["wall"].append(row["wall_ms"])
        times = row["latency_ms"]
        for stage, ms in times.items():
            stage_samples[stage].append(ms)
        if "retrieval" in times:
            stage_samples["retrieval_including_reranking"].append(
                times["retrieval"] + times.get("reranking", 0)
            )
    expected_stages = set(stage_samples) | {"wall", "generation", "retrieval_including_reranking"}
    check(name + ".stages", sorted(reported), sorted(expected_stages))
    for stage in expected_stages:
        vals = stage_samples[stage]
        p95 = (
            quantiles(vals, n=100, method="inclusive")[94]
            if len(vals) > 1
            else vals[0]
            if vals
            else None
        )
        check(
            f"{name}.{stage}",
            reported[stage],
            {"n": len(vals), "p50": median(vals) if vals else None, "p95": p95},
        )


def verify_ballots(review: Row, tasks: set[str]) -> None:
    ballots = review.get("ballots")
    if ballots is None:
        return
    check("reviewers.count", len(ballots), 2)
    check("reviewers.distinct", len({b["reviewer_id"] for b in ballots}), 2)
    left, right = (b["labels"] for b in ballots)
    third = (review.get("adjudication") or {}).get("labels", {})
    totals = {
        "paired_claims": 0,
        "matched_claims": 0,
        "paired_citations": 0,
        "matched_citations": 0,
    }
    labels = {}
    for task in tasks:
        if task not in left or task not in right:
            continue
        a, b = left[task], right[task]
        same = a["claim"] == b["claim"]
        totals["paired_claims"] += 1
        totals["matched_claims"] += int(same)
        pairs = list(zip(a["citations"], b["citations"], strict=True))
        totals["paired_citations"] += len(pairs)
        totals["matched_citations"] += sum(x == y for x, y in pairs)
        if same and all(x == y for x, y in pairs):
            labels[task] = {**a, "resolution": "agreement"}
        elif task in third:
            labels[task] = {**third[task], "resolution": "adjudicated"}
    check("review agreement", review["outcome"]["agreement"], totals)
    check("review resolved", review["outcome"]["labels"], labels)
    check("review unresolved", review["outcome"]["unresolved"], sorted(tasks - labels.keys()))


def audit(raw: Row, report: Row, dataset: Path) -> None:
    manifest = load(dataset / "manifest.json")
    if raw.get("environment", {}).get("public_corpus") is not None:
        protocol = load(dataset / "protocol.json")
        check("public study identity", raw["environment"]["public_corpus"], manifest["dataset_id"])
        check("public study split", raw["split"], protocol["split"])
    for filename, checksum in manifest["sha256"].items():
        check(
            "dataset.file", hashlib.sha256((dataset / filename).read_bytes()).hexdigest(), checksum
        )
    check("dataset.digest", raw["dataset_digest"], digest(manifest))
    check("matrix.raw", raw["matrix_digest"], digest(raw["matrix"]))
    if (dataset / "matrix.json").exists():
        matrix = load(dataset / "matrix.json")
        for v in matrix["variants"]:
            v.setdefault("embedding", None)
            v.setdefault("reranker", None)
        check("frozen.matrix", raw["matrix"], matrix)
    check("config.raw", raw["config_digest"], digest(raw["effective_configuration"]))
    check("report.configuration", report["config_digest"], raw["config_digest"])
    check("report.observations", report["observations_digest"], digest(raw["observations"]))
    check("report.matrix", report["matrix_digest"], digest(raw["matrix"]))
    labels = raw.get("review", {}).get("outcome", {}).get("labels", {})
    check("report.labels", report["review_labels_digest"], digest(labels))
    questions = {
        k: q for k, q in load(dataset / "queries.json").items() if q["split"] == raw["split"]
    }
    docs = {
        k: doc for k, doc in load(dataset / "corpus.json").items() if doc["split"] == raw["split"]
    }
    eligible = set(docs)
    for cid, snapshot in raw["publications"].items():
        check("published inventory", set(snapshot), eligible)
        for key, doc in snapshot.items():
            check(
                "source.sha256",
                doc["digest"],
                hashlib.sha256(docs[key]["text"].encode()).hexdigest(),
            )
            section_words = [
                word for section in doc["sections"] for word in section["text"].split()
            ]
            check("source text", section_words, docs[key]["text"].removeprefix("\ufeff").split())
            check(
                "snapshot.scope",
                (doc["workspace_id"], doc["collection_id"], doc["source_key"]),
                (raw["workspace_id"], cid, key),
            )
    card = raw.get("rate_card")
    check("report.pricing", report["rate_card_digest"], digest(card) if card else None)
    verify_execution(
        "indexing", observations(raw["indexing"], indexing=True), report["indexing"], card
    )
    check(
        "indexing.reused",
        report["indexing"]["reused"],
        sum(r.get("reused") is True for r in raw["indexing"]),
    )
    embeds = {v["name"]: v.get("embedding") is not None for v in raw["matrix"]["variants"]}
    model_space = {
        v["name"]: raw["models"]["embeddings"].get(v.get("embedding"))
        for v in raw["matrix"]["variants"]
    }
    methods = {v["name"]: v["method"] for v in raw["matrix"]["variants"]}
    cells = {(v, q) for v in methods for q in questions}
    check(
        "matrix cells",
        Counter((r["variant"], r["query_id"]) for r in raw["observations"]),
        Counter(cells),
    )
    check(
        "report cells",
        Counter((r["variant"], r["query_id"]) for r in report["queries"]),
        Counter(cells),
    )
    results = {(r["variant"], r["query_id"]): r for r in report["queries"]}
    k = raw["matrix"]["k"]
    for variant, method in methods.items():
        rows = [r for r in raw["observations"] if r["variant"] == variant]
        stat = report["variants"][variant]
        macro: dict[str, list[float]] = defaultdict(list)
        scored = 0
        answers: dict[str, list[bool | None]] = defaultdict(list)
        for row in rows:
            qid = row["query_id"]
            q = questions[qid]
            check("judgment coverage", set(q["judgments"]), eligible)
            cell = results[(variant, qid)]
            check("per-question labels", cell["judgments"], q["judgments"])
            attempts = observations([row], embedding_model=model_space[variant])
            details, _ = billing(attempts[0], card, embedded=embeds[variant])
            check("per-question usage/price", cell["query_accounting"], details)
            probes = observations([row], probe=True, embedding_model=model_space[variant])
            if "probe_accounting" in cell:
                probe_bill = (
                    billing(probes[0], card, embedded=embeds[variant])[0] if probes else None
                )
                check("per-question diagnostic usage/price", cell["probe_accounting"], probe_bill)
            usable = 2 in q["judgments"].values()
            response = row["response"] if row["http_status"] == 200 else None
            ranked = response or row.get("retrieval_probe")
            if ranked is not None:
                hits = (
                    ranked["reranked"] if method == "hybrid_rerank" else ranked["retrieval"]["hits"]
                )
                verify_rankings(raw, ranked, f"{variant}/{qid}")
                documents = [h["source_key"] for h in hits]
                check("result rank order", [h["rank"] for h in hits], list(range(1, len(hits) + 1)))
                check("reported ranking", cell["ranked_sources"], documents)
                metrics = score(documents, q["judgments"], k)
                check("per-query retrieval", cell["retrieval"], metrics)
                if usable:
                    scored += 1
                    for key, v in metrics.items():
                        macro[key].append(v)
            else:
                check("unavailable retrieval", cell["retrieval"], None)
            status = response["status"] if response else "failed"
            flags = (
                verify_support(q["text"], response, raw, labels, cell["assessments"])
                if response
                else defaultdict(list)
            )
            coverage_metric, credited_status = (
                ("answer_coverage", "answered")
                if usable
                else ("correct_abstention", "insufficient_evidence")
            )
            flags[coverage_metric].append(status == credited_status)
            if response:
                flags[coverage_metric + "_among_successes"].append(status == credited_status)
            for key in SUPPORT_METRICS:
                check("per-question." + key, cell["answer_metrics"][key], ratio(flags[key]))
                answers[key].extend(flags[key])
        total = sum(2 in q["judgments"].values() for q in questions.values())
        check("answerable", stat["answerable_queries"], total)
        check("measured", stat["retrieval_queries_measured"], scored)
        for key in ("recall_at_k", "precision_at_k", "mrr_at_k", "ndcg_at_k"):
            check(
                "macro." + key,
                stat["retrieval"][key],
                fmean(macro[key]) if scored == total and total else None,
            )
        for key in SUPPORT_METRICS:
            check("support." + key, stat["answer"][key], ratio(answers[key]))
        verify_execution(
            variant,
            observations(rows, embedding_model=model_space[variant]),
            stat["execution"]["query"],
            card,
            embeds_queries=embeds[variant],
        )
        if "retrieval_probes" in stat:
            verify_execution(
                variant + ".probes",
                observations(rows, probe=True, embedding_model=model_space[variant]),
                stat["retrieval_probes"],
                card,
                embeds_queries=embeds[variant],
            )
    tasks = {a["task_id"] for cell in results.values() for a in cell["assessments"]}
    verify_ballots(raw.get("review", {}), tasks)
    print(f"Verified {len(cells)} query/variant records across {len(methods)} variants.")


# Candidate scores may differ slightly on another CPU/runtime. All other fields are exact.
SCORE_ABS_TOL = 1e-7
SCORE_REL_TOL = 1e-6
_MISSING = object()


def display_value(value: object, field: str) -> str:
    if value is _MISSING:
        return "<missing>"
    if value is None or isinstance(value, (bool, int, float)):
        return str(value)
    # Operator metadata, passages, citations and model replies can contain private text.
    if isinstance(value, str):
        if (
            field
            in {"document_id", "version_id", "representation_id", "digest", "profile_fingerprint"}
            and all(c in "0123456789abcdef-" for c in value)
            and len(value) in (36, 64)
        ):
            return value
        return f"string(len={len(value)}, sha256={digest(value)[:16]})"
    if isinstance(value, dict) and {"document_id", "chunk_ordinal"} <= value.keys():
        doc = display_value(value["document_id"], "document_id")
        ordinal = display_value(value["chunk_ordinal"], "chunk_ordinal")
        return f"document={doc},chunk={ordinal}"
    return f"{type(value).__name__}(sha256={digest(value)[:16]})"


def differences(
    path: str, want: Any, got: Any, *, candidate_scores: bool = False
) -> list[tuple[str, bool]]:
    """Return each changed field and whether it is an admissible numeric score drift."""
    if isinstance(want, dict) and isinstance(got, dict):
        result = []
        for key in sorted(want.keys() | got.keys()):
            # A user-defined metadata key is itself potentially private.
            name = digest(key)[:16] if ".metadata" in path else key
            result.extend(
                differences(
                    f"{path}.{name}",
                    want.get(key, _MISSING),
                    got.get(key, _MISSING),
                    candidate_scores=candidate_scores,
                )
            )
        return result
    if isinstance(want, list) and isinstance(got, list):
        result = []
        if len(want) != len(got):
            result.append((f"{path}.length expected={len(want)} actual={len(got)}", False))
        for index, (a, b) in enumerate(zip(want, got, strict=False)):
            result.extend(differences(f"{path}[{index}]", a, b, candidate_scores=candidate_scores))
        for index in range(min(len(want), len(got)), max(len(want), len(got))):
            a = want[index] if index < len(want) else _MISSING
            b = got[index] if index < len(got) else _MISSING
            result.append(
                (
                    f"{path}[{index}] expected={display_value(a, '')} "
                    f"actual={display_value(b, '')}",
                    False,
                )
            )
        return result
    field = path.rsplit(".", 1)[-1]
    numeric_scores = (
        candidate_scores
        and re.fullmatch(
            r"ranking\.(response|retrieval_probe)\."
            r"((hits|inputs\.(lexical|semantic))\[\d+\]\.score|reranked\[\d+\]\.(retrieval_score|score))",
            path,
        )
        is not None
        and type(want) in {int, float}
        and type(got) in {int, float}
    )
    if numeric_scores:
        if math.isfinite(want) and math.isfinite(got) and want == got:
            return []
        allowed = (
            math.isclose(want, got, rel_tol=SCORE_REL_TOL, abs_tol=SCORE_ABS_TOL)
            and math.isfinite(want)
            and math.isfinite(got)
        )
        return [(f"{path} expected={want!r} actual={got!r} delta={got - want:+.9g}", allowed)]
    if type(want) is type(got) and want == got:
        return []
    return [
        (f"{path} expected={display_value(want, field)} actual={display_value(got, field)}", False)
    ]


def replay_evidence(row: Row) -> tuple[Row, Row]:
    ranks = {}
    for key in ("response", "retrieval_probe"):
        rec = row.get(key)
        if rec is not None:
            ret = rec["retrieval"]
            ranks[key] = {
                "configuration": ret.get("configuration"),
                "inputs": ret["inputs"],
                "hits": ret["hits"],
                "reranked": rec.get("reranked"),
            }
    answer = row.get("response") or {}
    trace = row.get("failure_trace")
    outcomes = {
        "http_status": row["http_status"],
        "error_code": row["error_code"],
        "answer_status": answer.get("status"),
        "claims": answer.get("claims"),
        "evidence": answer.get("evidence"),
        "probe_attempted": row.get("probe_wall_ms") is not None,
        "probe_error_code": row.get("probe_error_code"),
        "failure_trace": None
        if trace is None
        else {k: v for k, v in trace.items() if k != "latency_ms"},
    }
    return ranks, outcomes


def compare_runs(
    first: Row, second: Row, *, require_identical: bool = False, require_equivalent: bool = False
) -> None:
    first_id = first.get("reviewed_run_id") or first["run_id"]
    second_id = second.get("reviewed_run_id") or second["run_id"]
    if first_id == second_id:
        raise ValueError("A repeat requires a different original execution ID.")
    if digest(first["observations"]) == digest(second["observations"]):
        raise ValueError("The two executions have identical raw observation digests.")
    for key in (
        "dataset_digest",
        "matrix_digest",
        "config_digest",
        "split",
        "models",
        "publications",
        "execution",
    ):
        check(f"restored trial.{key}", second[key], first[key])
    expected = [
        (v, q)
        for v in first["execution"]["variant_order"]
        for q in first["execution"]["query_order"]
    ]
    if len(set(expected)) != len(expected):
        raise ValueError("The recorded execution schedule repeats a query or method.")
    for run in (first, second):
        check(
            "executed cell order",
            [(r["variant"], r["query_id"]) for r in run["observations"]],
            expected,
        )
    drift_cells = 0
    non_equivalent = 0
    same_ranks = 0
    same_outcomes = 0
    for (variant, query), left, right in zip(
        expected, first["observations"], second["observations"], strict=True
    ):
        lr, lo = replay_evidence(left)
        rr, ro = replay_evidence(right)
        deltas = differences("ranking", lr, rr, candidate_scores=True)
        same_ranks += int(not deltas)
        outputs = differences("outcome", lo, ro)
        same_outcomes += int(not outputs)
        all_deltas = deltas + outputs
        if all_deltas:
            drift_cells += 1
            non_equivalent += int(any(not within for _, within in all_deltas))
            for message, within in all_deltas:
                note = " (within score tolerance)" if within else ""
                print(f"{variant}/{query} {message}{note}")
    n = len(expected)
    print(f"Repeat ordered rankings and scores: {same_ranks}/{n} identical.")
    print(f"Repeat status, generated claims and citations: {same_outcomes}/{n} identical.")
    print(
        f"Repeat within score tolerance (rel={SCORE_REL_TOL:g}, abs={SCORE_ABS_TOL:g}) "
        f"and otherwise identical: {n - non_equivalent}/{n}."
    )
    if require_identical and drift_cells:
        raise ValueError("The repeat differs under exact comparison.")
    if require_equivalent and non_equivalent:
        raise ValueError(
            "The repeat differs outside the permitted score tolerance or on an exact field."
        )


def verify_summary(summary: Row, first: Row, second: Row, files: tuple[Path, Path]) -> None:
    report = first["report"]
    review = first["review"]
    ballots = review["ballots"]
    expected = {
        "dataset": first["dataset_id"],
        "dataset_revision": first["dataset_revision"],
        "dataset_digest": first["dataset_digest"],
        "matrix_digest": first["matrix_digest"],
        "effective_configuration_digest": first["config_digest"],
        "split": first["split"],
        "cutoff": report["k"],
        "attempts": len(first["observations"]),
        "relevance_review": first["judgment_provenance"],
        "factual_support_review": {
            "rubric": ballots[0]["rubric_version"],
            "reviewers": [b["reviewer_id"] for b in ballots],
            "adjudicator": (review.get("adjudication") or {}).get("reviewer_id"),
            "agreement": review["outcome"]["agreement"],
            "unresolved": len(review["outcome"]["unresolved"]),
        },
        "models": first["models"],
        "environment": first["environment"],
        "indexing": report["indexing"],
        "variants": report["variants"],
        "archives": [
            {
                "archive": path.name,
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                "observations_digest": digest(record["observations"]),
                "trial": record["environment"]["trial"],
                "reviewed_run_id": record["run_id"],
                "raw_run_id": record["reviewed_run_id"],
                "code_revision": record["environment"]["code_revision"],
            }
            for path, record in zip(files, (first, second), strict=True)
        ],
    }
    for key, value in expected.items():
        check("published summary." + key, summary[key], value)
    print("Verified published summary, archive hashes and raw observation digests.")


def verify_review_file(review: Row, runs: tuple[Row, Row], paths: tuple[Path, Path]) -> None:
    check("standalone review schema", review["schema_version"], 1)
    check("standalone review rubric version", review["rubric_version"], "atlas-support-v1")
    # Pin the instructions independently of both the installed evaluator and release file.
    rubric_sha = "f1876c866b4a91a435c82f220d852342178a38b3438a0c34a0ff03b0214f4e28"
    check("standalone rubric", hashlib.sha256(review["rubric"].encode()).hexdigest(), rubric_sha)
    origins = review["provenance"]
    revision = origins["review_code_revision"]
    if (
        not isinstance(revision, str)
        or len(revision) != 40
        or any(c not in "0123456789abcdef" for c in revision)
    ):
        raise ValueError("The standalone review must identify its complete review code revision.")
    expected = {}
    for run, path in zip(runs, paths, strict=True):
        check("standalone review dataset", origins["dataset_digest"], run["dataset_digest"])
        check(
            "standalone resolved labels",
            origins["review_labels_digest"],
            run["report"]["review_labels_digest"],
        )
        for field in ("ballots", "adjudication", "outcome"):
            check("standalone " + field, review[field], run["review"][field])
        expected[path.name] = {
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "run_id": run["run_id"],
            "reviewed_run_id": run["reviewed_run_id"],
        }
    check("standalone review archives", origins["archives"], expected)
    print("Verified standalone rubric, ballots, adjudication and outcome against both archives.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("raw", type=Path, help="Raw run record (.json or .json.gz)")
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument(
        "--report", type=Path, help="Separate report, if omitted from the run record"
    )
    parser.add_argument(
        "--repeat",
        type=Path,
        help="Also audit and compare a second execution on the restored public index",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--require-identical",
        action="store_true",
        help="Require identical rankings, scores, statuses, claims and citations",
    )
    mode.add_argument(
        "--require-equivalent",
        action="store_true",
        help="Require identical outcomes and candidates within the documented score tolerances",
    )
    parser.add_argument(
        "--summary",
        type=Path,
        help="Verify the published JSON summary against both reviewed archives",
    )
    parser.add_argument(
        "--review-file",
        type=Path,
        help="Verify the standalone blind review against both reviewed archives",
    )
    args = parser.parse_args()
    if args.review_file and not args.repeat:
        parser.error("--review-file requires --repeat")
    if args.summary and not args.repeat:
        parser.error("--summary requires --repeat")
    if (args.require_identical or args.require_equivalent) and not args.repeat:
        parser.error("A required replay comparison needs --repeat")
    record = load(args.raw)
    audit(record, load(args.report) if args.report else record["report"], args.dataset)
    if args.repeat:
        repeat = load(args.repeat)
        audit(repeat, repeat["report"], args.dataset)
        compare_runs(
            record,
            repeat,
            require_identical=args.require_identical,
            require_equivalent=args.require_equivalent,
        )
        if args.summary:
            verify_summary(load(args.summary), record, repeat, (args.raw, args.repeat))
        if args.review_file:
            verify_review_file(load(args.review_file), (record, repeat), (args.raw, args.repeat))
