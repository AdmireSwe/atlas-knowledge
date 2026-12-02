"""Exercise native generation wire protocols against unpaid, in-process HTTP fixtures."""

import json
import os
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from atlas_knowledge.application.answering import (
    GenerationSettings,
    Generator,
    InferenceTimeout,
    InvalidModelOutput,
    ProviderUnavailable,
    Usage,
)
from atlas_knowledge.application.citations import OUTPUT_SCHEMA
from atlas_knowledge.infrastructure.generation import get_generator

DIGEST = "de" * 32
REVISION = "snapshot-1"
ANSWER = '{"status":"insufficient_evidence","claims":[]}'
SETTINGS = GenerationSettings(max_output_tokens=77, temperature=0.2)
SYSTEM = "Answer from supplied evidence."
QUESTION = "Question and authorized evidence."
MESSAGES = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": QUESTION}]


@dataclass
class Reply:
    body: object
    status: int = 200
    location: str | None = None


@dataclass
class Call:
    method: str
    path: str
    token: str | None
    body: dict[str, object] | None


@contextmanager
def wire(replies: list[Reply]) -> Iterator[tuple[str, list[Call]]]:
    calls: list[Call] = []

    class Handler(BaseHTTPRequestHandler):
        def handle_request(self) -> None:
            data = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            calls.append(
                Call(
                    self.command,
                    self.path,
                    self.headers.get("Authorization"),
                    json.loads(data) if data else None,
                )
            )
            reply = replies.pop(0)
            self.send_response(reply.status)
            payload = (
                reply.body if isinstance(reply.body, bytes) else json.dumps(reply.body).encode()
            )
            self.send_header("Content-Length", str(len(payload)))
            if reply.location:
                self.send_header("Location", reply.location)
            self.end_headers()
            self.wfile.write(payload)

        do_GET = handle_request
        do_POST = handle_request

        def log_message(self, format: str, *args: object) -> None:
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        worker = threading.Thread(target=lambda: server.serve_forever(poll_interval=0.01))
        worker.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", calls
        finally:
            server.shutdown()
            worker.join()


def configure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str, url: str, **extra: object
) -> Generator:
    settings = {
        "kind": kind,
        "model": "named-model",
        "revision": DIGEST if kind == "ollama" else REVISION,
        "base_url": url,
        **extra,
    }
    path = tmp_path / "generation.json"
    path.write_text(json.dumps({"profiles": {"fixture": settings}}))
    monkeypatch.setenv("ATLAS_GENERATION_PROFILES_FILE", str(path))
    return get_generator("fixture")


def allow_dispatch() -> None:
    pass


def completion(**extra: object) -> dict[str, object]:
    return {
        "model": REVISION,
        "choices": [
            {
                "index": 0,
                "finish_reason": "stop",
                "message": {"role": "assistant", "content": ANSWER},
            }
        ],
        **extra,
    }


def test_openai_schema_roles_identity_limits_and_usage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    usage = {
        "prompt_tokens": 12,
        "completion_tokens": 9,
        "prompt_tokens_details": {"cached_tokens": 4},
    }
    with wire([Reply(completion(usage=usage))]) as (base, calls):
        provider = configure(
            tmp_path,
            monkeypatch,
            "openai-compatible",
            base + "/v1/",
            api_key_env="ATLAS_TEST_TOKEN",
        )
        monkeypatch.setenv("ATLAS_TEST_TOKEN", "fixture-only")
        result = provider.generate(SYSTEM, QUESTION, SETTINGS, before_send=allow_dispatch)
    assert result.content == ANSWER and result.usage == Usage(12, 9, 4)
    assert calls == [
        Call(
            "POST",
            "/v1/chat/completions",
            "Bearer fixture-only",
            {
                "model": REVISION,
                "messages": MESSAGES,
                "max_completion_tokens": 77,
                "temperature": 0.2,
                "stream": False,
                "response_format": {
                    "type": "json_schema",
                    "json_schema": {
                        "name": "atlas_answer",
                        "strict": True,
                        "schema": OUTPUT_SCHEMA,
                    },
                },
            },
        )
    ]
    assert provider.identity.model == "named-model" and provider.identity.revision == REVISION
    assert base not in provider.identity.provider


def test_ollama_schema_digest_checks_and_native_usage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    inventory = Reply({"models": [{"name": "named-model", "digest": DIGEST}]})
    chat = Reply(
        {
            "model": "named-model",
            "done": True,
            "done_reason": "stop",
            "message": {"role": "assistant", "content": ANSWER},
            "prompt_eval_count": 11,
            "eval_count": 3,
        }
    )
    with wire([inventory, chat, inventory]) as (base, calls):
        provider = configure(tmp_path, monkeypatch, "ollama", base)
        result = provider.generate(SYSTEM, QUESTION, SETTINGS, before_send=allow_dispatch)
    assert calls == [
        Call("GET", "/api/tags", None, None),
        Call(
            "POST",
            "/api/chat",
            None,
            {
                "model": "named-model",
                "stream": False,
                "messages": MESSAGES,
                "format": OUTPUT_SCHEMA,
                "options": {"temperature": 0.2, "num_predict": 77},
            },
        ),
        Call("GET", "/api/tags", None, None),
    ]
    assert result.content == ANSWER and result.usage == Usage(11, 3, None)
    assert provider.identity.revision == "sha256:" + DIGEST


@pytest.mark.parametrize(
    "reply",
    [
        Reply(b"unreadable"),
        Reply([]),
        Reply(completion(model="another")),
        Reply(completion(choices=[])),
        Reply(completion(usage={"prompt_tokens": True})),
        Reply(completion(usage={"completion_tokens": 78})),
        Reply(
            completion(usage={"prompt_tokens": 2, "prompt_tokens_details": {"cached_tokens": 3}})
        ),
        Reply(
            completion(
                choices=[
                    {
                        "index": 0,
                        "finish_reason": "length",
                        "message": {"role": "assistant", "content": ANSWER},
                    }
                ]
            )
        ),
        Reply(
            completion(
                choices=[
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": ANSWER, "tool_calls": [{}]},
                    }
                ]
            )
        ),
    ],
)
def test_invalid_provider_output_is_distinct_from_unavailability(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reply: Reply
) -> None:
    with wire([reply]) as (base, _):
        provider = configure(tmp_path, monkeypatch, "openai-compatible", base)
        with pytest.raises(InvalidModelOutput):
            provider.generate(SYSTEM, QUESTION, SETTINGS, before_send=allow_dispatch)


def test_missing_usage_is_unknown(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with wire([Reply(completion())]) as (base, _):
        provider = configure(tmp_path, monkeypatch, "openai-compatible", base)
        assert (
            provider.generate(SYSTEM, QUESTION, SETTINGS, before_send=allow_dispatch).usage
            == Usage()
        )


def test_changed_ollama_digest_invalidates_completed_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    replies = [
        Reply({"models": [{"name": "named-model", "digest": DIGEST}]}),
        Reply(
            {
                "model": "named-model",
                "done": True,
                "done_reason": "stop",
                "message": {"role": "assistant", "content": ANSWER},
            }
        ),
        Reply({"models": [{"name": "named-model", "digest": "ba" * 32}]}),
    ]
    with wire(replies) as (base, calls):
        provider = configure(tmp_path, monkeypatch, "ollama", base)
        with pytest.raises(ProviderUnavailable, match="digest"):
            provider.generate(SYSTEM, QUESTION, SETTINGS, before_send=allow_dispatch)
        assert [c.path for c in calls] == ["/api/tags", "/api/chat", "/api/tags"]


@pytest.mark.parametrize(
    ("status", "error"),
    [
        (403, ProviderUnavailable),
        (429, ProviderUnavailable),
        (503, ProviderUnavailable),
        (504, InferenceTimeout),
    ],
)
def test_provider_status_never_reflects_body(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: int, error: type[Exception]
) -> None:
    with wire([Reply("private-server-diagnostic", status)]) as (base, _):
        provider = configure(tmp_path, monkeypatch, "openai-compatible", base)
        with pytest.raises(error) as caught:
            provider.generate(SYSTEM, QUESTION, SETTINGS, before_send=allow_dispatch)
        assert "private-server-diagnostic" not in str(caught.value)
        assert base not in str(caught.value)


def test_redirect_is_never_followed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with wire([]) as (other, forwarded), wire([Reply({}, 302, other)]) as (base, calls):
        provider = configure(
            tmp_path, monkeypatch, "openai-compatible", base, api_key_env="ATLAS_TEST_TOKEN"
        )
        monkeypatch.setenv("ATLAS_TEST_TOKEN", "fixture-only")
        with pytest.raises(ProviderUnavailable):
            provider.generate(SYSTEM, QUESTION, SETTINGS, before_send=allow_dispatch)
        assert len(calls) == 1 and forwarded == []


@pytest.mark.parametrize(
    "url",
    ["http://example.test", "https://name:password@example.test", "https://example.test?q=token"],
)
def test_unsafe_profile_url_is_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, url: str
) -> None:
    with pytest.raises(ProviderUnavailable):
        configure(tmp_path, monkeypatch, "openai-compatible", url)


def test_config_errors_and_missing_key_fail_locally(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with wire([]) as (base, calls):
        provider = configure(
            tmp_path, monkeypatch, "openai-compatible", base, api_key_env="ATLAS_MISSING_TEST_KEY"
        )
        monkeypatch.delenv("ATLAS_MISSING_TEST_KEY", raising=False)
        with pytest.raises(ProviderUnavailable):
            provider.generate(SYSTEM, QUESTION, SETTINGS, before_send=allow_dispatch)
        with pytest.raises(ProviderUnavailable):
            get_generator("unregistered")
        assert calls == []
    path = tmp_path / "fifo"
    os.mkfifo(path)
    monkeypatch.setenv("ATLAS_GENERATION_PROFILES_FILE", str(path))
    with pytest.raises(ProviderUnavailable):
        get_generator("fixture")


def test_response_limit_checked_on_actual_wire_reply(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from atlas_knowledge.infrastructure.generation import remote

    monkeypatch.setattr(remote, "MAX_RESPONSE_BYTES", 48)
    with wire([Reply(completion())]) as (base, _):
        provider = configure(tmp_path, monkeypatch, "openai-compatible", base)
        with pytest.raises(InvalidModelOutput):
            provider.generate(SYSTEM, QUESTION, SETTINGS, before_send=allow_dispatch)


def test_blocked_connection_deadline_never_dispatches_prompt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import http.client
    import time

    ready = threading.Event()
    release = threading.Event()
    done = threading.Event()
    original = http.client.HTTPConnection.connect

    def delayed(conn: http.client.HTTPConnection) -> None:
        ready.set()
        try:
            if not release.wait(5):
                raise TimeoutError("Test fixture exceeded its time budget")
            original(conn)
        finally:
            done.set()

    with wire([]) as (base, calls):
        provider = configure(tmp_path, monkeypatch, "openai-compatible", base, timeout_seconds=1)
        monkeypatch.setattr(http.client.HTTPConnection, "connect", delayed)
        start = time.monotonic()
        try:
            with pytest.raises(InferenceTimeout):
                provider.generate(SYSTEM, QUESTION, SETTINGS, before_send=allow_dispatch)
            assert ready.is_set() and time.monotonic() - start < 3
        finally:
            release.set()
        assert done.wait(timeout=2)
        assert calls == []


@pytest.mark.parametrize(("limit", "temperature"), [(2049, 0.0), (12, -1.0), (12, float("nan"))])
def test_invalid_generation_settings_do_not_dispatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, limit: int, temperature: float
) -> None:
    with wire([]) as (base, calls):
        provider = configure(tmp_path, monkeypatch, "openai-compatible", base)
        with pytest.raises(ValueError):
            provider.generate(
                SYSTEM, QUESTION, GenerationSettings(limit, temperature), before_send=allow_dispatch
            )
        assert calls == []


def test_ollama_revocation_after_inventory_prevents_chat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi import HTTPException

    inventory = Reply({"models": [{"name": "named-model", "digest": DIGEST}]})
    with wire([inventory]) as (base, calls):
        provider = configure(tmp_path, monkeypatch, "ollama", base)
        denial = HTTPException(403, "Access changed")

        checks: list[int] = []

        def recheck() -> None:
            checks.append(len(calls))
            if calls:
                assert [call.path for call in calls] == ["/api/tags"]
                raise denial

        with pytest.raises(HTTPException) as caught:
            provider.generate(SYSTEM, QUESTION, SETTINGS, before_send=recheck)
        assert checks == [0, 1]
        assert caught.value is denial
        assert [call.path for call in calls] == ["/api/tags"]


def test_access_rechecked_after_connection_before_post(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import http.client

    connected = threading.Event()
    original = http.client.HTTPConnection.connect

    def connect(conn: http.client.HTTPConnection) -> None:
        original(conn)
        connected.set()

    def recheck() -> None:
        assert connected.is_set()
        raise PermissionError("Grant revoked during setup")

    with wire([]) as (base, calls):
        provider = configure(tmp_path, monkeypatch, "openai-compatible", base)
        monkeypatch.setattr(http.client.HTTPConnection, "connect", connect)
        with pytest.raises(PermissionError, match="Grant revoked"):
            provider.generate(SYSTEM, QUESTION, SETTINGS, before_send=recheck)
        assert calls == []


def test_production_endpoint_and_key_policy_is_rechecked_before_dispatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from atlas_knowledge.infrastructure.configuration import validate_profiles

    monkeypatch.setenv("ATLAS_ENVIRONMENT", "production")
    policy = tmp_path / "destinations.json"
    secret = tmp_path / "model-key"
    secret.write_text("fixture-credential\n")
    monkeypatch.setenv("FIXTURE_MODEL_KEY_FILE", str(secret))
    monkeypatch.delenv("FIXTURE_MODEL_KEY", raising=False)
    monkeypatch.delenv("ATLAS_PROVIDER_ENDPOINTS_FILE", raising=False)
    with wire([Reply(completion())]) as (base, calls):

        def configured() -> Generator:
            return configure(
                tmp_path, monkeypatch, "openai-compatible", base, api_key_env="FIXTURE_MODEL_KEY"
            )

        with pytest.raises(ProviderUnavailable):
            configured()
        monkeypatch.setenv("ATLAS_PROVIDER_ENDPOINTS_FILE", str(policy))
        policy.write_text(json.dumps({"endpoints": [{"base_url": base, "api_key_env": "OTHER"}]}))
        with pytest.raises(ValueError):
            validate_profiles()
        with pytest.raises(ProviderUnavailable):
            configured()
        policy.write_text(
            json.dumps({"endpoints": [{"base_url": base, "api_key_env": "FIXTURE_MODEL_KEY"}]})
        )
        validate_profiles()
        provider = configured()
        provider.generate(SYSTEM, QUESTION, SETTINGS, before_send=allow_dispatch)
        assert [call.token for call in calls] == ["Bearer fixture-credential"]

        def withdraw_destination() -> None:
            policy.write_text('{"endpoints":[]}')

        with pytest.raises(ProviderUnavailable):
            provider.generate(SYSTEM, QUESTION, SETTINGS, before_send=withdraw_destination)
        assert len(calls) == 1


def test_production_rejects_ambiguous_secret_bindings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from atlas_knowledge.infrastructure.configuration import provider_secret

    path = tmp_path / "fixture"
    path.write_text("fixture-file")
    monkeypatch.setenv("FIXTURE_MODEL_KEY_FILE", str(path))
    monkeypatch.setenv("FIXTURE_MODEL_KEY", "fixture-env")
    with pytest.raises(ValueError):
        provider_secret("FIXTURE_MODEL_KEY")


@pytest.mark.parametrize(
    ("hostname", "scheme", "peer"),
    [
        ("models.example", "https", "169.254.1.1"),
        ("models.example", "https", "::ffff:169.254.1.1"),
        ("models.example", "https", "127.0.0.1"),
        ("localhost", "http", "192.0.2.1"),
    ],
)
def test_connected_peer_must_match_locality_policy(hostname: str, scheme: str, peer: str) -> None:
    from atlas_knowledge.infrastructure.provider_http import _check_peer

    with pytest.raises(ValueError):
        _check_peer(hostname, scheme, peer)


@pytest.mark.parametrize("kind", ["openai-compatible", "ollama"])
@pytest.mark.parametrize("change", ["endpoint", "remove", "model", "credential"])
def test_generation_rechecks_alias_after_connect_and_inventory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str, change: str
) -> None:
    inventory = Reply({"models": [{"name": "named-model", "digest": DIGEST}]})
    with wire([inventory]) as (old, calls), wire([]) as (new, other_calls):
        endpoints = tmp_path / "endpoints.json"
        endpoints.write_text(
            json.dumps(
                {
                    "endpoints": [
                        {"base_url": base, "api_key_env": key}
                        for base in (old, new)
                        for key in ("MODEL_KEY", "NEXT_KEY")
                    ]
                }
            )
        )
        monkeypatch.setenv("ATLAS_PROVIDER_ENDPOINTS_FILE", str(endpoints))
        monkeypatch.setenv("MODEL_KEY", "fixture-secret")
        monkeypatch.setenv("NEXT_KEY", "changed-fixture-secret")
        provider = configure(tmp_path, monkeypatch, kind, old, api_key_env="MODEL_KEY")

        def update_policy() -> None:
            if kind == "ollama" and not calls:
                return  # The first authorized inventory request completes before remapping.
            config = tmp_path / "generation.json"
            data = json.loads(config.read_bytes())
            profile = data["profiles"]["fixture"]
            if change == "remove":
                del data["profiles"]["fixture"]
            else:
                key, value = {
                    "endpoint": ("base_url", new),
                    "model": ("model", "other-model"),
                    "credential": ("api_key_env", "NEXT_KEY"),
                }[change]
                profile[key] = value
            config.write_text(json.dumps(data))

        with pytest.raises(ProviderUnavailable) as error:
            provider.generate(SYSTEM, QUESTION, SETTINGS, before_send=update_policy)
        assert [c.path for c in calls] == (["/api/tags"] if kind == "ollama" else [])
        assert not other_calls
        assert all(
            value not in str(error.value) for value in (old, new, "fixture-secret", QUESTION)
        )
