"""Install ordered ATLAS database migrations atomically. Run as a module with ATLAS_DATABASE_URL."""

import hashlib
import os
import sys
from functools import cache
from importlib.resources import files

import psycopg
from psycopg.sql import SQL

from .connection import transaction

MIGRATIONS = (
    "0001_index.sql",
    "0002_lexical.sql",
    "0003_embeddings.sql",
    "0004_evaluations.sql",
    "0005_workspace.sql",
)


@cache
def schemas() -> tuple[str, ...]:
    root = files("atlas_knowledge.infrastructure.storage")
    return tuple(root.joinpath(name).read_text(encoding="utf-8") for name in MIGRATIONS)


@cache
def migration_history() -> tuple[tuple[int, str], ...]:
    return tuple(
        (version, hashlib.sha256(schema.encode("utf-8")).hexdigest())
        for version, schema in enumerate(schemas(), 1)
    )


def migrate(dsn: str) -> None:
    expected = migration_history()
    with transaction(dsn) as conn:
        # Serialize first-time table creation as well as schema changes from other processes.
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended('atlas.schema', 0))")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS atlas_schema_migration (
                version integer PRIMARY KEY,
                fingerprint text NOT NULL,
                installed_at timestamptz NOT NULL DEFAULT current_timestamp
            )
        """)
        installed = conn.execute(
            "SELECT version, fingerprint FROM atlas_schema_migration ORDER BY version"
        ).fetchall()
        if tuple(installed) != expected[: len(installed)]:
            raise RuntimeError("The installed ATLAS migration history differs from this release.")
        # Backfilling a populated installation can take longer than a single live request.
        # Keep the ordinary five-second DDL lock wait and bound each migration statement.
        conn.execute("SET LOCAL statement_timeout = '15min'")
        for version, fingerprint in expected[len(installed) :]:
            conn.execute(SQL(schemas()[version - 1]))
            conn.execute(
                "INSERT INTO atlas_schema_migration (version, fingerprint) VALUES (%s, %s)",
                (version, fingerprint),
            )


def main() -> int:
    dsn = os.environ.get("ATLAS_DATABASE_URL")
    if not dsn:
        print("Set ATLAS_DATABASE_URL to the target PostgreSQL database.", file=sys.stderr)
        return 2
    try:
        migrate(dsn)
    except psycopg.Error as error:
        print(f"PostgreSQL migration failed ({type(error).__name__}).", file=sys.stderr)
        return 1
    except RuntimeError as error:
        print(error, file=sys.stderr)
        return 1
    print(f"ATLAS index schema version {len(MIGRATIONS)} is installed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
