"""Recover a publication, vectors, hybrid ranking and protected evaluation after recreation."""

import argparse
import hashlib
import json
import os
import secrets
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Literal

from fastapi.testclient import TestClient

from atlas_knowledge.application.answering import Generator, ProviderUnavailable
from atlas_knowledge.domain.retrieval import EmbeddingBatch, EmbeddingSpace
from atlas_knowledge.evaluation.contracts import (
    Chunking,
    Corpus,
    Document,
    Matrix,
    Question,
    Variant,
    digest,
)
from atlas_knowledge.evaluation.persistence import save_run
from atlas_knowledge.evaluation.report import build_report
from atlas_knowledge.evaluation.runner import collection_plan, run_matrix
from atlas_knowledge.presentation.answers import get_generator
from atlas_knowledge.presentation.search import get_provider

WORKSPACE = "90000000-0000-0000-0000-000000000001"
COLLECTION = "90000000-0000-0000-0000-000000000002"
DOCUMENT = f"/api/v1/workspaces/{WORKSPACE}/collections/{COLLECTION}/documents/restart-probe"
SEARCH = f"/api/v1/workspaces/{WORKSPACE}/search"
FIRST_PASSAGE = "An archival note about the observatory."


EVAL_WORKSPACE = "eval-restart-probe"


def experiment() -> tuple[Corpus, Matrix]:
    key = "observatory"
    corpus = Corpus(
        dataset_id="evaluation-restart",
        revision=1,
        license="Apache-2.0",
        provenance="restart test fixture",
        digest=digest(FIRST_PASSAGE),
        documents={
            key: Document(title="Archive", family="archive", text=FIRST_PASSAGE, split="held_out")
        },
        queries={
            "query": Question(
                text=key,
                family="archive",
                split="held_out",
                kind="literal",
                judgments={key: 2},
                evidence={key: "observatory"},
            )
        },
    )
    matrix = Matrix(
        schema_version=1,
        dataset_digest=corpus.digest,
        k=1,
        depth=1,
        rrf_k=30,
        max_passages=1,
        max_context_chars=60,
        max_output_tokens=48,
        generator="unavailable",
        chunkers={"whole": Chunking(strategy="fixed", size=80, overlap=0)},
        variants=[Variant(name="literal", method="lexical", chunking="whole")],
    )
    return corpus, matrix


def unavailable_generator(alias: str) -> Generator:
    raise ProviderUnavailable("Restart fixture keeps model inference unavailable.")


class ProbeProvider:
    """Two hand-labelled directions solely for the persistence test."""

    space = EmbeddingSpace("test-only", "restart-probe", "1", 2)

    def __init__(self, *, allow_build: bool) -> None:
        self.allow_build = allow_build

    def embed(
        self, texts: Sequence[str], *, purpose: Literal["query", "document"]
    ) -> EmbeddingBatch:
        assert self.allow_build or purpose == "query", "Document embeddings must survive restart."
        vectors = tuple((1.0, 0.0) if "observatory" in text else (0.0, 1.0) for text in texts)
        return EmbeddingBatch(self.space, vectors)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("write", "verify"))
    parser.add_argument("state", type=Path)
    args = parser.parse_args()
    state: Path = args.state

    corpus, matrix = experiment()
    evaluation_collection = collection_plan(corpus, matrix, "held_out")["whole"]
    token = secrets.token_urlsafe(32)
    credential = {
        "sha256": hashlib.sha256(token.encode()).hexdigest(),
        "principal": "persistence-probe",
        "role": "writer" if args.phase == "write" else "reader",
        "grants": [
            {
                "workspace_id": WORKSPACE,
                "collection_id": COLLECTION,
                "sources": ["restart-probe"],
                "providers": {"embedding": ["restart-fixture"]},
            },
            {
                "workspace_id": EVAL_WORKSPACE,
                "collection_id": evaluation_collection,
                "sources": list(corpus.documents),
                "providers": {"generation": [matrix.generator]},
            },
        ],
    }
    access_file = state.with_name("probe-access.json")
    access_file.write_text(json.dumps({"credentials": [credential]}), encoding="utf-8")
    os.environ["ATLAS_ACCESS_FILE"] = str(access_file)
    from atlas_knowledge.api import app

    app.dependency_overrides[get_generator] = lambda: unavailable_generator
    providers = {"restart-fixture": ProbeProvider(allow_build=args.phase == "write")}
    app.dependency_overrides[get_provider] = lambda: providers.__getitem__
    with TestClient(app, headers={"Authorization": f"Bearer {token}"}) as client:
        if args.phase == "write":
            text = f"{FIRST_PASSAGE} Receipt {secrets.token_hex(8)}."
            response = client.put(
                DOCUMENT,
                content=text.encode(),
                headers={"Content-Type": "text/plain"},
                params={"strategy": "fixed", "size": len(FIRST_PASSAGE), "overlap": 0},
            )
            response.raise_for_status()
            assert response.json()["revision"] == 1
            build = client.post(
                f"{DOCUMENT}/embeddings",
                json={"expected_revision": 1, "embedding_profile": "restart-fixture"},
            )
            build.raise_for_status()
            assert build.json()["chunk_count"] == 2 and not build.json()["reused"]

        current = client.get(DOCUMENT)
        current.raise_for_status()
        historical = client.get(f"{DOCUMENT}/revisions/1")
        historical.raise_for_status()
        snapshot = current.json()
        assert historical.json() == snapshot
        search = client.post(
            SEARCH,
            json={
                "query": "observatory",
                "collections": [COLLECTION],
                "strategy": "hybrid",
                "embedding_profile": "restart-fixture",
                "limit": 2,
            },
        )
        search.raise_for_status()
        ranking = search.json()
        assert [row["chunk_ordinal"] for row in ranking["inputs"]["lexical"]] == [0]
        assert [row["chunk_ordinal"] for row in ranking["inputs"]["semantic"]] == [0, 1]
        assert [row["chunk_ordinal"] for row in ranking["hits"]] == [0, 1]
        assert all(hit["document_id"] == snapshot["document_id"] for hit in ranking["hits"])
        assert [hit["text"] for hit in ranking["hits"]] == [c["text"] for c in snapshot["chunks"]]
        if args.phase == "write":
            dsn = os.environ["ATLAS_TEST_DATABASE_URL"]
            run = run_matrix(
                corpus,
                matrix,
                "held_out",
                workspace_id=EVAL_WORKSPACE,
                dsn=dsn,
                token=token,
                client=client,
                environment={"fixture": "persistence"},
                expected_models={"embeddings": {}, "rerankers": {}, "generators": {}},
            )
            run["report"] = build_report(run, corpus)
            assert run["observations"][0]["error_code"] == "provider_unavailable"
            run_id = str(save_run(dsn, EVAL_WORKSPACE, corpus, matrix, "held_out", token, run))
        else:
            run_id = json.loads(state.read_text(encoding="utf-8"))["evaluation"]["run_id"]
        saved = client.get(f"/api/v1/workspaces/{EVAL_WORKSPACE}/evaluations/{run_id}")
        saved.raise_for_status()
        assert saved.headers["cache-control"] == "no-store"
        assert saved.json()["report"]["queries"][0]["expected_excerpts"] == {
            "observatory": "observatory"
        }
        listing = client.get(f"/api/v1/workspaces/{EVAL_WORKSPACE}/evaluations")
        listing.raise_for_status()
        register = listing.json()["runs"]
        assert [row["run_id"] for row in register] == [run_id]
        assert register[0]["dataset_id"] == corpus.dataset_id
        evidence: dict[str, Any] = {
            "evaluation_register": register,
            "publication": snapshot,
            "hybrid": ranking,
            "evaluation": {"run_id": run_id, "sha256": hashlib.sha256(saved.content).hexdigest()},
        }

        if args.phase == "write":
            assert snapshot["revision"] == 1
            assert snapshot["document_id"] and snapshot["version_id"]
            assert snapshot["digest"] == hashlib.sha256(text.encode()).hexdigest()
            assert snapshot["sections"][0]["text"] == text
            assert snapshot["chunks"]
            for chunk in snapshot["chunks"]:
                section = snapshot["sections"][chunk["section_ordinal"]]["text"]
                assert chunk["text"] and chunk["text"] == section[chunk["start"] : chunk["end"]]
            state.write_text(json.dumps(evidence), encoding="utf-8")
            print("Saved publication, hybrid ranking and protected evaluation before recreation.")
        else:
            assert evidence == json.loads(state.read_text(encoding="utf-8")), (
                "The publication, ranking or evaluation changed across database recreation."
            )
            print(
                "Recovered identical publication, vector ranking and authorized evaluation bytes."
            )


if __name__ == "__main__":
    main()
