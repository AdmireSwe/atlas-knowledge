"""Measure the release wheel on a newly provisioned, exclusively owned register database."""

import argparse
import gzip
import hashlib
import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

import psycopg
from corpus import corpus_digest, document, query
from report import summarize
from resources import Sampler

from atlas_knowledge.domain.chunking import get_chunker
from atlas_knowledge.domain.documents import ParsedSection
from atlas_knowledge.evaluation.runtime import environment

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
CFG = json.loads((HERE / "workload.json").read_bytes())
API = "/api/v1/workspaces/workshop"
DOCS = API + "/collections/register/documents/"
Json = dict[str, Any]


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


class Client:
    def __init__(self, origin: str, token: str):
        self.origin = origin
        self.token = token

    def request(self, route: str, method="GET", body=None, media="application/json"):
        headers = {"Authorization": "Bearer " + self.token, "Content-Type": media}
        payload = body if isinstance(body, bytes) else json.dumps(body).encode() if body else None
        req = Request(self.origin + route, payload, headers, method=method)
        opener = build_opener(ProxyHandler({}), NoRedirect())
        start = time.perf_counter()
        status = code = retry = execution = None
        data = {}
        try:
            try:
                reply = opener.open(req, timeout=CFG["service"]["client_timeout_seconds"])
            except HTTPError as error:
                reply = error
            with reply:
                status = reply.status
                retry = reply.headers.get("Retry-After")
                execution = reply.headers.get("X-Execution-ID")
                data = json.load(reply)
                if status != 200:
                    code = data.get("code", "http_" + str(status))
        except (TimeoutError, URLError, ConnectionError) as error:
            code = (
                "client_timeout"
                if isinstance(getattr(error, "reason", error), TimeoutError)
                else "transport_error"
            )
        elapsed = (time.perf_counter() - start) * 1000
        record = {
            "status": status,
            "code": code,
            "execution_id": execution,
            "wall_ms": elapsed,
            "retry_after": retry,
            "stage_ms": data.get("latency_ms", {}),
        }
        return record, data


@contextmanager
def serve(
    env: dict[str, str], token: str, folder: Path, label: str
) -> Iterator[tuple[Client, int]]:
    with socket.socket() as sock, (folder / (label + ".log")).open("wb") as log:
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        client = Client(f"http://127.0.0.1:{sock.getsockname()[1]}", token)
        with subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "atlas_knowledge.api:app",
                "--fd",
                str(sock.fileno()),
                "--no-access-log",
            ],
            env=env,
            stdout=log,
            stderr=log,
            pass_fds=(sock.fileno(),),
        ) as proc:
            try:
                row, _ = client.request("/api/v1/health")
                if row["status"] != 200:
                    raise RuntimeError("The isolated API failed to start.")
                yield client, proc.pid
            finally:
                proc.terminate()
                proc.wait(timeout=15)


class SlowProvider(BaseHTTPRequestHandler):
    def log_message(self, *args: object) -> None:
        pass

    def do_POST(self) -> None:
        self.rfile.read(int(self.headers["Content-Length"]))
        time.sleep(CFG["probes"]["provider_wait_seconds"])
        self.send_response(503)
        self.end_headers()


def batch(clients: int, n: int, start_index: int, call: Callable[[int], Json]) -> Json:
    start = time.perf_counter()
    with ThreadPoolExecutor(max_workers=clients) as workers:
        rows = list(workers.map(call, range(start_index, start_index + n)))
    return {
        "seconds": time.perf_counter() - start,
        "requests": [{**r, "index": start_index + i} for i, r in enumerate(rows)],
    }


def publish(client: Client, i: int) -> Json:
    name, body = document(i)
    chunking = CFG["chunking"]
    suffix = (
        f"?expected_revision=0&strategy=fixed&size={chunking['size']}&overlap={chunking['overlap']}"
    )
    row, data = client.request(DOCS + name + suffix, "PUT", body, "text/plain")
    body_sha = hashlib.sha256(body).hexdigest()
    row.update(
        valid=(
            data.get("revision") == 1
            and data.get("source_key") == name
            and data.get("digest") == body_sha
        ),
        digest=data.get("digest"),
        version_id=data.get("version_id"),
    )
    return row


def embed(client: Client, i: int) -> Json:
    name, _ = document(i)
    row, data = client.request(
        DOCS + name + "/embeddings", "POST", {"embedding_profile": "spacy", "expected_revision": 1}
    )
    n = 1 if i == 0 else 6
    row.update(
        valid=(
            data.get("inferred_chunks") == n
            and data.get("chunk_count") == n
            and data.get("reused") is False
            and data.get("embedding_space", {}).get("revision") == CFG["embedding"]["sha256"]
        ),
        inferred_chunks=data.get("inferred_chunks", 0),
        embedding_tokens=data.get("embedding_tokens"),
    )
    return row


def query_body(stage: str, i: int) -> Json:
    if stage == "answer":
        return {**CFG["answer"], "collections": ["register"], "generation_profile": "qwen"}
    strategy = "hybrid" if stage == "rerank" else stage
    body = {**CFG["search"], "strategy": strategy, "collections": ["register"], "query": query(i)}
    if stage != "lexical":
        body["embedding_profile"] = "spacy"
    if stage == "rerank":
        body.update(reranker_profile="tinybert", rerank_depth=CFG["rerank_depth"])
    return body


def query_request(client: Client, stage: str, i: int, source: Json) -> Json:
    route = {"answer": "answers", "rerank": "rerank"}.get(stage, "search")
    row, data = client.request(API + "/" + route, "POST", query_body(stage, i))
    search = data.get("retrieval", data)
    hits = search.get("hits", [])
    row["top_source"] = hits[0]["source_key"] if hits else None
    row["hit_count"] = len(hits)
    row["valid"] = bool(hits) and all(
        h["workspace_id"] == "workshop" and h["collection_id"] == "register" for h in hits
    )
    if stage == "rerank":
        row["model"] = data.get("configuration", {}).get("reranker")
        row["valid"] = (
            row["valid"]
            and len(data.get("reranked", [])) >= CFG["rerank_depth"]
            and row["model"] is not None
            and "reranking" in row["stage_ms"]
        )
    if stage == "answer":
        citations = [c for claim in data.get("claims", []) for c in claim["citations"]]
        row.update(
            usage=data.get("usage"),
            model=data.get("configuration", {}).get("generator"),
            answer_status=data.get("status"),
            citations=citations,
        )
        row["valid"] = (
            row["valid"]
            and data.get("status") == "answered"
            and bool(citations)
            and "generation" in row["stage_ms"]
            and all(
                c["source_key"] == source["source_key"]
                and c["version_id"] == source["version_id"]
                and source["sections"][c["section_ordinal"]]["text"][c["start"] : c["end"]]
                == c["quote"]
                and c["quote"]
                for c in citations
            )
        )
    return row


def chunk_rounds() -> list[Json]:
    chunker = get_chunker(CFG["chunking"]["strategy"])
    options = {k: CFG["chunking"][k] for k in ("size", "overlap")}
    sections = [
        [ParsedSection(j, s) for j, s in enumerate(document(i)[1].decode().split("\n\n"))]
        for i in range(CFG["documents"])
    ]
    result = []
    for _ in range(CFG["chunk_micro_rounds"]):
        start = time.perf_counter()
        n = sum(len(chunker.chunk(section, options)) for section in sections)
        result.append({"chunks": n, "seconds": time.perf_counter() - start})
    return result


def database(conn) -> Json:
    names = ("documents", "chunks", "embeddings")
    counts = conn.execute("""SELECT (SELECT count(*) FROM atlas_document),
        (SELECT count(*) FROM atlas_chunk),
        (SELECT count(*) FROM atlas_chunk_embedding)""").fetchone()
    return {
        "counts": dict(zip(names, counts, strict=True)),
        "version": conn.execute("SELECT version()").fetchone()[0],
        "pgvector": conn.execute(
            "SELECT extversion FROM pg_extension WHERE extname='vector'"
        ).fetchone()[0],
        "database_bytes": conn.execute("SELECT pg_database_size(current_database())").fetchone()[0],
        "settings": dict(
            conn.execute("""SELECT name, setting FROM pg_settings WHERE name IN
            ('shared_buffers','work_mem','maintenance_work_mem','max_connections','effective_cache_size')""").fetchall()
        ),
        "tables": dict(
            conn.execute("""SELECT c.relname, pg_table_size(c.oid)
            FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
            WHERE n.nspname='public' AND c.relkind='r'""").fetchall()
        ),
        "indexes": dict(
            conn.execute("""SELECT indexrelname, pg_relation_size(indexrelid)
            FROM pg_stat_user_indexes WHERE schemaname='public'""").fetchall()
        ),
    }


def attach_stage_timings(raw: Json, log: Path) -> None:
    """Join allowlisted API time counters by its server-issued execution ID."""
    completed = {}
    with log.open() as stream:
        for line in stream:
            if line.startswith("{"):
                event = json.loads(line)
                if event.get("event") == "request":
                    completed[event["execution_id"]] = event
    for batches in raw["batches"].values():
        for b in batches:
            for row in b["requests"]:
                if row["execution_id"] is None:
                    continue
                trace = completed[row["execution_id"]]
                if trace["status"] != row["status"]:
                    raise ValueError("HTTP status differs from service telemetry.")
                row["service_stage_ms"] = {
                    key: value
                    for key, value in trace["stage_latency_ms"].items()
                    if value is not None
                }


def run(output: Path, folder: Path, wheel: Path, pg_pid: int) -> None:
    env = os.environ.copy()
    admin_dsn = env.pop("ATLAS_PERF_ADMIN_DSN")
    env.pop("ATLAS_BENCHMARK_TINYBERT_QEMU", None)
    env.pop("ATLAS_RERANKER_X64_QUANT_PRECISION", None)
    token = secrets.token_urlsafe(32)
    policy = {
        "credentials": [
            {
                "principal": "register-load",
                "role": "admin",
                "sha256": hashlib.sha256(token.encode()).hexdigest(),
                "grants": [
                    {
                        "workspace_id": "workshop",
                        "collection_id": "register",
                        "providers": {
                            "embedding": ["spacy"],
                            "reranking": ["tinybert"],
                            "generation": ["qwen", "slow-fixture"],
                        },
                    }
                ],
            }
        ]
    }
    (folder / "access.json").write_text(json.dumps(policy))
    gen = json.loads(Path(env["ATLAS_GENERATION_PROFILES_FILE"]).read_bytes())
    slow = ThreadingHTTPServer(("127.0.0.1", 0), SlowProvider)
    slow_url = f"http://127.0.0.1:{slow.server_port}/v1"
    gen["profiles"]["slow-fixture"] = {
        "kind": "openai-compatible",
        "model": "slow-fixture",
        "revision": "v1",
        "base_url": slow_url,
        "timeout_seconds": CFG["probes"]["slow_provider_timeout_seconds"],
    }
    (folder / "generation.json").write_text(json.dumps(gen))
    (folder / "endpoints.json").write_text(
        json.dumps({"endpoints": [{"base_url": v["base_url"]} for v in gen["profiles"].values()]})
    )
    env.update(
        ATLAS_ENVIRONMENT="production",
        ATLAS_ACCESS_FILE=str(folder / "access.json"),
        ATLAS_GENERATION_PROFILES_FILE=str(folder / "generation.json"),
        ATLAS_PROVIDER_ENDPOINTS_FILE=str(folder / "endpoints.json"),
        ATLAS_REQUESTS_PER_MINUTE=str(CFG["service"]["requests_per_minute"]),
        ATLAS_MAX_IN_FLIGHT=str(CFG["service"]["max_in_flight"]),
    )
    info = environment(REPO)
    if info["code_dirty"] or subprocess.check_output(
        ["git", "-C", str(REPO), "status", "--porcelain", "--", "benchmarks/performance"]
    ):
        raise ValueError("Commit measured code and protocol before running.")
    if env.get("PERF_REVISION", info["code_revision"]) != info["code_revision"]:
        raise ValueError("The runner is not using the selected release revision.")
    info.update(
        runner_image=env.get("ImageOS"),
        runner_image_version=env.get("ImageVersion"),
        github_run_id=env.get("GITHUB_RUN_ID"),
        wheel=wheel.name,
        wheel_sha256=digest(wheel),
        python_executable=Path(sys.executable).name,
        runner_affinity_cpus=len(os.sched_getaffinity(0)),
        db_image=CFG["database"],
        models=json.loads(Path(env["ATLAS_BENCHMARK_MODEL_MANIFEST"]).read_bytes()),
    )
    if (
        corpus_digest() != CFG["corpus_sha256"]
        or sum(len(document(i)[1]) for i in range(CFG["documents"])) != CFG["corpus_bytes"]
    ):
        raise ValueError("Generated corpus differs from its protocol")
    raw = {
        "schema_version": 1,
        "environment": info,
        "corpus_sha256": corpus_digest(),
        "manifest_sha256": digest(HERE / "workload.json"),
        "batches": {},
        "warmups": {},
        "probes": {},
    }
    with (
        slow,
        psycopg.connect(admin_dsn, autocommit=True) as conn,
        serve(env, token, folder, "load") as (client, api_pid),
    ):
        threading.Thread(target=slow.serve_forever, daemon=True).start()
        ready, _ = client.request("/api/v1/ready")
        if ready["status"] != 200 or database(conn)["counts"]["documents"]:
            raise RuntimeError("Performance gate requires a ready API and fresh database")
        roots = {"api": api_pid, "generator": int(env["ATLAS_BENCHMARK_SERVER_PID"]), "db": pg_pid}
        with Sampler(roots, CFG["resource_sample_seconds"]) as sampler:
            raw["chunk_rounds"] = chunk_rounds()
            for name, operation in (("ingest", publish), ("embed", embed)):
                print("Measuring", name, flush=True)

                def perform(i: int, op=operation) -> Json:
                    return op(client, i)

                raw["batches"][name + "-c2"] = [
                    batch(CFG["index_clients"], CFG["documents"], 0, perform)
                ]
            gin = []
            for _ in range(CFG["reindex_rounds"]):
                start = time.perf_counter()
                conn.execute("REINDEX INDEX atlas_chunk_lexical_gin")
                gin.append((time.perf_counter() - start) * 1000)
            conn.execute("ANALYZE")
            raw["gin_rebuild_ms"] = gin
            raw["database"] = database(conn)
            historical, source = client.request(DOCS + "register-000/revisions/1")
            if historical["status"] != 200:
                raise RuntimeError("Cannot verify citations against the published FAQ")
            for stage in ("lexical", "semantic", "hybrid", "rerank", "answer"):
                for concurrency in (
                    CFG["search_clients"] if stage not in ("rerank", "answer") else [1]
                ):
                    cell = f"{stage}-c{concurrency}"
                    print("Measuring", cell, flush=True)

                    def search(i: int, method=stage) -> Json:
                        return query_request(client, method, i, source)

                    raw["warmups"][cell] = [search(-1) for _ in range(CFG["warmups_per_cell"])]
                    n = CFG.get(stage + "_per_round", CFG["search_per_round"])
                    raw["batches"][cell] = [
                        batch(concurrency, n, j * n, search) for j in range(CFG["query_rounds"])
                    ]
        raw["resources"] = sampler.samples
        fault = {**query_body("answer", 0), "generation_profile": "slow-fixture"}
        raw["probes"]["timeout"], _ = client.request(API + "/answers", "POST", fault)
        with serve(
            {**env, "ATLAS_REQUESTS_PER_MINUTE": str(CFG["probes"]["admission_rpm"])},
            token,
            folder,
            "limit",
        ) as (limited, _):
            for name in ("admitted", "limited"):
                raw["probes"][name], _ = limited.request("/api/v1/session")
        slow.shutdown()
    attach_stage_timings(raw, folder / "load.log")
    encoded = json.dumps(raw, allow_nan=False, separators=(",", ":"), sort_keys=True).encode()
    (output / "raw.json.gz").write_bytes(gzip.compress(encoded, mtime=0))
    summary = summarize(raw, CFG)
    (output / "summary.json").write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n")
    if not summary["passed"]:
        raise SystemExit(
            "Failed budgets: " + ", ".join(k for k, v in summary["checks"].items() if not v)
        )


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("output", type=Path)
    cli.add_argument("wheel", type=Path)
    cli.add_argument("postgres_pid", type=int)
    args = cli.parse_args()
    with tempfile.TemporaryDirectory() as working:
        run(args.output, Path(working), args.wheel, args.postgres_pid)
