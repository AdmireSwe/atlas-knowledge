"""Deployment preflight, schema readiness, and bounded admission for API processes."""

import os
import sys
from collections import OrderedDict
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from threading import Lock
from time import monotonic

import psycopg
from fastapi import FastAPI, HTTPException, Request
from psycopg.conninfo import conninfo_to_dict
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from atlas_knowledge.infrastructure.storage.connection import transaction
from atlas_knowledge.infrastructure.storage.migrate import migration_history


@dataclass(frozen=True)
class AdmissionSettings:
    per_minute: int
    concurrency: int

    @classmethod
    def from_env(cls) -> "AdmissionSettings":
        mode = os.getenv("ATLAS_ENVIRONMENT", "development")
        if mode not in {"development", "production"}:
            raise ValueError("Invalid ATLAS_ENVIRONMENT.")
        rpm = int(os.getenv("ATLAS_REQUESTS_PER_MINUTE", "240" if mode == "production" else "6000"))
        concurrent = int(os.getenv("ATLAS_MAX_IN_FLIGHT", "32"))
        if not (1 <= rpm <= 100000 and 1 <= concurrent <= 256):
            raise ValueError("Invalid request limits.")
        return cls(rpm, concurrent)


@dataclass
class Window:
    expires_at: float
    count: int


class Admission:
    """Fixed windows per socket peer, one process-wide window and a hard concurrency bound."""

    def __init__(self, settings: AdmissionSettings) -> None:
        self.settings = settings
        self.lock = Lock()
        self.peers: OrderedDict[str, Window] = OrderedDict()
        self.total = Window(0.0, 0)
        self.active = 0

    def enter(self, peer: str, now: float) -> bool:
        with self.lock:
            if now >= self.total.expires_at:
                self.total = Window(now + 60.0, 0)
            if self.total.count >= 4 * self.settings.per_minute:
                return False
            if self.active >= self.settings.concurrency:
                return False
            # Entries are ordered by window creation. An active peer cannot evict other peers.
            while self.peers and now >= next(iter(self.peers.values())).expires_at:
                self.peers.popitem(last=False)
            window = self.peers.get(peer)
            if window is None:
                if len(self.peers) >= 4096:
                    return False
                window = self.peers[peer] = Window(now + 60.0, 0)
            if window.count >= self.settings.per_minute:
                return False
            window.count += 1
            self.total.count += 1
            self.active += 1
            return True

    def leave(self) -> None:
        with self.lock:
            self.active -= 1


class AdmissionMiddleware:
    def __init__(self, app: ASGIApp, settings: AdmissionSettings) -> None:
        self.app = app
        self.admission = Admission(settings)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def secured(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                headers = [(k, v) for k, v in headers if k.lower() != b"cache-control"]
                headers.extend(
                    [(b"cache-control", b"no-store"), (b"x-content-type-options", b"nosniff")]
                )
                message = {**message, "headers": headers}
            await send(message)

        if scope["path"] == "/api/v1/health" and scope["method"] == "GET":
            await self.app(scope, receive, secured)
            return
        client = scope.get("client")
        if not self.admission.enter(client[0] if client else "unknown", monotonic()):
            scope.setdefault("state", {})["diagnostic_code"] = "request_limit"
            response = JSONResponse(
                {"code": "request_limit", "detail": "Request capacity exceeded."},
                status_code=429,
                headers={"Retry-After": "60", "X-Atlas-Pre-Inference-Rejection": "1"},
            )
            await response(scope, receive, secured)
            return
        try:
            await self.app(scope, receive, secured)
        finally:
            self.admission.leave()


class ConfigurationError(ValueError):
    """The message is a static component name safe for operational diagnostics."""


@contextmanager
def configuration_component(code: str) -> Iterator[None]:
    try:
        yield
    except (ValueError, OSError, RuntimeError, HTTPException, psycopg.Error):
        raise ConfigurationError(code) from None


def validate_configuration() -> str:
    """Validate local inputs without sending credentials or test requests to providers."""
    from atlas_knowledge.infrastructure.configuration import validate_profiles
    from atlas_knowledge.presentation.access import load_access_file
    from atlas_knowledge.telemetry import validate_rate_card_file

    with configuration_component("admission_configuration"):
        AdmissionSettings.from_env()
    with configuration_component("database_configuration"):
        dsn = os.environ.get("ATLAS_DATABASE_URL")
        if not dsn:
            raise ValueError
        conninfo_to_dict(dsn)
    with configuration_component("access_configuration"):
        load_access_file()
    with configuration_component("provider_configuration"):
        validate_profiles()
    with configuration_component("pricing_configuration"):
        validate_rate_card_file()
    return dsn


def ready(request: Request) -> JSONResponse:
    try:
        dsn = validate_configuration()
        with transaction(dsn, read_snapshot=True) as conn:
            installed = conn.execute(
                "SELECT version, fingerprint FROM atlas_schema_migration ORDER BY version"
            ).fetchall()
            if tuple(installed) != migration_history():
                raise ConfigurationError("incompatible_schema")
            conn.execute("SELECT vector_dims('[1]'::vector) FROM atlas_active_chunk LIMIT 0")
    except ConfigurationError as error:
        request.state.diagnostic_code = str(error)
    except psycopg.Error:
        request.state.diagnostic_code = "storage_unavailable"
    else:
        return JSONResponse({"status": "ready"})
    return JSONResponse({"status": "unavailable"}, status_code=503)


def install_operations(app: FastAPI) -> None:
    app.add_middleware(AdmissionMiddleware, settings=AdmissionSettings.from_env())
    app.add_api_route("/api/v1/ready", ready, methods=["GET"], tags=["operations"])


def main() -> int:
    try:
        validate_configuration()
    except ConfigurationError as error:
        print(f"ATLAS configuration validation failed ({error}).", file=sys.stderr)
        return 1
    print("ATLAS configuration is valid.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
