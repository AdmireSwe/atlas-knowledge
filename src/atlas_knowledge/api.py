"""HTTP entry point for the ATLAS Knowledge service."""

from collections.abc import Callable
from dataclasses import asdict
from importlib.metadata import version
from typing import Literal

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from atlas_knowledge.application.answering import (
    AccessChanged,
    InferenceError,
    InferenceTimeout,
    InvalidModelOutput,
    ProviderUnavailable,
)
from atlas_knowledge.application.indexing import (
    DocumentLimitExceeded,
    DocumentNotFound,
    MalformedDocument,
    NoExtractableText,
    ParserUnavailable,
    RevisionConflict,
    StorageUnavailable,
    UnsupportedMediaType,
)
from atlas_knowledge.application.retrieval import (
    EmbeddingTimeout,
    EmbeddingUnavailable,
    IncompleteIndex,
)
from atlas_knowledge.domain.chunking import ChunkLimitExceeded
from atlas_knowledge.operations import install_operations
from atlas_knowledge.presentation.answers import router as answer_router
from atlas_knowledge.presentation.benchmark import router as benchmark_router
from atlas_knowledge.presentation.catalog import router as catalog_router
from atlas_knowledge.presentation.documents import router as document_router
from atlas_knowledge.presentation.evaluations import router as evaluation_router
from atlas_knowledge.presentation.management import router as management_router
from atlas_knowledge.presentation.search import SpaceResponse
from atlas_knowledge.presentation.search import router as search_router
from atlas_knowledge.telemetry import install_telemetry

app = FastAPI(title="ATLAS Knowledge", version=version("atlas-knowledge"))


class HealthResponse(BaseModel):
    status: Literal["ok"]


@app.get("/api/v1/health")
async def health() -> HealthResponse:
    """Report API process liveness independently of storage and providers."""
    return HealthResponse(status="ok")


def api_error(
    status: int, code: str, message: str | None = None
) -> Callable[[Request, Exception], JSONResponse]:
    def respond(request: Request, error: Exception) -> JSONResponse:
        request.state.diagnostic_code = code
        body: dict[str, object] = {
            "detail": message if message is not None else str(error),
            "code": code,
        }
        if isinstance(error, InferenceError) and error.trace is not None:
            trace = asdict(error.trace)
            if error.trace.embedding_space is not None:
                trace["embedding_space"] = SpaceResponse.model_validate(
                    error.trace.embedding_space
                ).model_dump()
            body["trace"] = trace
        return JSONResponse(
            body,
            status_code=status,
            headers={"Cache-Control": "no-store"},
        )

    return respond


for error_type, status, code in (
    (IncompleteIndex, 409, "incomplete_index"),
    (DocumentNotFound, 404, "document_not_found"),
    (RevisionConflict, 409, "revision_conflict"),
    (DocumentLimitExceeded, 413, "document_limit_exceeded"),
    (ChunkLimitExceeded, 413, "chunk_limit_exceeded"),
    (UnsupportedMediaType, 415, "unsupported_media_type"),
    (MalformedDocument, 422, "malformed_document"),
    (NoExtractableText, 422, "no_extractable_text"),
    (StorageUnavailable, 503, "storage_unavailable"),
    (ParserUnavailable, 503, "parser_unavailable"),
):
    app.add_exception_handler(error_type, api_error(status, code))

# Provider diagnostics may contain private endpoints, response bodies or document content.
for inference_error, status, code, message in (
    (EmbeddingUnavailable, 503, "embedding_unavailable", "The embedding provider is unavailable."),
    (EmbeddingTimeout, 503, "embedding_timeout", "The embedding provider timed out."),
    (AccessChanged, 403, "access_changed", "Source access changed during the request."),
    (InferenceTimeout, 504, "inference_timeout", "Model inference timed out."),
    (InvalidModelOutput, 502, "invalid_model_output", "The model returned an invalid response."),
    (ProviderUnavailable, 503, "provider_unavailable", "The configured provider is unavailable."),
):
    app.add_exception_handler(inference_error, api_error(status, code, message))

app.include_router(document_router)
app.include_router(search_router)
app.include_router(answer_router)
app.include_router(evaluation_router)
app.include_router(benchmark_router)
app.include_router(catalog_router)
app.include_router(management_router)

install_operations(app)
install_telemetry(app)
