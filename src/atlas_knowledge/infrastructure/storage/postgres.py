"""Serialize publishers per scoped source and resolve reads through immutable representations."""

import json
import re
from collections.abc import Callable, Sequence
from typing import cast
from uuid import UUID

import psycopg
from psycopg import Connection
from psycopg.rows import TupleRow
from psycopg.types.json import Json

from atlas_knowledge.application.indexing import (
    DocumentNotFound,
    RevisionConflict,
    StorageUnavailable,
)
from atlas_knowledge.domain.documents import (
    ChunkDraft,
    IndexProfile,
    IndexSnapshot,
    ParsedSection,
    Scope,
    validate_index,
)

from .connection import transaction


def read_publication(
    conn: Connection[TupleRow], scope: Scope, source_key: str, revision: int | None
) -> IndexSnapshot:
    # Resolve the current pointer once. Later statements read the same immutable representation
    # even if a different transaction publishes a new revision between statements.
    row = conn.execute(
        """
        SELECT d.id, v.id, p.revision, v.digest, r.media_type, r.profile_json, r.id
        FROM atlas_document d
        JOIN atlas_publication p ON p.document_id = d.id
        JOIN atlas_representation r ON r.id = p.representation_id
        JOIN atlas_content_version v ON v.id = r.content_version_id
        WHERE d.workspace_id = %s AND d.collection_id = %s AND d.source_key = %s
          AND p.revision = COALESCE(%s, d.active_revision)
        """,
        (scope.workspace_id, scope.collection_id, source_key, revision),
    ).fetchone()
    if row is None:
        raise DocumentNotFound("No published document at the requested scope and revision.")
    doc_id, version_id, published_revision, digest, media_type, profile_json, rep_id = row
    profile = IndexProfile(**json.loads(profile_json))
    sections = tuple(
        ParsedSection(ordinal, text, page, metadata)
        for ordinal, text, page, metadata in conn.execute(
            """SELECT ordinal, text_content, page, metadata FROM atlas_section
               WHERE representation_id = %s ORDER BY ordinal""",
            (rep_id,),
        )
    )
    chunks = tuple(
        ChunkDraft(section, start, end, sections[section].text[start:end])
        for section, start, end in conn.execute(
            """SELECT section_ordinal, start_offset, end_offset FROM atlas_chunk
               WHERE representation_id = %s ORDER BY ordinal""",
            (rep_id,),
        )
    )
    return IndexSnapshot(
        scope=scope,
        source_key=source_key,
        document_id=doc_id,
        content_version_id=version_id,
        revision=published_revision,
        digest=digest,
        media_type=media_type,
        profile=profile,
        sections=sections,
        chunks=chunks,
    )


def _representation(
    conn: Connection[TupleRow],
    document_id: UUID,
    digest: str,
    media_type: str,
    profile: IndexProfile,
    sections: Sequence[ParsedSection],
    chunks: Sequence[ChunkDraft],
) -> UUID:
    existing = conn.execute(
        """SELECT r.id FROM atlas_content_version v
           JOIN atlas_representation r ON r.content_version_id = v.id
           WHERE v.document_id = %s AND v.digest = %s AND r.profile_fingerprint = %s""",
        (document_id, digest, profile.fingerprint),
    ).fetchone()
    if existing is not None:
        return cast(UUID, existing[0])

    conn.execute(
        """INSERT INTO atlas_content_version (id, document_id, digest)
           VALUES (gen_random_uuid(), %s, %s)
           ON CONFLICT (document_id, digest) DO NOTHING""",
        (document_id, digest),
    )
    created = conn.execute(
        """INSERT INTO atlas_representation
               (id, document_id, content_version_id, media_type, profile_fingerprint, profile_json)
           SELECT gen_random_uuid(), document_id, id, %s, %s, %s FROM atlas_content_version
           WHERE document_id = %s AND digest = %s RETURNING id""",
        (media_type, profile.fingerprint, profile.canonical_json, document_id, digest),
    ).fetchone()
    assert created is not None  # The version was inserted or found in this locked transaction.
    representation_id: UUID = created[0]
    with conn.cursor() as cur:
        cur.executemany(
            """INSERT INTO atlas_section (representation_id, ordinal, text_content, page, metadata)
               VALUES (%s, %s, %s, %s, %s)""",
            ((representation_id, s.ordinal, s.text, s.page, Json(s.metadata)) for s in sections),
        )
        cur.executemany(
            """INSERT INTO atlas_chunk
                   (representation_id, ordinal, section_ordinal, start_offset, end_offset)
               VALUES (%s, %s, %s, %s, %s)""",
            (
                (representation_id, ordinal, c.section_ordinal, c.start, c.end)
                for ordinal, c in enumerate(chunks)
            ),
        )
    return representation_id


class PostgresIndexStore:
    def __init__(self, dsn: str, *, before_commit: Callable[[], object] | None = None) -> None:
        self._dsn = dsn
        self._before_commit = before_commit

    def read(self, scope: Scope, source_key: str, revision: int | None = None) -> IndexSnapshot:
        try:
            with transaction(self._dsn) as conn:
                return read_publication(conn, scope, source_key, revision)
        except psycopg.Error as error:
            raise StorageUnavailable("The index could not be read.") from error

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
        if type(expected_revision) is not int or expected_revision < 0:
            raise ValueError("Expected revision must be a nonnegative integer.")
        if not re.fullmatch(r"[a-f0-9]{64}", digest):
            raise ValueError("The digest must be a lowercase hexadecimal SHA-256.")
        if not source_key.strip() or not media_type.strip():
            raise ValueError("A source key and media type are required.")
        sections, chunks = tuple(sections), tuple(chunks)
        validate_index(sections, chunks)
        try:
            with transaction(self._dsn) as conn:
                key = (scope.workspace_id, scope.collection_id, source_key)
                conn.execute(
                    """INSERT INTO atlas_document (id, workspace_id, collection_id, source_key)
                       VALUES (gen_random_uuid(), %s, %s, %s)
                       ON CONFLICT (workspace_id, collection_id, source_key) DO NOTHING""",
                    key,
                )
                locked = conn.execute(
                    """SELECT id, active_revision FROM atlas_document
                       WHERE workspace_id = %s AND collection_id = %s AND source_key = %s
                       FOR UPDATE""",
                    key,
                ).fetchone()
                assert locked is not None  # Source handles are immutable and never deleted.
                document_id, active_revision = locked
                if active_revision is not None:
                    current = conn.execute(
                        """SELECT v.digest, r.profile_fingerprint FROM atlas_publication p
                           JOIN atlas_representation r ON r.id = p.representation_id
                           JOIN atlas_content_version v ON v.id = r.content_version_id
                           WHERE p.document_id = %s AND p.revision = %s""",
                        (document_id, active_revision),
                    ).fetchone()
                    if current == (digest, profile.fingerprint):
                        return read_publication(conn, scope, source_key, active_revision)
                if (active_revision or 0) != expected_revision:
                    raise RevisionConflict(
                        "The source changed. Read the current revision and retry."
                    )
                representation_id = _representation(
                    conn, document_id, digest, media_type, profile, sections, chunks
                )
                revision = expected_revision + 1
                conn.execute(
                    """INSERT INTO atlas_publication (document_id, revision, representation_id)
                       VALUES (%s, %s, %s)""",
                    (document_id, revision, representation_id),
                )
                conn.execute(
                    "UPDATE atlas_document SET active_revision = %s WHERE id = %s",
                    (revision, document_id),
                )
                snapshot = read_publication(conn, scope, source_key, revision)
                if self._before_commit is not None:
                    self._before_commit()
                return snapshot
        except psycopg.Error as error:
            raise StorageUnavailable("The index could not be published.") from error
