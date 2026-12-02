"""HTTP entry point for the ATLAS Knowledge service."""

from collections.abc import Callable
from importlib.metadata import version
from typing import Literal

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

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
from atlas_knowledge.application.retrieval import EmbeddingUnavailable, IncompleteIndex
from atlas_knowledge.domain.chunking import ChunkLimitExceeded
from atlas_knowledge.presentation.documents import router as document_router
from atlas_knowledge.presentation.search import router as search_router

app = FastAPI(title="ATLAS Knowledge", version=version("atlas-knowledge"))


class HealthResponse(BaseModel):
    status: Literal["ok"]


@app.get("/api/v1/health")
async def health() -> HealthResponse:
    """Report API process liveness independently of storage and providers."""
    return HealthResponse(status="ok")


def document_error(status: int, code: str) -> Callable[[Request, Exception], JSONResponse]:
    def respond(request: Request, error: Exception) -> JSONResponse:
        return JSONResponse(
            {"detail": str(error), "code": code},
            status_code=status,
            headers={"Cache-Control": "no-store"},
        )

    return respond


for error_type, status, code in (
    (IncompleteIndex, 409, "incomplete_index"),
    (EmbeddingUnavailable, 503, "embedding_unavailable"),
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
    app.add_exception_handler(error_type, document_error(status, code))

app.include_router(document_router)
app.include_router(search_router)
