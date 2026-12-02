"""Measure only the repository's frozen public corpus in a job-owned disposable DB."""

import argparse
import gzip
import hashlib
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any
from urllib.request import urlopen

from atlas_knowledge.evaluation.__main__ import read_object
from atlas_knowledge.evaluation.contracts import Matrix
from atlas_knowledge.evaluation.dataset import load_corpus
from atlas_knowledge.evaluation.persistence import load_run, save_run
from atlas_knowledge.evaluation.report import build_report, review_packet
from atlas_knowledge.evaluation.runner import collection_plan, run_matrix
from atlas_knowledge.evaluation.runtime import LocalAPI, environment

ROOT = Path(__file__).resolve().parents[1]
STUDY = ROOT / "benchmarks/field-manual-v1"
WORKSPACE = "eval-field-manual-held-out"


def model_manifest(path: Path) -> dict[str, Any]:
    raw = read_object(path)
    assets = (
        "spacy",
        "minilm_graph",
        "minilm_tokenizer",
        "tinybert",
        "tinybert_qemu",
        "tinybert_qemu_package",
        "qwen_weights",
        "llama_binary_archive",
        "llama_cpu_kernel",
    )
    fields = {a + "_sha256" for a in assets}
    if set(raw) != fields | {
        "llama_release",
        "llama_cpu_kernel",
        "context_tokens",
        "tinybert_cpu",
        "threads",
        "seed",
    }:
        raise ValueError("Unexpected public provisioning fields.")
    if any(
        not isinstance(raw[k], str) or not re.fullmatch(r"[a-f0-9]{64}", raw[k]) for k in fields
    ):
        raise ValueError("Expected artifact SHA-256.")
    if (
        raw["llama_release"] != "b6800"
        or raw["llama_cpu_kernel"] != "libggml-cpu-haswell.so"
        or raw["tinybert_cpu"] != "Haswell-v1"
        or raw["context_tokens"] != 4096
        or type(raw["threads"]) is not int
        or raw["threads"] != 1
        or raw["seed"] != 42
    ):
        raise ValueError("Invalid public runtime metadata.")
    return raw


def main() -> None:
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("scratch", type=Path)
    cli.add_argument("output", type=Path)
    cli.add_argument("mode", choices=("cold", "restored"))
    args = cli.parse_args()
    corpus = load_corpus(STUDY)
    matrix = Matrix.model_validate(read_object(STUDY / "matrix.json"))
    sources = sorted(k for k, item in corpus.documents.items() if item.split == "held_out")
    token = secrets.token_urlsafe(32)
    grants = [
        {"workspace_id": WORKSPACE, "collection_id": c, "sources": sources}
        for c in collection_plan(corpus, matrix, "held_out").values()
    ]
    policy = args.scratch / "access.json"
    policy.write_text(
        json.dumps(
            {
                "credentials": [
                    {
                        "principal": "public-benchmark",
                        "sha256": hashlib.sha256(token.encode()).hexdigest(),
                        "grants": grants,
                    }
                ]
            }
        )
    )
    os.environ["ATLAS_ACCESS_FILE"] = str(policy)
    run_environment = environment(ROOT)
    if run_environment["code_dirty"]:
        raise ValueError("Commit the measured source before publishing public benchmark results.")
    run_environment.update(
        {
            "trial": args.mode,
            "concurrency": 1,
            "repetitions": 1,
            "warmup_queries": 0,
            "public_corpus": corpus.dataset_id,
            "model_provisioning": model_manifest(
                Path(os.environ["ATLAS_BENCHMARK_MODEL_MANIFEST"])
            ),
            "command": "./scripts/run-public-benchmark.sh OUTPUT [PUBLIC_INDEX_DUMP]",
        }
    )
    dsn = os.environ["ATLAS_DATABASE_URL"]
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        origin = f"http://127.0.0.1:{sock.getsockname()[1]}"
        process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "atlas_knowledge.api:app",
                "--fd",
                str(sock.fileno()),
                "--no-access-log",
            ],
            pass_fds=(sock.fileno(),),
        )
        try:
            with urlopen(origin + "/api/v1/health", timeout=30) as reply:
                if reply.status != 200:
                    raise RuntimeError("The evaluation API failed to start.")
            raw = run_matrix(
                corpus,
                matrix,
                "held_out",
                workspace_id=WORKSPACE,
                dsn=dsn,
                token=token,
                client=LocalAPI(origin),
                environment=run_environment,
                progress=lambda message: print(message, flush=True),
            )
            card = read_object(ROOT / "benchmarks/rate-cards/openai-2025-04-14.json")
            raw["rate_card"] = card
            raw["report"] = build_report(raw, corpus, rate_card=card)
            run_id = save_run(dsn, WORKSPACE, corpus, matrix, "held_out", token, raw)
            persisted = load_run(dsn, WORKSPACE, run_id, token)
            if persisted != raw:
                raise RuntimeError(
                    "Persisted evaluation evidence differs from the measured result."
                )
        finally:
            process.terminate()
            process.wait(timeout=15)
    payload = json.dumps(
        persisted, ensure_ascii=False, allow_nan=False, separators=(",", ":")
    ).encode()
    (args.output / "evidence.json.gz").write_bytes(gzip.compress(payload, mtime=0))
    (args.output / "blind.json").write_text(
        json.dumps(review_packet(raw, corpus), ensure_ascii=False, indent=2)
    )
    print(
        f"Recorded {len(raw['observations'])} observations for {run_id} at {time.time()}",
        flush=True,
    )


if __name__ == "__main__":
    main()
