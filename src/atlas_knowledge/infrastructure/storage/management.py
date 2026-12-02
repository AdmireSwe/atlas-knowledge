"""Read and update workspace UI metadata independently of operator-granted access."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

import psycopg
from psycopg.rows import TupleRow
from psycopg.types.json import Jsonb

from atlas_knowledge.application.indexing import RevisionConflict, StorageUnavailable

from .connection import transaction


@contextmanager
def _metadata(dsn: str) -> Iterator[psycopg.Connection[TupleRow]]:
    try:
        with transaction(dsn) as conn:
            yield conn
    except psycopg.Error as error:
        raise StorageUnavailable("Workspace metadata storage is unavailable.") from error


def names(dsn: str, scopes: list[tuple[str, str]]) -> list[tuple[str, str, str, str]]:
    """Only request label rows for grant pairs belonging to this credential."""
    if not scopes:
        return []
    with _metadata(dsn) as conn:
        return conn.execute(
            """SELECT g.workspace, COALESCE(w.name, g.workspace),
                      g.collection, COALESCE(c.name, g.collection)
               FROM unnest(%s::text[], %s::text[]) AS g(workspace, collection)
               LEFT JOIN atlas_workspace_label w ON w.workspace_id = g.workspace
               LEFT JOIN atlas_collection_label c
                 ON c.workspace_id = g.workspace AND c.collection_id = g.collection
               ORDER BY g.workspace COLLATE "C", g.collection COLLATE "C" """,
            ([w for w, _ in scopes], [c for _, c in scopes]),
        ).fetchall()


def label(
    dsn: str, workspace: str, collection: str | None, name: str, recheck: Callable[[], None]
) -> None:
    with _metadata(dsn) as conn:
        if collection is None:
            conn.execute(
                """INSERT INTO atlas_workspace_label (workspace_id, name) VALUES (%s, %s)
                   ON CONFLICT (workspace_id) DO UPDATE SET name = EXCLUDED.name""",
                (workspace, name),
            )
        else:
            conn.execute(
                """INSERT INTO atlas_collection_label (workspace_id, collection_id, name)
                   VALUES (%s, %s, %s) ON CONFLICT (workspace_id, collection_id)
                   DO UPDATE SET name = EXCLUDED.name""",
                (workspace, collection, name),
            )
        recheck()


def defaults(dsn: str, workspace: str) -> tuple[int, dict[str, Any]] | None:
    with _metadata(dsn) as conn:
        record = conn.execute(
            "SELECT revision, settings FROM atlas_workspace_defaults WHERE workspace_id = %s",
            (workspace,),
        ).fetchone()
        return (record[0], record[1]) if record is not None else None


def update_defaults(
    dsn: str, workspace: str, expected: int, values: dict[str, Any], recheck: Callable[[], None]
) -> int:
    with _metadata(dsn) as conn:
        if expected == 0:
            row = conn.execute(
                """INSERT INTO atlas_workspace_defaults (workspace_id, revision, settings)
                   VALUES (%s, 1, %s) ON CONFLICT DO NOTHING RETURNING revision""",
                (workspace, Jsonb(values)),
            ).fetchone()
        else:
            row = conn.execute(
                """UPDATE atlas_workspace_defaults SET revision = revision + 1, settings = %s
                   WHERE workspace_id = %s AND revision = %s RETURNING revision""",
                (Jsonb(values), workspace, expected),
            ).fetchone()
        recheck()
        if row is None:
            raise RevisionConflict("Workspace defaults have changed. Reload them and retry.")
        return int(row[0])
