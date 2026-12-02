"""Bounded reads of operator-managed JSON configuration at request boundaries."""

import json
import os
import re
import stat
from pathlib import Path


def _read_file(path: str, max_bytes: int) -> bytes:
    def open_nonblocking(filename: str, flags: int) -> int:
        return os.open(filename, flags | getattr(os, "O_NONBLOCK", 0))

    with open(path, "rb", opener=open_nonblocking) as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError("Configuration must be a regular file.")
        data = stream.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise ValueError("Configuration exceeds its byte limit.")
    return data


def _unique_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate configuration key.")
    return result


def read_configuration(path: str, max_bytes: int = 65536) -> bytes:
    data = _read_file(path, max_bytes)
    try:
        json.loads(data, object_pairs_hook=_unique_keys)
    except RecursionError:
        raise ValueError("Configuration nesting exceeds its limit.") from None
    return data


def provider_secret(name: str) -> str:
    """Resolve a credential from exactly one environment or mounted file binding."""
    if not re.fullmatch(r"[a-zA-Z_][a-zA-Z_0-9]*", name):
        raise ValueError("Invalid credential binding.")
    value = os.getenv(name)
    path = os.getenv(name + "_FILE")
    if path is not None:
        if value is not None or not os.path.isabs(path):
            raise ValueError("Ambiguous or invalid credential binding.")
        value = _read_file(path, 8194).decode("ascii").removesuffix("\n").removesuffix("\r")
    if (
        not value
        or len(value) > 8192
        or not value.isascii()
        or any(ord(char) < 33 or ord(char) == 127 for char in value)
    ):
        raise ValueError("Provider credential is unavailable or invalid.")
    return value


def validate_profiles() -> None:
    """Check all configured aliases and secret bindings locally, without running a model."""
    from atlas_knowledge.application.answering import ProviderUnavailable
    from atlas_knowledge.application.retrieval import EmbeddingUnavailable
    from atlas_knowledge.infrastructure import embeddings, generation, reranking
    from atlas_knowledge.infrastructure.provider_http import permitted_endpoints

    try:
        permitted_endpoints()
        if (path := os.getenv("ATLAS_EMBEDDING_PROFILES_FILE")) is not None:
            embeddings.validate_profiles(path)
        if (path := os.getenv("ATLAS_GENERATION_PROFILES_FILE")) is not None:
            generation.validate_profiles(path)
        if (path := os.getenv("ATLAS_RERANKER_MODEL_FILE")) is not None:
            reranking.get_reranker("tinybert")
            if not Path(path).is_file():
                raise ValueError("The configured reranking model is unavailable.")
    except (OSError, ValueError, ProviderUnavailable, EmbeddingUnavailable):
        raise ValueError("Model provider configuration is unavailable or invalid.") from None
