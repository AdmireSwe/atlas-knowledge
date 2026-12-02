"""Source provenance, immutable publication identities and index invariants."""

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from hashlib import sha256
from typing import cast
from uuid import UUID

type JsonValue = None | bool | int | float | str | list[JsonValue] | dict[str, JsonValue]
type JsonObject = dict[str, JsonValue]


def _validate_text(value: str) -> None:
    if not isinstance(value, str) or "\x00" in value:
        raise ValueError("Text must be a Unicode string without a null character.")
    value.encode("utf-8")


def _validate_label(value: str) -> None:
    _validate_text(value)
    if not value.strip():
        raise ValueError("An identifier must contain a non-whitespace character.")


def _validate_json(value: object) -> None:
    if isinstance(value, dict):
        for key, child in value.items():
            _validate_text(key)
            _validate_json(child)
    elif isinstance(value, list):
        for child in value:
            _validate_json(child)
    elif isinstance(value, str):
        _validate_text(value)
    elif value is not None and not isinstance(value, int | float):
        raise ValueError("Metadata and configuration may contain only JSON values.")


def _encode_object(value: JsonObject) -> str:
    if not isinstance(value, dict):
        raise ValueError("Expected a JSON object.")
    try:
        _validate_json(value)
        return json.dumps(
            value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
        )
    except RecursionError as exc:
        raise ValueError("JSON object exceeds the supported nesting depth.") from exc


def _check_integer(value: int, minimum: int, name: str) -> None:
    if type(value) is not int or value < minimum:
        raise ValueError(f"{name} must be an integer greater than or equal to {minimum}.")


@dataclass(frozen=True, slots=True)
class Scope:
    workspace_id: str
    collection_id: str

    def __post_init__(self) -> None:
        _validate_label(self.workspace_id)
        _validate_label(self.collection_id)


@dataclass(frozen=True, slots=True)
class IngestSource:
    workspace_id: str
    collection_id: str
    source_key: str
    media_type: str
    payload: bytes = field(repr=False)

    def __post_init__(self) -> None:
        _validate_label(self.workspace_id)
        _validate_label(self.collection_id)
        _validate_label(self.source_key)
        _validate_label(self.media_type)
        if not isinstance(self.payload, bytes):
            raise ValueError("The source payload must be immutable bytes.")

    @property
    def scope(self) -> Scope:
        return Scope(self.workspace_id, self.collection_id)

    @property
    def digest(self) -> str:
        return sha256(self.payload).hexdigest()


@dataclass(frozen=True, slots=True, init=False)
class ParsedSection:
    ordinal: int
    text: str
    page: int | None
    _metadata_json: str = field(repr=False)

    def __init__(
        self, ordinal: int, text: str, page: int | None = None, metadata: JsonObject | None = None
    ) -> None:
        _check_integer(ordinal, 0, "Section ordinal")
        _validate_text(text)
        if page is not None:
            _check_integer(page, 1, "Page")
        object.__setattr__(self, "ordinal", ordinal)
        object.__setattr__(self, "text", text)
        object.__setattr__(self, "page", page)
        encoded = _encode_object({} if metadata is None else metadata)
        object.__setattr__(self, "_metadata_json", encoded)

    @property
    def metadata(self) -> JsonObject:
        return cast(JsonObject, json.loads(self._metadata_json))


@dataclass(frozen=True, slots=True)
class ChunkDraft:
    section_ordinal: int
    start: int
    end: int
    text: str

    def __post_init__(self) -> None:
        _check_integer(self.section_ordinal, 0, "Section ordinal")
        _check_integer(self.start, 0, "Chunk start")
        _check_integer(self.end, self.start + 1, "Chunk end")
        _validate_text(self.text)
        if len(self.text) != self.end - self.start:
            raise ValueError("Chunk text length differs from its code-point span.")


@dataclass(frozen=True, slots=True, init=False)
class IndexProfile:
    parser_id: str
    parser_version: str
    chunker_id: str
    chunker_version: str
    canonical_json: str = field(repr=False)

    def __init__(
        self,
        parser_id: str,
        parser_version: str,
        chunker_id: str,
        chunker_version: str,
        configuration: JsonObject,
    ) -> None:
        for label in (parser_id, parser_version, chunker_id, chunker_version):
            _validate_label(label)
        if not isinstance(configuration, dict):
            raise ValueError("Index configuration must be a JSON object.")
        encoded = _encode_object(
            {
                "parser_id": parser_id,
                "parser_version": parser_version,
                "chunker_id": chunker_id,
                "chunker_version": chunker_version,
                "configuration": configuration,
            }
        )
        object.__setattr__(self, "parser_id", parser_id)
        object.__setattr__(self, "parser_version", parser_version)
        object.__setattr__(self, "chunker_id", chunker_id)
        object.__setattr__(self, "chunker_version", chunker_version)
        object.__setattr__(self, "canonical_json", encoded)

    @property
    def configuration(self) -> JsonObject:
        return cast(JsonObject, json.loads(self.canonical_json)["configuration"])

    @property
    def fingerprint(self) -> str:
        return sha256(self.canonical_json.encode("utf-8")).hexdigest()


def validate_index(sections: Sequence[ParsedSection], chunks: Sequence[ChunkDraft]) -> None:
    """Validate a complete parsed batch before it can become a publication."""
    if not sections or not chunks:
        raise ValueError("An index requires at least one section and one chunk.")
    for ordinal, section in enumerate(sections):
        if section.ordinal != ordinal:
            raise ValueError("Section ordinals must be contiguous and follow reading order.")
    for chunk in chunks:
        if chunk.section_ordinal >= len(sections):
            raise ValueError("A chunk references an unknown section.")
        section = sections[chunk.section_ordinal]
        if chunk.end > len(section.text) or section.text[chunk.start : chunk.end] != chunk.text:
            raise ValueError("A chunk must equal the identified span of its source section.")


@dataclass(frozen=True, slots=True)
class IndexSnapshot:
    scope: Scope
    source_key: str
    document_id: UUID
    content_version_id: UUID
    revision: int
    digest: str
    media_type: str
    profile: IndexProfile
    sections: tuple[ParsedSection, ...]
    chunks: tuple[ChunkDraft, ...]

    def __post_init__(self) -> None:
        _validate_label(self.source_key)
        _validate_label(self.media_type)
        _check_integer(self.revision, 1, "Published revision")
        if not re.fullmatch(r"[a-f0-9]{64}", self.digest):
            raise ValueError("Content digest must be a lowercase SHA-256 hex digest.")
        if not isinstance(self.document_id, UUID) or not isinstance(self.content_version_id, UUID):
            raise ValueError("Document and content-version IDs must be UUIDs.")
        if not isinstance(self.sections, tuple) or not isinstance(self.chunks, tuple):
            raise ValueError("Published sections and chunks must be immutable tuples.")
        validate_index(self.sections, self.chunks)
