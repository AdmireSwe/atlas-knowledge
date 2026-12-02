"""Bounded JSON transport for operator-configured model endpoints."""

import http.client
import json
import os
import re
import socket
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from ipaddress import ip_address
from urllib.parse import urlsplit


class WireFailure(Exception):
    """The configured provider could not complete its request."""


class WireTimeout(WireFailure):
    """The request exhausted its wall-clock budget."""


class WireProtocolError(WireFailure):
    """The provider returned an invalid wire response."""


def endpoint(configured: str) -> str:
    url = urlsplit(configured)
    if (
        url.scheme not in ("http", "https")
        or not url.hostname
        or url.username is not None
        or url.password is not None
        or url.query
        or url.fragment
        or not configured.isascii()
        or any(ord(char) <= 32 or ord(char) == 127 for char in configured)
    ):
        raise ValueError("Invalid model endpoint.")
    host = url.hostname
    if url.scheme == "http" and host != "localhost":
        try:
            local = ip_address(host).is_loopback
        except ValueError:
            local = False
        if not local:
            raise ValueError("Non-loopback model endpoints require HTTPS.")
    authority = f"[{host}]" if ":" in host else host
    if url.port is not None and url.port != (443 if url.scheme == "https" else 80):
        authority += f":{url.port}"
    return f"{url.scheme}://{authority}{url.path.rstrip('/')}"


def ollama_revision(revision: str) -> str:
    digest = revision.removeprefix("sha256:")
    if not re.fullmatch(r"[a-f0-9]{64}", digest):
        raise ValueError("Ollama requires a full immutable manifest digest.")
    return "sha256:" + digest


def check_ollama_digest(reply: dict[str, object], model: str, revision: str) -> None:
    models = reply.get("models")
    if not isinstance(models, list):
        raise WireProtocolError("Ollama returned an invalid model inventory.")
    matches = [
        item.get("digest")
        for item in models
        if isinstance(item, dict) and item.get("name") == model
    ]
    if len(matches) != 1 or not isinstance(matches[0], str):
        raise WireFailure("Ollama model is missing or ambiguous.")
    if "sha256:" + matches[0].removeprefix("sha256:") != revision:
        raise WireFailure("Ollama model digest differs from the configured revision.")


# System DNS resolution can outlast the socket connect timeout. Run only connection setup
# in bounded workers; a late connection is closed without sending headers or document data.
_CONNECT_SLOTS = threading.BoundedSemaphore(32)


def _connect(conn: http.client.HTTPConnection, deadline: float) -> None:
    if not _CONNECT_SLOTS.acquire(blocking=False):
        raise WireFailure("Model provider connection capacity is in use.")
    ready = threading.Event()
    cancelled = threading.Event()
    errors: list[Exception] = []

    def connect() -> None:
        try:
            conn.connect()
        except Exception as error:
            errors.append(error)
        finally:
            ready.set()
            if cancelled.is_set():
                conn.close()
            _CONNECT_SLOTS.release()

    try:
        threading.Thread(target=connect, daemon=True).start()
    except RuntimeError as error:
        _CONNECT_SLOTS.release()
        raise WireFailure("Model provider connection capacity is unavailable.") from error
    if not ready.wait(max(0.0, deadline - time.monotonic())):
        cancelled.set()
        raise WireTimeout("Model provider request exceeded its deadline.")
    if errors:
        raise errors[0]


def _object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise WireProtocolError("Model provider returned ambiguous JSON fields.")
    return obj


def _constant(value: str) -> None:
    raise WireProtocolError("Model provider returned a nonfinite JSON number.")


@contextmanager
def _transport_errors(deadline: float) -> Iterator[None]:
    try:
        yield
    except (
        TimeoutError,
        http.client.HTTPException,
        OSError,
        UnicodeError,
        ValueError,
        RecursionError,
        WireProtocolError,
    ) as error:
        if isinstance(error, TimeoutError) or time.monotonic() >= deadline:
            raise WireTimeout("Model provider request exceeded its deadline.") from error
        if isinstance(error, WireProtocolError):
            raise
        if isinstance(error, (ValueError, RecursionError)) or (
            isinstance(error, http.client.HTTPException)
            and not isinstance(error, http.client.RemoteDisconnected)
        ):
            raise WireProtocolError("Model provider returned invalid JSON or framing.") from error
        raise WireFailure("Model provider transport failed.") from error


def request_json(
    base_url: str,
    route: str,
    body: dict[str, object] | None,
    *,
    api_key_env: str | None,
    deadline: float,
    max_response: int,
    max_request: int,
    before_send: Callable[[], None] | None = None,
) -> dict[str, object]:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise WireTimeout("Model provider request exceeded its deadline.")
    url = urlsplit(base_url)
    connect = http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection
    conn = connect(url.hostname or "", port=url.port, timeout=remaining)
    headers = {"Accept": "application/json", "Content-Type": "application/json"}
    if api_key_env:
        credential = os.environ.get(api_key_env)
        if (
            not credential
            or not credential.isascii()
            or any(ord(c) < 33 or ord(c) == 127 for c in credential)
        ):
            raise WireFailure("Model provider credential is unavailable or invalid.")
        headers["Authorization"] = "Bearer " + credential
    timer: threading.Timer | None = None
    try:
        with _transport_errors(deadline):
            payload = (
                json.dumps(body, ensure_ascii=False, allow_nan=False).encode()
                if body is not None
                else None
            )
            if payload is not None and len(payload) > max_request:
                raise WireFailure("Model provider request exceeds its byte limit.")
            _connect(conn, deadline)
            if time.monotonic() >= deadline:
                raise WireTimeout("Model provider request exceeded its deadline.")
        transport = conn.sock
        if transport is None:
            raise WireFailure("Model provider connection failed.")

        def expire() -> None:
            try:
                transport.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

        timer = threading.Timer(max(0.0, deadline - time.monotonic()), expire)
        timer.start()
        # Revalidate grants after connecting, before transferring any prompt or credentials.
        # Authorization failures propagate to the caller with their original type and status.
        if before_send is not None:
            before_send()
        with _transport_errors(deadline):
            if time.monotonic() >= deadline:
                raise WireTimeout("Model provider request exceeded its deadline.")
            conn.request(
                "POST" if body is not None else "GET",
                url.path.rstrip("/") + route,
                payload,
                headers,
            )
            response = conn.getresponse()
            if response.status in (408, 504):
                raise WireTimeout("Model provider reported a timeout.")
            if response.status != 200:
                raise WireFailure("Model provider returned an unsuccessful status.")
            declared = response.getheader("Content-Length")
            if declared is not None and not 0 <= int(declared) <= max_response:
                raise WireProtocolError("Model provider response exceeds its byte limit.")
            encoded = bytearray()
            while True:
                if time.monotonic() >= deadline:
                    raise WireTimeout("Model provider request exceeded its deadline.")
                part = response.read1(min(65536, max_response + 1 - len(encoded)))
                if not part:
                    break
                encoded.extend(part)
                if len(encoded) > max_response:
                    raise WireProtocolError("Model provider response exceeds its byte limit.")
            if declared is not None and len(encoded) != int(declared):
                raise WireProtocolError("Model provider response was incomplete.")
            value = json.loads(encoded, object_pairs_hook=_object, parse_constant=_constant)
            if not isinstance(value, dict):
                raise WireProtocolError("Model provider did not return a JSON object.")
            if time.monotonic() >= deadline:
                raise WireTimeout("Model provider request exceeded its deadline.")
            return value
    finally:
        if timer is not None:
            timer.cancel()
        conn.close()
