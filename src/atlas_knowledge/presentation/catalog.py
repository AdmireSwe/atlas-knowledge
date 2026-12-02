"""Versioned read models for the workspace document browser and evaluation register."""

from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Response
from pydantic import BaseModel

from atlas_knowledge.domain.retrieval import AuthorizedScope, CollectionGrant
from atlas_knowledge.infrastructure.storage.catalog import (
    DocumentEntry,
    RunEntry,
    list_documents,
    list_revisions,
    list_runs,
)
from atlas_knowledge.presentation.access import (
    ID_PATTERN,
    Authorization,
    PathId,
    authorize_collections,
    collection_grant,
    resolve_credential,
    workspace_collections,
)
from atlas_knowledge.presentation.search import database_url

router = APIRouter(prefix="/api/v1/workspaces/{workspace_id}", tags=["workspace catalog"])
Limit = Annotated[int, Query(ge=1, le=100)]
KeyCursor = Annotated[str | None, Query(max_length=200, pattern=ID_PATTERN)]
RevisionCursor = Annotated[int | None, Query(ge=1, le=2**63 - 1)]
RunCursor = Annotated[str | None, Query(max_length=100)]


class DocumentsPage(BaseModel):
    documents: list[DocumentEntry]
    next_cursor: str | None


class RevisionsPage(BaseModel):
    revisions: list[DocumentEntry]
    next_cursor: str | None


class RunsPage(BaseModel):
    runs: list[RunEntry]
    next_cursor: str | None


def _collection(workspace: str, collection: str, auth: Authorization) -> CollectionGrant:
    return authorize_collections(workspace, [collection], auth).grants[0]


def _workspace(workspace: str, auth: Authorization) -> AuthorizedScope:
    credential = resolve_credential(auth)
    grants = []
    for collection in sorted(workspace_collections(credential, workspace)):
        grant = collection_grant(credential, workspace, collection)
        if grant is not None:
            grants.append(grant)
    if not grants:
        raise HTTPException(403, "The credential does not grant access to this workspace.")
    return AuthorizedScope(workspace, tuple(grants))


def _unchanged(ok: bool, response: Response) -> None:
    if not ok:
        raise HTTPException(
            403, "Source access changed during the request.", headers={"Cache-Control": "no-store"}
        )
    response.headers["Cache-Control"] = "no-store"


@router.get("/collections/{collection_id}/documents")
def documents(
    workspace_id: PathId,
    collection_id: PathId,
    authorization: Authorization,
    response: Response,
    limit: Limit = 50,
    cursor: KeyCursor = None,
) -> DocumentsPage:
    grant = _collection(workspace_id, collection_id, authorization)
    rows = list_documents(database_url(), workspace_id, grant, cursor, limit + 1)
    _unchanged(grant == _collection(workspace_id, collection_id, authorization), response)
    return DocumentsPage(
        documents=rows[:limit],
        next_cursor=rows[limit - 1].source_key if len(rows) > limit else None,
    )


@router.get("/collections/{collection_id}/documents/{source_key}/revisions")
def revisions(
    workspace_id: PathId,
    collection_id: PathId,
    source_key: PathId,
    authorization: Authorization,
    response: Response,
    limit: Limit = 50,
    cursor: RevisionCursor = None,
) -> RevisionsPage:
    grant = _collection(workspace_id, collection_id, authorization)
    if not grant.permits(source_key):
        raise HTTPException(403, "The credential does not grant access to this document.")
    rows = list_revisions(database_url(), workspace_id, grant, source_key, cursor, limit + 1)
    _unchanged(
        _collection(workspace_id, collection_id, authorization).permits(source_key), response
    )
    return RevisionsPage(
        revisions=rows[:limit],
        next_cursor=str(rows[limit - 1].revision) if len(rows) > limit else None,
    )


def _run_position(cursor: str | None) -> tuple[datetime, UUID] | None:
    if cursor is None:
        return None
    try:
        date, key = cursor.split("|")
        stamp = datetime.fromisoformat(date)
        if stamp.tzinfo is None:
            raise ValueError
        return stamp, UUID(key)
    except ValueError:
        raise HTTPException(422, "Invalid evaluation cursor.") from None


@router.get("/evaluations")
def evaluations(
    workspace_id: PathId,
    authorization: Authorization,
    response: Response,
    limit: Limit = 50,
    cursor: RunCursor = None,
) -> RunsPage:
    scope = _workspace(workspace_id, authorization)
    rows = list_runs(database_url(), scope, _run_position(cursor), limit + 1)
    _unchanged(scope == _workspace(workspace_id, authorization), response)
    following = None
    if len(rows) > limit:
        last = rows[limit - 1]
        following = f"{last.recorded_at.isoformat()}|{last.run_id}"
    return RunsPage(runs=rows[:limit], next_cursor=following)
