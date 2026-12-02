"""Parse and chunk one validated source, then publish its complete index atomically."""

from collections.abc import Callable

from atlas_knowledge.application.indexing import Chunker, DocumentParser, IndexStore
from atlas_knowledge.application.observation import measured
from atlas_knowledge.domain.documents import IndexProfile, IndexSnapshot, IngestSource, JsonObject


@measured("ingestion")
def ingest(
    source: IngestSource,
    parser: DocumentParser,
    chunker: Chunker,
    configuration: JsonObject,
    store: IndexStore,
    expected_revision: int,
    *,
    before_publish: Callable[[], object] | None = None,
) -> IndexSnapshot:
    profile = IndexProfile(
        parser.parser_id,
        parser.version,
        chunker.chunker_id,
        chunker.version,
        {"media_type": source.media_type, "chunking": configuration},
    )
    sections = parser.parse(source)
    chunks = chunker.chunk(sections, configuration)
    if before_publish is not None:
        before_publish()
    return store.publish(
        source.scope,
        source.source_key,
        source.digest,
        profile,
        sections,
        chunks,
        expected_revision,
        media_type=source.media_type,
    )
