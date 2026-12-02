import os
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import sql
from psycopg.conninfo import make_conninfo

from atlas_knowledge.api import app


def test_readiness_requires_this_releases_migrated_schema(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dsn = os.getenv("ATLAS_TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("Set ATLAS_TEST_DATABASE_URL to a migrated disposable database.")
    policy = tmp_path / "policy.json"
    policy.write_text('{"credentials":[]}')
    monkeypatch.setenv("ATLAS_ACCESS_FILE", str(policy))
    monkeypatch.setenv("ATLAS_DATABASE_URL", dsn)
    schema = "probe_" + uuid4().hex
    with TestClient(app) as client, psycopg.connect(dsn, autocommit=True) as conn:
        assert client.get("/api/v1/ready").json() == {"status": "ready"}
        conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        try:
            monkeypatch.setenv(
                "ATLAS_DATABASE_URL", make_conninfo(dsn, options=f"-csearch_path={schema}")
            )
            assert client.get("/api/v1/ready").status_code == 503
            migration_table = sql.Identifier(schema, "atlas_schema_migration")
            conn.execute(
                sql.SQL("CREATE TABLE {} (version int, fingerprint text)").format(migration_table)
            )
            conn.execute(
                sql.SQL("INSERT INTO {} VALUES (1, 'incompatible')").format(migration_table)
            )
            assert client.get("/api/v1/ready").status_code == 503
            assert client.get("/api/v1/health").status_code == 200
        finally:
            conn.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))
