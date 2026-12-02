"""Resolve a public profile alias using operator-owned provider configuration."""

import hashlib
import os
import re
from ipaddress import ip_address
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from atlas_knowledge.application.retrieval import EmbeddingProvider, EmbeddingUnavailable
from atlas_knowledge.domain.retrieval import EmbeddingSpace

from .local import LocalEmbeddings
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


class _Configuration(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    profiles: dict[str, Annotated[_Remote | _Local, Field(discriminator="kind")]]


def _endpoint(configured: str) -> str:
    url = urlsplit(configured)
    if (
        url.scheme not in ("http", "https")
        or not url.hostname
        or url.username is not None
        or url.password is not None
        or url.query
        or url.fragment
        or not configured.isascii()
        or any(ord(char) <= 32 or ord(char) == 127 for char in configured)
    ):
        raise ValueError("Invalid embedding endpoint.")
    host = url.hostname
    if url.scheme == "http" and host != "localhost":
        try:
            local = ip_address(host).is_loopback
        except ValueError:
            local = False
        if not local:
            raise ValueError("Non-loopback embedding endpoints require HTTPS.")
    authority = f"[{host}]" if ":" in host else host
    if url.port is not None and url.port != (443 if url.scheme == "https" else 80):
        authority += f":{url.port}"
    return f"{url.scheme}://{authority}{url.path.rstrip('/')}"


def get_provider(alias: str) -> EmbeddingProvider:
    file = os.environ.get("ATLAS_EMBEDDING_PROFILES_FILE")
    if not file:
        raise EmbeddingUnavailable("Embedding profiles are not configured.")
    try:
        with Path(file).open("rb") as stream:
            raw = stream.read(65537)
        if len(raw) > 65536:
            raise ValueError("Embedding profile configuration is too large.")
        config = _Configuration.model_validate_json(raw)
        profile = config.profiles.get(alias)
        if profile is None:
            raise EmbeddingUnavailable("The requested embedding profile is unavailable.")
        if isinstance(profile, _Local):
            return LocalEmbeddings.configured(
                profile.model, profile.revision, profile.dimensions, Path(profile.wheel_path)
            )
        endpoint = _endpoint(profile.base_url)
        endpoint_id = hashlib.sha256(endpoint.encode()).hexdigest()
        revision = profile.revision
        if profile.kind == "ollama":
            digest = revision.removeprefix("sha256:")
            if not re.fullmatch(r"[a-f0-9]{64}", digest):
                raise ValueError("Ollama requires a full immutable manifest digest.")
            revision = "sha256:" + digest
        space = EmbeddingSpace(
            profile.kind + "@" + endpoint_id, profile.model, revision, profile.dimensions
        )
        return RemoteEmbeddings(space, profile.kind, endpoint, profile.api_key_env)
    except (OSError, ValidationError, ValueError) as error:
        raise EmbeddingUnavailable(
            "Embedding profile configuration is invalid or unreadable."
        ) from error
