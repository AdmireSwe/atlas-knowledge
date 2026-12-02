"""Provision public ATLAS documents and the published M4 evidence into a disposable database."""

import gzip
import hashlib
import json
import os
import secrets
from pathlib import Path
from typing import Any

from providers import EMBEDDING, GENERATOR, RERANKER

from atlas_knowledge.evaluation.contracts import Matrix
from atlas_knowledge.evaluation.dataset import load_corpus
from atlas_knowledge.evaluation.persistence import load_run, save_run
from atlas_knowledge.evaluation.report import build_report
from atlas_knowledge.evaluation.runtime import LocalAPI

ROOT = Path(__file__).resolve().parents[3]
STUDY = ROOT / "benchmarks/field-manual-v1"
PUBLIC = ROOT / "benchmarks/results/field-manual-v1"
ARCHIVE = "eval-field-manual-held-out"
WORKSPACE = "reading-room"
COLLECTION = "field-manuals"


def load_trials() -> list[dict[str, Any]]:
    summary = json.loads((PUBLIC / "summary.json").read_text())
    records = []
    hashes = {item["archive"]: item["sha256"] for item in summary["archives"]}
    for filename in ("evidence.json.gz", "reproduction.json.gz"):
        body = (PUBLIC / filename).read_bytes()
        if hashlib.sha256(body).hexdigest() != hashes[filename]:
            raise ValueError(f"{filename} differs from the published summary")
        records.append(json.loads(gzip.decompress(body)))
    return records


def configure(folder: Path, model_origin: str, trials: list[dict[str, Any]]) -> dict[str, str]:
    tokens = {name: secrets.token_urlsafe(32) for name in ("admin", "writer", "reader", "analyst")}
    models = {"embedding": [EMBEDDING], "reranking": [RERANKER], "generation": [GENERATOR]}
    credentials = []
    for name, principal in (
        ("admin", "archive-curator"),
        ("writer", "reading-room-editor"),
        ("reader", "reading-room-guest"),
        ("analyst", "reading-room-analyst"),
    ):
        archive_grants = [
            {"workspace_id": ARCHIVE, "collection_id": c} for c in trials[0]["collections"]
        ]
        if name in {"writer", "analyst"}:
            archive_grants = []
        elif name == "reader":
            archive_grants = [dict(g, sources=["h-bind-spine"]) for g in archive_grants]
        home_grants = [
            {"workspace_id": WORKSPACE, "collection_id": c, "providers": models}
            for c in (COLLECTION, "intake")
        ]
        if name == "analyst":
            home_grants = [
                {"workspace_id": WORKSPACE, "collection_id": COLLECTION, "providers": {}},
                {
                    "workspace_id": WORKSPACE,
                    "collection_id": COLLECTION,
                    "sources": ["banner-rail.txt"],
                    "providers": {"embedding": [EMBEDDING], "reranking": [RERANKER]},
                },
                {
                    "workspace_id": WORKSPACE,
                    "collection_id": "intake",
                    "providers": {"generation": [GENERATOR]},
                },
            ]
        credentials.append(
            {
                "principal": principal,
                "sha256": hashlib.sha256(tokens[name].encode()).hexdigest(),
                "grants": archive_grants + home_grants,
                "role": "reader" if name == "analyst" else name,
            }
        )
    (folder / "access.json").write_text(json.dumps({"credentials": credentials}))
    base_url = model_origin + "/v1"
    (folder / "endpoints.json").write_text(json.dumps({"endpoints": [{"base_url": base_url}]}))
    for basename, alias in (("embeddings", EMBEDDING), ("generation", GENERATOR)):
        profile: dict[str, object] = {
            "kind": "openai-compatible",
            "model": alias,
            "revision": alias,
            "base_url": base_url,
        }
        if alias == EMBEDDING:
            profile["dimensions"] = 24
        (folder / f"{basename}.json").write_text(json.dumps({"profiles": {alias: profile}}))
    return tokens


def provision(origin: str, admin: str, trials: list[dict[str, Any]]) -> dict[str, str]:
    corpus = load_corpus(STUDY)
    dsn = os.environ["ATLAS_DATABASE_URL"]
    matrix = Matrix.model_validate(trials[0]["matrix"])
    token_header = {"Authorization": f"Bearer {admin}"}
    api = LocalAPI(origin)

    def request(method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        reply = api.request(
            method,
            "/api/v1/workspaces/" + path,
            headers={**token_header, **kwargs.pop("headers", {})},
            **kwargs,
        )
        if not 200 <= reply.status_code < 300:
            raise RuntimeError(f"{method} {path}: {reply.status_code} {reply.json()}")
        return reply.json()

    for workspace, name in ((WORKSPACE, "Reading Room"), (ARCHIVE, "Field Manual Study")):
        request("PUT", workspace, json={"name": name})
    for cid, name in ((COLLECTION, "Workshop Field Manuals"), ("intake", "Incoming Documents")):
        request("PUT", f"{WORKSPACE}/collections/{cid}", json={"name": name})
    for cid in trials[0]["collections"]:
        label = "Fixed-character index" if "fixed" in cid else "Word-aware index"
        request("PUT", f"{ARCHIVE}/collections/{cid}", json={"name": label})
    defaults = request("GET", WORKSPACE + "/settings")
    request(
        "PUT",
        WORKSPACE + "/settings",
        json={
            "expected_revision": defaults["revision"],
            "defaults": {
                **defaults["defaults"],
                "strategy": "hybrid",
                "embedding_profile": EMBEDDING,
                "generation_profile": GENERATOR,
                "reranker_profile": RERANKER,
            },
        },
    )
    for name in (
        "d-banner-rail",
        "d-banner-box",
        "d-map-key",
        "d-potter-woad",
        "d-print-proof",
        "d-seats-floor",
        "d-clock-master",
    ):
        doc = corpus.documents[name]
        key = name.removeprefix("d-") + ".txt"
        path = f"{WORKSPACE}/collections/{COLLECTION}/documents/{key}"
        revision = request(
            "PUT", path, content=doc.text.encode(), headers={"Content-Type": "text/plain"}
        )
        request(
            "POST",
            path + "/embeddings",
            json={"expected_revision": revision["revision"], "embedding_profile": EMBEDDING},
        )
    for trial in trials:
        original = dict(trial)
        for key in ("review", "reviewed_run_id"):
            del original[key]
        original["run_id"] = trial["reviewed_run_id"]
        original["report"] = build_report(original, corpus, rate_card=trial.get("rate_card"))
        save_run(dsn, ARCHIVE, corpus, matrix, "held_out", admin, original)
        result = save_run(dsn, ARCHIVE, corpus, matrix, "held_out", admin, trial)
        if load_run(dsn, ARCHIVE, result, admin) != trial:
            raise RuntimeError("Persisted trial differs from public archive")
    return {
        "workspace": WORKSPACE,
        "collection": COLLECTION,
        "archive": ARCHIVE,
        "cold": trials[0]["run_id"],
        "restored": trials[1]["run_id"],
    }
