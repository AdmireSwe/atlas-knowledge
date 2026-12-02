"""M4 orchestration through real M1–M3 routes, with explicitly deterministic model fixtures."""

import copy
import hashlib
import json
import os
import secrets
from collections.abc import Callable, Iterator, Sequence
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from threading import BoundedSemaphore
from typing import Any, Literal
from uuid import uuid4

import pytest
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials
from fastapi.testclient import TestClient

from atlas_knowledge.api import app
from atlas_knowledge.application.answering import (
    GenerationReply,
    GenerationSettings,
    InferenceTimeout,
    ModelIdentity,
    Usage,
)
from atlas_knowledge.domain.retrieval import EmbeddingBatch, EmbeddingSpace
from atlas_knowledge.evaluation.contracts import (
    Chunking,
    Corpus,
    Document,
    Matrix,
    Question,
    Variant,
)
from atlas_knowledge.evaluation.persistence import load_run, save_run
from atlas_knowledge.evaluation.report import build_report
from atlas_knowledge.evaluation.runner import collection_plan, run_matrix
from atlas_knowledge.evaluation.validation import EvaluationIntegrityError, checked_result
from atlas_knowledge.presentation.access import Credential, resolve_credential
from atlas_knowledge.presentation.answers import get_generator, get_reranker
from atlas_knowledge.presentation.search import SpaceResponse, get_provider


class Vectors:
    space = EmbeddingSpace("fixture", "direction", "1", 2)

    def embed(
        self, texts: Sequence[str], *, purpose: Literal["query", "document"]
    ) -> EmbeddingBatch:
        return EmbeddingBatch(
            self.space, tuple((1.0, 0.0) if "lantern" in t.lower() else (0.0, 1.0) for t in texts)
        )


class Encoder:
    identity = ModelIdentity("fixture", "pair-order", "1")
    max_pair_tokens = 128

    def score(self, query: str, passages: tuple[str, ...]) -> tuple[float, ...]:
        return tuple(float("lantern" in t.lower()) for t in passages)


class Reader:
    identity = ModelIdentity("fixture", "quoted-reader", "1")
    fail = False

    def generate(
        self,
        system: str,
        user: str,
        settings: GenerationSettings,
        *,
        before_send: Callable[[], None],
    ) -> GenerationReply:
        before_send()
        if self.fail:
            raise InferenceTimeout("Confidential upstream diagnostic")
        first = json.loads(user)["passages"][0]
        return GenerationReply(
            json.dumps(
                {
                    "status": "answered",
                    "claims": [
                        {
                            "text": first["text"],
                            "citations": [
                                {"evidence_id": first["evidence_id"], "quote": first["text"]}
                            ],
                        }
                    ],
                }
            ),
            Usage(20, 15, 0),
        )


@dataclass
class Study:
    corpus: Corpus
    matrix: Matrix
    workspace: str
    token: str
    access: Path
    dsn: str
    reader: Reader
    client: TestClient

    def run(self) -> dict[str, Any]:
        expected = {
            "embeddings": {"vectors": SpaceResponse.model_validate(Vectors.space).model_dump()},
            "rerankers": {"pairs": asdict(Encoder.identity)},
            "generators": {"reader": asdict(self.reader.identity)},
        }
        return run_matrix(
            self.corpus,
            self.matrix,
            "development",
            workspace_id=self.workspace,
            token=self.token,
            dsn=self.dsn,
            client=self.client,
            expected_models=expected,
            environment={"runtime": "deterministic test"},
        )


@pytest.fixture
def study(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Study]:
    corpus = Corpus(
        dataset_id="runner-fixture",
        revision=1,
        license="Apache-2.0",
        provenance="test author",
        digest="a" * 64,
        documents={
            k: Document(title=k, text=t, family=k, split="development")
            for k, t in {
                "lantern": "The lantern opens at noon.",
                "bells": "Copper bells ring at dusk.",
            }.items()
        },
        queries={
            "when": Question(
                text="lantern",
                kind="keyword",
                split="development",
                family="lantern",
                judgments={"lantern": 2, "bells": 0},
                evidence={"lantern": "noon"},
            )
        },
    )
    matrix = Matrix(
        schema_version=1,
        dataset_digest=corpus.digest,
        k=1,
        depth=2,
        rrf_k=5,
        max_passages=1,
        max_context_chars=200,
        max_output_tokens=48,
        generator="reader",
        chunkers={
            "whole": Chunking(strategy="fixed", size=80, overlap=0),
            "words": Chunking(strategy="word", size=22, overlap=2),
        },
        variants=[
            Variant(name="literal", method="lexical", chunking="whole"),
            Variant(name="vector", method="semantic", embedding="vectors", chunking="whole"),
            Variant(name="fusion", method="hybrid", embedding="vectors", chunking="whole"),
            Variant(
                name="rerank",
                method="hybrid_rerank",
                embedding="vectors",
                reranker="pairs",
                chunking="words",
            ),
        ],
    )
    workspace = "eval-" + uuid4().hex
    token = secrets.token_urlsafe(32)
    grants = [
        {"workspace_id": workspace, "collection_id": cid, "sources": list(corpus.documents)}
        for cid in collection_plan(corpus, matrix, "development").values()
    ]
    path = tmp_path / "access.json"
    path.write_text(
        json.dumps(
            {
                "credentials": [
                    {
                        "sha256": hashlib.sha256(token.encode()).hexdigest(),
                        "principal": "eval",
                        "grants": grants,
                    }
                ]
            }
        )
    )
    dsn = os.environ["ATLAS_TEST_DATABASE_URL"]
    monkeypatch.setenv("ATLAS_ACCESS_FILE", str(path))
    monkeypatch.setenv("ATLAS_DATABASE_URL", dsn)
    reader = Reader()
    for dependency, alias, model in (
        (get_generator, "reader", reader),
        (get_reranker, "pairs", Encoder()),
        (get_provider, "vectors", Vectors()),
    ):
        monkeypatch.setitem(
            app.dependency_overrides,
            dependency,
            lambda alias=alias, model=model: {alias: model}.__getitem__,
        )
    with TestClient(app) as client:
        yield Study(corpus, matrix, workspace, token, path, dsn, reader, client)


def test_frozen_replay_preserves_rankings_and_reuses_all_indexes(study: Study) -> None:
    first, second = study.run(), study.run()
    assert first["config_digest"] == second["config_digest"] and first["run_id"] != second["run_id"]
    assert first["publications"] == second["publications"]
    assert first["status"] == second["status"] == "complete"
    assert all(not record["reused"] for record in first["indexing"])
    assert all(record["reused"] for record in second["indexing"])
    for a, b in zip(first["observations"], second["observations"], strict=True):
        assert a["response"]["retrieval"] == b["response"]["retrieval"]
        assert a["response"]["reranked"] == b["response"]["reranked"]
        assert a["response"]["claims"] == b["response"]["claims"]
        assert a["wall_ms"] > 0 and b["wall_ms"] > 0
        assert bool(a["response"]["reranked"]) == (a["variant"] == "rerank")


def test_timeout_preserves_independent_rankings_and_redacts_messages(study: Study) -> None:
    study.reader.fail = True
    raw = study.run()
    assert raw["status"] == "completed_with_errors"
    assert "Confidential upstream" not in json.dumps(raw)
    for row in raw["observations"]:
        assert row["http_status"] == 504 and row["error_code"] == "inference_timeout"
        assert row["response"] is None and row["failure_trace"]["stage"] == "generation"
        assert row["retrieval_probe"]["retrieval"]["hits"] and row["probe_wall_ms"] > 0
        assert bool(row["retrieval_probe"]["reranked"]) == (row["variant"] == "rerank")


def test_identical_http_statuses_before_and_after_dispatch_have_different_costs(
    study: Study, monkeypatch: pytest.MonkeyPatch
) -> None:
    slots = BoundedSemaphore(1)
    monkeypatch.setattr("atlas_knowledge.presentation.answers.inference_slots", slots)
    with slots:
        rejected = study.run()

    dispatched = []

    def reject_after_dispatch(
        system: str, user: str, settings: GenerationSettings, *, before_send: Callable[[], None]
    ) -> GenerationReply:
        before_send()
        dispatched.append(True)
        raise HTTPException(429, "Unobserved generation result")

    monkeypatch.setattr(study.reader, "generate", reject_after_dispatch)
    ambiguous = study.run()
    assert len(dispatched) == len(ambiguous["observations"])
    for run, code, unknown in (
        (rejected, "answer_capacity_exhausted", 0),
        (ambiguous, "http_429", 1),
    ):
        for row in run["observations"]:
            assert row["http_status"] == 429
            assert row["error_code"] == code
            assert row["failure_trace"] is None
        for metrics in build_report(run, study.corpus)["variants"].values():
            query = metrics["execution"]["query"]
            assert query["generation_cost"]["unknown"] == unknown
            assert query["tokens"]["output_tokens"]["unknown"] == unknown


def test_model_usage_is_attributed_to_each_actual_embedding_request(
    study: Study, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Distinct known query counts expose any mistaken substitution of a diagnostic probe.
    class Metered(Vectors):
        next_query_count = 11

        def embed(
            self, texts: Sequence[str], *, purpose: Literal["query", "document"]
        ) -> EmbeddingBatch:
            batch = super().embed(texts, purpose=purpose)
            if purpose == "document":
                return replace(batch, input_tokens=5 * len(texts))
            count = self.next_query_count
            self.next_query_count += 1
            return replace(batch, input_tokens=count)

    provider = Metered()
    monkeypatch.setitem(
        app.dependency_overrides, get_provider, lambda: {"vectors": provider}.__getitem__
    )
    raw = study.run()
    identity = raw["models"]["embeddings"]["vectors"]
    for row in raw["indexing"]:
        if row["stage"] == "embedding":
            build = row["response"]
            assert (
                build["embedding_space"] == identity
                and build["inferred_chunks"] == build["chunk_count"]
            )
            assert (
                row["embedding_tokens"] == build["embedding_tokens"] == 5 * build["inferred_chunks"]
            )
            assert row["usage"] == {"input_tokens": row["embedding_tokens"]}
    counts = [row["response"]["retrieval"]["embedding_tokens"] for row in raw["observations"]]
    assert counts == [None, 11, 12, 13]
    study.reader.fail = True
    failed = study.run()
    for row in failed["indexing"]:
        if row["stage"] == "embedding":
            assert (
                row["reused"] and row["embedding_tokens"] == row["response"]["inferred_chunks"] == 0
            )
    for row, expected in zip(failed["observations"], (None, 14, 16, 18), strict=True):
        assert row["failure_trace"]["embedding_tokens"] == expected
        assert row["failure_trace"]["embedding_space"] == (None if expected is None else identity)
        assert row["retrieval_probe"]["retrieval"]["embedding_tokens"] == (
            None if expected is None else expected + 1
        )


def test_off_corpus_and_changed_source_rejected(study: Study) -> None:
    plan = collection_plan(study.corpus, study.matrix, "development")
    cid = plan["whole"]
    headers = {"Authorization": "Bearer " + study.token, "Content-Type": "text/plain"}
    target = f"/api/v1/workspaces/{study.workspace}/collections/{cid}/documents/lantern"
    response = study.client.put(target, headers=headers, content=b"Unrelated private note.")
    assert response.status_code == 200
    with pytest.raises(EvaluationIntegrityError, match="off-corpus or changed"):
        study.run()
    assert (
        study.client.get(target.replace("/lantern", "/bells"), headers=headers).status_code == 404
    )


def test_workspace_grant_must_exclude_future_foreign_sources(study: Study) -> None:
    config = json.loads(study.access.read_text())
    del config["credentials"][0]["grants"][0]["sources"]
    study.access.write_text(json.dumps(config))
    with pytest.raises(EvaluationIntegrityError, match="grant restricted"):
        study.run()


def test_off_corpus_document_outside_token_scope_rejects_entire_run(study: Study) -> None:
    config = json.loads(study.access.read_text())
    grant = config["credentials"][0]["grants"][0]
    original = study.access.read_text()
    grant["sources"].append("foreign")
    study.access.write_text(json.dumps(config))
    headers = {"Authorization": "Bearer " + study.token, "Content-Type": "text/plain"}
    uri = f"/api/v1/workspaces/{study.workspace}/collections/{grant['collection_id']}/documents"
    assert (
        study.client.put(uri + "/foreign", headers=headers, content=b"Private.").status_code == 200
    )
    study.access.write_text(original)
    with pytest.raises(EvaluationIntegrityError, match="off-corpus"):
        study.run()
    assert study.client.get(uri + "/lantern", headers=headers).status_code == 404


def test_raw_inputs_rank_evidence_and_effective_identities_are_verified(study: Study) -> None:
    raw = study.run()
    variant = study.matrix.variants[-1]
    cid = collection_plan(study.corpus, study.matrix, "development")[variant.chunking]
    response = raw["observations"][-1]["response"]
    request = {**response["retrieval"]["configuration"], **response["configuration"]}
    for changed in ("raw_locator", "semantic_coverage", "fusion", "evidence", "model"):
        bad = copy.deepcopy(response)
        if changed == "raw_locator":
            bad["retrieval"]["inputs"]["semantic"][0]["workspace_id"] = "elsewhere"
        elif changed == "semantic_coverage":
            bad["retrieval"]["inputs"]["semantic"].pop()
        elif changed == "fusion":
            bad["retrieval"]["hits"][0]["semantic_rank"] = -1
        elif changed == "evidence":
            bad["evidence"][0]["representation_id"] = str(uuid4())
        else:
            bad["configuration"]["generator"]["revision"] = "unexpected"
        with pytest.raises(EvaluationIntegrityError):
            checked_result(
                bad,
                "answers",
                publications=raw["publications"][cid],
                workspace=study.workspace,
                collection=cid,
                request=request,
                variant=variant,
                matrix=study.matrix,
                models=raw["models"],
            )
    study.reader.identity = ModelIdentity("fixture", "quoted-reader", "2")
    revised = study.run()
    assert revised["matrix_digest"] == raw["matrix_digest"]
    assert revised["config_digest"] != raw["config_digest"]


def test_persisted_evidence_requires_entire_live_scope_even_after_failure(study: Study) -> None:
    study.reader.fail = True
    raw = study.run()
    raw["report"] = build_report(raw, study.corpus)
    rid = save_run(
        study.dsn, study.workspace, study.corpus, study.matrix, "development", study.token, raw
    )
    base = f"/api/v1/workspaces/{study.workspace}/evaluations"
    url = f"{base}/{rid}"
    auth = {"Authorization": "Bearer " + study.token}
    response = study.client.get(url, headers=auth)
    assert response.status_code == 200 and response.json() == raw
    assert response.headers["cache-control"] == "no-store"
    assert study.client.get(url).status_code == 401
    assert study.client.post(url, headers=auth, json=raw).status_code == 405
    assert load_run(study.dsn, study.workspace, rid, study.token) == raw
    original = json.loads(study.access.read_text())
    for missing in ("collection", "source", "workspace"):
        config = copy.deepcopy(original)
        grants = config["credentials"][0]["grants"]
        if missing == "collection":
            grants.pop()
        elif missing == "source":
            grants[1]["sources"].remove("bells")
        else:
            for grant in grants:
                grant["workspace_id"] = "elsewhere"
        study.access.write_text(json.dumps(config))
        denied = study.client.get(url, headers=auth)
        absent = study.client.get(f"{base}/{uuid4()}", headers=auth)
        foreign = study.client.get(url.replace(study.workspace, "unrelated"), headers=auth)
        assert denied.status_code == absent.status_code == foreign.status_code == 404
        assert denied.content == absent.content == foreign.content
        assert denied.headers["cache-control"] == "no-store"
        with pytest.raises(HTTPException) as error:
            save_run(
                study.dsn,
                study.workspace,
                study.corpus,
                study.matrix,
                "development",
                study.token,
                raw,
            )
        assert error.value.status_code == 403
    for grant in original["credentials"][0]["grants"]:
        del grant["sources"]
    study.access.write_text(json.dumps(original))
    assert study.client.get(url, headers=auth).json() == raw
    assert (
        save_run(
            study.dsn, study.workspace, study.corpus, study.matrix, "development", study.token, raw
        )
        == rid
    )


def test_persisted_evidence_rejects_mislabeled_or_changed_publications(study: Study) -> None:
    raw = study.run()

    def save(report: dict[str, Any]) -> str:
        return str(
            save_run(
                study.dsn,
                study.workspace,
                study.corpus,
                study.matrix,
                "development",
                study.token,
                report,
            )
        )

    assert save(raw) == raw["run_id"]
    for change in (
        "missing_collection",
        "missing_document",
        "representation",
        "chunk",
        "private_locator",
        "observation",
    ):
        bad = copy.deepcopy(raw)
        bad["run_id"] = str(uuid4())
        docmap = bad["publications"][bad["collections"][0]]
        if change == "missing_collection":
            bad["collections"].pop()
        elif change == "missing_document":
            docmap.pop("bells")
        elif change == "representation":
            docmap["lantern"]["representation_id"] = docmap["bells"]["representation_id"]
        elif change == "chunk":
            docmap["lantern"]["chunks"][0]["text"] = "Foreign unpublished text."
        elif change == "private_locator":
            bad["observations"][0]["response"]["claims"][0]["citations"][0]["workspace_id"] = (
                "foreign"
            )
        else:
            bad["observations"].pop()
        with pytest.raises(EvaluationIntegrityError):
            save(bad)
        target = f"/api/v1/workspaces/{study.workspace}/evaluations/{bad['run_id']}"
        assert (
            study.client.get(target, headers={"Authorization": "Bearer " + study.token}).status_code
            == 404
        )

    modified = {**raw, "environment": {"changed": True}}
    with pytest.raises(EvaluationIntegrityError, match="different immutable"):
        save(modified)
    reviewed = {
        **raw,
        "run_id": str(uuid4()),
        "reviewed_run_id": raw["run_id"],
        "review": {"outcome": {"labels": {}}},
        "report": build_report(raw, study.corpus),
    }
    assert save(reviewed) == reviewed["run_id"]
    assert load_run(study.dsn, study.workspace, raw["run_id"], study.token) == raw
    assert load_run(study.dsn, study.workspace, reviewed["run_id"], study.token) == reviewed
    bad_review = {**modified, "run_id": str(uuid4()), "reviewed_run_id": raw["run_id"]}
    with pytest.raises(EvaluationIntegrityError, match="authorized original"):
        save(bad_review)


def test_persisted_evidence_rechecks_access_before_commit_and_response(
    study: Study, monkeypatch: pytest.MonkeyPatch
) -> None:
    from atlas_knowledge.evaluation import persistence

    raw = study.run()
    original = study.access.read_text()
    reads = 0

    def change_grants(auth: HTTPAuthorizationCredentials | None) -> Credential:
        nonlocal reads
        reads += 1
        if reads == 2:
            config = json.loads(original)
            config["credentials"][0]["grants"][0]["sources"] = ["lantern"]
            study.access.write_text(json.dumps(config))
        return resolve_credential(auth)

    monkeypatch.setattr(persistence, "resolve_credential", change_grants)
    with pytest.raises(HTTPException) as denied:
        save_run(
            study.dsn, study.workspace, study.corpus, study.matrix, "development", study.token, raw
        )
    assert denied.value.status_code == 403
    target = f"/api/v1/workspaces/{study.workspace}/evaluations/{raw['run_id']}"
    auth = {"Authorization": "Bearer " + study.token}
    study.access.write_text(original)
    assert study.client.get(target, headers=auth).status_code == 404
    save_run(
        study.dsn, study.workspace, study.corpus, study.matrix, "development", study.token, raw
    )
    reads = 0
    denied_read = study.client.get(target, headers=auth)
    assert denied_read.status_code == 404 and "lantern" not in denied_read.text
    # An empty-token digest in operator configuration must still require HTTP authentication.
    config = json.loads(original)
    config["credentials"][0]["sha256"] = hashlib.sha256(b"").hexdigest()
    study.access.write_text(json.dumps(config))
    assert study.client.get(target).status_code == 401


def test_evaluation_reader_can_view_scoped_evidence_but_cannot_write(study: Study) -> None:
    policy = json.loads(study.access.read_text())
    credential = policy["credentials"][0]
    credential["role"] = "writer"
    for grant in credential["grants"]:
        grant["providers"] = {
            "generation": ["reader"],
            "embedding": ["vectors"],
            "reranking": ["pairs"],
        }
    study.access.write_text(json.dumps(policy))
    raw = study.run()
    run_id = save_run(
        study.dsn, study.workspace, study.corpus, study.matrix, "development", study.token, raw
    )
    credential["role"] = "reader"
    study.access.write_text(json.dumps(policy))
    path = f"/api/v1/workspaces/{study.workspace}/evaluations/{run_id}"
    headers = {"Authorization": f"Bearer {study.token}"}
    assert study.client.get(path, headers=headers).status_code == 200
    with pytest.raises(HTTPException) as denied:
        save_run(
            study.dsn, study.workspace, study.corpus, study.matrix, "development", study.token, raw
        )
    assert denied.value.status_code == 403
    with pytest.raises(EvaluationIntegrityError):
        study.run()
    credential["grants"][0]["sources"] = ["lantern"]
    study.access.write_text(json.dumps(policy))
    assert study.client.get(path, headers=headers).status_code == 404
    study.access.write_text('{"credentials":[]}')
    assert study.client.get(path, headers=headers).status_code == 401
