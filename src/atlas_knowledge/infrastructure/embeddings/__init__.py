"""Resolve a public profile alias using operator-owned provider configuration."""

import hashlib
import os
from dataclasses import replace
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from atlas_knowledge.application.retrieval import EmbeddingProvider, EmbeddingUnavailable
from atlas_knowledge.domain.retrieval import EmbeddingSpace
from atlas_knowledge.infrastructure.configuration import provider_secret, read_configuration
from atlas_knowledge.infrastructure.provider_http import ollama_revision, permitted_endpoint

from .local import LocalEmbeddings
from .minilm import GRAPH, MiniLMEmbeddings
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
    profiles: dict[
        Annotated[str, Field(pattern=r"^[a-zA-Z0-9_~-][a-zA-Z0-9._~-]{0,199}$")],
        Annotated[_Remote | _Local | _MiniLM, Field(discriminator="kind")],
    ]


def _configured_profile(alias: str) -> _Remote | _Local | _MiniLM:
    path = os.getenv("ATLAS_EMBEDDING_PROFILES_FILE")
    if not path:
        raise EmbeddingUnavailable("Embedding profiles are not configured.")
    try:
        config = _Configuration.model_validate_json(read_configuration(path))
    except (OSError, ValueError):
        raise EmbeddingUnavailable(
            "Embedding profile configuration is invalid or unreadable."
        ) from None
    profile = config.profiles.get(alias)
    if profile is None:
        raise EmbeddingUnavailable("The requested embedding profile is unavailable.")
    return profile


def configured_aliases() -> list[str]:
    path = os.getenv("ATLAS_EMBEDDING_PROFILES_FILE")
    return (
        list(_Configuration.model_validate_json(read_configuration(path)).profiles) if path else []
    )


def get_provider(alias: str) -> EmbeddingProvider:
    profile = _configured_profile(alias)
    try:
        provider = _resolve(profile)
    except (OSError, ValueError):
        raise EmbeddingUnavailable(
            "Embedding profile configuration is invalid or unreadable."
        ) from None
    if not isinstance(provider, RemoteEmbeddings):
        return provider

    def check_profile() -> None:
        if _configured_profile(alias) != profile:
            raise EmbeddingUnavailable("The selected embedding profile changed before dispatch.")

    return replace(provider, check_profile=check_profile)


def _resolve(profile: _Remote | _Local | _MiniLM) -> EmbeddingProvider:
    if isinstance(profile, _MiniLM):
        return MiniLMEmbeddings.configured(
            profile.model, profile.revision, profile.dimensions, Path(profile.model_directory)
        )
    if isinstance(profile, _Local):
        return LocalEmbeddings.configured(
            profile.model, profile.revision, profile.dimensions, Path(profile.wheel_path)
        )
    base_url = permitted_endpoint(profile.base_url, profile.api_key_env)
    endpoint_id = hashlib.sha256(base_url.encode()).hexdigest()
    revision = profile.revision
    if profile.kind == "ollama":
        revision = ollama_revision(revision)
    space = EmbeddingSpace(
        profile.kind + "@" + endpoint_id, profile.model, revision, profile.dimensions
    )
    return RemoteEmbeddings(space, profile.kind, base_url, profile.api_key_env)


def validate_profiles(path: str) -> None:
    config = _Configuration.model_validate_json(read_configuration(path))
    for profile in config.profiles.values():
        _resolve(profile)
        if isinstance(profile, _Remote):
            if profile.api_key_env:
                provider_secret(profile.api_key_env)
        elif isinstance(profile, _Local):
            if not Path(profile.wheel_path).is_file():
                raise ValueError("The configured embedding wheel is unavailable.")
        else:
            directory = Path(profile.model_directory)
            if not all((directory / name).is_file() for name in (GRAPH, "tokenizer.json")):
                raise ValueError("The configured embedding artifacts are unavailable.")
