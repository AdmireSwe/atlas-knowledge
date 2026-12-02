"""Section-local, deterministic chunking policies for M1 indexing."""

from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from typing import ClassVar

from atlas_knowledge.domain.documents import ChunkDraft, JsonObject, ParsedSection

MAX_CHUNKS = 16_384
MAX_CHUNK_CHARACTERS = 4_194_304


class ChunkLimitExceeded(ValueError):
    """The full set of chunks would exceed the per-document output budget."""


def _settings(configuration: JsonObject) -> tuple[int, int]:
    if not isinstance(configuration, dict) or configuration.keys() - {"size", "overlap"}:
        raise ValueError("Chunk configuration accepts only size and overlap.")
    size = configuration.get("size", 800)
    if type(size) is not int or not 1 <= size <= 8192:
        raise ValueError("Chunk size must be an integer from 1 to 8192.")
    overlap = configuration.get("overlap", 0)
    if type(overlap) is not int or not 0 <= overlap < size:
        raise ValueError("Chunk overlap must be a nonnegative integer smaller than size.")
    return size, overlap


def normalize_configuration(configuration: JsonObject) -> JsonObject:
    """Return all effective settings for use in a reproducible index profile."""
    size, overlap = _settings(configuration)
    return {"size": size, "overlap": overlap}


@dataclass(frozen=True, slots=True)
class WindowChunker:
    chunker_id: str
    prefer_whitespace: bool
    version: ClassVar[str] = "1"

    def _spans(self, text: str, size: int, overlap: int) -> Iterator[tuple[int, int]]:
        start = scanned = boundary = 0
        while start < len(text):
            end = min(start + size, len(text))
            if self.prefer_whitespace and end < len(text):
                # Windows advance monotonically. Scan each character for whitespace once,
                # even if consecutive candidate windows overlap almost completely.
                for position in range(scanned, end):
                    if text[position].isspace():
                        boundary = position + 1
                scanned = end
                if boundary > start + overlap:
                    end = boundary
            yield start, end
            if end == len(text):
                return
            start = end - overlap

    def chunk(
        self, sections: Sequence[ParsedSection], configuration: JsonObject
    ) -> tuple[ChunkDraft, ...]:
        size, overlap = _settings(configuration)
        planned: list[tuple[ParsedSection, int, int]] = []
        characters = 0
        for ordinal, section in enumerate(sections):
            if section.ordinal != ordinal:
                raise ValueError("Section ordinals must be contiguous and follow reading order.")
            for start, end in self._spans(section.text, size, overlap):
                if len(planned) == MAX_CHUNKS:
                    raise ChunkLimitExceeded(f"Document exceeds {MAX_CHUNKS} chunks.")
                characters += end - start
                if characters > MAX_CHUNK_CHARACTERS:
                    raise ChunkLimitExceeded(
                        f"Document exceeds {MAX_CHUNK_CHARACTERS} chunk characters."
                    )
                planned.append((section, start, end))

        # Materialize overlapping substrings only after the whole request fits both budgets.
        return tuple(
            ChunkDraft(section.ordinal, start, end, section.text[start:end])
            for section, start, end in planned
        )


_BUILTINS = {
    "fixed": WindowChunker("fixed", prefer_whitespace=False),
    "word": WindowChunker("word", prefer_whitespace=True),
}


def get_chunker(chunker_id: str = "fixed") -> WindowChunker:
    """Resolve the stable ID recorded in an index profile."""
    try:
        return _BUILTINS[chunker_id]
    except KeyError:
        raise ValueError(f"Unknown chunking strategy: {chunker_id!r}.") from None
