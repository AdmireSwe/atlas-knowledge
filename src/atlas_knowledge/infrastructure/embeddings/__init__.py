"""Resolve a public profile alias using operator-owned provider configuration."""

import hashlib
import os
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from atlas_knowledge.application.retrieval import EmbeddingProvider, EmbeddingUnavailable
from atlas_knowledge.domain.retrieval import EmbeddingSpace
from atlas_knowledge.infrastructure.configuration import read_configuration
from atlas_knowledge.infrastructure.provider_http import endpoint, ollama_revision

from .local import LocalEmbeddings
from .minilm import MiniLMEmbeddings
from .remote import RemoteEmbeddings


class _Profile(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    model: str = Field(min_length=1, max_length=256)
    revision: str = Field(min_length=1, max_length=256)
    dimensions: int = Field(ge=1, le=16000)


class _Remote(_Profile):
    kind: Literal["openai-compatible", "ollama"]
    base_url: str = Field(max_length=2048)
    api_key_env: str | None = Field(default=None, pattern=r"^[a-zA-Z_][a-zA-Z_0-9]*$")


class _Local(_Profile):
    kind: Literal["spacy"]
    wheel_path: str


class _MiniLM(_Profile):
    kind: Literal["minilm"]
    model_directory: str


class _Configuration(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    profiles: dict[str, Annotated[_Remote | _Local | _MiniLM, Field(discriminator="kind")]]


def configured_aliases() -> list[str]:
    path = os.getenv("ATLAS_EMBEDDING_PROFILES_FILE")
    return (
        list(_Configuration.model_validate_json(read_configuration(path)).profiles) if path else []
    )


def get_provider(alias: str) -> EmbeddingProvider:
    file = os.environ.get("ATLAS_EMBEDDING_PROFILES_FILE")
    if not file:
        raise EmbeddingUnavailable("Embedding profiles are not configured.")
    try:
        config = _Configuration.model_validate_json(read_configuration(file))
        profile = config.profiles.get(alias)
        if profile is None:
            raise EmbeddingUnavailable("The requested embedding profile is unavailable.")
        if isinstance(profile, _MiniLM):
            return MiniLMEmbeddings.configured(
                profile.model, profile.revision, profile.dimensions, Path(profile.model_directory)
            )
        if isinstance(profile, _Local):
            return LocalEmbeddings.configured(
                profile.model, profile.revision, profile.dimensions, Path(profile.wheel_path)
            )
        base_url = endpoint(profile.base_url)
        endpoint_id = hashlib.sha256(base_url.encode()).hexdigest()
        revision = profile.revision
        if profile.kind == "ollama":
            revision = ollama_revision(revision)
        space = EmbeddingSpace(
            profile.kind + "@" + endpoint_id, profile.model, revision, profile.dimensions
        )
        return RemoteEmbeddings(space, profile.kind, base_url, profile.api_key_env)
    except (OSError, ValidationError, ValueError) as error:
        raise EmbeddingUnavailable(
            "Embedding profile configuration is invalid or unreadable."
        ) from error
