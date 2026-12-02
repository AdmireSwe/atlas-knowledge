"""Contract fixtures exercise wire mapping and validation without external endpoints."""

import json
import math
import threading
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Literal, cast

import pytest

from atlas_knowledge.application.embeddings import (
    MAX_BATCH_SIZE,
    normalized_vector,
    validated_embed,
    validated_embedding_batch,
)
from atlas_knowledge.application.retrieval import EmbeddingUnavailable
from atlas_knowledge.domain.retrieval import EmbeddingBatch, EmbeddingSpace
from atlas_knowledge.infrastructure.embeddings import get_provider
from atlas_knowledge.infrastructure.embeddings.local import REVISION
from atlas_knowledge.infrastructure.embeddings.remote import RemoteEmbeddings

SPACE = EmbeddingSpace("test-only", "fixture", "1", 2)
DIGEST = "ab" * 32


@dataclass
class Reply:
    body: object
    status: int = 200
    location: str | None = None


@dataclass
class Call:
    method: str
    path: str
    authorization: str | None
    body: object


@contextmanager
def wire(replies: list[Reply]) -> Iterator[tuple[str, list[Call]]]:
    calls: list[Call] = []

    class Handler(BaseHTTPRequestHandler):
        def handle_call(self) -> None:
            data = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            calls.append(
                Call(
                    self.command,
                    self.path,
                    self.headers.get("Authorization"),
                    json.loads(data) if data else None,
                )
            )
            reply = replies.pop(0)
            raw = reply.body if isinstance(reply.body, bytes) else json.dumps(reply.body).encode()
            self.send_response(reply.status)
            if reply.location:
                self.send_header("Location", reply.location)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        do_GET = handle_call
        do_POST = handle_call

        def log_message(self, format: str, *args: object) -> None:
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=0.01))
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", calls
        finally:
            server.shutdown()
            thread.join()


def configure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, profile: dict[str, object]) -> None:
    config = tmp_path / "profiles.json"
    config.write_text(json.dumps({"profiles": {"fixture": profile}}))
    monkeypatch.setenv("ATLAS_EMBEDDING_PROFILES_FILE", str(config))


def test_openai_resolves_deployment_and_restores_input_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reply = {
        "model": "immutable-42",
        "data": [{"index": 1, "embedding": [0, 3]}, {"index": 0, "embedding": [3, 0]}],
    }
    with wire([Reply(reply)]) as (base, calls):
        configure(
            tmp_path,
            monkeypatch,
            {
                "kind": "openai-compatible",
                "model": "example",
                "revision": "immutable-42",
                "dimensions": 2,
                "base_url": base + "/v1/",
                "api_key_env": "ATLAS_TEST_TOKEN",
            },
        )
        monkeypatch.setenv("ATLAS_TEST_TOKEN", "test-token")
        provider = get_provider("fixture")
        result = validated_embed(provider, ["one", "two"], purpose="document")
    assert result == ((1.0, 0.0), (0.0, 1.0))
    assert calls == [
        Call(
            "POST",
            "/v1/embeddings",
            "Bearer test-token",
            {"model": "immutable-42", "input": ["one", "two"], "encoding_format": "float"},
        )
    ]
    assert provider.space.model == "example" and provider.space.revision == "immutable-42"
    assert base not in provider.space.provider


@pytest.mark.parametrize(
    "reply",
    [
        {"model": "other", "data": [{"index": 0, "embedding": [1, 1]}]},
        {"model": "v1", "data": [{"index": False, "embedding": [1, 1]}]},
        {"model": "v1", "data": [{"index": -1, "embedding": [1, 1]}]},
        {"model": "v1", "data": [{"index": 0, "embedding": [True, "1"]}]},
        {"model": "v1", "data": []},
        {"model": "v1", "data": [{"index": 0, "embedding": [1]}]},
        {
            "model": "v1",
            "data": [{"index": 0, "embedding": [1, 2]}, {"index": 0, "embedding": [2, 1]}],
        },
        b"invalid json",
    ],
)
def test_openai_rejects_mismatched_response(reply: object) -> None:
    count = 2 if isinstance(reply, dict) and len(reply.get("data", [])) == 2 else 1
    with wire([Reply(reply)]) as (base, _):
        space = EmbeddingSpace("fixture", "model", "v1", 2)
        provider = RemoteEmbeddings(space, "openai-compatible", base, None)
        with pytest.raises(EmbeddingUnavailable):
            validated_embed(provider, ["x"] * count, purpose="query")


def test_provider_does_not_follow_redirects() -> None:
    with wire([]) as (other, second):
        with wire([Reply({}, 307, other + "/another")]) as (base, first):
            provider = RemoteEmbeddings(SPACE, "openai-compatible", base, None)
            with pytest.raises(EmbeddingUnavailable):
                validated_embed(provider, ["private"], purpose="query")
    assert len(first) == 1
    assert second == []


def test_ollama_checks_manifest_before_and_after_embedding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    info = Reply({"models": [{"name": "lab:7", "digest": DIGEST}]})
    prediction = Reply({"model": "lab:7", "embeddings": [[0, 2]]})
    with wire(
        [
            info,
            prediction,
            info,
            info,
            prediction,
            Reply({"models": [{"name": "lab:7", "digest": "f" * 64}]}),
        ]
    ) as (base, calls):
        configure(
            tmp_path,
            monkeypatch,
            {
                "kind": "ollama",
                "base_url": base,
                "model": "lab:7",
                "revision": DIGEST,
                "dimensions": 2,
            },
        )
        provider = get_provider("fixture")
        assert provider.space.revision == "sha256:" + DIGEST
        assert validated_embed(provider, ["beam"], purpose="query") == ((0.0, 1.0),)
        with pytest.raises(EmbeddingUnavailable, match="digest"):
            validated_embed(provider, ["beam"], purpose="query")
    assert [c.path for c in calls] == ["/api/tags", "/api/embed", "/api/tags"] * 2
    assert calls[1].body == {"model": "lab:7", "input": ["beam"], "truncate": False}


@pytest.mark.parametrize(
    ("usage", "expected"),
    [
        ({}, None),
        ({"usage": {}}, None),
        ({"usage": None}, None),
        ({"usage": {"prompt_tokens": None}}, None),
        ({"usage": {"total_tokens": 19}}, None),
        ({"usage": {"prompt_tokens": 0}}, 0),
        ({"usage": {"prompt_tokens": 17, "total_tokens": 19}}, 17),
    ],
)
def test_openai_reports_batch_prompt_tokens(usage: dict[str, object], expected: int | None) -> None:
    reply = {
        "model": SPACE.revision,
        "data": [{"index": 1, "embedding": [0, 3]}, {"index": 0, "embedding": [3, 0]}],
        **usage,
    }
    with wire([Reply(reply)]) as (base, calls):
        provider = RemoteEmbeddings(SPACE, "openai-compatible", base, None)
        batch = validated_embedding_batch(provider, ["one", "two"], purpose="document")
    assert batch.vectors == ((1.0, 0.0), (0.0, 1.0))
    assert batch.input_tokens == expected
    assert [call.path for call in calls] == ["/embeddings"]


@pytest.mark.parametrize(
    ("usage", "expected"),
    [
        ({}, None),
        ({"eval_count": 13}, None),
        ({"prompt_eval_count": None}, None),
        ({"prompt_eval_count": 0}, 0),
        ({"prompt_eval_count": 11, "eval_count": 13}, 11),
    ],
)
def test_ollama_reports_prompt_evaluation_count(
    usage: dict[str, object], expected: int | None
) -> None:
    space = EmbeddingSpace("ollama", "lab:7", "sha256:" + DIGEST, 2)
    info = Reply({"models": [{"name": space.model, "digest": DIGEST}]})
    reply = Reply({"model": space.model, "embeddings": [[0, 2]], **usage})
    with wire([info, reply, info]) as (base, calls):
        provider = RemoteEmbeddings(space, "ollama", base, None)
        batch = validated_embedding_batch(provider, ["beam"], purpose="query")
    assert [call.path for call in calls] == ["/api/tags", "/api/embed", "/api/tags"]
    assert batch.vectors == ((0.0, 1.0),)
    assert batch.input_tokens == expected


@pytest.mark.parametrize(
    "usage",
    [
        [],
        "17",
        {"prompt_tokens": False},
        {"prompt_tokens": -1},
        {"prompt_tokens": 2.5},
        {"prompt_tokens": "3"},
    ],
)
def test_openai_rejects_malformed_embedding_usage(usage: object) -> None:
    reply = Reply(
        {"model": SPACE.revision, "data": [{"index": 0, "embedding": [1, 0]}], "usage": usage}
    )
    with wire([reply]) as (base, _):
        provider = RemoteEmbeddings(SPACE, "openai-compatible", base, None)
        with pytest.raises(EmbeddingUnavailable):
            validated_embedding_batch(provider, ["sample"], purpose="query")


@pytest.mark.parametrize("count", [True, -7, 3.5, "12", [4]])
def test_ollama_rejects_invalid_embedding_count(count: object) -> None:
    space = EmbeddingSpace("ollama", "lab:7", "sha256:" + DIGEST, 2)
    info = Reply({"models": [{"name": space.model, "digest": DIGEST}]})
    reply = Reply({"model": space.model, "embeddings": [[1, 0]], "prompt_eval_count": count})
    with wire([info, reply, info]) as (base, _):
        provider = RemoteEmbeddings(space, "ollama", base, None)
        with pytest.raises(EmbeddingUnavailable):
            validated_embedding_batch(provider, ["sample"], purpose="document")


@pytest.mark.parametrize(
    "source",
    [
        [False, 1],
        ["2", 1],
        [None, 1],
        [math.inf, 1],
        [math.nan, 1],
        [1e100, 1],
        [0, 0],
        [1e-100, 0],
        [1, 2, 3],
        [[1], 2],
    ],
)
def test_malformed_components_are_rejected(source: object) -> None:
    with pytest.raises(EmbeddingUnavailable):
        normalized_vector(source, 2)


def test_unit_vectors_preserve_extreme_float32_directions() -> None:
    for vector in ([1e-40, 1e-40], [3e38, 3e38], [3, 3]):
        assert normalized_vector(vector, 2) == pytest.approx([2**-0.5] * 2)


class FixtureProvider:
    space = SPACE

    def __init__(self, result: EmbeddingBatch) -> None:
        self.result = result
        self.calls = 0

    def embed(
        self, texts: Sequence[str], *, purpose: Literal["query", "document"]
    ) -> EmbeddingBatch:
        self.calls += 1
        return self.result


def test_batch_contract_guards_inputs_and_space_identity() -> None:
    broken = FixtureProvider(
        EmbeddingBatch(EmbeddingSpace("fixture", "model", "other", 2), ((1, 2),))
    )
    with pytest.raises(EmbeddingUnavailable, match="different embedding space"):
        validated_embed(broken, ["a"], purpose="query")
    good = FixtureProvider(EmbeddingBatch(SPACE, ((1, 2),)))
    for inputs in ([], [""], ["a"] * (MAX_BATCH_SIZE + 1), ["ü" * 530000]):
        with pytest.raises(EmbeddingUnavailable):
            validated_embed(good, inputs, purpose="document")
    assert good.calls == 0
    with pytest.raises(EmbeddingUnavailable, match="number"):
        validated_embed(good, ["1", "2"], purpose="query")


@pytest.mark.parametrize("count", [True, -1, 2.5, "3"])
def test_batch_validation_rejects_invalid_programmatic_count(count: object) -> None:
    provider = FixtureProvider(EmbeddingBatch(SPACE, ((4, 0),), input_tokens=cast(int, count)))
    with pytest.raises(EmbeddingUnavailable):
        validated_embedding_batch(provider, ["sample"], purpose="query")


def test_vector_only_wrapper_preserves_normalized_vectors() -> None:
    provider = FixtureProvider(EmbeddingBatch(SPACE, ((4, 0),), input_tokens=7))
    assert validated_embed(provider, ["sample"], purpose="document") == ((1.0, 0.0),)
    assert provider.calls == 1


@pytest.mark.parametrize(
    "url",
    [
        "http://example.test",
        "https://user:pass@example.test",
        "https://example.test/?x=1",
        "file:///tmp/test",
        "http://localhost:90000",
        "http://127.0.0.1/#f",
    ],
)
def test_profile_rejects_bad_endpoints(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, url: str
) -> None:
    configure(
        tmp_path,
        monkeypatch,
        {
            "kind": "openai-compatible",
            "base_url": url,
            "model": "model",
            "revision": "v1",
            "dimensions": 2,
        },
    )
    with pytest.raises(EmbeddingUnavailable):
        get_provider("fixture")


def test_profile_and_artifact_controls(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ATLAS_EMBEDDING_PROFILES_FILE", raising=False)
    with pytest.raises(EmbeddingUnavailable):
        get_provider("fixture")
    configure(
        tmp_path,
        monkeypatch,
        {
            "kind": "spacy",
            "model": "en_core_web_md",
            "revision": "other",
            "dimensions": 300,
            "wheel_path": "/missing",
        },
    )
    with pytest.raises(EmbeddingUnavailable):
        get_provider("fixture")
    configure(
        tmp_path,
        monkeypatch,
        {
            "kind": "ollama",
            "base_url": "http://127.0.0.1",
            "model": "m",
            "revision": "latest",
            "dimensions": 2,
        },
    )
    with pytest.raises(EmbeddingUnavailable):
        get_provider("fixture")
    with pytest.raises(EmbeddingUnavailable):
        get_provider("absent")
    # Integrity check precedes the optional spaCy import. Use no external models.
    from atlas_knowledge.infrastructure.embeddings.local import LocalEmbeddings

    wrong = tmp_path / "unverified.whl"
    wrong.write_bytes(b"fixture")
    local = LocalEmbeddings(EmbeddingSpace("fixture", "en_core_web_md", REVISION, 300), wrong)
    with pytest.raises(EmbeddingUnavailable, match="size"):
        validated_embed(local, ["text"], purpose="document")


def test_normalization_is_stable_across_application_and_sql_boundaries() -> None:
    for source in ([1.5e30, -0.5e30], [0.6, 0.8], [1e-40, 3e-40], [17.0, -819.3]):
        first = normalized_vector(source, 2)
        assert normalized_vector(first, 2) == first


def test_local_wheel_with_correct_size_and_wrong_checksum_fails(tmp_path: Path) -> None:
    from atlas_knowledge.infrastructure.embeddings.local import WHEEL_BYTES, LocalEmbeddings

    wheel = tmp_path / "model.whl"
    with wheel.open("wb") as stream:
        stream.truncate(WHEEL_BYTES)
    provider = LocalEmbeddings(EmbeddingSpace("fixture", "en_core_web_md", REVISION, 300), wheel)
    with pytest.raises(EmbeddingUnavailable, match="checksum"):
        validated_embed(provider, ["fixture"], purpose="query")


def test_bounded_provider_response(monkeypatch: pytest.MonkeyPatch) -> None:
    from atlas_knowledge.infrastructure.embeddings import remote

    monkeypatch.setattr(remote, "MAX_RESPONSE_BYTES", 16)
    with wire([Reply(b" " * 17)]) as (base, _):
        provider = RemoteEmbeddings(SPACE, "openai-compatible", base, None)
        with pytest.raises(EmbeddingUnavailable, match="byte limit"):
            validated_embed(provider, ["test"], purpose="query")


def test_provider_deadline_interrupts_a_stalled_response(monkeypatch: pytest.MonkeyPatch) -> None:
    from atlas_knowledge.infrastructure.embeddings import remote

    started = threading.Event()
    release = threading.Event()

    class Stalled(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            started.set()
            release.wait(timeout=5)

    with ThreadingHTTPServer(("127.0.0.1", 0), Stalled) as server:
        server_thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=0.01))
        server_thread.start()
        try:
            monkeypatch.setattr(remote, "REQUEST_TIMEOUT", 0.15)
            provider = RemoteEmbeddings(
                SPACE, "openai-compatible", f"http://127.0.0.1:{server.server_port}", None
            )
            with pytest.raises(EmbeddingUnavailable):
                validated_embed(provider, ["test"], purpose="query")
            assert started.is_set()
        finally:
            release.set()
            server.shutdown()
            server_thread.join()


def test_ambiguous_wire_model_identity_is_rejected() -> None:
    payload = b'{"model":"other","model":"1","data":[{"index":0,"embedding":[1,0]}]}'
    with wire([Reply(payload)]) as (base, _):
        provider = RemoteEmbeddings(SPACE, "openai-compatible", base, None)
        with pytest.raises(EmbeddingUnavailable, match="ambiguous JSON fields"):
            validated_embed(provider, ["fixture"], purpose="query")


def test_embedding_revocation_after_inventory_prevents_document_dispatch() -> None:
    from atlas_knowledge.application.answering import AccessChanged

    inventory = Reply({"models": [{"name": "lab:7", "digest": DIGEST}]})
    with wire([inventory]) as (base, calls):

        def recheck() -> None:
            if calls:
                raise AccessChanged("The grant changed.")

        space = EmbeddingSpace("ollama", "lab:7", "sha256:" + DIGEST, 2)
        provider = RemoteEmbeddings(space, "ollama", base, None, before_send=recheck)
        with pytest.raises(AccessChanged):
            validated_embed(provider, ["permitted until revocation"], purpose="document")
        assert [call.path for call in calls] == ["/api/tags"]


def test_embedding_timeout_has_distinct_type_and_private_reply_stays_private() -> None:
    from atlas_knowledge.application.retrieval import EmbeddingTimeout

    with wire([Reply("fixture upstream diagnostic", 504)]) as (base, calls):
        provider = RemoteEmbeddings(SPACE, "openai-compatible", base, None)
        with pytest.raises(EmbeddingTimeout) as caught:
            validated_embed(provider, ["fixture sample"], purpose="query")
        assert len(calls) == 1
        assert "fixture" not in str(caught.value)


@pytest.mark.parametrize("purpose", ["query", "document"])
def test_embedding_rechecks_alias_before_disclosing_input(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, purpose: Literal["query", "document"]
) -> None:
    from dataclasses import replace

    inventory = Reply({"models": [{"name": "fixture", "digest": DIGEST}]})
    with wire([inventory]) as (old, calls), wire([]) as (new, other_calls):
        allowlist = tmp_path / "endpoints.json"
        allowlist.write_text(json.dumps({"endpoints": [{"base_url": old}, {"base_url": new}]}))
        monkeypatch.setenv("ATLAS_PROVIDER_ENDPOINTS_FILE", str(allowlist))
        profile: dict[str, object] = {
            "kind": "ollama",
            "model": "fixture",
            "revision": DIGEST,
            "dimensions": 2,
            "base_url": old,
        }
        configure(tmp_path, monkeypatch, profile)
        provider = get_provider("fixture")
        assert isinstance(provider, RemoteEmbeddings)

        def remap_after_inventory() -> None:
            if calls:
                configure(tmp_path, monkeypatch, {**profile, "base_url": new})

        with pytest.raises(EmbeddingUnavailable, match="profile changed") as error:
            validated_embed(
                replace(provider, before_send=remap_after_inventory),
                ["private input"],
                purpose=purpose,
            )
        assert [call.path for call in calls] == ["/api/tags"] and not other_calls
        assert all(value not in str(error.value) for value in ("private input", old, new))
