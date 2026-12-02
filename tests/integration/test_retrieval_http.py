"""Public search and derived index contracts against PostgreSQL using explicit fixture vectors."""

import hashlib
import json
import os
import secrets
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from html import escape
from pathlib import Path
from typing import Literal
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from psycopg import Connection
from psycopg.rows import TupleRow

from atlas_knowledge import search as search_module
from atlas_knowledge.api import app
from atlas_knowledge.domain.retrieval import (
    AuthorizedScope,
    Candidate,
    EmbeddingBatch,
    EmbeddingSpace,
    Vector,
)
from atlas_knowledge.infrastructure.retrieval.lexical import lexical
from atlas_knowledge.presentation.search import get_provider

FIXTURE = Path(__file__).parents[1] / "fixtures" / "retrieval" / "workshop-v1"
CORPUS: dict[str, dict[str, str]] = json.loads((FIXTURE / "corpus.json").read_text())
QUERIES = json.loads((FIXTURE / "queries.json").read_text())
HIDDEN = "bicycles bicycles bicycles restricted maintenance record"


class FixtureProvider:
    """Hand-authored numeric contract fixture, independent of any trained model."""

    def __init__(self, revision: str, dimensions: int, mismatched: bool = False) -> None:
        self.space = EmbeddingSpace("test-only", "workshop-fixture", revision, dimensions)
        self.mismatched = mismatched

    def embed(
        self, texts: Sequence[str], *, purpose: Literal["query", "document"]
    ) -> EmbeddingBatch:
        examples: dict[str, Vector] = {
            CORPUS["workshop"]["text"]: (0.9, 0.1),
            CORPUS["quilt"]["text"]: (-1.0, 0.1),
            CORPUS["garden"]["text"]: (0.0, 1.0),
            HIDDEN: (1.0, 0.0),
            QUERIES["exact"]["question"]: (1.0, 0.0),
            QUERIES["paraphrase"]["question"]: (1.0, 0.0),
        }
        padding = self.space.dimensions - 2 + int(self.mismatched)
        return EmbeddingBatch(
            self.space, tuple(examples[text] + (0.0,) * padding for text in texts)
        )


@dataclass
class Study:
    http: TestClient
    workspace: str
    other: str
    reader: dict[str, str]

    def doc(self, source: str, workspace: str | None = None, collection: str = "cards") -> str:
        root = f"/api/v1/workspaces/{workspace or self.workspace}/collections/{collection}"
        return f"{root}/documents/{source}"

    @property
    def search(self) -> str:
        return f"/api/v1/workspaces/{self.workspace}/search"

    def publish(self, url: str, title: str, text: str, revision: int = 0) -> None:
        response = self.http.put(
            url,
            headers={"Content-Type": "text/html"},
            params={"expected_revision": revision},
            content=f"<title>{escape(title)}</title><p>{escape(text)}</p>",
        )
        assert response.status_code == 200, response.text

    def index(self, url: str, alias: str, revision: int = 1) -> None:
        response = self.http.post(
            url + "/embeddings", json={"embedding_profile": alias, "expected_revision": revision}
        )
        assert response.status_code == 200, response.text


@pytest.fixture
def study(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Study]:
    west, east = uuid4().hex, uuid4().hex
    editor, reader = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    grants = [
        {"workspace_id": w, "collection_id": c}
        for w, c in ((west, "cards"), (east, "cards"), (west, "annex"))
    ]
    credentials = [
        {
            "principal": "writer",
            "sha256": hashlib.sha256(editor.encode()).hexdigest(),
            "grants": grants,
        },
        {
            "principal": "reader",
            "sha256": hashlib.sha256(reader.encode()).hexdigest(),
            "grants": [
                {
                    "workspace_id": west,
                    "collection_id": "cards",
                    "sources": [*CORPUS, "other-title"],
                }
            ],
        },
    ]
    access = tmp_path / "access.json"
    access.write_text(json.dumps({"credentials": credentials}))
    monkeypatch.setenv("ATLAS_DATABASE_URL", os.environ["ATLAS_TEST_DATABASE_URL"])
    monkeypatch.setenv("ATLAS_ACCESS_FILE", str(access))
    providers = {
        "one": FixtureProvider("r1", 2),
        "two": FixtureProvider("r2", 3),
        "bad": FixtureProvider("r1", 2, mismatched=True),
    }
    monkeypatch.setitem(app.dependency_overrides, get_provider, lambda: providers.__getitem__)
    with TestClient(app, headers={"Authorization": f"Bearer {editor}"}) as client:
        yield Study(client, west, east, {"Authorization": f"Bearer {reader}"})


def test_scoped_exact_paraphrase_and_hybrid_with_provenance(study: Study) -> None:
    for source, card in CORPUS.items():
        url = study.doc(source)
        study.publish(url, card["title"], card["text"])
        study.index(url, "one")

    # Stronger matches compete with the visible card when authorization is applied too late.
    for url in (
        study.doc("restricted"),
        study.doc("workshop", study.other),
        study.doc("workshop", collection="annex"),
    ):
        study.publish(url, CORPUS["workshop"]["title"], HIDDEN)
        study.index(url, "one")

    # This permitted source is a stronger match too, but its metadata differs.
    alternate = study.doc("other-title")
    study.publish(alternate, "Other title", HIDDEN)
    study.index(alternate, "one")

    for strategy, qid in (("lexical", "exact"), ("semantic", "paraphrase"), ("hybrid", "exact")):
        query = QUERIES[qid]
        body: dict[str, object] = {
            "strategy": strategy,
            "query": query["question"],
            "collections": ["cards"],
            "lexical_depth": 1,
            "semantic_depth": 1,
            "limit": 1,
            "rrf_k": 5,
            "metadata": {"title": CORPUS["workshop"]["title"]},
        }
        if strategy != "lexical":
            body["embedding_profile"] = "one"
        result = study.http.post(study.search, json=body, headers=study.reader)
        assert result.status_code == 200, result.text
        decoded = result.json()
        assert [h["source_key"] for h in decoded["hits"]] == [
            key for key, grade in query["judgments"].items() if grade == 2
        ]
        assert all(decoded["configuration"][key] == value for key, value in body.items())
        scoring = decoded["configuration"]["scoring"]
        expected_stages = {"lexical", "semantic", "fusion"} if strategy == "hybrid" else {strategy}
        assert set(scoring) == expected_stages
        if "lexical" in expected_stages:
            assert scoring["lexical"] == {
                "configuration": "pg_catalog.simple",
                "query_parser": "plainto_tsquery",
                "ranker": "ts_rank_cd",
            }
        if "semantic" in expected_stages:
            assert scoring["semantic"] == {
                "measure": "cosine_similarity",
                "score": "1 - cosine_distance",
            }
        if "fusion" in expected_stages:
            assert scoring["fusion"] == {
                "method": "reciprocal_rank_fusion",
                "formula": "sum(1 / (rrf_k + rank))",
            }
        hit = decoded["hits"][0]
        for name, stage in decoded["inputs"].items():
            assert len(stage) == int(name in expected_stages)
            for candidate in stage:
                assert candidate["digest"] == hit["digest"]
                assert candidate["profile_fingerprint"] == hit["profile_fingerprint"]
            assert all(
                (c["workspace_id"], c["collection_id"], c["source_key"])
                == (study.workspace, "cards", "workshop")
                for c in stage
            )
        assert hit["rank"] == 1
        assert hit["lexical_rank"] == (None if strategy == "semantic" else 1)
        assert hit["semantic_rank"] == (None if strategy == "lexical" else 1)
        if strategy == "hybrid":
            assert hit["score"] == pytest.approx(1 / 3)
        response = study.http.get(
            study.doc("workshop") + f"/revisions/{hit['revision']}", headers=study.reader
        )
        assert response.status_code == 200
        snapshot = response.json()
        assert (
            hit["document_id"] == snapshot["document_id"]
            and hit["version_id"] == snapshot["version_id"]
        )
        assert hit["digest"] == snapshot["digest"]
        assert hit["profile_fingerprint"] == snapshot["profile"]["fingerprint"]
        section = snapshot["sections"][hit["section_ordinal"]]
        assert (
            section["text"][hit["start"] : hit["end"]] == hit["text"] == CORPUS["workshop"]["text"]
        )
        assert hit["metadata"] == section["metadata"]
        assert hit["page"] == section["page"]


def test_embedding_profiles_revision_coverage_and_dimension_errors(study: Study) -> None:
    url = study.doc("workshop")
    study.publish(url, "Card", CORPUS["workshop"]["text"])
    study.index(url, "one")
    body = {
        "strategy": "semantic",
        "query": QUERIES["paraphrase"]["question"],
        "collections": ["cards"],
    }

    def search(alias: str) -> tuple[int, dict[str, object]]:
        response = study.http.post(
            study.search, json={**body, "embedding_profile": alias}, headers=study.reader
        )
        return response.status_code, response.json()

    status, data = search("two")
    assert status == 409 and data["code"] == "incomplete_index"
    study.index(url, "two")
    first = study.http.post(
        study.search, json={**body, "embedding_profile": "one"}, headers=study.reader
    ).json()
    second = study.http.post(
        study.search, json={**body, "embedding_profile": "two"}, headers=study.reader
    ).json()
    spaces = [r["configuration"]["embedding_space"] for r in (first, second)]
    assert [(s["revision"], s["dimensions"]) for s in spaces] == [("r1", 2), ("r2", 3)]
    assert spaces[0]["fingerprint"] != spaces[1]["fingerprint"]
    assert [r["hits"][0]["source_key"] for r in (first, second)] == ["workshop", "workshop"]
    status, data = search("bad")
    assert status == 503 and data["code"] == "embedding_unavailable"

    study.publish(url, "Card", CORPUS["garden"]["text"], revision=1)
    status, data = search("one")
    assert status == 409 and data["code"] == "incomplete_index"
    lexical = study.http.post(
        study.search,
        json={**body, "strategy": "lexical", "query": "bicycles"},
        headers=study.reader,
    )
    assert lexical.status_code == 200 and lexical.json()["hits"] == []
    study.index(url, "one", revision=2)
    result = study.http.post(
        study.search, json={**body, "embedding_profile": "one"}, headers=study.reader
    )
    assert result.status_code == 200
    assert [(h["revision"], h["text"]) for h in result.json()["hits"]] == [
        (2, CORPUS["garden"]["text"])
    ]
    status, data = search("two")
    assert status == 409 and data["code"] == "incomplete_index"


def test_hybrid_branches_share_one_publication_snapshot(
    study: Study, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = study.doc("workshop")
    study.publish(url, "Live", CORPUS["workshop"]["text"])
    study.index(url, "one")

    def change_after_lexical(
        conn: Connection[TupleRow],
        scope: AuthorizedScope,
        metadata: dict[str, str],
        query: str,
        depth: int,
    ) -> tuple[Candidate, ...]:
        candidates = lexical(conn, scope, metadata, query, depth)
        # Commit a concurrent edit after real FTS has established the reader's snapshot.
        with TestClient(app, headers=dict(study.http.headers)) as writer:
            update = writer.put(
                url,
                params={"expected_revision": 1},
                headers={"Content-Type": "text/plain"},
                content=CORPUS["garden"]["text"],
            )
            assert update.status_code == 200 and update.json()["revision"] == 2
        return candidates

    monkeypatch.setattr(search_module, "lexical", change_after_lexical)
    body = {
        "strategy": "hybrid",
        "query": "bicycles",
        "collections": ["cards"],
        "embedding_profile": "one",
    }
    response = study.http.post(study.search, json=body, headers=study.reader)
    assert response.status_code == 200, response.text
    result = response.json()
    for stage in ("lexical", "semantic"):
        assert [c["revision"] for c in result["inputs"][stage]] == [1]
    assert [h["text"] for h in result["hits"]] == [CORPUS["workshop"]["text"]]

    response = study.http.post(
        study.search, json={**body, "strategy": "semantic"}, headers=study.reader
    )
    assert response.status_code == 409 and response.json()["code"] == "incomplete_index"
    study.index(url, "one", revision=2)
    response = study.http.post(
        study.search, json={**body, "strategy": "semantic"}, headers=study.reader
    )
    assert response.status_code == 200
    assert [h["revision"] for h in response.json()["hits"]] == [2]


def test_revocation_during_query_inference_applies_to_results(
    study: Study, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = study.doc("workshop")
    study.publish(url, "Private card", CORPUS["workshop"]["text"])
    study.index(url, "one")
    original_embed = FixtureProvider.embed
    access = Path(os.environ["ATLAS_ACCESS_FILE"])

    def revoke(
        provider: FixtureProvider, texts: Sequence[str], *, purpose: Literal["query", "document"]
    ) -> EmbeddingBatch:
        result = original_embed(provider, texts, purpose=purpose)
        assert purpose == "query"
        access.write_text(json.dumps({"credentials": []}))
        return result

    monkeypatch.setattr(FixtureProvider, "embed", revoke)
    request = {
        "strategy": "semantic",
        "query": "bicycles",
        "collections": ["cards"],
        "embedding_profile": "one",
    }
    response = study.http.post(study.search, json=request, headers=study.reader)
    assert response.status_code == 401
    assert CORPUS["workshop"]["text"] not in response.text
