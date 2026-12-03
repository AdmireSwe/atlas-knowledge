"""Loopback HTTP peers exercising the installed SDK wire transport and redaction."""

import json
import socket
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from atlas_knowledge.sdk import (
    AtlasClient,
    AtlasError,
    AtlasTimeoutError,
    AuthenticationError,
    AuthorizationError,
    ConflictError,
    InvalidInputError,
    NotFoundError,
    ProtocolError,
    ProviderError,
    RateLimitError,
    TransportError,
)


@contextmanager
def peer(
    status: int,
    body: bytes,
    headers: dict[str, str] | None = None,
    *,
    trickle: bool = False,
) -> Iterator[tuple[str, list[tuple[str, str | None]]]]:
    calls: list[tuple[str, str | None]] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            pass

        def handle_request(self) -> None:
            calls.append((self.command, self.headers.get("Authorization")))
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
            if status == 0:
                self.connection.shutdown(socket.SHUT_RDWR)
                return
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            for key, value in (headers or {}).items():
                self.send_header(key, value)
            self.end_headers()
            if trickle:
                try:
                    for part in body:
                        self.wfile.write(bytes([part]))
                        time.sleep(0.025)
                except OSError:
                    pass
            else:
                self.wfile.write(body)

        do_GET = handle_request
        do_PUT = handle_request

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(
            target=lambda: server.serve_forever(poll_interval=0.01), daemon=True
        )
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", calls
        finally:
            server.shutdown()
            thread.join()


@pytest.mark.parametrize(
    "url",
    [
        "http://service.example",
        "ftp://127.0.0.1",
        "https://user:private@example.org",
        "https://example.org/a",
        "https://example.org?private",
        "https://example.org#private",
        "http://127.0.0.1:0",
        "http://127.0.0.1\n",
    ],
)
def test_origin_restrictions(url: str) -> None:
    with pytest.raises(InvalidInputError) as error:
        AtlasClient(url, "private")
    assert "private" not in str(error.value)


def test_bearer_limit_matches_the_v1_service() -> None:
    with pytest.raises(InvalidInputError):
        AtlasClient("http://127.0.0.1", "x" * 1025)
    AtlasClient("http://127.0.0.1", "x" * 1024)


def test_authenticated_discovery_and_additive_fields() -> None:
    with peer(200, b'{"principal":"p","role":"reader","workspaces":[],"future":3}') as (
        origin,
        calls,
    ):
        client = AtlasClient(origin, "private")
        assert client.session().model_dump()["future"] == 3
        assert calls == [("GET", "Bearer private")]
        assert "private" not in repr(client)


@pytest.mark.parametrize(
    ("status", "code", "kind"),
    [
        (401, None, AuthenticationError),
        (403, None, AuthorizationError),
        (404, "document_not_found", NotFoundError),
        (409, "revision_conflict", ConflictError),
        (422, None, InvalidInputError),
        (429, "request_limit", RateLimitError),
        (502, "invalid_model_output", ProviderError),
        (503, "provider_unavailable", ProviderError),
        (503, "embedding_timeout", AtlasTimeoutError),
        (504, "inference_timeout", AtlasTimeoutError),
    ],
)
def test_safe_failures(status: int, code: str | None, kind: type[AtlasError]) -> None:
    with peer(
        status,
        json.dumps({"detail": "private note", "code": code or "private code"}).encode(),
        {"Retry-After": "3"},
    ) as (origin, calls):
        with pytest.raises(kind) as error:
            AtlasClient(origin, "private").session()
    assert error.value.status == status and error.value.code == code
    assert error.value.retry_after == 3 and "private" not in repr(error.value)
    assert len(calls) == 1


def test_redirect_does_not_transfer_bearer_and_ambiguous_write_is_not_replayed() -> None:
    with (
        peer(200, b"{}") as (other, forwarded),
        peer(307, b"", {"Location": other}) as (origin, calls),
    ):
        with pytest.raises(ProtocolError):
            AtlasClient(origin, "private").ingest("w", "c", "source", b"data")
        assert len(calls) == 1 and not forwarded
    with peer(0, b"") as (origin, calls):
        with pytest.raises(TransportError):
            AtlasClient(origin, "private").ingest("w", "c", "source", b"data")
        assert len(calls) == 1


def test_read_deadline_applies_to_trickled_body() -> None:
    with peer(200, b'{"principal":"p","role":"reader","workspaces":[]}', trickle=True) as (
        origin,
        _,
    ):
        started = time.monotonic()
        with pytest.raises(AtlasTimeoutError):
            AtlasClient(origin, "private", timeout=0.14).session()
        assert time.monotonic() - started < 1.0


def test_invalid_responses_and_inputs_do_not_leak_submitted_values() -> None:
    with peer(200, b'{"private response":true}') as (origin, calls):
        client = AtlasClient(origin, "private")
        with pytest.raises(ProtocolError) as error:
            client.session()
        assert "private" not in str(error.value)
        assert error.value.__context__ is None
        with pytest.raises(InvalidInputError):
            client.document("w", "c", "../secrets")
        with pytest.raises(InvalidInputError):
            client.ingest("w", "c", "source", b"a" * (8 * 1024 * 1024 + 1))
        assert len(calls) == 1
