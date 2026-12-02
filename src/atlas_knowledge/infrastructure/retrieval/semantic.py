"""Atomic publication of model-specific vectors and exact, scoped cosine retrieval."""

import struct
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from tempfile import TemporaryFile
from typing import BinaryIO, cast
from uuid import UUID

import psycopg
from psycopg import Connection, sql
from psycopg.rows import TupleRow

from atlas_knowledge.application.embeddings import normalized_vector, validated_embedding_batch
from atlas_knowledge.application.indexing import (
    DocumentLimitExceeded,
    DocumentNotFound,
    RevisionConflict,
    StorageUnavailable,
)
from atlas_knowledge.application.retrieval import (
    EmbeddingProvider,
    EmbeddingUnavailable,
    IncompleteIndex,
)
from atlas_knowledge.domain.documents import Scope
from atlas_knowledge.domain.retrieval import AuthorizedScope, Candidate, EmbeddingSpace, Vector
from atlas_knowledge.infrastructure.storage.connection import transaction

from .eligible import CANDIDATE_COLUMNS, candidate, eligibility

# 32 M1 chunks of 8192 Unicode code points each fit within the 1 MiB provider request budget.
_DOCUMENT_BATCH = 32
MAX_STAGING_BYTES = 128 * 1024 * 1024
_SPACE_LOOKUP = sql.SQL("""SELECT id FROM atlas_embedding_space
    WHERE provider = %s AND model = %s AND revision = %s AND dimensions = %s""")


def _space_key(space: EmbeddingSpace) -> tuple[str, str, str, int]:
    return space.provider, space.model, space.revision, space.dimensions


@dataclass(frozen=True, slots=True)
class IndexBuild:
    revision: int
    representation_id: UUID
    space: EmbeddingSpace
    chunk_count: int
    reused: bool
    embedding_tokens: int | None
    inferred_chunks: int


def _active_representation(
    conn: Connection[TupleRow], scope: Scope, source: str, expected: int
) -> UUID:
    # Lock the same row used by the M1 publisher. Resolve its immutable publication only
    # after acquiring that lock, so a writer that was waiting sees the latest revision.
    row = conn.execute(
        """SELECT id, active_revision FROM atlas_document
           WHERE workspace_id = %s AND collection_id = %s AND source_key = %s FOR UPDATE""",
        (scope.workspace_id, scope.collection_id, source),
    ).fetchone()
    if row is None:
        raise DocumentNotFound("No published document in the requested scope.")
    if row[1] != expected:
        raise RevisionConflict("The active publication changed. Read it and retry.")
    publication = conn.execute(
        "SELECT representation_id FROM atlas_publication WHERE document_id = %s AND revision = %s",
        (row[0], expected),
    ).fetchone()
    if publication is None:
        raise StorageUnavailable("The active publication is unavailable.")
    return cast(UUID, publication[0])


def _input_chunks(
    conn: Connection[TupleRow], rep: UUID, space: EmbeddingSpace
) -> tuple[int, list[tuple[int, str]]]:
    # An existing immutable vector needs neither text extraction nor a provider call.
    query = sql.SQL("""
        SELECT c.ordinal, CASE WHEN e.space_id IS NULL THEN
            substring(s.text_content FROM c.start_offset + 1 FOR c.end_offset - c.start_offset) END
        FROM atlas_chunk c JOIN atlas_section s
          ON s.representation_id = c.representation_id AND s.ordinal = c.section_ordinal
        LEFT JOIN atlas_chunk_embedding e ON e.representation_id = c.representation_id
          AND e.chunk_ordinal = c.ordinal AND e.space_id = ({space})
        WHERE c.representation_id = %s ORDER BY c.ordinal
        """).format(space=_SPACE_LOOKUP)
    rows = conn.execute(query, (*_space_key(space), rep)).fetchall()
    if not rows:
        raise IncompleteIndex("The active representation contains no indexable chunks.")
    return len(rows), [(ordinal, text) for ordinal, text in rows if text is not None]


def _embed_missing(
    output: BinaryIO,
    missing: list[tuple[int, str]],
    provider: EmbeddingProvider,
    space: EmbeddingSpace,
    record: struct.Struct,
    check_access: Callable[[], None],
) -> int | None:
    total_tokens: int | None = 0
    for start in range(0, len(missing), _DOCUMENT_BATCH):
        batch = missing[start : start + _DOCUMENT_BATCH]
        if provider.space != space:
            raise EmbeddingUnavailable("Provider identity changed during the index build.")
        check_access()
        result = validated_embedding_batch(
            provider, [text for _, text in batch], purpose="document"
        )
        if total_tokens is not None:
            total_tokens = (
                None if result.input_tokens is None else total_tokens + result.input_tokens
            )
        if provider.space != space:
            raise EmbeddingUnavailable("Provider identity changed during the index build.")
        for (ordinal, _), vector in zip(batch, result.vectors, strict=True):
            try:
                output.write(record.pack(ordinal, *vector))
            except OSError as error:
                raise StorageUnavailable("Unable to stage document embeddings.") from error
    try:
        output.seek(0)
    except OSError as error:
        raise StorageUnavailable("Unable to read staged document embeddings.") from error
    return total_tokens


def _pending_vectors(
    source: BinaryIO, record: struct.Struct, rep: UUID, space_id: int, dimensions: int
) -> Iterator[tuple[UUID, int, int, int, str]]:
    try:
        while row := source.read(record.size):
            ordinal, *values = record.unpack(row)
            yield rep, ordinal, space_id, dimensions, str(values)
    except OSError as error:
        raise StorageUnavailable("Unable to read staged document embeddings.") from error


def build_index(
    dsn: str,
    scope: Scope,
    source_key: str,
    expected_revision: int,
    provider: EmbeddingProvider,
    check_access: Callable[[], None],
) -> IndexBuild:
    if type(expected_revision) is not int or expected_revision < 1:
        raise ValueError("An active positive publication revision is required.")
    check_access()
    space = provider.space
    try:
        with transaction(dsn) as conn:
            rep = _active_representation(conn, scope, source_key, expected_revision)
            count, missing = _input_chunks(conn, rep, space)
            if not missing:
                check_access()
                return IndexBuild(expected_revision, rep, space, count, True, 0, 0)

        # A document can have thousands of high-dimensional vectors. Keep at most one
        # provider batch in memory and leave no partial database state on provider failure.
        record = struct.Struct(f"!I{space.dimensions}f")
        if len(missing) * record.size > MAX_STAGING_BYTES:
            raise DocumentLimitExceeded("Document vectors exceed the build staging byte limit.")
        try:
            spool = TemporaryFile()
        except OSError as error:
            raise StorageUnavailable("Unable to create the vector staging file.") from error
        with spool as staging:
            tokens = _embed_missing(staging, missing, provider, space, record, check_access)
            check_access()
            with transaction(dsn) as conn:
                if _active_representation(conn, scope, source_key, expected_revision) != rep:
                    raise RevisionConflict("The active representation changed. Read it and retry.")
                conn.execute(
                    """INSERT INTO atlas_embedding_space (provider, model, revision, dimensions)
                       VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING""",
                    _space_key(space),
                )
                key = conn.execute(_SPACE_LOOKUP, _space_key(space)).fetchone()
                if key is None:
                    raise StorageUnavailable("The embedding space could not be resolved.")
                with conn.cursor() as cur:
                    cur.executemany(
                        """INSERT INTO atlas_chunk_embedding
                          (representation_id, chunk_ordinal, space_id, dimensions, embedding)
                          VALUES (%s, %s, %s, %s, %s::vector) ON CONFLICT DO NOTHING""",
                        _pending_vectors(staging, record, rep, key[0], space.dimensions),
                    )
                    reused = cur.rowcount == 0
                check_access()
                return IndexBuild(
                    expected_revision, rep, space, count, reused, tokens, len(missing)
                )
    except psycopg.Error as error:
        raise StorageUnavailable("The embedding index could not be built.") from error


def semantic(
    conn: Connection[TupleRow],
    scope: AuthorizedScope,
    metadata: dict[str, str],
    space: EmbeddingSpace,
    vector: Vector,
    depth: int,
) -> tuple[Candidate, ...]:
    if type(depth) is not int or not 1 <= depth <= 500:
        raise ValueError("Semantic depth must be between 1 and 500.")
    query_vector = normalized_vector(vector, space.dimensions)
    predicate, params = eligibility(scope, metadata)
    # The window sees *every* eligible chunk before ordering/limiting. A missing vector
    # elsewhere in the permitted corpus therefore blocks even a one-result query. Project
    # passage text only for winners and do both operations against one statement snapshot.
    query = sql.SQL("""
        WITH top AS MATERIALIZED (
            SELECT hit.document_id, hit.representation_id, hit.chunk_ordinal,
                   1 - (e.embedding <=> %s::vector) AS score,
                   bool_or(e.space_id IS NULL) OVER () AS incomplete
            FROM atlas_active_chunk hit LEFT JOIN atlas_chunk_embedding e
              ON e.representation_id = hit.representation_id AND e.chunk_ordinal = hit.chunk_ordinal
             AND e.space_id = ({space})
            WHERE {predicate}
            ORDER BY score DESC NULLS LAST, hit.document_id,
                     hit.representation_id, hit.chunk_ordinal
            LIMIT %s
        )
        SELECT {columns}, top.score, top.incomplete FROM top
        JOIN atlas_active_chunk hit ON hit.representation_id = top.representation_id
                                   AND hit.chunk_ordinal = top.chunk_ordinal
        ORDER BY top.score DESC NULLS LAST, top.document_id,
                 top.representation_id, top.chunk_ordinal
        """).format(space=_SPACE_LOOKUP, predicate=predicate, columns=CANDIDATE_COLUMNS)
    rows = conn.execute(
        query, (str(list(query_vector)), *_space_key(space), *params, depth)
    ).fetchall()
    if rows and rows[0][-1]:
        raise IncompleteIndex("Build the requested embedding space for all eligible chunks.")
    return tuple(candidate(row[:-1]) for row in rows)
