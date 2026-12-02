from collections.abc import Sequence
from dataclasses import replace
from hashlib import sha256
from uuid import UUID

import pytest

from atlas_knowledge.application.indexing import Chunker, DocumentParser
from atlas_knowledge.domain.documents import (
    ChunkDraft,
    IndexProfile,
    IndexSnapshot,
    IngestSource,
    JsonObject,
    ParsedSection,
    Scope,
    validate_index,
)


def test_source_scope_and_original_bytes_digest() -> None:
    raw = b"\xef\xbb\xbfline\r\n"
    source = IngestSource("room", "volumes", "a", "text/plain", raw)
    assert source.scope == Scope("room", "volumes")
    assert source.digest == sha256(raw).hexdigest()
    assert source.digest != sha256(b"line\n").hexdigest()


def test_detached_metadata_and_unicode_provenance() -> None:
    metadata: JsonObject = {"heading": ["piñata", 1], "revised": False}
    section = ParsedSection(0, "🦦AéB", 3, metadata)
    metadata["heading"] = None
    section.metadata.clear()
    assert section.metadata == {"heading": ["piñata", 1], "revised": False}
    assert section.page == 3
    validate_index((section,), (ChunkDraft(0, 0, 3, "🦦Aé"), ChunkDraft(0, 2, 4, "éB")))
    assert ParsedSection(1, "tail").page is None


@pytest.mark.parametrize("ordinal,page", [(-1, None), (0, 0), (False, 1), (0, True)])
def test_invalid_provenance(ordinal: int, page: int | None) -> None:
    with pytest.raises(ValueError):
        ParsedSection(ordinal, "passage", page)


def test_profile_canonical_bytes_and_detached_configuration() -> None:
    configuration: JsonObject = {"z": [True, 1.5], "a": "é"}
    profile = IndexProfile("pdf", "1", "chars", "2", configuration)
    canonical = (
        '{"chunker_id":"chars","chunker_version":"2","configuration":{"a":"é","z":[true,1.5]},'
        '"parser_id":"pdf","parser_version":"1"}'
    )
    configuration.clear()
    profile.configuration.clear()
    assert profile.canonical_json == canonical
    assert profile.fingerprint == sha256(canonical.encode()).hexdigest()
    assert profile == IndexProfile("pdf", "1", "chars", "2", {"a": "é", "z": [True, 1.5]})
    assert profile.fingerprint != IndexProfile("pdf", "2", "chars", "2", {}).fingerprint


@pytest.mark.parametrize("value", [float("inf"), float("nan"), "\x00", "\udfff"])
def test_profile_and_metadata_reject_unstoreable_values(value: str | float) -> None:
    with pytest.raises(ValueError):
        IndexProfile("pdf", "1", "chars", "2", {"nested": [{"value": value}]})
    with pytest.raises(ValueError):
        ParsedSection(0, "ok", metadata={"nested": [{"value": value}]})


def test_chunk_coordinates_exclude_empty_broken_and_missing_spans() -> None:
    sections = (ParsedSection(0, "αβγ", 1),)
    with pytest.raises(ValueError):
        ChunkDraft(0, 0, 0, "")
    with pytest.raises(ValueError):
        ChunkDraft(0, 0, 4, "αβγ")
    for chunk in (ChunkDraft(0, 1, 3, "αβ"), ChunkDraft(0, 2, 4, "γδ"), ChunkDraft(1, 0, 1, "α")):
        with pytest.raises(ValueError):
            validate_index(sections, (chunk,))
    with pytest.raises(ValueError):
        validate_index((ParsedSection(1, "αβγ"),), (ChunkDraft(0, 0, 2, "αβ"),))
    with pytest.raises(ValueError):
        validate_index(sections, ())


def test_snapshot_identity_stays_scoped_and_bound_to_a_published_revision() -> None:
    source = IngestSource("w", "c", "record", "text/plain", b"v1")
    snapshot = IndexSnapshot(
        source.scope,
        source.source_key,
        UUID(int=1),
        UUID(int=2),
        1,
        source.digest,
        source.media_type,
        IndexProfile("plain", "1", "chars", "1", {}),
        (ParsedSection(0, "v1"),),
        (ChunkDraft(0, 0, 2, "v1"),),
    )
    assert snapshot.document_id != snapshot.content_version_id
    assert replace(snapshot, scope=Scope("w2", "c")) != snapshot
    with pytest.raises(ValueError):
        replace(snapshot, revision=0)
    with pytest.raises(ValueError):
        replace(snapshot, digest="missing")
    with pytest.raises(ValueError):
        replace(snapshot, sections=(ParsedSection(0, "v2"),))


def test_structural_ports_accept_standalone_adapters() -> None:
    class Parser:
        parser_id = "fixture"
        version = "1"
        media_types = frozenset({"text/plain"})

        def parse(self, source: IngestSource) -> tuple[ParsedSection, ...]:
            return (ParsedSection(0, source.payload.decode()),)

    class WholeSection:
        chunker_id = "whole"
        version = "1"

        def chunk(
            self, sections: Sequence[ParsedSection], configuration: JsonObject
        ) -> tuple[ChunkDraft, ...]:
            return tuple(ChunkDraft(s.ordinal, 0, len(s.text), s.text) for s in sections if s.text)

    parser: DocumentParser = Parser()
    chunker: Chunker = WholeSection()
    sections = parser.parse(IngestSource("w", "c", "k", "text/plain", b"example"))
    chunks = chunker.chunk(sections, {})
    validate_index(sections, chunks)
    assert chunks == (ChunkDraft(0, 0, 7, "example"),)
