"""M1-02 checks for deterministic spans, boundary behavior and resource limits."""

import pytest

from atlas_knowledge.application.indexing import Chunker
from atlas_knowledge.domain import chunking
from atlas_knowledge.domain.chunking import (
    MAX_CHUNK_CHARACTERS,
    MAX_CHUNKS,
    ChunkLimitExceeded,
    get_chunker,
    normalize_configuration,
)
from atlas_knowledge.domain.documents import ChunkDraft, JsonObject, ParsedSection, validate_index


def test_registry_and_effective_configuration() -> None:
    default: Chunker = get_chunker()
    word: Chunker = get_chunker("word")
    assert (default.chunker_id, default.version) == ("fixed", "1")
    assert (word.chunker_id, word.version) == ("word", "1")
    with pytest.raises(ValueError, match="Unknown chunking strategy"):
        get_chunker("absent")
    assert normalize_configuration({}) == {"size": 800, "overlap": 0}
    assert normalize_configuration({"size": 8192}) == {"size": 8192, "overlap": 0}


@pytest.mark.parametrize(
    "configuration",
    [
        {"unknown": 2},
        {"size": 0},
        {"size": 8193},
        {"size": True},
        {"size": 3.0},
        {"size": "8"},
        {"overlap": False},
        {"overlap": -1},
        {"size": 3, "overlap": 3},
    ],
)
def test_invalid_configuration_precedes_section_processing(configuration: JsonObject) -> None:
    with pytest.raises(ValueError, match="Chunk (configuration|size|overlap)"):
        get_chunker().chunk([ParsedSection(5, "invalid ordinal")], configuration)


@pytest.mark.parametrize("strategy", ["fixed", "word"])
def test_unicode_offsets_overlap_and_page_boundaries(strategy: str) -> None:
    chunker = get_chunker(strategy)
    sections = (
        ParsedSection(0, "A🎻e\u0301漢Z", page=1),
        ParsedSection(1, "", page=2),
        ParsedSection(2, "XYZ", page=3),
    )
    config: JsonObject = {"size": 3, "overlap": 1}
    expected = (
        ChunkDraft(0, 0, 3, "A🎻e"),
        ChunkDraft(0, 2, 5, "e\u0301漢"),
        ChunkDraft(0, 4, 6, "漢Z"),
        ChunkDraft(2, 0, 3, "XYZ"),
    )
    assert chunker.chunk(sections, config) == expected
    assert chunker.chunk(sections, dict(reversed(config.items()))) == expected
    validate_index(sections, expected)


def test_word_boundary_preserves_unicode_whitespace() -> None:
    sections = [ParsedSection(0, "ab\u2003cde\tfghijk")]
    config: JsonObject = {"size": 5}
    fixed = [chunk.text for chunk in get_chunker().chunk(sections, config)]
    word = [chunk.text for chunk in get_chunker("word").chunk(sections, config)]
    assert fixed == ["ab\u2003cd", "e\tfgh", "ijk"]
    assert word == ["ab\u2003", "cde\t", "fghij", "k"]


@pytest.mark.parametrize("strategy", ["fixed", "word"])
def test_complete_coverage_across_all_small_window_and_overlap_settings(strategy: str) -> None:
    text = " a  𝄞\u2003b\r\nlongword ends"
    for size in range(1, len(text) + 2):
        for overlap in range(size):
            chunks = get_chunker(strategy).chunk(
                [ParsedSection(0, text)], {"size": size, "overlap": overlap}
            )
            assert chunks[0].start == 0 and chunks[-1].end == len(text)
            for chunk in chunks:
                assert 0 < len(chunk.text) <= size
                assert chunk.text == text[chunk.start : chunk.end]
            for prev, following in zip(chunks[:-1], chunks[1:], strict=True):
                assert following.start == prev.end - overlap
                assert following.start > prev.start and following.end > prev.end


@pytest.mark.parametrize("strategy", ["fixed", "word"])
def test_empty_input_and_invalid_section_order(strategy: str) -> None:
    chunker = get_chunker(strategy)
    assert chunker.chunk([], {}) == ()
    assert chunker.chunk([ParsedSection(0, "")], {}) == ()
    with pytest.raises(ValueError, match="ordinals"):
        chunker.chunk([ParsedSection(1, "content")], {})


def unexpected_draft(*args: object) -> ChunkDraft:
    pytest.fail("A draft was materialized before the complete output budget was checked.")


@pytest.mark.parametrize("strategy", ["fixed", "word"])
def test_chunk_count_budget_precedes_materialization(
    monkeypatch: pytest.MonkeyPatch, strategy: str
) -> None:
    monkeypatch.setattr(chunking, "ChunkDraft", unexpected_draft)
    with pytest.raises(ChunkLimitExceeded, match="chunks"):
        get_chunker(strategy).chunk([ParsedSection(0, "A" * (MAX_CHUNKS + 1))], {"size": 1})


@pytest.mark.parametrize("strategy", ["fixed", "word"])
def test_overlap_cannot_amplify_input_beyond_document_character_budget(
    monkeypatch: pytest.MonkeyPatch, strategy: str
) -> None:
    size = 8192
    # Each section fits on its own. Together, repeated long windows exceed the budget.
    length = size + MAX_CHUNK_CHARACTERS // (2 * size)
    sections = [ParsedSection(0, "X" * length), ParsedSection(1, "Y" * length)]
    monkeypatch.setattr(chunking, "ChunkDraft", unexpected_draft)
    with pytest.raises(ChunkLimitExceeded, match="chunk characters"):
        get_chunker(strategy).chunk(sections, {"size": size, "overlap": size - 1})
