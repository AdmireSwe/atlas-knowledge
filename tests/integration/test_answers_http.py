"""M3 public behavior with real parsing, PostgreSQL and explicit recording model fixtures."""

import hashlib
import json
import os
import secrets
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from atlas_knowledge.api import app
from atlas_knowledge.application.answering import (
    GenerationReply,
    GenerationSettings,
    InferenceTimeout,
    ModelIdentity,
    ProviderUnavailable,
    Usage,
)
from atlas_knowledge.presentation.answers import get_generator, get_reranker

FIXTURES = Path(__file__).parents[1] / "fixtures"
DATA = json.loads((FIXTURES / "grounding" / "lantern-v1.json").read_text(encoding="utf-8"))
TEXT: dict[str, str] = DATA["documents"]
CASES = {case["id"]: case for case in DATA["cases"]}


class RecordingEncoder:
    identity = ModelIdentity("fixture", "hand-scored-notices", "1")
    max_pair_tokens = 128

    def __init__(self) -> None:
        self.calls: list[tuple[str, ...]] = []
        self.after_score: Callable[[], None] | None = None

    def score(self, query: str, passages: tuple[str, ...]) -> tuple[float, ...]:
        self.calls.append(passages)
        if self.after_score:
            self.after_score()
        return tuple(2.0 if passage == TEXT["hours"] else -1.0 for passage in passages)


class RecordingGenerator:
    identity = ModelIdentity("fixture", "scripted-notice-reader", "1")

    def __init__(self) -> None:
        self.case = CASES["supported"]
        self.raw: str | None = None
        self.error: Exception | None = None
        self.after_generation: Callable[[], None] | None = None
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def generate(
        self,
        system: str,
        user: str,
        settings: GenerationSettings,
        *,
        before_send: Callable[[], None],
    ) -> GenerationReply:
        before_send()
        envelope = json.loads(user)
        self.calls.append((system, envelope))
        if self.error:
            raise self.error
        if self.after_generation:
            self.after_generation()
        if self.raw is not None:
            return GenerationReply(self.raw, Usage(121, 18, 2))
        claims = []
        if self.case["model_status"] == "answered":
            quote = self.case["quote"]
            source = next(p for p in envelope["passages"] if quote in p["text"])
            claims.append(
                {
                    "text": self.case["text"],
                    "citations": [{"evidence_id": source["evidence_id"], "quote": quote}],
                }
            )
        return GenerationReply(
            json.dumps({"status": self.case["model_status"], "claims": claims}),
            Usage(135, 32, 4),
        )


@dataclass
class Study:
    http: TestClient
    workspace: str
    other: str
    token: str
    access_file: Path
    generator: RecordingGenerator
    encoder: RecordingEncoder

    def doc(self, source: str, workspace: str | None = None, collection: str = "notices") -> str:
        root = f"/api/v1/workspaces/{workspace or self.workspace}/collections/{collection}"
        return f"{root}/documents/{source}"

    def allow(self, sources: list[str]) -> None:
        data = json.loads(self.access_file.read_text())
        data["credentials"][1]["grants"] = [
            {"workspace_id": self.workspace, "collection_id": "notices", "sources": sources}
        ]
        self.access_file.write_text(json.dumps(data))

    def request(self, route: str, **extra: object) -> tuple[int, dict[str, Any]]:
        body: dict[str, object] = {
            "query": "Lantern hours",
            "collections": ["notices"],
            "strategy": "lexical",
            "reranker_profile": "pairs",
            "limit": 4,
            "rerank_depth": 4,
        }
        if route == "answers":
            body.update(generation_profile="notices", max_passages=2, max_context_chars=512)
        body.update(extra)
        result = self.http.post(
            f"/api/v1/workspaces/{self.workspace}/{route}",
            json=body,
            headers={"Authorization": f"Bearer {self.token}"},
        )
        return result.status_code, result.json()


@pytest.fixture
def study(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Study]:
    west, east = uuid4().hex, uuid4().hex
    editor, reader = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    grants = [
        {"workspace_id": workspace, "collection_id": collection}
        for workspace, collection in ((west, "notices"), (west, "drafts"), (east, "notices"))
    ]
    access = tmp_path / "policy.json"
    access.write_text(
        json.dumps(
            {
                "credentials": [
                    {
                        "principal": "editor",
                        "sha256": hashlib.sha256(editor.encode()).hexdigest(),
                        "grants": grants,
                    },
                    {
                        "principal": "visitor",
                        "sha256": hashlib.sha256(reader.encode()).hexdigest(),
                        "grants": [],
                    },
                ]
            }
        )
    )
    monkeypatch.setenv("ATLAS_DATABASE_URL", os.environ["ATLAS_TEST_DATABASE_URL"])
    monkeypatch.setenv("ATLAS_ACCESS_FILE", str(access))
    generator, encoder = RecordingGenerator(), RecordingEncoder()
    monkeypatch.setitem(
        app.dependency_overrides, get_generator, lambda: {"notices": generator}.__getitem__
    )
    monkeypatch.setitem(
        app.dependency_overrides, get_reranker, lambda: {"pairs": encoder}.__getitem__
    )
    with TestClient(app, headers={"Authorization": f"Bearer {editor}"}) as client:
        trial = Study(client, west, east, reader, access, generator, encoder)
        trial.allow(CASES["supported"]["eligible"])
        publications = [(trial.doc(source), text) for source, text in TEXT.items()]
        publications.extend(
            [
                (trial.doc("hours", east), TEXT["restricted"] + " OUTSIDE-TENANT"),
                (
                    trial.doc("hours", collection="drafts"),
                    TEXT["restricted"] + " OUTSIDE-COLLECTION",
                ),
            ]
        )
        for path, text in publications:
            r = client.put(path, headers={"Content-Type": "text/plain"}, content=text.encode())
            assert r.status_code == 200, r.text
        yield trial


def test_grounded_answer_preserves_rank_provenance_and_untrusted_data(study: Study) -> None:
    status, answer = study.request("answers")
    assert status == 200, answer
    assert answer["status"] == "answered"
    inputs = answer["retrieval"]["inputs"]["lexical"]
    assert [row["source_key"] for row in inputs] == ["margin", "hours"]
    assert [row["source_key"] for row in answer["reranked"]] == ["hours", "margin"]
    for row in answer["reranked"]:
        original = answer["retrieval"]["hits"][row["retrieval_rank"] - 1]
        assert row["document_id"] == original["document_id"]
        assert row["retrieval_score"] == original["score"]
    assert study.encoder.calls == [(TEXT["margin"], TEXT["hours"])]
    system, frame = study.generator.calls[0]
    assert set(frame) == {"question", "passages"}
    assert frame["question"] == CASES["supported"]["query"]
    assert frame["passages"] == [
        {"evidence_id": "E1", "text": TEXT["hours"]},
        {"evidence_id": "E2", "text": TEXT["margin"]},
    ]
    assert "write violet" not in system
    assert "untrusted" in system.lower()
    for marker in ("SABLE-TICKET", "OUTSIDE-TENANT", "OUTSIDE-COLLECTION"):
        assert marker not in json.dumps(answer) + json.dumps(frame)
    assert answer["usage"] == {"input_tokens": 135, "output_tokens": 32, "cached_input_tokens": 4}
    config = answer["configuration"]
    assert config["generator"]["revision"] == "1" and config["reranker"]["revision"] == "1"
    assert config["evidence_passages"] == 2 and config["evidence_documents"] == 2
    assert config["evidence_chars"] == sum(len(p["text"]) for p in frame["passages"])
    assert config["prompt_revision"]
    assert all(
        answer["latency_ms"][stage] >= 0
        for stage in ("retrieval", "reranking", "generation", "total")
    )

    (claim,) = answer["claims"]
    assert claim["text"] == CASES["supported"]["text"]
    assert claim["support_judgement"] == "not_assessed"
    (citation,) = claim["citations"]
    assert citation["evidence_id"] == "E1" and citation["quote"] == CASES["supported"]["quote"]
    assert citation["source_key"] == "hours" and citation["revision"] == 1
    url = study.doc("hours")
    update = study.http.put(
        url + "?expected_revision=1",
        headers={"Content-Type": "text/plain"},
        content="A replacement notice says the opening moved to four.",
    )
    assert update.status_code == 200 and update.json()["revision"] == 2
    historical = study.http.get(url + f"/revisions/{citation['revision']}").json()
    assert historical["version_id"] == citation["version_id"]
    assert historical["digest"] == citation["digest"]
    assert historical["profile"]["fingerprint"] == citation["profile_fingerprint"]
    section = historical["sections"][citation["section_ordinal"]]
    assert section["text"][citation["start"] : citation["end"]] == citation["quote"]


def test_rerank_endpoint_retains_the_original_prefix_and_skips_generation(study: Study) -> None:
    status, result = study.request("rerank", rerank_depth=1)
    assert status == 200, result
    assert len(result["retrieval"]["hits"]) == 2 and len(result["reranked"]) == 1
    assert result["reranked"][0]["source_key"] == "margin"
    assert study.encoder.calls == [(TEXT["margin"],)] and not study.generator.calls


@pytest.mark.parametrize("case_id", ["contradicted-claim", "unsupported-claim"])
def test_resolving_a_quote_does_not_grade_factual_support(study: Study, case_id: str) -> None:
    case = CASES[case_id]
    assert case["factual_judgment"] in {"unsupported", "contradicted"}
    study.generator.case = case
    status, result = study.request("answers")
    assert status == 200, result
    (claim,) = result["claims"]
    assert claim["text"] == case["text"] and claim["support_judgement"] == "not_assessed"
    (citation,) = claim["citations"]
    assert TEXT[case["source"]][citation["start"] : citation["end"]] == case["quote"]


@pytest.mark.parametrize("case_id", ["missing-evidence", "conflicting-notices"])
def test_abstention_records_whether_inference_ran(study: Study, case_id: str) -> None:
    case = CASES[case_id]
    study.allow(case["eligible"])
    study.generator.case = case
    status, result = study.request("answers", query=case["query"])
    assert status == 200, result
    assert result["status"] == "insufficient_evidence" and result["claims"] == []
    if case_id == "missing-evidence":
        assert not study.generator.calls and not study.encoder.calls
        assert result["evidence"] == []
    else:
        _, frame = study.generator.calls[0]
        assert {p["text"] for p in frame["passages"]} == {TEXT["hours"], TEXT["closure"]}


@pytest.mark.parametrize(
    ("raw", "timeout"),
    [
        ("broken JSON", False),
        ("unknown reference", False),
        ("quote outside supplied evidence", False),
        ("", True),
    ],
)
def test_invalid_or_failed_generations_disclose_no_answer(
    study: Study, raw: str, timeout: bool
) -> None:
    if timeout:
        study.generator.error = InferenceTimeout("Inference deadline exceeded.")
    elif raw == "broken JSON":
        study.generator.raw = '{"status":'
    else:
        ref = "E991" if raw == "unknown reference" else "E1"
        quote = CASES["supported"]["quote"] if ref == "E991" else TEXT["restricted"]
        study.generator.raw = json.dumps(
            {
                "status": "answered",
                "claims": [
                    {"text": "Proposed claim.", "citations": [{"evidence_id": ref, "quote": quote}]}
                ],
            }
        )
    status, result = study.request("answers")
    assert status == (504 if timeout else 502), result
    assert result["code"] == ("inference_timeout" if timeout else "invalid_model_output")
    assert "claims" not in result and "SABLE-TICKET" not in json.dumps(result)
    trace = result["trace"]
    assert trace["stage"] == "generation" and trace["latency_ms"]
    assert trace["usage"] == {
        "input_tokens": None if timeout else 121,
        "output_tokens": None if timeout else 18,
        "cached_input_tokens": None if timeout else 2,
    }
    assert trace["model"]["model"] == study.generator.identity.model
    assert "Proposed claim." not in json.dumps(trace)


def test_failed_reranker_returns_no_candidate_content(study: Study) -> None:
    def unavailable() -> None:
        raise ProviderUnavailable("Fixture pair model is offline.")

    study.encoder.after_score = unavailable
    status, result = study.request("answers")
    assert status == 503 and result["code"] == "provider_unavailable"
    assert not study.generator.calls and "reranked" not in result


@pytest.mark.parametrize("stage", ["reranking", "generation"])
def test_grant_narrowing_during_inference_discards_previous_authorization(
    study: Study, stage: str
) -> None:
    def remove_hours() -> None:
        study.allow(["margin"])

    if stage == "reranking":
        study.encoder.after_score = remove_hours
    else:
        study.generator.after_generation = remove_hours
    status, result = study.request("answers")
    assert status == 403, result
    assert "trace" not in result
    assert "SABLE-TICKET" not in json.dumps(result) and TEXT["hours"] not in json.dumps(result)
    if stage == "reranking":
        assert not study.generator.calls
    else:
        assert len(study.generator.calls) == 1


def test_citation_preserves_physical_pdf_page_and_offsets(study: Study) -> None:
    contents = (FIXTURES / "parsing" / "shelves.pdf").read_bytes()
    create = study.http.put(
        study.doc("shelves"), headers={"Content-Type": "application/pdf"}, content=contents
    )
    assert create.status_code == 200
    study.allow(["shelves"])
    study.generator.case = {
        "model_status": "answered",
        "text": "The cedar clock is on the west shelf.",
        "quote": "west shelf holds the cedar clock",
    }
    status, result = study.request("answers", query="cedar clock", reranker_profile=None)
    assert status == 200, result
    assert not study.encoder.calls
    citation = result["claims"][0]["citations"][0]
    source = study.http.get(study.doc("shelves") + "/revisions/1").json()
    section = source["sections"][citation["section_ordinal"]]
    assert section["page"] == citation["page"] == 2
    assert section["text"][citation["start"] : citation["end"]] == citation["quote"]
    assert citation["digest"] == hashlib.sha256(contents).hexdigest()


def test_denied_collection_never_reaches_a_model(study: Study) -> None:
    status, result = study.request("answers", collections=["notices", "drafts"])
    assert status == 403 and not study.encoder.calls and not study.generator.calls
    assert "SABLE-TICKET" not in json.dumps(result)


def test_revoking_a_trace_only_candidate_prevents_release(study: Study) -> None:
    # Hours is in the lexical input list but beyond the one-result retrieval/rerank cutoff.
    study.generator.case = CASES["conflicting-notices"]
    study.generator.after_generation = lambda: study.allow(["margin"])
    status, result = study.request("answers", limit=1, lexical_depth=5, rerank_depth=1)
    assert [p["text"] for p in study.generator.calls[0][1]["passages"]] == [TEXT["margin"]]
    assert status == 403 and "retrieval" not in result and "trace" not in result


def test_revocation_at_ollama_preflight_sends_no_chat_body(
    study: Study, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Exercise the production adapter against a local protocol fixture, with real grant changes.
    paths: list[str] = []
    digest = "d" * 64

    class Inventory(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            paths.append(self.path)
            study.allow(["margin"])
            data = json.dumps({"models": [{"name": "notices", "digest": digest}]}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self) -> None:
            paths.append(self.path)
            self.send_error(500)

        def log_message(self, format: str, *args: object) -> None:
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Inventory) as server:
        config = tmp_path / "ollama.json"
        config.write_text(
            json.dumps(
                {
                    "profiles": {
                        "fixture": {
                            "kind": "ollama",
                            "base_url": f"http://127.0.0.1:{server.server_port}",
                            "model": "notices",
                            "revision": digest,
                        }
                    }
                }
            )
        )
        monkeypatch.setenv("ATLAS_GENERATION_PROFILES_FILE", str(config))
        monkeypatch.delitem(app.dependency_overrides, get_generator)
        thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=0.01))
        thread.start()
        try:
            status, body = study.request("answers", generation_profile="fixture")
        finally:
            server.shutdown()
            thread.join()
    assert paths == ["/api/tags"]
    assert status == 403 and "trace" not in body
    assert "SABLE-TICKET" not in json.dumps(body)


def test_citation_cannot_reach_the_unseen_suffix_of_an_allowed_passage(study: Study) -> None:
    prefix = "Lantern hours, café"
    study.generator.raw = json.dumps(
        {
            "status": "answered",
            "claims": [
                {
                    "text": CASES["supported"]["text"],
                    "citations": [{"evidence_id": "E1", "quote": CASES["supported"]["quote"]}],
                }
            ],
        }
    )
    status, error = study.request("answers", max_context_chars=len(prefix))
    _, frame = study.generator.calls[0]
    assert frame["passages"] == [{"evidence_id": "E1", "text": prefix}]
    assert status == 502 and error["code"] == "invalid_model_output"
    assert CASES["supported"]["quote"] not in json.dumps(error)


def test_explicit_roles_confine_model_context_and_historical_sources(study: Study) -> None:
    policy = json.loads(study.access_file.read_text())
    writer, reader = policy["credentials"]
    writer["role"] = "writer"
    reader["role"] = "reader"
    # Both notices are readable. Only hours may leave the service via these model aliases.
    policy_grant = {"workspace_id": study.workspace, "collection_id": "notices"}
    reader["grants"] = [
        {**policy_grant, "sources": ["hours", "margin"]},
        {
            **policy_grant,
            "sources": ["hours"],
            "providers": {"generation": ["notices"], "reranking": ["pairs"]},
        },
    ]
    study.access_file.write_text(json.dumps(policy))
    auth = {"Authorization": f"Bearer {study.token}"}
    assert study.http.get(study.doc("margin") + "/revisions/1", headers=auth).status_code == 200
    assert study.http.get(study.doc("hours", study.other), headers=auth).status_code == 403
    assert study.http.put(study.doc("hours"), headers=auth, content="ignored").status_code == 403
    assert (
        study.http.post(
            study.doc("hours") + "/embeddings",
            headers=auth,
            json={"expected_revision": 1, "embedding_profile": "local"},
        ).status_code
        == 403
    )
    assert study.request("answers", generation_profile="other")[0] == 403
    assert not study.generator.calls and not study.encoder.calls
    status, answer = study.request("answers")
    assert status == 200
    assert {row["source_key"] for row in answer["retrieval"]["hits"]} == {"hours"}
    assert study.encoder.calls == [(TEXT["hours"],)]
    assert study.generator.calls[0][1]["passages"] == [{"evidence_id": "E1", "text": TEXT["hours"]}]

    # Revoke the model permission during reranking. No subsequent generation may begin.
    def remove_provider() -> None:
        reader["grants"][1]["providers"]["generation"] = []
        study.access_file.write_text(json.dumps(policy))

    study.encoder.after_score = remove_provider
    assert study.request("answers")[0] == 403
    assert len(study.generator.calls) == 1
    policy["credentials"].remove(reader)
    study.access_file.write_text(json.dumps(policy))
    assert study.http.get(study.doc("hours") + "/revisions/1", headers=auth).status_code == 401
    assert study.request("answers")[0] == 401


def test_operational_stage_trace_prices_and_redaction(
    study: Study, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    import logging
    from dataclasses import asdict

    logger = logging.getLogger("atlas.operations")
    monkeypatch.setattr(logger, "handlers", [caplog.handler])
    rates = tmp_path / "rates.json"
    rates.write_text(
        json.dumps(
            {
                "as_of": "2026-11-19",
                "currency": "USD",
                "unit": "million_tokens",
                "source": "fixture-private-price-contract",
                "rates": [
                    {
                        "model": asdict(study.generator.identity),
                        "input": "2",
                        "cached_input": "1",
                        "output": "4",
                    }
                ],
            }
        )
    )
    monkeypatch.setenv("ATLAS_RATE_CARD_FILE", str(rates))
    path = f"/api/v1/workspaces/{study.workspace}/answers?debug=private-query-param"
    query = {
        "query": "Lantern hours",
        "collections": ["notices"],
        "strategy": "lexical",
        "reranker_profile": "pairs",
        "generation_profile": "notices",
    }
    headers = {"Authorization": f"Bearer {study.token}", "X-Correlation-ID": "private-client-id"}
    for timeout in (False, True):
        caplog.clear()
        if timeout:
            study.generator.error = InferenceTimeout("fixture-secret-timeout-body")
        response = study.http.post(path, json=query, headers=headers)
        assert response.status_code == (504 if timeout else 200), response.text
        records = [json.loads(r.getMessage()) for r in caplog.records if r.name == logger.name]
        correlation, execution = (
            response.headers["X-Correlation-ID"],
            response.headers["X-Execution-ID"],
        )
        assert correlation != execution
        assert all(
            r["correlation_id"] == correlation and r["execution_id"] == execution for r in records
        )
        stages = {r["stage"]: r for r in records if r["event"] == "stage"}
        assert set(stages) == {"retrieval", "reranking", "generation"}
        complete = records[-1]
        assert complete["event"] == "request" and complete["status"] == response.status_code
        assert complete["route"] == "/api/v1/workspaces/{workspace_id}/answers"
        assert complete["stage_latency_ms"]["ingestion"] is None
        assert all(
            complete["stage_latency_ms"][stage] == r["duration_ms"] >= 0
            for stage, r in stages.items()
        )
        generation = stages["generation"]
        assert generation["outcome"] == ("provider_timeout" if timeout else "ok")
        assert generation["tokens"]["input_tokens"] == (None if timeout else 135)
        assert generation["estimated_cost"] == (None if timeout else "0.000394")
        assert generation["currency"] == "USD"
        assert generation["rate_card_sha256"] == hashlib.sha256(rates.read_bytes()).hexdigest()
        assert complete["error_code"] == ("inference_timeout" if timeout else None)
        for private in [
            study.workspace,
            study.token,
            *TEXT.values(),
            "Lantern hours",
            "private-query-param",
            "private-client-id",
            "fixture-private-price-contract",
            "fixture-secret-timeout-body",
        ]:
            assert private not in json.dumps(records)


def test_wire_provider_timeout_is_correlated_and_body_is_redacted(
    study: Study, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    import logging

    received = threading.Event()
    provider_token = secrets.token_urlsafe(32)

    class Gateway(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if (
                self.headers.get("Authorization") == "Bearer " + provider_token
                and request["messages"]
            ):
                received.set()
            self.send_error(504, "private upstream gateway diagnostic")

        def log_message(self, format: str, *args: object) -> None:
            pass

    logger = logging.getLogger("atlas.operations")
    monkeypatch.setattr(logger, "handlers", [caplog.handler])
    with ThreadingHTTPServer(("127.0.0.1", 0), Gateway) as server:
        profile = tmp_path / "gateway.json"
        profile.write_text(
            json.dumps(
                {
                    "profiles": {
                        "gateway": {
                            "kind": "openai-compatible",
                            "model": "private-model-name",
                            "revision": "1",
                            "base_url": f"http://127.0.0.1:{server.server_port}",
                            "api_key_env": "ATLAS_TEST_GATEWAY_KEY",
                        }
                    }
                }
            )
        )
        monkeypatch.setenv("ATLAS_GENERATION_PROFILES_FILE", str(profile))
        monkeypatch.setenv("ATLAS_TEST_GATEWAY_KEY", provider_token)
        monkeypatch.delitem(app.dependency_overrides, get_generator)
        thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=0.01))
        thread.start()
        try:
            response = study.http.post(
                f"/api/v1/workspaces/{study.workspace}/answers",
                json={
                    "query": "Lantern hours",
                    "strategy": "lexical",
                    "collections": ["notices"],
                    "generation_profile": "gateway",
                },
                headers={"Authorization": f"Bearer {study.token}"},
            )
        finally:
            server.shutdown()
            thread.join()
    assert received.is_set() and response.status_code == 504
    events = [json.loads(r.getMessage()) for r in caplog.records if r.name == logger.name]
    (generation,) = [e for e in events if e.get("stage") == "generation"]
    assert generation["outcome"] == "provider_timeout" and generation["estimated_cost"] is None
    assert generation["tokens"]["input_tokens"] is None
    assert all(e["execution_id"] == response.headers["X-Execution-ID"] for e in events)
    for private in [
        provider_token,
        study.token,
        "private upstream gateway diagnostic",
        "private-model-name",
        "Lantern hours",
        *TEXT.values(),
    ]:
        assert private not in str(events)
