"""Authorized read access to immutable evaluation evidence."""

from uuid import UUID

from fastapi import APIRouter, Response

from atlas_knowledge.evaluation.persistence import read_run_bytes
from atlas_knowledge.presentation.access import Authorization, PathId, resolve_credential
from atlas_knowledge.presentation.search import database_url

router = APIRouter()


@router.get(
    "/api/v1/workspaces/{workspace_id}/evaluations/{run_id}",
    response_class=Response,
    responses={200: {"content": {"application/json": {"schema": {"type": "object"}}}}},
)
def evaluation_result(workspace_id: PathId, run_id: UUID, authorization: Authorization) -> Response:
    """Require current access to every corpus source in every evaluated collection."""
    resolve_credential(authorization)
    token = authorization.credentials if authorization else ""
    payload = read_run_bytes(database_url(), workspace_id, run_id, token)
    return Response(payload, media_type="application/json", headers={"Cache-Control": "no-store"})
