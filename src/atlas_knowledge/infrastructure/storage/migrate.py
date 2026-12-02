"""Install the M1 database schema atomically. Run as a module with ATLAS_DATABASE_URL."""

import hashlib
import os
import sys
from importlib.resources import files

import psycopg
from psycopg.sql import SQL

from .connection import transaction


def migrate(dsn: str) -> None:
    migration = files("atlas_knowledge.infrastructure.storage").joinpath("0001_index.sql")
    schema = migration.read_text(encoding="utf-8")
    fingerprint = hashlib.sha256(schema.encode("utf-8")).hexdigest()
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
        if installed:
            if installed != [(1, fingerprint)]:
                raise RuntimeError("The installed ATLAS schema differs from this migration.")
            return
        conn.execute(SQL(schema))
        conn.execute(
            "INSERT INTO atlas_schema_migration (version, fingerprint) VALUES (1, %s)",
            (fingerprint,),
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
    print("ATLAS index schema version 1 is installed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
