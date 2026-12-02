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
from ipaddress import IPv6Address, ip_address
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field

from atlas_knowledge.infrastructure.configuration import provider_secret, read_configuration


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
        or "?" in configured
        or "#" in configured
        or "\\" in configured
        or "%" in configured
        or any(segment in {".", ".."} for segment in url.path.split("/"))
        or "//" in url.path
        or not configured.isascii()
        or any(ord(char) <= 32 or ord(char) == 127 for char in configured)
    ):
        raise ValueError("Invalid model endpoint.")
    host = url.hostname
    try:
        address = ip_address(host)
    except ValueError:
        address = None
        if not re.fullmatch(r"[a-z0-9]([a-z0-9.-]*[a-z0-9])?", host):
            raise ValueError("Invalid model hostname.") from None
    if address is not None and (
        address.is_link_local or address.is_multicast or address.is_unspecified
    ):
        raise ValueError("Invalid model destination.")
    if url.scheme == "http" and host != "localhost":
        if address is None or not address.is_loopback:
            raise ValueError("Non-loopback model endpoints require HTTPS.")
    authority = f"[{host}]" if ":" in host else host
    if url.port is not None and url.port != (443 if url.scheme == "https" else 80):
        authority += f":{url.port}"
    return f"{url.scheme}://{authority}{url.path.rstrip('/')}"


class _Destination(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    base_url: str = Field(max_length=2048)
    api_key_env: str | None = Field(default=None, pattern=r"^[a-zA-Z_][a-zA-Z_0-9]*$")


class _Destinations(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    endpoints: list[_Destination]


def permitted_endpoints() -> set[tuple[str, str | None]] | None:
    path = os.getenv("ATLAS_PROVIDER_ENDPOINTS_FILE")
    if path is None:
        if os.getenv("ATLAS_ENVIRONMENT") == "production":
            return set()
        return None  # Standalone legacy deployments use the operator's profile file itself.
    config = _Destinations.model_validate_json(read_configuration(path))
    return {(endpoint(item.base_url), item.api_key_env) for item in config.endpoints}


def permitted_endpoint(base: str, key: str | None) -> str:
    canonical = endpoint(base)
    policy = permitted_endpoints()
    if policy is not None and (canonical, key) not in policy:
        raise ValueError("Model endpoint and credential are outside the operator's policy.")
    return canonical


def _check_peer(hostname: str, scheme: str, peer: str) -> None:
    address = ip_address(peer)
    # Convert mapped v4 peers before applying link-local/loopback checks.
    if isinstance(address, IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    if address.is_link_local or address.is_multicast or address.is_unspecified:
        raise ValueError("Invalid model peer.")
    if scheme == "http" and not address.is_loopback:
        raise ValueError("Plain HTTP requires a loopback peer.")
    if address.is_loopback and hostname != "localhost":
        # A regular DNS hostname must never be redirected to a process on this machine.
        if not ip_address(hostname).is_loopback:
            raise ValueError("Loopback requires an explicitly local endpoint.")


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
    check_profile: Callable[[], None] | None = None,
) -> dict[str, object]:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise WireTimeout("Model provider request exceeded its deadline.")
    try:
        url = urlsplit(permitted_endpoint(base_url, api_key_env))
    except (OSError, ValueError):
        raise WireFailure("Model endpoint policy rejected the configured destination.") from None
    connect = http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection
    conn = connect(url.hostname or "", port=url.port, timeout=remaining)
    headers = {"Accept": "application/json", "Content-Type": "application/json"}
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
        # A grant names a capability-specific alias. Its global destination may still be
        # permitted for another alias after an operator withdraws or remaps this one.
        if check_profile is not None:
            check_profile()
        try:
            permitted_endpoint(base_url, api_key_env)
            _check_peer(url.hostname or "", url.scheme, transport.getpeername()[0])
            if api_key_env:
                headers["Authorization"] = "Bearer " + provider_secret(api_key_env)
        except (OSError, ValueError):
            raise WireFailure("Model endpoint or credential is unavailable or forbidden.") from None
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
