"""Audit a saved evaluation using the original judgments and Python's standard library."""

import argparse
import gzip
import hashlib
import json
import math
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


def section_span(raw: Row, hit: Row) -> str:
    doc = raw["publications"][hit["collection_id"]][hit["source_key"]]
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
        check(f"locator.{field}", hit[field], doc[field])
    check("locator.profile", hit["profile_fingerprint"], doc["profile"]["fingerprint"])
    chunk = doc["chunks"][hit["chunk_ordinal"]]
    check("locator.section", hit["section_ordinal"], chunk["section_ordinal"])
    section = doc["sections"][hit["section_ordinal"]]
    check("locator.page", hit["page"], section["page"])
    check("locator.span", chunk["start"] == hit["start"] < hit["end"] <= chunk["end"], True)
    check("locator.chunk content", chunk["text"], section["text"][chunk["start"] : chunk["end"]])
    text: str = section["text"]
    return text[hit["start"] : hit["end"]]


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
        generated = (
            "generation" in times
            or rec.get("stage") == "generation"
            or (not indexing and status is None)
        )
        if probe:
            if row.get("probe_wall_ms") is None:
                continue
            error = row["probe_error_code"]
            status = (
                504 if error in ("client_timeout", "inference_timeout") else (500 if error else 200)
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
    if embedded:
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
        r["http_status"] in (408, 504) or r["error_code"] == "client_timeout" for r in rows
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
                for hit in ranked["retrieval"]["hits"]:
                    check("returned immutable text", hit["text"], section_span(raw, hit))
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


def compare_runs(first: Row, second: Row, *, require_identical: bool = False) -> None:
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
    ):
        check(f"restored trial.{key}", second[key], first[key])

    def by_method(run: Row) -> dict[tuple[str, str], Row]:
        return {(r["variant"], r["query_id"]): r for r in run["observations"]}

    a, b = by_method(first), by_method(second)
    check("restored trial.cells", set(a), set(b))

    def signals(row: Row) -> tuple[object, object]:
        rec = row["response"] or row.get("retrieval_probe") or {}
        retrieval = rec.get("retrieval") or {}
        # Stage rankings and order include immutable source, version and chunk IDs,
        # scores, and both raw branch ranks. Wall times may drift independently.
        ranks = (retrieval.get("inputs"), retrieval.get("hits"), rec.get("reranked"))
        answer = row["response"] or {}
        generation = (
            row["http_status"],
            row["error_code"],
            row.get("probe_error_code"),
            answer.get("status"),
            answer.get("claims"),
            answer.get("evidence"),
        )
        return ranks, generation

    ranking_changes = []
    answer_changes = []
    for cell in sorted(a):
        left, right = signals(a[cell]), signals(b[cell])
        if left[0] != right[0]:
            ranking_changes.append("/".join(cell))
        if left[1] != right[1]:
            answer_changes.append("/".join(cell))
    for label, changes in (
        ("ordered rankings and scores", ranking_changes),
        ("status, generated claims and citations", answer_changes),
    ):
        print(f"Repeat {label}: {len(a) - len(changes)}/{len(a)} identical.")
        if changes:
            print("Differing cells: " + ", ".join(changes))
    if require_identical and (ranking_changes or answer_changes):
        raise ValueError(
            "The published pair differs on retrieved rankings, scores or generated outcomes."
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
    parser.add_argument(
        "--require-identical",
        action="store_true",
        help="Require identical rankings, scores, statuses, claims and citations",
    )
    parser.add_argument(
        "--summary",
        type=Path,
        help="Verify the published JSON summary against both reviewed archives",
    )
    args = parser.parse_args()
    if args.summary and not args.repeat:
        parser.error("--summary requires --repeat")
    if args.require_identical and not args.repeat:
        parser.error("--require-identical requires --repeat")
    record = load(args.raw)
    audit(record, load(args.report) if args.report else record["report"], args.dataset)
    if args.repeat:
        repeat = load(args.repeat)
        audit(repeat, repeat["report"], args.dataset)
        compare_runs(record, repeat, require_identical=args.require_identical)
        if args.summary:
            verify_summary(load(args.summary), record, repeat, (args.raw, args.repeat))
