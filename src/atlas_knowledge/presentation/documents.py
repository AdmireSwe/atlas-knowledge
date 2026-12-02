"""Scoped document endpoints and wiring for the M1 ingestion use case."""

import asyncio
import os
from collections.abc import Callable
from email.message import Message
from functools import partial
from threading import BoundedSemaphore
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Path, Query, Request, Response
from fastapi.concurrency import run_in_threadpool

from atlas_knowledge.application.ingestion import ingest
from atlas_knowledge.domain.chunking import get_chunker, normalize_configuration
from atlas_knowledge.domain.documents import IngestSource, Scope
from atlas_knowledge.infrastructure.parsing import (
    MAX_INPUT_BYTES,
    SUPPORTED_MEDIA_TYPES,
    get_parser,
)
from atlas_knowledge.infrastructure.storage import PostgresIndexStore
from atlas_knowledge.presentation.access import Authorization, PathId, check_document
from atlas_knowledge.presentation.responses import (
    DocumentResponse,
    Publication,
    document,
    publication,
)

router = APIRouter(
    prefix="/api/v1/workspaces/{workspace_id}/collections/{collection_id}/documents",
    tags=["documents"],
    responses={
        401: {"description": "A valid bearer credential is required"},
        403: {"description": "Document outside the credential's grant"},
        503: {"description": "Document service unavailable"},
    },
)
ingestion_slots = BoundedSemaphore(4)


def store(*, before_commit: Callable[[], object] | None = None) -> PostgresIndexStore:
    dsn = os.getenv("ATLAS_DATABASE_URL")
    if not dsn:
        raise HTTPException(503, "Document storage is not configured.")
    return PostgresIndexStore(dsn, before_commit=before_commit)


async def read_upload(request: Request) -> bytes:
    declared_length = request.headers.get("content-length")
    if declared_length is not None:
        try:
            length = int(declared_length)
        except ValueError:
            raise HTTPException(400, "Invalid Content-Length.") from None
        if length < 0:
            raise HTTPException(400, "Invalid Content-Length.")
        if length > MAX_INPUT_BYTES:
            raise HTTPException(413, "Document exceeds the upload limit.")
    body = bytearray()
    try:
        async with asyncio.timeout(30):
            async for part in request.stream():
                if len(body) + len(part) > MAX_INPUT_BYTES:
                    raise HTTPException(413, "Document exceeds the upload limit.")
                body.extend(part)
    except TimeoutError:
        raise HTTPException(408, "Document upload timed out.") from None
    return bytes(body)


@router.put(
    "/{source_key}",
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                mime: {"schema": {"type": "string", "format": "binary"}}
                for mime in sorted(SUPPORTED_MEDIA_TYPES)
            },
        }
    },
    responses={
        409: {"description": "Expected revision differs from the active publication"},
        413: {"description": "Input, parser or chunking resource limit exceeded"},
        415: {"description": "Unsupported media type or content encoding"},
        422: {"description": "Invalid configuration, malformed document or no extractable text"},
        429: {"description": "All ingestion slots are in use"},
    },
)
async def put_document(
    workspace_id: PathId,
    collection_id: PathId,
    source_key: PathId,
    request: Request,
    response: Response,
    authorization: Authorization,
    expected_revision: Annotated[int, Query(ge=0, le=2**63 - 2)] = 0,
    strategy: Literal["fixed", "word"] = "fixed",
    size: Annotated[int, Query(ge=1, le=8192)] = 800,
    overlap: Annotated[int, Query(ge=0)] = 0,
) -> Publication:
    """Publish raw document bytes within the authenticated grant."""
    check = partial(
        check_document, workspace_id, collection_id, source_key, authorization, write=True
    )
    await run_in_threadpool(check)
    if request.headers.get("content-encoding", "identity").lower() != "identity":
        raise HTTPException(415, "Only identity content encoding is supported.")
    content_type = request.headers.get("content-type", "")
    media_type = content_type.partition(";")[0].strip().lower()
    parser = get_parser(media_type)
    if media_type.startswith("text/") or media_type == "application/json":
        message = Message()
        message["Content-Type"] = content_type
        charset = message.get_content_charset("utf-8")
        if charset not in {"utf-8", "utf8"}:
            raise HTTPException(415, "Text document uploads must use UTF-8.")
    chunker = get_chunker(strategy)
    try:
        configuration = normalize_configuration({"size": size, "overlap": overlap})
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    repository = store(before_commit=check)
    if not ingestion_slots.acquire(blocking=False):
        raise HTTPException(429, "Ingestion capacity is in use.", headers={"Retry-After": "1"})
    try:
        payload = await read_upload(request)
        source = IngestSource(workspace_id, collection_id, source_key, media_type, payload)
        await run_in_threadpool(check)
        snapshot = await run_in_threadpool(
            ingest,
            source,
            parser,
            chunker,
            configuration,
            repository,
            expected_revision,
            before_publish=check,
        )
    finally:
        ingestion_slots.release()
    await run_in_threadpool(check)
    response.headers["Cache-Control"] = "no-store"
    response.headers["Content-Location"] = f"{request.url.path}/revisions/{snapshot.revision}"
    return publication(snapshot)


@router.get("/{source_key}", responses={404: {"description": "No current document"}})
def get_document(
    workspace_id: PathId,
    collection_id: PathId,
    source_key: PathId,
    response: Response,
    authorization: Authorization,
) -> DocumentResponse:
    """Read the complete active publication."""
    check = partial(check_document, workspace_id, collection_id, source_key, authorization)
    check()
    snapshot = store().read(Scope(workspace_id, collection_id), source_key)
    check()
    response.headers["Cache-Control"] = "no-store"
    return document(snapshot)


@router.get(
    "/{source_key}/revisions/{revision}", responses={404: {"description": "Unknown revision"}}
)
def get_revision(
    workspace_id: PathId,
    collection_id: PathId,
    source_key: PathId,
    revision: Annotated[int, Path(ge=1, le=2**63 - 1)],
    authorization: Authorization,
    response: Response,
) -> DocumentResponse:
    """Resolve a historical publication and its original page and span provenance."""
    check = partial(check_document, workspace_id, collection_id, source_key, authorization)
    check()
    snapshot = store().read(Scope(workspace_id, collection_id), source_key, revision)
    check()
    response.headers["Cache-Control"] = "no-store"
    return document(snapshot)
