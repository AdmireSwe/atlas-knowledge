"""Read scoped, paginated publication and evaluation headers from PostgreSQL."""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

import psycopg
from psycopg import sql
from psycopg.rows import TupleRow, class_row
from psycopg.types.json import Jsonb

from atlas_knowledge.application.indexing import DocumentNotFound, StorageUnavailable
from atlas_knowledge.domain.retrieval import AuthorizedScope, CollectionGrant
from atlas_knowledge.infrastructure.storage.connection import transaction


@dataclass(frozen=True)
class DocumentEntry:
    source_key: str
    document_id: UUID
    version_id: UUID
    representation_id: UUID
    revision: int
    digest: str
    media_type: str
    profile_fingerprint: str
    section_count: int
    chunk_count: int
    is_current: bool


@dataclass(frozen=True)
class RunEntry:
    run_id: UUID
    dataset_id: str | None
    split: str | None
    started_at: str | None
    status: str | None
    recorded_at: datetime
    reviewed_run_id: UUID | None


@contextmanager
def _snapshot(dsn: str) -> Iterator[psycopg.Connection[TupleRow]]:
    try:
        with transaction(dsn, read_snapshot=True) as conn:
            yield conn
    except psycopg.Error:
        raise StorageUnavailable("Catalog storage is unavailable.") from None


_PUBLICATIONS = sql.SQL("""
    SELECT d.source_key, d.id AS document_id, v.id AS version_id, r.id AS representation_id,
           p.revision, v.digest, r.media_type, r.profile_fingerprint,
           (SELECT count(*) FROM atlas_section s WHERE s.representation_id=r.id) AS section_count,
           (SELECT count(*) FROM atlas_chunk c WHERE c.representation_id=r.id) AS chunk_count,
           (p.revision=d.active_revision) AS is_current
      FROM atlas_document d
      JOIN atlas_publication p ON p.document_id=d.id
      JOIN atlas_representation r ON r.id=p.representation_id
      JOIN atlas_content_version v ON v.id=r.content_version_id
     WHERE d.workspace_id=%s AND d.collection_id=%s
""")


def list_documents(
    dsn: str, workspace_id: str, grant: CollectionGrant, cursor: str | None, limit: int
) -> list[DocumentEntry]:
    sources = None if grant.sources is None else list(grant.sources)
    query = _PUBLICATIONS + sql.SQL("""
        AND p.revision=d.active_revision
        AND (%s::text[] IS NULL OR d.source_key=ANY(%s))
        AND (%s::text IS NULL OR d.source_key > %s)
        ORDER BY d.source_key LIMIT %s
    """)
    with _snapshot(dsn) as conn, conn.cursor(row_factory=class_row(DocumentEntry)) as rows:
        return rows.execute(
            query, (workspace_id, grant.collection_id, sources, sources, cursor, cursor, limit)
        ).fetchall()


def list_revisions(
    dsn: str,
    workspace_id: str,
    grant: CollectionGrant,
    source_key: str,
    cursor: int | None,
    limit: int,
) -> list[DocumentEntry]:
    if not grant.permits(source_key):
        raise DocumentNotFound("No published document at the requested scope.")
    query = _PUBLICATIONS + sql.SQL("""
        AND d.source_key=%s AND (%s::bigint IS NULL OR p.revision < %s)
        ORDER BY p.revision DESC LIMIT %s
    """)
    with _snapshot(dsn) as conn, conn.cursor(row_factory=class_row(DocumentEntry)) as rows:
        found = rows.execute(
            query, (workspace_id, grant.collection_id, source_key, cursor, cursor, limit)
        ).fetchall()
        if (
            not found
            and not conn.execute(
                """SELECT 1 FROM atlas_document WHERE workspace_id=%s AND collection_id=%s
               AND source_key=%s AND active_revision IS NOT NULL""",
                (workspace_id, grant.collection_id, source_key),
            ).fetchone()
        ):
            raise DocumentNotFound("No published document at the requested scope.")
        return found


def list_runs(
    dsn: str, scope: AuthorizedScope, cursor: tuple[datetime, UUID] | None, limit: int
) -> list[RunEntry]:
    # Each evaluated collection must cover *all* source keys, even when a failed query
    # returned no hits. Absent JSON keys deny a collection; explicit null grants all its keys.
    grants = Jsonb({grant.collection_id: grant.sources for grant in scope.grants})
    timestamp, run_id = cursor if cursor else (None, None)
    with _snapshot(dsn) as conn, conn.cursor(row_factory=class_row(RunEntry)) as rows:
        return rows.execute(
            """SELECT e.run_id, e.catalog_summary->>'dataset_id' AS dataset_id,
                      e.catalog_summary->>'split' AS split,
                      e.catalog_summary->>'started_at' AS started_at,
                      e.catalog_summary->>'status' AS status, e.recorded_at, e.reviewed_run_id
               FROM atlas_evaluation_run e CROSS JOIN (SELECT %s::jsonb AS grants) a
               WHERE e.workspace_id=%s AND NOT EXISTS (
                   SELECT 1 FROM unnest(e.collection_ids) AS required(collection_id)
                   WHERE NOT (a.grants ? required.collection_id)
                      OR (a.grants->required.collection_id <> 'null'::jsonb AND
                          NOT ((a.grants->required.collection_id) ?& e.source_keys))
               ) AND (%s::timestamptz IS NULL OR (e.recorded_at,e.run_id)<(%s,%s))
               ORDER BY e.recorded_at DESC, e.run_id DESC LIMIT %s""",
            (grants, scope.workspace_id, timestamp, timestamp, run_id, limit),
        ).fetchall()
