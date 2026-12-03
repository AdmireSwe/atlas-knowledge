"""Recompute Workshop Register summaries and frozen gates using only saved observations."""

import argparse
import gzip
import hashlib
import json
import math
import re
from collections import Counter
from pathlib import Path
from statistics import median

HERE = Path(__file__).resolve().parent
FROZEN_MANIFEST = "02d712d4a62458abf35ac0d8ba63d498e5fe01278e2f39641877ac89b245efe8"


def quantile(values: list[float], p: float) -> float:
    ordered = sorted(values)
    if not ordered or any(not math.isfinite(x) or x < 0 for x in ordered):
        raise ValueError("Expected finite nonnegative observations")
    i = p * (len(ordered) - 1)
    lo = int(i)
    return ordered[lo] + (ordered[math.ceil(i)] - ordered[lo]) * (i - lo)


def distribution(values: list[float]) -> dict:
    return {"n": len(values), **{f"p{p}": quantile(values, p / 100) for p in (50, 95, 99)}}


def summarize(raw: dict, cfg: dict) -> dict:
    expected = {"ingest-c2": (1, cfg["documents"]), "embed-c2": (1, cfg["documents"])}
    for stage in ("lexical", "semantic", "hybrid"):
        for clients in cfg["search_clients"]:
            expected[f"{stage}-c{clients}"] = (cfg["query_rounds"], cfg["search_per_round"])
    for stage in ("rerank", "answer"):
        expected[stage + "-c1"] = (cfg["query_rounds"], cfg[stage + "_per_round"])
    limits = cfg["limits"]
    checks: dict[str, bool] = {}
    cells: dict[str, dict] = {}
    if set(raw["batches"]) != set(expected):
        raise ValueError("Missing or unexpected workload cells")
    if raw["corpus_sha256"] != cfg["corpus_sha256"]:
        raise ValueError("Wrong corpus")
    if raw["manifest_sha256"] != FROZEN_MANIFEST:
        raise ValueError("Performance protocol differs from the pre-measurement freeze")
    info = raw["environment"]
    checks["provenance"] = (
        info["code_dirty"] is False
        and bool(re.fullmatch(r"[a-f0-9]{40}", info["code_revision"]))
        and bool(re.fullmatch(r"[a-f0-9]{64}", info["wheel_sha256"]))
        and info["architecture"] == "x86_64"
        and info["db_image"] == cfg["database"]
        and all(
            info["models"][key] == cfg[model]["sha256"]
            for key, model in (
                ("spacy_sha256", "embedding"),
                ("tinybert_sha256", "reranker"),
                ("qwen_weights_sha256", "generator"),
            )
        )
    )
    for cell, (rounds, count) in expected.items():
        batches = raw["batches"][cell]
        checks[cell + "_schedule"] = len(batches) == rounds and all(
            len(b["requests"]) == count
            and b["seconds"] > 0
            and [r["index"] for r in b["requests"]] == list(range(i * count, (i + 1) * count))
            for i, b in enumerate(batches)
        )
        rows = [r for b in batches for r in b["requests"]]
        success = [r for r in rows if r["status"] == 200 and r["valid"]]
        failures = len(rows) - len(success)
        invalid = sum(r["status"] == 502 and r.get("code") == "invalid_model_output" for r in rows)
        timeouts = sum(
            r.get("code") in ("inference_timeout", "client_timeout", "embedding_timeout")
            or r["status"] in (408, 504)
            for r in rows
        )
        limited = sum(r["status"] == 429 for r in rows)
        allowance = limits["model_output_failure_rate_max"] if cell == "answer-c1" else 0
        checks[cell + "_errors"] = (
            failures - invalid <= limits["infrastructure_errors_max"]
            and invalid / len(rows) <= allowance
            and timeouts <= limits["normal_timeouts_max"]
            and limited <= limits["normal_rate_limits_max"]
        )
        seconds = sum(b["seconds"] for b in batches)
        lat = distribution([r["wall_ms"] for r in rows])
        stages = sorted({s for r in rows for s in r["stage_ms"]})
        cells[cell] = {
            "attempts": len(rows),
            "successful": len(success),
            "errors": failures,
            "error_rate": failures / len(rows),
            "timeouts": timeouts,
            "rate_limited": limited,
            "status_counts": dict(sorted(Counter(str(r["status"]) for r in rows).items())),
            "wall_ms": lat,
            "elapsed_s": seconds,
            "success_rps": len(success) / seconds,
            "batch_success_rps": [
                sum(r["status"] == 200 and r["valid"] for r in b["requests"]) / b["seconds"]
                for b in batches
            ],
            "stage_ms": {
                s: distribution([r["stage_ms"][s] for r in rows if s in r["stage_ms"]])
                for s in stages
            },
        }
        rate = cells[cell]["success_rps"]
        service_stages = sorted({s for r in rows for s in r.get("service_stage_ms", {})})
        if service_stages:
            cells[cell]["service_stage_ms"] = {
                s: distribution(
                    [r["service_stage_ms"][s] for r in rows if s in r.get("service_stage_ms", {})]
                )
                for s in service_stages
            }
        stage, _, clients = cell.partition("-c")
        if stage in ("lexical", "semantic", "hybrid"):
            for percentile in ("p95", "p99"):
                checks[cell + "_" + percentile] = (
                    lat[percentile] <= limits["search_" + percentile + "_ms_max"][stage]
                )
            if clients == "4":
                checks[cell + "_throughput"] = rate >= limits["concurrent_rps_min"][stage]
        elif stage == "ingest":
            checks["ingest_throughput"] = rate >= limits["ingest_docs_per_s_min"]
        elif stage == "embed":
            chunks = sum(r.get("inferred_chunks", 0) for r in success)
            checks["inferred_chunks"] = chunks == cfg["sections_and_chunks"]
            cells[cell]["inferred_chunks_per_s"] = chunks / seconds
            checks["embedding_throughput"] = chunks / seconds >= limits["embed_chunks_per_s_min"]
        elif stage in ("rerank", "answer"):
            checks[cell + "_p95"] = lat["p95"] <= limits[stage + "_wall_p95_ms_max"]
            if stage == "answer":
                checks["answer_p99"] = lat["p99"] <= limits["answer_wall_p99_ms_max"]
    warmed = set(expected) - {"ingest-c2", "embed-c2"}
    checks["warmup_schedule"] = set(raw["warmups"]) == warmed and all(
        len(raw["warmups"][name]) == cfg["warmups_per_cell"]
        and all(r["status"] == 200 and r["valid"] for r in raw["warmups"][name])
        for name in warmed
    )
    chunk = raw["chunk_rounds"]
    checks["chunk_schedule"] = len(chunk) == cfg["chunk_micro_rounds"] and all(
        r["chunks"] == cfg["sections_and_chunks"] and r["seconds"] > 0 for r in chunk
    )
    chunk_rate = sum(r["chunks"] for r in chunk) / sum(r["seconds"] for r in chunk)
    checks["chunk_throughput"] = chunk_rate >= limits["chunk_chunks_per_s_min"]
    gin = distribution(raw["gin_rebuild_ms"])
    checks["gin_construction"] = (
        gin["n"] == cfg["reindex_rounds"] and gin["p95"] <= limits["gin_rebuild_p95_ms_max"]
    )
    db = raw["database"]
    checks["stored_population"] = db["counts"] == {
        "documents": cfg["documents"],
        "chunks": cfg["sections_and_chunks"],
        "embeddings": cfg["sections_and_chunks"],
    }
    checks["database_storage"] = 0 < db["database_bytes"] <= limits["db_size_bytes_max"]
    checks["index_storage"] = (
        0 < sum(db["indexes"].values()) <= limits["all_relation_indexes_bytes_max"]
    )
    checks["lexical_gin_present"] = db["indexes"].get("atlas_chunk_lexical_gin", 0) > 0
    checks["embedding_storage"] = db["tables"].get("atlas_chunk_embedding", 0) > 0
    samples = raw["resources"]
    elapsed = samples[-1]["monotonic_s"] - samples[0]["monotonic_s"]
    resources = {}
    for name in ("api", "generator", "db"):
        m = [sample["trees"][name] for sample in samples]
        peak = max(row["rss_bytes"] for row in m)
        cpu = m[-1]["cpu_seconds"] - m[0]["cpu_seconds"]
        checks[name + "_resource"] = (
            len(m) > 2
            and elapsed > 0
            and cpu > 0
            and 0 < peak <= limits[name + "_tree_peak_rss_bytes_max"]
        )
        resources[name] = {
            "samples": len(m),
            "peak_rss_bytes": peak,
            "cpu_seconds": cpu,
            "mean_cpu_cores": cpu / elapsed,
        }
    faults = raw["probes"]
    checks["rate_limit_probe"] = faults["admitted"]["status"] == 200 and (
        faults["limited"]["status"],
        faults["limited"]["code"],
        int(faults["limited"]["retry_after"] or 0),
    ) == (429, "request_limit", 60)
    checks["timeout_probe"] = (faults["timeout"]["status"], faults["timeout"]["code"]) == (
        504,
        "inference_timeout",
    )
    return {
        "schema_version": 1,
        "revision": raw["environment"]["code_revision"],
        "manifest_sha256": raw["manifest_sha256"],
        "corpus_sha256": raw["corpus_sha256"],
        "checks": checks,
        "passed": all(checks.values()),
        "cells": cells,
        "chunk_chunks_per_s": chunk_rate,
        "gin_rebuild_ms": gin,
        "resources": resources,
        "resource_elapsed_s": elapsed,
        "database": db,
        "probes": faults,
        "chunk_round_median_s": median(r["seconds"] for r in chunk),
    }


def main() -> None:
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("raw", type=Path)
    cli.add_argument("--check-summary", type=Path)
    cli.add_argument("--revision", help="Require a specific measured Git commit.")
    args = cli.parse_args()
    with gzip.open(args.raw, "rt") as source:
        raw = json.load(source)
    manifest = (HERE / "workload.json").read_bytes()
    if hashlib.sha256(manifest).hexdigest() != FROZEN_MANIFEST:
        raise SystemExit("Local performance protocol differs from its frozen digest.")
    result = summarize(raw, json.loads(manifest))
    if args.revision and result["revision"] != args.revision:
        raise SystemExit("Raw observations are from a different Git commit.")
    if args.check_summary and result != json.loads(args.check_summary.read_bytes()):
        raise SystemExit("Published summary differs from raw evidence.")
    if not result["passed"]:
        raise SystemExit(
            "Failed budgets: " + ", ".join(k for k, v in result["checks"].items() if not v)
        )
    print(f"Verified {len(result['checks'])} performance checks on {result['revision']}.")


if __name__ == "__main__":
    main()
