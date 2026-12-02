"""Public client through real loopback Uvicorn, parsers and PostgreSQL. Models are fixtures."""

import hashlib
import json
import os
import secrets
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Literal
from uuid import uuid4

import pytest
import uvicorn

from atlas_knowledge.api import app
from atlas_knowledge.application.answering import (
    GenerationReply,
    GenerationSettings,
    ModelIdentity,
    Usage,
)
from atlas_knowledge.domain.retrieval import EmbeddingBatch, EmbeddingSpace
from atlas_knowledge.presentation.answers import get_generator, get_reranker
from atlas_knowledge.presentation.search import get_provider
from atlas_knowledge.sdk import (
    AnswerRequest,
    AtlasClient,
    AuthenticationError,
    AuthorizationError,
    ConflictError,
    ProtocolError,
    RerankRequest,
    SearchRequest,
)


class FixedModels:
    identity = ModelIdentity("sdk-test", "quotation", "v1")
    space = EmbeddingSpace("sdk-test", "two-dimensional", "v1", 2)
    max_pair_tokens = 128

    def embed(
        self, texts: Sequence[str], *, purpose: Literal["query", "document"]
    ) -> EmbeddingBatch:
        return EmbeddingBatch(self.space, tuple((1.0, 0.0) for _ in texts))

    def score(self, query: str, passages: tuple[str, ...]) -> tuple[float, ...]:
        return tuple(float("lantern" in p) for p in passages)

    def generate(
        self,
        system: str,
        user: str,
        settings: GenerationSettings,
        *,
        before_send: Callable[[], None],
    ) -> GenerationReply:
        before_send()
        passage = json.loads(user)["passages"][0]
        quote = "the lantern is blue"
        return GenerationReply(
            json.dumps(
                {
                    "status": "answered",
                    "claims": [
                        {
                            "text": quote,
                            "citations": [{"evidence_id": passage["evidence_id"], "quote": quote}],
                        }
                    ],
                }
            ),
            Usage(7, 3, 0),
        )


def test_sdk_uses_deployed_v1_routes_with_scoped_immutable_citations(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ATLAS_DATABASE_URL", os.environ["ATLAS_TEST_DATABASE_URL"])
    workspace = uuid4().hex
    token = secrets.token_urlsafe(32)
    policy = tmp_path / "access.json"
    grants = [
        {
            "workspace_id": workspace,
            "collection_id": "notes",
            "providers": {
                "embedding": ["vectors"],
                "reranking": ["pairs"],
                "generation": ["scribe"],
            },
        }
    ]
    policy.write_text(
        json.dumps(
            {
                "credentials": [
                    {
                        "principal": "sdk-test",
                        "role": "writer",
                        "sha256": hashlib.sha256(token.encode()).hexdigest(),
                        "grants": grants,
                    }
                ]
            }
        )
    )
    monkeypatch.setenv("ATLAS_ACCESS_FILE", str(policy))
    fixture = FixedModels()
    for dep in (get_provider, get_reranker, get_generator):
        monkeypatch.setitem(app.dependency_overrides, dep, lambda: lambda _: fixture)

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        server = uvicorn.Server(uvicorn.Config(app, log_level="critical", access_log=False))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            until = time.monotonic() + 10
            while not server.started and time.monotonic() < until:
                time.sleep(0.01)
            assert server.started
            origin = f"http://127.0.0.1:{listener.getsockname()[1]}"
            client = AtlasClient(origin, token)
            with pytest.raises(AuthenticationError):
                AtlasClient(origin, secrets.token_urlsafe(32)).session()
            assert client.session().role == "writer"
            assert client.workspaces()[0].id == workspace
            assert client.collections(workspace)[0].id == "notes"
            assert client.settings(workspace, collection="notes").revision == 0
            args = (workspace, "notes", "field-card")
            publication = client.ingest(*args, "🌍 On the shelf, the lantern is blue.".encode())
            assert publication.revision == 1
            assert client.documents(workspace, "notes").documents[0].digest == publication.digest
            assert (
                client.build_index(
                    *args, expected_revision=1, embedding_profile="vectors"
                ).chunk_count
                == 1
            )
            for strategy in ("lexical", "semantic", "hybrid"):
                request = SearchRequest.model_validate(
                    {
                        "collections": ["notes"],
                        "strategy": strategy,
                        "query": "lantern",
                        "embedding_profile": None if strategy == "lexical" else "vectors",
                    }
                )
                assert client.search(workspace, request).hits[0].source_key == "field-card"
            ranked = client.rerank(
                workspace,
                RerankRequest(collections=["notes"], query="lantern", reranker_profile="pairs"),
            )
            assert ranked.reranked[0].retrieval_rank == 1
            answer = client.answer(
                workspace,
                AnswerRequest(collections=["notes"], query="lantern", generation_profile="scribe"),
            )
            assert answer.status == "answered" and answer.usage.cached_input_tokens == 0
            citation = answer.claims[0].citations[0]
            assert client.ingest(*args, b"The shelf is empty.", expected_revision=1).revision == 2
            with pytest.raises(ConflictError):
                client.ingest(*args, b"A stale update.", expected_revision=1)
            assert (
                client.document(*args).revision == 2
                and client.document(*args, revision=1).revision == 1
            )
            first = client.revisions(*args, limit=1)
            assert first.next_cursor == "2"
            assert (
                client.revisions(*args, limit=1, cursor=first.next_cursor).revisions[0].revision
                == 1
            )
            resolved = client.resolve_citation(citation)
            assert resolved.quote == "the lantern is blue" and resolved.section_text.startswith(
                "🌍"
            )
            with pytest.raises(ProtocolError):
                client.resolve_citation(
                    citation.model_copy(update={"representation_id": str(uuid4())})
                )
            with pytest.raises(AuthorizationError):
                client.document(workspace, "another", "field-card", revision=1)
            assert client.evaluations(workspace).runs == []
            example = Path(__file__).resolve().parents[2] / "examples" / "sdk_quickstart.py"
            demonstrated = subprocess.run(
                [
                    sys.executable,
                    str(example),
                    "--api-url",
                    origin,
                    "--workspace",
                    workspace,
                    "--collection",
                    "notes",
                ],
                cwd=tmp_path,
                env={**os.environ, "ATLAS_TOKEN": token},
                capture_output=True,
                text=True,
                timeout=20,
                check=True,
            )
            assert "sdk-orientation-note (revision 1, rank 1)" in demonstrated.stdout
            assert token not in demonstrated.stdout + demonstrated.stderr
            policy.write_text(json.dumps({"credentials": []}))
            with pytest.raises(AuthenticationError):
                client.resolve_citation(citation)
        finally:
            server.should_exit = True
            thread.join(10)
            assert not thread.is_alive()
