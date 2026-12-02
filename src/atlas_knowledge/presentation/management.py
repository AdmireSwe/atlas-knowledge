"""Authenticated discovery and management of workspace labels and saved UI defaults."""

import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated, Literal, Self

from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from atlas_knowledge.domain.retrieval import Strategy
from atlas_knowledge.infrastructure import embeddings, generation, reranking
from atlas_knowledge.infrastructure.storage import management as store
from atlas_knowledge.presentation.access import (
    ID_PATTERN,
    Authorization,
    Capability,
    Credential,
    Grant,
    Identifier,
    ModelSelection,
    PathId,
    Role,
    resolve_credential,
    session_scopes,
)
from atlas_knowledge.presentation.search import RetrievalRoute, database_url


class Named(BaseModel):
    id: str
    name: str


class Workspace(Named):
    can_admin: bool
    can_write: bool
    scope_revision: str
    collections: list[Named]


class Session(BaseModel):
    principal: str
    role: Role
    workspaces: list[Workspace]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Label(Input):
    name: str = Field(min_length=1, max_length=120)

    @field_validator("name")
    @classmethod
    def display_name(cls, value: str) -> str:
        value = value.strip()
        if not value or any(unicodedata.category(c) in {"Cc", "Cs"} for c in value):
            raise ValueError("Choose a nonempty display name without control characters.")
        return value


class Defaults(Input):
    strategy: Strategy
    limit: int = Field(ge=1, le=100)
    embedding_profile: Identifier | None
    reranker_profile: Identifier | None
    generation_profile: Identifier | None
    chunk_strategy: Literal["fixed", "word"]
    chunk_size: int = Field(ge=1, le=8192)
    chunk_overlap: int = Field(ge=0)

    @model_validator(mode="after")
    def check_defaults(self) -> Self:
        if self.chunk_overlap >= self.chunk_size:
            raise ValueError("Chunk overlap must be smaller than chunk size.")
        if self.strategy != "lexical" and self.embedding_profile is None:
            raise ValueError("Choose an embedding profile for semantic or hybrid retrieval.")
        return self


class Profiles(BaseModel):
    embeddings: list[str]
    rerankers: list[str]
    generators: list[str]


class Settings(BaseModel):
    revision: int
    defaults: Defaults
    profiles: Profiles


class Update(Input):
    expected_revision: Annotated[int, Field(ge=0, le=2**63 - 2)]
    defaults: Defaults


_INITIAL = Defaults(
    strategy="lexical",
    limit=10,
    embedding_profile=None,
    reranker_profile=None,
    generation_profile=None,
    chunk_strategy="fixed",
    chunk_size=800,
    chunk_overlap=0,
)


@dataclass(frozen=True)
class _ModelScope:
    grants: tuple[Grant, ...]
    legacy: bool

    def permits(self, models: ModelSelection) -> bool:
        # A combined operation must be permitted by one nonempty grant.
        return any(grant.permits_models(models, self.legacy) for grant in self.grants)


def _require_scope(
    credential: Credential,
    workspace: str,
    *,
    collection: str | None = None,
    admin: bool = False,
) -> _ModelScope:
    grants = tuple(
        grant
        for grant in credential.grants
        if grant.workspace_id == workspace
        and (collection is None or grant.collection_id == collection)
        and grant.sources != []
    )
    if not grants:
        raise HTTPException(403, "The credential does not grant this scope.")
    if admin and credential.role != "admin":
        raise HTTPException(403, "Workspace administration is required.")
    return _ModelScope(grants, "role" not in credential.model_fields_set)


def _catalog(scope: _ModelScope) -> Profiles:
    def aliases(purpose: Capability, configured: Callable[[], list[str]]) -> list[str]:
        return sorted(
            alias
            for alias in configured()
            if re.fullmatch(ID_PATTERN, alias) and scope.permits(((purpose, alias),))
        )

    try:
        return Profiles(
            embeddings=aliases("embedding", embeddings.configured_aliases),
            rerankers=aliases("reranking", reranking.configured_aliases),
            generators=aliases("generation", generation.configured_aliases),
        )
    except (OSError, ValueError):
        raise HTTPException(503, "Configured model profiles could not be read.") from None


def _project_defaults(settings: Defaults, profiles: Profiles, scope: _ModelScope) -> Defaults:
    # Keep permitted stages in execution order, starting with retrieval.
    selected: ModelSelection = ()

    def include(purpose: Capability, alias: str | None, allowed: list[str]) -> str | None:
        nonlocal selected
        if alias is None or alias not in allowed:
            return None
        combined = (*selected, (purpose, alias))
        if not scope.permits(combined):
            return None
        selected = combined
        return alias

    embedding = include("embedding", settings.embedding_profile, profiles.embeddings)
    reranker = include("reranking", settings.reranker_profile, profiles.rerankers)
    generator = include("generation", settings.generation_profile, profiles.generators)
    return settings.model_copy(
        update={
            "strategy": settings.strategy if embedding else "lexical",
            "embedding_profile": embedding,
            "reranker_profile": reranker,
            "generation_profile": generator,
        }
    )


router = APIRouter(prefix="/api/v1", tags=["workspace management"], route_class=RetrievalRoute)


@router.get("/session")
def session(authorization: Authorization, response: Response) -> Session:
    credential = resolve_credential(authorization)
    assert authorization is not None
    permitted, revisions = session_scopes(credential, authorization.credentials)
    workspaces: dict[str, Workspace] = {}
    if permitted:
        for workspace, name, collection, label in store.names(database_url(), permitted):
            if workspace not in workspaces:
                workspaces[workspace] = Workspace(
                    id=workspace,
                    name=name,
                    can_admin=credential.role == "admin",
                    can_write=credential.role != "reader",
                    scope_revision=revisions[workspace],
                    collections=[],
                )
            workspaces[workspace].collections.append(Named(id=collection, name=label))
    live = resolve_credential(authorization)
    if (
        live.principal != credential.principal
        or live.role != credential.role
        or (session_scopes(live, authorization.credentials)[1] != revisions)
    ):
        raise HTTPException(403, "Access changed during the request.")
    response.headers["Cache-Control"] = "no-store"
    return Session(
        principal=credential.principal, role=credential.role, workspaces=list(workspaces.values())
    )


def _label(
    workspace: str,
    collection: str | None,
    body: Label,
    authorization: Authorization,
    response: Response,
) -> Named:
    credential = resolve_credential(authorization)
    _require_scope(credential, workspace, collection=collection, admin=True)

    def check() -> None:
        live = resolve_credential(authorization)
        if live.principal != credential.principal:
            raise HTTPException(403, "Access changed during the request.")
        _require_scope(live, workspace, collection=collection, admin=True)

    store.label(database_url(), workspace, collection, body.name, check)
    check()
    response.headers["Cache-Control"] = "no-store"
    return Named(id=collection if collection is not None else workspace, name=body.name)


@router.put("/workspaces/{workspace_id}")
def label_workspace(
    workspace_id: PathId, body: Label, authorization: Authorization, response: Response
) -> Named:
    return _label(workspace_id, None, body, authorization, response)


@router.put("/workspaces/{workspace_id}/collections/{collection_id}")
def label_collection(
    workspace_id: PathId,
    collection_id: PathId,
    body: Label,
    authorization: Authorization,
    response: Response,
) -> Named:
    return _label(workspace_id, collection_id, body, authorization, response)


@router.get("/workspaces/{workspace_id}/settings")
def settings(
    workspace_id: PathId,
    authorization: Authorization,
    response: Response,
    collection_id: Identifier | None = None,
) -> Settings:
    initial = resolve_credential(authorization)
    scope = _require_scope(initial, workspace_id, collection=collection_id)
    current = store.defaults(database_url(), workspace_id)
    saved = Defaults.model_validate(current[1]) if current else _INITIAL
    profiles = _catalog(scope)
    result = Settings(
        revision=current[0] if current else 0,
        defaults=_project_defaults(saved, profiles, scope),
        profiles=profiles,
    )
    live = resolve_credential(authorization)
    if live.principal != initial.principal or (
        _require_scope(live, workspace_id, collection=collection_id) != scope
    ):
        raise HTTPException(403, "Access changed during the request.")
    response.headers["Cache-Control"] = "no-store"
    return result


@router.put("/workspaces/{workspace_id}/settings")
def update_settings(
    workspace_id: PathId,
    body: Update,
    authorization: Authorization,
    response: Response,
    collection_id: Identifier | None = None,
) -> Settings:
    initial = resolve_credential(authorization)

    def permitted(credential: Credential, *, recheck_scope: bool = False) -> Profiles:
        if credential.principal != initial.principal:
            raise HTTPException(403, "Access changed during the request.")
        scope = _require_scope(credential, workspace_id, collection=collection_id, admin=True)
        profiles = _catalog(scope)
        if _project_defaults(body.defaults, profiles, scope) != body.defaults:
            raise HTTPException(422, "Choose model profiles permitted together in this scope.")
        if recheck_scope:
            # Reading operator profiles can take time. Recheck authorization after that I/O.
            live = resolve_credential(authorization)
            if live.principal != credential.principal or (
                _require_scope(live, workspace_id, collection=collection_id, admin=True) != scope
            ):
                raise HTTPException(403, "Access changed during the request.")
        return profiles

    permitted(initial)

    def recheck() -> None:
        permitted(resolve_credential(authorization), recheck_scope=True)

    revision = store.update_defaults(
        database_url(), workspace_id, body.expected_revision, body.defaults.model_dump(), recheck
    )
    profiles = permitted(resolve_credential(authorization), recheck_scope=True)
    response.headers["Cache-Control"] = "no-store"
    return Settings(revision=revision, defaults=body.defaults, profiles=profiles)
