"""Ports and errors shared by document ingestion and publication adapters."""

from collections.abc import Sequence
from typing import Protocol

from atlas_knowledge.domain.documents import (
    ChunkDraft,
    IndexProfile,
    IndexSnapshot,
    IngestSource,
    JsonObject,
    ParsedSection,
    Scope,
)


class UnsupportedMediaType(ValueError):
    """No parser is registered for the supplied media type."""


class MalformedDocument(ValueError):
    """The document does not conform to the declared format."""


class NoExtractableText(ValueError):
    """The parser found no indexable content in this document."""


class DocumentLimitExceeded(ValueError):
    """The input or its extracted representation exceeds an ingestion limit."""


class ParserUnavailable(Exception):
    """The isolated worker could not run or returned an invalid response."""


class RevisionConflict(Exception):
    """A competing publication advanced the source beyond the expected revision."""


class DocumentNotFound(Exception):
    """There is no matching publication in the requested scope."""


class StorageUnavailable(Exception):
    """The index database or schema is unavailable."""


class DocumentParser(Protocol):
    @property
    def parser_id(self) -> str: ...
    @property
    def version(self) -> str: ...
    @property
    def media_types(self) -> frozenset[str]: ...
    def parse(self, source: IngestSource) -> tuple[ParsedSection, ...]: ...


class Chunker(Protocol):
    @property
    def chunker_id(self) -> str: ...
    @property
    def version(self) -> str: ...
    def chunk(
        self, sections: Sequence[ParsedSection], configuration: JsonObject
    ) -> tuple[ChunkDraft, ...]: ...


class IndexStore(Protocol):
    def publish(
        self,
        scope: Scope,
        source_key: str,
        digest: str,
        profile: IndexProfile,
        sections: Sequence[ParsedSection],
        chunks: Sequence[ChunkDraft],
        expected_revision: int,
        *,
        media_type: str,
    ) -> IndexSnapshot:
        """Publish atomically, accepting an identical current digest/profile on retry."""
        ...

    def read(self, scope: Scope, source_key: str, revision: int | None = None) -> IndexSnapshot:
        """Resolve the current or historical complete publication within this scope."""
        ...
