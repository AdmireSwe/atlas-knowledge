"""Resolve bearer credentials to current workspace, collection and document grants."""

import hashlib
import hmac
import json
import os
from collections import defaultdict
from collections.abc import Iterable
from typing import Annotated, Literal

from fastapi import Depends, HTTPException
from fastapi import Path as PathParam
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from atlas_knowledge.domain.retrieval import AuthorizedScope, CollectionGrant
from atlas_knowledge.infrastructure.configuration import read_configuration

MAX_ACCESS_FILE_BYTES = 4 * 1024 * 1024

ID_PATTERN = r"^[a-zA-Z0-9_~-][a-zA-Z0-9._~-]{0,199}$"
Identifier = Annotated[str, Field(pattern=ID_PATTERN)]
PathId = Annotated[str, PathParam(pattern=ID_PATTERN)]
TokenDigest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
type Role = Literal["reader", "writer", "admin"]


class Grant(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    workspace_id: Identifier
    collection_id: Identifier
    sources: list[Identifier] | None = None


class Credential(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    sha256: TokenDigest
    principal: Identifier
    role: Role = "writer"
    grants: list[Grant]


def workspace_collections(credential: Credential, workspace_id: str) -> set[str]:
    return {
        grant.collection_id
        for grant in credential.grants
        if grant.workspace_id == workspace_id and (grant.sources is None or grant.sources)
    }


class AccessFile(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    credentials: list[Credential]


bearer = HTTPBearer(auto_error=False)


Authorization = Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]


def resolve_credential(authorization: HTTPAuthorizationCredentials | None) -> Credential:
    denied = HTTPException(
        401, "A valid bearer credential is required.", headers={"WWW-Authenticate": "Bearer"}
    )
    if authorization is None or len(authorization.credentials) > 1024:
        raise denied
    filename = os.getenv("ATLAS_ACCESS_FILE")
    if not filename:
        raise HTTPException(503, "Document access is not configured.")
    try:
        access = AccessFile.model_validate_json(read_configuration(filename, MAX_ACCESS_FILE_BYTES))
        credentials = {item.sha256: item for item in access.credentials}
        if len(credentials) != len(access.credentials):
            raise ValueError("Duplicate credential digest")
    except (OSError, ValidationError, ValueError):
        raise HTTPException(503, "Document access configuration is unavailable.") from None
    digest = hashlib.sha256(authorization.credentials.encode()).hexdigest()
    credential = credentials.get(digest)
    if credential is None:
        raise denied
    return credential


def _merge_collection(collection_id: str, grants: Iterable[Grant]) -> CollectionGrant | None:
    sources: set[str] = set()
    for grant in grants:
        if grant.sources is None:
            return CollectionGrant(collection_id, None)
        sources.update(grant.sources)
    if sources:
        return CollectionGrant(collection_id, tuple(sorted(sources)))
    return None


def require_writer(credential: Credential) -> None:
    if credential.role == "reader":
        raise HTTPException(403, "The credential does not permit writes.")


def collection_grant(
    credential: Credential, workspace_id: str, collection_id: str
) -> CollectionGrant | None:
    return _merge_collection(
        collection_id,
        (
            g
            for g in credential.grants
            if g.workspace_id == workspace_id and g.collection_id == collection_id
        ),
    )


def session_scopes(
    credential: Credential, bearer_token: str
) -> tuple[list[tuple[str, str]], dict[str, str]]:
    """Issue a per-credential change indicator for each workspace's effective visibility."""
    grouped: defaultdict[tuple[str, str], list[Grant]] = defaultdict(list)
    for grant in credential.grants:
        grouped[grant.workspace_id, grant.collection_id].append(grant)
    visible: defaultdict[str, dict[str, tuple[str, ...] | None]] = defaultdict(dict)
    scopes = []
    for (workspace, collection), group in grouped.items():
        merged = _merge_collection(collection, group)
        if merged:
            visible[workspace][collection] = merged.sources
            scopes.append((workspace, collection))
    key = hmac.digest(bearer_token.encode(), b"ATLAS/session-scope/v1", "sha256")
    revisions = {}
    for workspace, collections in visible.items():
        policy = [workspace, credential.role, collections]
        encoded = json.dumps(policy, sort_keys=True, separators=(",", ":")).encode()
        revisions[workspace] = hmac.digest(key, encoded, "sha256").hex()
    return scopes, revisions


def authorize_collections(
    workspace_id: str, collections: list[str], authorization: HTTPAuthorizationCredentials | None
) -> AuthorizedScope:
    credential = resolve_credential(authorization)
    grants = []
    for collection_id in collections:
        grant = collection_grant(credential, workspace_id, collection_id)
        if grant is None:
            raise HTTPException(403, "The credential does not grant the requested collections.")
        grants.append(grant)
    return AuthorizedScope(workspace_id, tuple(grants))


def check_document(
    workspace_id: str,
    collection_id: str,
    source_key: str,
    authorization: HTTPAuthorizationCredentials | None,
    *,
    write: bool = False,
) -> str:
    credential = resolve_credential(authorization)
    if write:
        require_writer(credential)
    grant = collection_grant(credential, workspace_id, collection_id)
    if grant is None or not grant.permits(source_key):
        raise HTTPException(403, "The credential does not grant access to this document.")
    return credential.principal


def authorize_document(
    workspace_id: PathId, collection_id: PathId, source_key: PathId, authorization: Authorization
) -> str:
    return check_document(workspace_id, collection_id, source_key, authorization)
