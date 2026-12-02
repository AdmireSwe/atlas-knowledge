"""Direct origin-bound HTTP transport with a deadline and no automatic retries."""

import http.client
import ipaddress
import json
import math
import re
import socket
import ssl
import threading
import time
from collections.abc import Sequence
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from queue import Empty, SimpleQueue
from urllib.parse import urlsplit

from pydantic import SecretStr, ValidationError

from .errors import (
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
from .models import WireModel

MAX_UPLOAD = 8 * 1024 * 1024
MAX_REPLY = 32 * 1024 * 1024
_UNKNOWN = "The service could not complete the request."
_RESOLVERS = threading.BoundedSemaphore(16)
_CODES = frozenset(
    {
        "revision_conflict",
        "incomplete_index",
        "document_not_found",
        "document_limit_exceeded",
        "chunk_limit_exceeded",
        "unsupported_media_type",
        "malformed_document",
        "no_extractable_text",
        "storage_unavailable",
        "parser_unavailable",
        "embedding_unavailable",
        "embedding_timeout",
        "access_changed",
        "inference_timeout",
        "invalid_model_output",
        "provider_unavailable",
        "internal_error",
        "request_limit",
        "in_flight_limit",
    }
)


def origin(base_url: str) -> tuple[str, str, int]:
    try:
        if not isinstance(base_url, str) or re.search(r"[\s\\\x00-\x1f\x7f?#]", base_url):
            raise ValueError
        url = urlsplit(base_url)
        host = url.hostname
        if (
            not host
            or url.username is not None
            or url.password is not None
            or url.path not in ("", "/")
        ):
            raise ValueError
        host = host.encode("idna").decode("ascii")
        if "%" in host:
            raise ValueError
        if url.scheme == "http" and host == "localhost":
            host = "127.0.0.1"
        if url.scheme != "https" and not (
            url.scheme == "http" and ipaddress.ip_address(host).is_loopback
        ):
            raise ValueError
        port = url.port if url.port is not None else (443 if url.scheme == "https" else 80)
        if port < 1:
            raise ValueError
        return url.scheme, host, port
    except (ValueError, UnicodeError):
        pass
    raise InvalidInputError(
        "Use an HTTPS service origin or loopback HTTP without user info, path, query or fragment."
    )


def _delay(value: str | None) -> float | None:
    if value is None or len(value) > 80:
        return None
    if re.fullmatch(r"[0-9]{1,10}", value):
        return float(value)
    try:
        stamp = parsedate_to_datetime(value)
        if stamp.tzinfo is not None:
            return max(0.0, (stamp - datetime.now(UTC)).total_seconds())
    except (ValueError, TypeError, OverflowError):
        pass
    return None


def _http_error(status: int, payload: bytes, retry_after: str | None) -> AtlasError:
    code: str | None = None
    try:
        value = json.loads(payload)
        if (
            isinstance(value, dict)
            and isinstance(value.get("code"), str)
            and value["code"] in _CODES
        ):
            code = value["code"]
    except (ValueError, RecursionError):
        pass
    by_status: dict[int, tuple[type[AtlasError], str]] = {
        401: (AuthenticationError, "Authentication failed."),
        403: (AuthorizationError, "Access denied."),
        404: (NotFoundError, "The requested record was not found."),
        408: (AtlasTimeoutError, "The request timed out."),
        409: (ConflictError, "The expected revision or index state does not match."),
        429: (RateLimitError, "Request capacity or rate limit reached."),
        502: (ProviderError, "The provider returned an invalid response."),
        504: (AtlasTimeoutError, "The service or provider timed out."),
    }
    error, message = by_status.get(status, (AtlasError, _UNKNOWN))
    if status in (400, 413, 415, 422):
        error, message = InvalidInputError, "The service rejected the input."
    elif status == 503 and code == "embedding_timeout":
        error, message = AtlasTimeoutError, "The embedding provider timed out."
    elif status == 503 and code in ("embedding_unavailable", "provider_unavailable"):
        error, message = ProviderError, "The configured provider is unavailable."
    elif 300 <= status < 400:
        error, message = ProtocolError, "The service returned a redirect."
    return error(message, status=status, code=code, retry_after=_delay(retry_after))


def _remaining(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError
    return remaining


type Addresses = Sequence[
    tuple[socket.AddressFamily, socket.SocketKind, int, str, tuple[object, ...] | str]
]


def _resolve(host: str, port: int, deadline: float) -> Addresses:
    # getaddrinfo has no portable timeout. Limit outstanding resolver work as well as caller wait.
    if not _RESOLVERS.acquire(timeout=_remaining(deadline)):
        raise TimeoutError
    result: SimpleQueue[Addresses | None] = SimpleQueue()

    def resolve() -> None:
        try:
            result.put(socket.getaddrinfo(host, port, type=socket.SOCK_STREAM))
        except OSError:
            result.put(None)
        finally:
            _RESOLVERS.release()

    threading.Thread(target=resolve, daemon=True).start()
    try:
        addresses = result.get(timeout=_remaining(deadline))
    except Empty:
        raise TimeoutError from None
    if not addresses:
        raise OSError
    return addresses


def _connect(host: str, port: int, deadline: float) -> socket.socket:
    for family, kind, proto, _, addr in _resolve(host, port, deadline):
        sock = socket.socket(family, kind, proto)
        try:
            sock.settimeout(_remaining(deadline))
            sock.connect(addr)
            return sock
        except OSError:
            sock.close()
    _remaining(deadline)
    raise OSError


class Transport:
    def __init__(self, base_url: str, token: str, timeout: float) -> None:
        self.scheme, self.host, self.port = origin(base_url)
        if not isinstance(token, str) or not re.fullmatch(r"[!-~]{1,1024}", token):
            raise InvalidInputError(
                "Supply a bearer containing printable ASCII without whitespace."
            )
        if (
            type(timeout) not in (int, float)
            or not math.isfinite(timeout)
            or not 0 < timeout <= 120
        ):
            raise InvalidInputError("Timeout must be greater than zero and at most 120 seconds.")
        self.token = SecretStr(token)
        self.timeout = timeout
        self.tls = ssl.create_default_context() if self.scheme == "https" else None

    def request[T: WireModel](
        self,
        method: str,
        path: str,
        model: type[T],
        *,
        body: bytes | None = None,
        media_type: str = "application/json",
    ) -> T:
        if body is not None and len(body) > MAX_UPLOAD:
            raise InvalidInputError("Request exceeds the 8 MiB upload limit.")
        deadline = time.monotonic() + self.timeout
        failure: AtlasError
        sock: socket.socket | None = None
        timer: threading.Timer | None = None
        cls = http.client.HTTPSConnection if self.tls else http.client.HTTPConnection
        conn = cls(self.host, self.port, timeout=self.timeout)
        try:
            sock = _connect(self.host, self.port, deadline)
            if self.tls:
                sock.settimeout(_remaining(deadline))
                sock = self.tls.wrap_socket(sock, server_hostname=self.host)
            conn.sock = sock

            # A socket timeout alone allows trickled headers/body to extend a call indefinitely.
            def expire(active: socket.socket) -> None:
                try:
                    active.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

            timer = threading.Timer(_remaining(deadline), expire, (sock,))
            timer.daemon = True
            timer.start()
            headers = {
                "Accept": "application/json",
                "Authorization": "Bearer " + self.token.get_secret_value(),
            }
            if body is not None:
                headers["Content-Type"] = media_type
            conn.request(method, path, body=body, headers=headers)
            with conn.getresponse() as response:
                if not 200 <= response.status < 300:
                    payload = response.read(64 * 1024) if response.status >= 400 else b""
                    raise _http_error(response.status, payload, response.getheader("Retry-After"))
                if (response.getheader("Content-Type") or "").split(";")[
                    0
                ].strip().lower() != "application/json":
                    raise ProtocolError("Expected an application/json response.")
                if response.getheader("Content-Encoding", "identity") != "identity":
                    raise ProtocolError("Unsupported response content encoding.")
                length = response.getheader("Content-Length")
                if length is not None and (
                    not re.fullmatch(r"[0-9]{1,12}", length) or int(length) > MAX_REPLY
                ):
                    raise ProtocolError("Invalid or oversized response length.")
                payload = response.read(MAX_REPLY + 1)
                _remaining(deadline)
                if len(payload) > MAX_REPLY:
                    raise ProtocolError("Response exceeds the 32 MiB limit.")
                if length is not None and int(length) != len(payload):
                    raise ProtocolError("The service returned an incomplete response.")
                return model.model_validate_json(payload)
        except TimeoutError:
            failure = AtlasTimeoutError("The client request timed out.")
        except (OSError, http.client.HTTPException):
            failure = (
                AtlasTimeoutError("The client request timed out.")
                if time.monotonic() >= deadline
                else TransportError("Unable to complete the service connection.")
            )
        except (ValidationError, ValueError, RecursionError):
            failure = ProtocolError("The service returned an invalid v1 response.")
        finally:
            if timer:
                timer.cancel()
            conn.close()
            if sock is not None:
                sock.close()
        raise failure
