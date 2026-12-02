"""Resolve a bearer credential to a server-defined document grant."""

import hashlib
import os
from pathlib import Path
from typing import Annotated

from fastapi import Depends, HTTPException
from fastapi import Path as PathParam
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field, ValidationError

ID_PATTERN = r"^[a-zA-Z0-9_~-][a-zA-Z0-9._~-]{0,199}$"
Identifier = Annotated[str, Field(pattern=ID_PATTERN)]
PathId = Annotated[str, PathParam(pattern=ID_PATTERN)]
TokenDigest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


class Grant(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    workspace_id: Identifier
    collection_id: Identifier
    sources: list[Identifier] | None = None


class Credential(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    sha256: TokenDigest
    principal: Identifier
    grants: list[Grant]


class AccessFile(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    credentials: list[Credential]


bearer = HTTPBearer(auto_error=False)


def authorize_document(
    workspace_id: PathId,
    collection_id: PathId,
    source_key: PathId,
    authorization: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> str:
    denied = HTTPException(
        401, "A valid bearer credential is required.", headers={"WWW-Authenticate": "Bearer"}
    )
    if authorization is None or len(authorization.credentials) > 1024:
        raise denied
    filename = os.getenv("ATLAS_ACCESS_FILE")
    if not filename:
        raise HTTPException(503, "Document access is not configured.")
    try:
        access = AccessFile.model_validate_json(Path(filename).read_bytes())
        credentials = {item.sha256: item for item in access.credentials}
        if len(credentials) != len(access.credentials):
            raise ValueError("Duplicate credential digest")
    except (OSError, ValidationError, ValueError):
        raise HTTPException(503, "Document access configuration is unavailable.") from None
    digest = hashlib.sha256(authorization.credentials.encode()).hexdigest()
    credential = credentials.get(digest)
    if credential is None:
        raise denied
    for grant in credential.grants:
        if grant.workspace_id == workspace_id and grant.collection_id == collection_id:
            if grant.sources is None or source_key in grant.sources:
                return credential.principal
    raise HTTPException(403, "The credential does not grant access to this document.")
