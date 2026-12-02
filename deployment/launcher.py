"""Entrypoint for the runtime API or the one-shot database installation job."""

import os
import sys
from pathlib import Path

import psycopg
from psycopg import sql

from atlas_knowledge.infrastructure.storage.migrate import MIGRATIONS, migrate


def install(dsn: str) -> None:
    migrate(dsn)
    with psycopg.connect(dsn) as conn:
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended('atlas.db_roles', 0))")
        for role, filename in (
            ("atlas_api", "api_db_password"),
            ("atlas_evaluator", "evaluator_db_password"),
        ):
            password = (Path("/run/secrets") / filename).read_text().strip()
            if len(password) < 32:
                raise ValueError("Invalid database credential")
            if not conn.execute("SELECT 1 FROM pg_roles WHERE rolname=%s", (role,)).fetchone():
                conn.execute(sql.SQL("CREATE ROLE {} LOGIN").format(sql.Identifier(role)))
            conn.execute(
                sql.SQL("ALTER ROLE {} PASSWORD {}").format(
                    sql.Identifier(role), sql.Literal(password)
                )
            )
        conn.execute("REVOKE ALL ON DATABASE atlas FROM PUBLIC")
        conn.execute("GRANT CONNECT ON DATABASE atlas TO atlas_api, atlas_evaluator")
        conn.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC")
        conn.execute("GRANT USAGE ON SCHEMA public TO atlas_api, atlas_evaluator")
        conn.execute("GRANT SELECT ON ALL TABLES IN SCHEMA public TO atlas_api, atlas_evaluator")
        conn.execute(
            """GRANT INSERT ON atlas_document, atlas_content_version, atlas_representation,
               atlas_section, atlas_chunk, atlas_publication, atlas_chunk_embedding,
               atlas_embedding_space TO atlas_api"""
        )
        conn.execute(
            "GRANT UPDATE (active_revision) ON atlas_document TO atlas_api, atlas_evaluator"
        )
        # The M5 console migration can ship separately. Apply its narrow write grants only
        # after migrate() has verified the entire installed history against this release.
        if "0005_workspace.sql" in MIGRATIONS:
            conn.execute(
                "GRANT INSERT ON atlas_workspace_label, atlas_collection_label, "
                "atlas_workspace_defaults TO atlas_api"
            )
            conn.execute(
                "GRANT UPDATE (name) ON atlas_workspace_label, atlas_collection_label TO atlas_api"
            )
            conn.execute(
                "GRANT UPDATE (revision, settings) ON atlas_workspace_defaults TO atlas_api"
            )
        conn.execute("GRANT INSERT ON atlas_evaluation_run TO atlas_evaluator")
        conn.execute("GRANT USAGE ON ALL SEQUENCES IN SCHEMA public TO atlas_api")


def main(command: str) -> None:
    os.environ["PGPASSWORD"] = Path("/run/secrets/db_password").read_text().strip()
    if command == "install":
        install(os.environ["ATLAS_DATABASE_URL"])
        print("Installed migrations and API database grants.")
    elif command == "serve":
        import subprocess

        subprocess.run([sys.executable, "-m", "atlas_knowledge.operations"], check=True)
        os.execvp(
            "uvicorn",
            [
                "uvicorn",
                "atlas_knowledge.api:app",
                "--host",
                "0.0.0.0",
                "--port",
                "8000",
                "--no-access-log",
                "--no-server-header",
                "--no-proxy-headers",
            ],
        )
    else:
        raise ValueError("Unknown command")


if __name__ == "__main__":
    try:
        main(sys.argv[1])
    except Exception as error:
        sys.exit(f"Service initialization failed ({type(error).__name__}).")
