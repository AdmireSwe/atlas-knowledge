"""Run a labelled retrieval smoke through Uvicorn, pgvector and a pinned spaCy model."""

import argparse
import hashlib
import json
import os
import secrets
import socket
import subprocess
import sys
import time
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from uuid import uuid4

REPO = Path(__file__).resolve().parents[1]
FIXTURE = REPO / "tests" / "fixtures" / "retrieval" / "workshop-v1"
REVISION = "5e6329fe3fecedb1d1a02c3ea2172ee0fede6cea6e4aefb6a02d832dba78a310"
ROOT = "/api/v1/workspaces/smoke"


def run_queries(port: int, token: str) -> None:
    def request(
        method: str, path: str, body: bytes | None = None, mime: str = "application/json"
    ) -> dict[str, Any]:
        client = HTTPConnection("127.0.0.1", port, timeout=60)
        try:
            client.request(
                method, path, body, {"Authorization": f"Bearer {token}", "Content-Type": mime}
            )
            response = client.getresponse()
            result = json.loads(response.read())
            if response.status != 200:
                raise RuntimeError(f"{method} {path} returned {response.status}: {result}")
            if not isinstance(result, dict):
                raise RuntimeError(f"{method} {path} returned an invalid response object.")
            return result
        finally:
            client.close()

    corpus = json.loads((FIXTURE / "corpus.json").read_text(encoding="utf-8"))
    queries = json.loads((FIXTURE / "queries.json").read_text(encoding="utf-8"))
    for source, record in corpus.items():
        path = f"{ROOT}/collections/cards/documents/{source}"
        publication = request("PUT", path, record["text"].encode(), "text/plain")
        settings = {"embedding_profile": "local", "expected_revision": publication["revision"]}
        request("POST", path + "/embeddings", json.dumps(settings).encode())

    for strategy, qid in (
        ("lexical", "exact"),
        ("lexical", "paraphrase"),
        ("semantic", "paraphrase"),
        ("hybrid", "paraphrase"),
    ):
        query = queries[qid]
        payload = {"query": query["question"], "collections": ["cards"], "strategy": strategy}
        if strategy != "lexical":
            payload["embedding_profile"] = "local"
        result = request("POST", f"{ROOT}/search", json.dumps(payload).encode())
        hits = [(h["source_key"], h["score"]) for h in result["hits"]]
        print(
            json.dumps(
                {
                    "strategy": strategy,
                    "query": query["question"],
                    "hits": hits,
                    "embedding_space": result["configuration"]["embedding_space"],
                }
            ),
            flush=True,
        )
        if strategy == "lexical" and qid == "paraphrase":
            if hits:
                raise RuntimeError("The disjoint-token paraphrase unexpectedly matched lexically.")
        elif not hits or query["judgments"][hits[0][0]] != 2:
            raise RuntimeError("The top result did not match the precommitted relevance label.")


def run(wheel: Path) -> None:
    with wheel.open("rb") as artifact:
        if hashlib.file_digest(artifact, "sha256").hexdigest() != REVISION:
            raise ValueError(
                "The model wheel differs from the pinned en_core_web_md 3.8.0 release."
            )
    password = secrets.token_hex(32)
    token = secrets.token_urlsafe(32)
    env = {**os.environ, "ATLAS_DB_PORT": "0", "ATLAS_DB_PASSWORD": password}
    compose = [
        "docker",
        "compose",
        "--env-file",
        "/dev/null",
        "-p",
        f"atlas-demo-{uuid4().hex}",
        "-f",
        str(REPO / "deployment" / "compose.yaml"),
    ]
    with TemporaryDirectory() as tmp:
        access = Path(tmp) / "grants.json"
        profiles = Path(tmp) / "profiles.json"
        access.write_text(
            json.dumps(
                {
                    "credentials": [
                        {
                            "principal": "demo",
                            "sha256": hashlib.sha256(token.encode()).hexdigest(),
                            "grants": [{"workspace_id": "smoke", "collection_id": "cards"}],
                        }
                    ]
                }
            )
        )
        profiles.write_text(
            json.dumps(
                {
                    "profiles": {
                        "local": {
                            "kind": "spacy",
                            "model": "en_core_web_md",
                            "revision": REVISION,
                            "dimensions": 300,
                            "wheel_path": str(wheel),
                        }
                    }
                }
            )
        )
        env.update(ATLAS_ACCESS_FILE=str(access), ATLAS_EMBEDDING_PROFILES_FILE=str(profiles))
        try:
            subprocess.run(
                [*compose, "up", "-d", "--wait", "--wait-timeout", "120"], env=env, check=True
            )
            address = subprocess.check_output(
                [*compose, "port", "db", "5432"], env=env, text=True
            ).strip()
            if not address.startswith("127.0.0.1:"):
                raise RuntimeError("Expected the development database on a local port.")
            env["ATLAS_DATABASE_URL"] = f"postgresql://atlas:{password}@{address}/atlas"
            subprocess.run(
                [sys.executable, "-m", "atlas_knowledge.infrastructure.storage.migrate"],
                env=env,
                check=True,
            )
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                sock.listen()
                port = sock.getsockname()[1]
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
                    env=env,
                    pass_fds=(sock.fileno(),),
                )
                try:
                    deadline = time.monotonic() + 30
                    while time.monotonic() < deadline:
                        if process.poll() is not None:
                            raise RuntimeError("API exited during startup.")
                        probe = HTTPConnection("127.0.0.1", port, timeout=1)
                        try:
                            probe.request("GET", "/api/v1/health")
                            if probe.getresponse().status == 200:
                                break
                        except OSError:
                            time.sleep(0.1)
                        finally:
                            probe.close()
                    else:
                        raise TimeoutError("API failed to respond to its health check.")
                    run_queries(port, token)
                finally:
                    process.terminate()
                    process.wait(timeout=15)
        finally:
            subprocess.run([*compose, "down", "--volumes"], env=env, check=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model_wheel", type=Path, help="Local en_core_web_md 3.8.0 release wheel")
    run(parser.parse_args().model_wheel.resolve())
