"""Allowlisted operational events and process-local metrics for the HTTP deployment."""

import hashlib
import json
import logging
import os
import resource
import sys
from collections import Counter
from dataclasses import asdict
from datetime import UTC, datetime
from decimal import DecimalException
from functools import cached_property
from threading import Lock
from time import perf_counter, process_time
from typing import Annotated, Any
from uuid import uuid4

from fastapi import Depends, FastAPI, HTTPException
from starlette.datastructures import MutableHeaders
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from atlas_knowledge.application.answering import (
    AccessChanged,
    InferenceTimeout,
    InvalidModelOutput,
    ProviderUnavailable,
)
from atlas_knowledge.application.indexing import StorageUnavailable
from atlas_knowledge.application.observation import Stage, StageName, stage_sink
from atlas_knowledge.application.retrieval import EmbeddingTimeout, EmbeddingUnavailable
from atlas_knowledge.evaluation.accounting import account_usage
from atlas_knowledge.infrastructure.configuration import read_configuration
from atlas_knowledge.presentation.access import authorize_admin

_STAGES: tuple[StageName, ...] = (
    "ingestion",
    "retrieval",
    "reranking",
    "generation",
    "query_embedding",
    "index_embedding",
)
_LOG = logging.getLogger("atlas.operations")
_LOG.setLevel(logging.INFO)
_LOG.propagate = False
if not _LOG.handlers:
    _LOG.addHandler(logging.StreamHandler())


def _classification(error: Exception | None) -> str:
    if error is None:
        return "ok"
    if isinstance(error, (InferenceTimeout, EmbeddingTimeout)):
        return "provider_timeout"
    if isinstance(error, InvalidModelOutput):
        return "invalid_model_output"
    if isinstance(error, (EmbeddingUnavailable, ProviderUnavailable)):
        return "provider_unavailable"
    if isinstance(error, StorageUnavailable):
        return "storage_unavailable"
    if (
        isinstance(error, AccessChanged)
        or isinstance(error, HTTPException)
        and error.status_code in (401, 403)
    ):
        return "access_denied"
    return "error"


def _rate_card() -> tuple[dict[str, Any] | None, str | None]:
    path = os.getenv("ATLAS_RATE_CARD_FILE")
    if not path:
        return None, None
    try:
        raw = read_configuration(path)
        card = json.loads(raw)
        if not isinstance(card, dict) or not isinstance(card.get("rates"), list):
            raise ValueError
        # Share the exact M4 model matching and pricing validation rules.
        account_usage({}, card)
        return card, hashlib.sha256(raw).hexdigest()
    except (OSError, KeyError, ValueError, TypeError, RecursionError, DecimalException):
        raise ValueError("Invalid operational rate card.") from None


def validate_rate_card_file() -> None:
    """Reject an unreadable or malformed optional rate card at config validation."""
    _rate_card()


class Metrics:
    def __init__(self) -> None:
        self.lock = Lock()
        self.active = 0
        self.responses: Counter[str] = Counter()
        self.stages: Counter[tuple[str, str]] = Counter()
        self.start = perf_counter()

    def snapshot(self) -> dict[str, object]:
        with self.lock:
            return {
                "pid": os.getpid(),
                "uptime_seconds": perf_counter() - self.start,
                "process_cpu_seconds": process_time(),
                "process_peak_rss_bytes": (
                    resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024
                    if sys.platform.startswith("linux")
                    else None
                ),
                "active_requests": self.active,
                "completed_requests": dict(self.responses),
                "stage_attempts": [
                    {"stage": name, "outcome": outcome, "count": count}
                    for (name, outcome), count in sorted(self.stages.items())
                ],
            }


_metrics = Metrics()


class RequestTrace:
    def __init__(self, scope: Scope) -> None:
        self.scope = scope
        # Clients can put secrets into arbitrary headers, including UUID-shaped credentials.
        self.correlation_id = str(uuid4())
        self.execution_id = str(uuid4())
        self.elapsed: dict[StageName, float | None] = dict.fromkeys(_STAGES)

    def emit(self, event: str, **fields: object) -> None:
        record = {
            "timestamp": datetime.now(UTC).isoformat(),
            "event": event,
            "correlation_id": self.correlation_id,
            "execution_id": self.execution_id,
            # Set by the router, including parameter placeholders. Never use raw_path or URL.
            "route": getattr(self.scope.get("route"), "path", None),
            **fields,
        }
        _LOG.info(json.dumps(record, separators=(",", ":"), allow_nan=False))

    @cached_property
    def pricing(self) -> tuple[dict[str, Any] | None, str | None, str]:
        try:
            card, digest = _rate_card()
            return card, digest, "configured" if card is not None else "unconfigured"
        except ValueError:
            return None, None, "invalid"

    def record(self, stage: Stage, elapsed_ms: float, error: Exception | None) -> None:
        self.elapsed[stage.name] = (self.elapsed[stage.name] or 0) + elapsed_ms
        outcome = _classification(error)
        with _metrics.lock:
            _metrics.stages[stage.name, outcome] += 1
        fields: dict[str, object] = {}
        if stage.model is not None:
            identity = {key: getattr(stage.model, key) for key in ("provider", "model", "revision")}
            canonical = json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()
            fields["model_sha256"] = hashlib.sha256(canonical).hexdigest()
            if stage.name in ("generation", "query_embedding", "index_embedding"):
                card, digest, state = self.pricing
                attempt = {
                    "model": identity,
                    "embedding_model": identity,
                    "embedding_tokens": stage.embedding_tokens,
                    "usage": asdict(stage.usage) if stage.usage is not None else None,
                }
                try:
                    accounting = account_usage(attempt, card)
                except (ValueError, DecimalException):
                    # Even a bad operator price must not interrupt a measured data operation.
                    state = "invalid"
                    accounting = account_usage(attempt)
                fields.update(
                    tokens=accounting["tokens"],
                    estimated_cost=accounting[
                        "generation_cost" if stage.name == "generation" else "embedding_cost"
                    ],
                    currency=accounting["currency"],
                    rate_card_sha256=digest,
                    rate_card_status=state,
                    rate_card_as_of=card["as_of"] if card else None,
                )
        self.emit("stage", stage=stage.name, duration_ms=elapsed_ms, outcome=outcome, **fields)


class RequestTelemetry:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        trace = RequestTrace(scope)
        token = stage_sink.set(trace.record)
        started = perf_counter()
        status: int | None = None
        diagnostic = None
        with _metrics.lock:
            _metrics.active += 1

        async def send_with_ids(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                headers = MutableHeaders(scope=message)
                headers["X-Correlation-ID"] = trace.correlation_id
                headers["X-Execution-ID"] = trace.execution_id
            await send(message)

        try:
            await self.app(scope, receive, send_with_ids)
        except Exception:
            diagnostic = "internal_error"
            if status is not None:
                # Preserve ASGI response-start semantics without logging the original exception.
                raise RuntimeError("Response stream interrupted.") from None
            response = JSONResponse(
                {"code": diagnostic, "detail": "Internal service error."},
                status_code=500,
                headers={"Cache-Control": "no-store"},
            )
            await response(scope, receive, send_with_ids)
        finally:
            stage_sink.reset(token)
            with _metrics.lock:
                _metrics.active -= 1
                _metrics.responses[str(status) if status is not None else "interrupted"] += 1
            trace.emit(
                "request",
                status=status,
                duration_ms=(perf_counter() - started) * 1000,
                stage_latency_ms=trace.elapsed,
                error_code=diagnostic or scope.get("state", {}).get("diagnostic_code"),
            )


def install_telemetry(app: FastAPI) -> None:
    # Standard Uvicorn access records include the request target with its query string.
    logging.getLogger("uvicorn.access").disabled = True
    app.add_middleware(RequestTelemetry)

    @app.get("/api/v1/admin/metrics")
    def operational_metrics(
        principal: Annotated[str, Depends(authorize_admin)],
    ) -> dict[str, object]:
        return _metrics.snapshot()
