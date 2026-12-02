"""Resolve operator-managed aliases for native structured generation endpoints."""

import hashlib
import os
from dataclasses import replace
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from atlas_knowledge.application.answering import Generator, ModelIdentity, ProviderUnavailable
from atlas_knowledge.infrastructure.configuration import provider_secret, read_configuration
from atlas_knowledge.infrastructure.provider_http import ollama_revision, permitted_endpoint

from .remote import RemoteGenerator


class _Profile(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    kind: Literal["openai-compatible", "ollama"]
    model: str = Field(min_length=1, max_length=256)
    revision: str = Field(min_length=1, max_length=256)
    base_url: str = Field(min_length=1, max_length=2048)
    api_key_env: str | None = Field(default=None, pattern=r"^[a-zA-Z_][a-zA-Z_0-9]*$")
    timeout_seconds: float = Field(default=60.0, ge=1.0, le=120.0)


class _Configuration(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    profiles: dict[
        Annotated[str, Field(pattern=r"^[a-zA-Z0-9_~-][a-zA-Z0-9._~-]{0,199}$")], _Profile
    ]


def _configured_profile(alias: str) -> _Profile:
    path = os.getenv("ATLAS_GENERATION_PROFILES_FILE")
    if not path:
        raise ProviderUnavailable("Generation profiles are not configured.")
    try:
        config = _Configuration.model_validate_json(read_configuration(path))
    except (OSError, ValueError):
        raise ProviderUnavailable(
            "Generation profile configuration is invalid or unreadable."
        ) from None
    profile = config.profiles.get(alias)
    if profile is None:
        raise ProviderUnavailable("The requested generation profile is unavailable.")
    return profile


def configured_aliases() -> list[str]:
    path = os.getenv("ATLAS_GENERATION_PROFILES_FILE")
    return (
        list(_Configuration.model_validate_json(read_configuration(path)).profiles) if path else []
    )


def get_generator(alias: str) -> Generator:
    profile = _configured_profile(alias)
    try:
        provider = _resolve(profile)
    except (OSError, ValueError):
        raise ProviderUnavailable(
            "Generation profile configuration is invalid or unreadable."
        ) from None

    def check_profile() -> None:
        if _configured_profile(alias) != profile:
            raise ProviderUnavailable("The selected generation profile changed before dispatch.")

    return replace(provider, check_profile=check_profile)


def _resolve(profile: _Profile) -> RemoteGenerator:
    base_url = permitted_endpoint(profile.base_url, profile.api_key_env)
    if any(
        not value.strip() or any(ord(char) < 32 for char in value)
        for value in (profile.model, profile.revision)
    ):
        raise ValueError("Invalid model identity.")
    revision = ollama_revision(profile.revision) if profile.kind == "ollama" else profile.revision
    provider = profile.kind + "@" + hashlib.sha256(base_url.encode()).hexdigest()
    identity = ModelIdentity(provider, profile.model, revision)
    return RemoteGenerator(
        identity, profile.kind, base_url, profile.api_key_env, profile.timeout_seconds
    )


def validate_profiles(path: str) -> None:
    config = _Configuration.model_validate_json(read_configuration(path))
    for profile in config.profiles.values():
        _resolve(profile)
        if profile.api_key_env:
            provider_secret(profile.api_key_env)
