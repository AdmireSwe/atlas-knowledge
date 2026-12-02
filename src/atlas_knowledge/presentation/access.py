"""Resolve bearer credentials to current workspace, collection and document grants."""

import hashlib
import hmac
import json
import os
from collections import defaultdict
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Annotated, Literal, Self

from fastapi import Depends, HTTPException
from fastapi import Path as PathParam
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError, model_validator

from atlas_knowledge.domain.retrieval import AuthorizedScope, CollectionGrant
from atlas_knowledge.infrastructure.configuration import read_configuration

MAX_ACCESS_FILE_BYTES = 4 * 1024 * 1024

ID_PATTERN = r"^[a-zA-Z0-9_~-][a-zA-Z0-9._~-]{0,199}$"
Identifier = Annotated[str, Field(pattern=ID_PATTERN)]
PathId = Annotated[str, PathParam(pattern=ID_PATTERN)]
TokenDigest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


type Role = Literal["reader", "writer", "admin"]
type Capability = Literal["embedding", "reranking", "generation"]
type ModelSelection = tuple[tuple[Capability, str], ...]


class ProviderGrants(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    embedding: list[Identifier] = Field(default_factory=list)
    reranking: list[Identifier] = Field(default_factory=list)
    generation: list[Identifier] = Field(default_factory=list)

    def permits(self, models: ModelSelection) -> bool:
        allowed = {
            "embedding": self.embedding,
            "reranking": self.reranking,
            "generation": self.generation,
        }
        return all(alias in allowed[capability] for capability, alias in models)


class Grant(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    workspace_id: Identifier
    collection_id: Identifier
    sources: list[Identifier] | None = None
    providers: ProviderGrants | None = None

    def permits_models(self, models: ModelSelection, legacy: bool) -> bool:
        if self.providers is None:
            return not models or legacy
        return self.providers.permits(models)


class Credential(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    sha256: TokenDigest
    principal: Identifier
    role: Role = "writer"
    expires_at: AwareDatetime | None = None
    grants: list[Grant]


class AccessFile(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    credentials: list[Credential]

    @model_validator(mode="after")
    def unique_digests(self) -> Self:
        if len({item.sha256 for item in self.credentials}) != len(self.credentials):
            raise ValueError("Duplicate credential digest.")
        return self


bearer = HTTPBearer(auto_error=False)


Authorization = Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]


def load_access_file() -> AccessFile:
    filename = os.getenv("ATLAS_ACCESS_FILE")
    if not filename:
        raise HTTPException(503, "Document access is not configured.")
    try:
        access = AccessFile.model_validate_json(read_configuration(filename, MAX_ACCESS_FILE_BYTES))
        if os.getenv("ATLAS_ENVIRONMENT") == "production" and any(
            "role" not in item.model_fields_set for item in access.credentials
        ):
            raise ValueError("Production credentials require explicit roles.")
        return access
    except (OSError, ValidationError, ValueError):
        raise HTTPException(503, "Document access configuration is unavailable.") from None


def resolve_credential(authorization: HTTPAuthorizationCredentials | None) -> Credential:
    denied = HTTPException(
        401, "A valid bearer credential is required.", headers={"WWW-Authenticate": "Bearer"}
    )
    if authorization is None or len(authorization.credentials) > 1024:
        raise denied
    digest = hashlib.sha256(authorization.credentials.encode()).hexdigest()
    credential = next(
        (item for item in load_access_file().credentials if item.sha256 == digest), None
    )
    if credential is None or (
        credential.expires_at is not None and credential.expires_at <= datetime.now(UTC)
    ):
        raise denied
    return credential


def require_writer(credential: Credential) -> None:
    if credential.role == "reader":
        raise HTTPException(403, "The credential does not permit writes.")


def authorize_admin(authorization: Authorization) -> str:
    credential = resolve_credential(authorization)
    if credential.role != "admin":
        raise HTTPException(403, "Administrator access is required.")
    return credential.principal


def _merge_collection(collection_id: str, grants: Iterable[Grant]) -> CollectionGrant | None:
    sources: set[str] = set()
    for grant in grants:
        if grant.sources is None:
            return CollectionGrant(collection_id, None)
        sources.update(grant.sources)
    if sources:
        return CollectionGrant(collection_id, tuple(sorted(sources)))
    return None


def collection_grant(
    credential: Credential, workspace_id: str, collection_id: str, models: ModelSelection = ()
) -> CollectionGrant | None:
    legacy = "role" not in credential.model_fields_set
    return _merge_collection(
        collection_id,
        (
            grant
            for grant in credential.grants
            if grant.workspace_id == workspace_id
            and grant.collection_id == collection_id
            and grant.permits_models(models, legacy)
        ),
    )


def workspace_collections(credential: Credential, workspace_id: str) -> set[str]:
    return {
        grant.collection_id
        for grant in credential.grants
        if grant.workspace_id == workspace_id and (grant.sources is None or grant.sources)
    }


def session_scopes(
    credential: Credential, bearer_token: str
) -> tuple[list[tuple[str, str]], dict[str, str]]:
    """Bind the workspace revision to the bearer, principal, role and source/model combinations."""
    grouped: defaultdict[tuple[str, str, str], list[Grant]] = defaultdict(list)
    for grant in credential.grants:
        if grant.sources == []:
            continue
        # A legacy development grant with no explicit providers permits any configured alias.
        providers = grant.providers
        if providers is None and "role" in credential.model_fields_set:
            providers = ProviderGrants()
        permissions = (
            [
                sorted(set(providers.embedding)),
                sorted(set(providers.reranking)),
                sorted(set(providers.generation)),
            ]
            if providers is not None
            else None
        )
        grouped[grant.workspace_id, grant.collection_id, json.dumps(permissions)].append(grant)

    visible: defaultdict[str, list[tuple[str, str, tuple[str, ...] | None]]] = defaultdict(list)
    scopes = set()
    for (workspace, collection, permission_key), grants in sorted(grouped.items()):
        merged = _merge_collection(collection, grants)
        assert merged is not None
        visible[workspace].append((collection, permission_key, merged.sources))
        scopes.add((workspace, collection))
    key = hmac.digest(bearer_token.encode(), b"ATLAS/session-scope/v2", "sha256")
    revisions = {}
    for workspace, grants_by_purpose in visible.items():
        policy = [workspace, credential.principal, credential.role, grants_by_purpose]
        encoded = json.dumps(policy, separators=(",", ":")).encode()
        revisions[workspace] = hmac.digest(key, encoded, "sha256").hex()
    return sorted(scopes), revisions


def authorize_collections(
    workspace_id: str,
    collections: list[str],
    authorization: HTTPAuthorizationCredentials | None,
    *,
    models: ModelSelection = (),
    write: bool = False,
) -> AuthorizedScope:
    credential = resolve_credential(authorization)
    if write:
        require_writer(credential)
    grants = []
    for collection_id in collections:
        grant = collection_grant(credential, workspace_id, collection_id, models)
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
    models: ModelSelection = (),
) -> str:
    credential = resolve_credential(authorization)
    if write:
        require_writer(credential)
    grant = collection_grant(credential, workspace_id, collection_id, models)
    if grant is None or not grant.permits(source_key):
        raise HTTPException(403, "The credential does not grant access to this document.")
    return credential.principal


def authorize_document(
    workspace_id: PathId, collection_id: PathId, source_key: PathId, authorization: Authorization
) -> str:
    return check_document(workspace_id, collection_id, source_key, authorization)
