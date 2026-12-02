"""Public catalog pagination, historical M4 headers and current ACLs on PostgreSQL."""

import hashlib
import json
import os
import secrets
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib.resources import files
from pathlib import Path
from uuid import UUID, uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import sql
from psycopg.conninfo import make_conninfo

from atlas_knowledge.api import app
from atlas_knowledge.domain.retrieval import AuthorizedScope, CollectionGrant
from atlas_knowledge.infrastructure.storage import catalog as stored
from atlas_knowledge.infrastructure.storage import migrate
from atlas_knowledge.presentation import catalog


@dataclass
class Study:
    http: TestClient
    workspace: str
    other: str
    policy: Path
    token: str
    dsn: str

    @property
    def base(self) -> str:
        return f"/api/v1/workspaces/{self.workspace}"

    def allow(self, grants: list[tuple[str, str, list[str] | None]]) -> None:
        self.policy.write_text(
            json.dumps(
                {
                    "credentials": [
                        {
                            "sha256": hashlib.sha256(self.token.encode()).hexdigest(),
                            "principal": "catalog-fixture",
                            "role": "writer",
                            "grants": [
                                {"workspace_id": w, "collection_id": c, "sources": keys}
                                for w, c, keys in grants
                            ],
                        }
                    ]
                }
            )
        )

    def publish(
        self, workspace: str, collection: str, key: str, text: str, expected: int = 0
    ) -> None:
        resp = self.http.put(
            f"/api/v1/workspaces/{workspace}/collections/{collection}/documents/{key}",
            params={"expected_revision": expected, "size": 24, "overlap": 0},
            headers={"Content-Type": "text/plain"},
            content=text.encode(),
        )
        assert resp.status_code == 200 and resp.json()["revision"] == expected + 1


@pytest.fixture
def study(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Study]:
    dsn = os.environ["ATLAS_TEST_DATABASE_URL"]
    policy = tmp_path / "access.json"
    token = secrets.token_urlsafe(24)
    monkeypatch.setenv("ATLAS_DATABASE_URL", dsn)
    monkeypatch.setenv("ATLAS_ACCESS_FILE", str(policy))
    with TestClient(app, headers={"Authorization": "Bearer " + token}) as http:
        s = Study(http, "catalog-" + uuid4().hex, "other-" + uuid4().hex, policy, token, dsn)
        s.allow(
            [
                (s.workspace, "manuals", None),
                (s.workspace, "empty", None),
                (s.other, "manuals", None),
            ]
        )
        yield s


def test_catalog_pages_filter_sources_before_paging_and_preserve_history(study: Study) -> None:
    url = study.base + "/collections/manuals/documents"
    assert study.http.get(url).json() == {"documents": [], "next_cursor": None}
    for key in ("alpha", "beta", "gamma"):
        study.publish(study.workspace, "manuals", key, "A private note from " + key)
    study.publish(
        study.workspace, "manuals", "alpha", "The updated section has changed.", expected=1
    )
    study.publish(study.other, "manuals", "foreign", "Marker visible in the other workspace only.")
    study.allow([(study.workspace, "manuals", ["alpha"]), (study.workspace, "manuals", ["gamma"])])
    resp = study.http.get(url, params={"limit": 1})
    assert resp.status_code == 200 and resp.headers["cache-control"] == "no-store"
    first = resp.json()
    assert [r["source_key"] for r in first["documents"]] == ["alpha"]
    cursor = first["next_cursor"]
    assert isinstance(cursor, str)
    second = study.http.get(url, params={"limit": 1, "cursor": cursor}).json()
    assert [r["source_key"] for r in second["documents"]] == ["gamma"] and second[
        "next_cursor"
    ] is None
    assert (
        "private note" not in resp.text and "beta" not in resp.text and "foreign" not in resp.text
    )
    revisions = url + "/alpha/revisions"
    active = study.http.get(revisions, params={"limit": 1}).json()
    old = study.http.get(revisions, params={"cursor": active["next_cursor"]}).json()
    assert active["revisions"] == first["documents"]
    assert old["next_cursor"] is None
    a, b = active["revisions"][0], old["revisions"][0]
    assert (a["revision"], a["is_current"], b["revision"], b["is_current"]) == (2, True, 1, False)
    assert a["document_id"] == b["document_id"] and a["representation_id"] != b["representation_id"]
    assert a["version_id"] != b["version_id"]
    for row in (a, b):
        doc = study.http.get(f"{revisions}/{row['revision']}").json()
        assert row["media_type"] == doc["media_type"] and row["digest"] == doc["digest"]
        assert row["profile_fingerprint"] == doc["profile"]["fingerprint"]
        assert row["section_count"] == len(doc["sections"]) and row["chunk_count"] == len(
            doc["chunks"]
        )
    assert study.http.get(revisions, params={"cursor": "1"}).json() == {
        "revisions": [],
        "next_cursor": None,
    }
    assert study.http.get(url + "/beta/revisions").status_code == 403
    assert study.http.get(url + "/unknown/revisions").status_code == 403
    assert study.http.get(url.replace(study.workspace, study.other)).status_code == 403
    assert study.http.get(url, params={"limit": 0}).status_code == 422
    assert study.http.get(url, params={"limit": 101}).status_code == 422
    assert study.http.get(url, params={"cursor": "/"}).status_code == 422
    study.allow([(study.workspace, "manuals", None)])
    assert study.http.get(url + "/unknown/revisions").status_code == 404


def _insert_run(
    dsn: str,
    workspace: str,
    collections: list[str],
    sources: list[str],
    dataset: str,
    recorded: datetime,
    run_id: UUID | None = None,
) -> UUID:
    rid = run_id or uuid4()
    archive = json.dumps(
        {
            "run_id": str(rid),
            "workspace_id": workspace,
            "dataset_id": dataset,
            "split": "held_out",
            "started_at": "2025-01-02T03:04:05+00:00",
            "status": "completed_with_errors",
            "observations": [{"private_excerpt": "Never show result payloads in the register."}],
        }
    ).encode()
    report_digest = hashlib.sha256(archive).hexdigest()
    with psycopg.connect(dsn) as conn:
        conn.execute(
            """INSERT INTO atlas_evaluation_run
            (workspace_id,run_id,collection_ids,source_keys,recorded_at,observation_digest,
             report_digest,report_json) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
            (workspace, rid, collections, sources, recorded, report_digest, report_digest, archive),
        )
    return rid


def test_runs_apply_full_pool_before_pagination_with_stable_timestamp_ties(study: Study) -> None:
    t = datetime(2025, 1, 2, tzinfo=UTC)
    a, b = sorted([uuid4(), uuid4()])
    _insert_run(study.dsn, study.workspace, ["x", "y"], ["alpha", "omega"], "trial-A", t, a)
    _insert_run(study.dsn, study.workspace, ["x"], ["alpha"], "trial-B", t, b)
    for collections, keys in [(["x", "z"], ["alpha"]), (["x", "y"], ["unlisted"])]:
        _insert_run(
            study.dsn, study.workspace, collections, keys, "unauthorized-study", datetime.now(UTC)
        )
    _insert_run(study.dsn, study.other, ["x"], ["alpha"], "foreign-study", datetime.now(UTC), a)
    study.allow(
        [
            (study.workspace, "x", None),
            (study.workspace, "y", ["alpha"]),
            (study.workspace, "y", ["omega"]),
        ]
    )
    url = study.base + "/evaluations"
    resp = study.http.get(url, params={"limit": 1})
    assert resp.status_code == 200 and resp.headers["cache-control"] == "no-store"
    page = resp.json()
    assert len(page["runs"]) == 1 and page["runs"][0]["run_id"] == str(b)
    assert "private_excerpt" not in resp.text and "unauthorized-study" not in resp.text
    next_page = study.http.get(url, params={"cursor": page["next_cursor"], "limit": 1}).json()
    assert next_page["next_cursor"] is None and next_page["runs"][0]["run_id"] == str(a)
    assert next_page["runs"][0]["started_at"] == "2025-01-02T03:04:05+00:00"
    assert study.http.get(url.replace(study.workspace, study.other)).status_code == 403
    assert study.http.get(url, params={"cursor": "malformed"}).status_code == 422
    study.allow([(study.workspace, "x", None), (study.workspace, "y", ["alpha"])])
    assert [r["run_id"] for r in study.http.get(url).json()["runs"]] == [str(b)]
    assert study.http.get(url + f"/{a}").status_code == 404
    study.allow([(study.workspace, "x", ["another"])])
    assert study.http.get(url).json() == {"runs": [], "next_cursor": None}
    assert study.http.get(url, headers={"Authorization": "Bearer invalid"}).status_code == 401


def test_recheck_revocation_before_returning_catalog_page(
    study: Study, monkeypatch: pytest.MonkeyPatch
) -> None:
    study.publish(study.workspace, "manuals", "private", "Private source revision")
    read = stored.list_documents

    def revoke(
        dsn: str, workspace: str, grant: CollectionGrant, cursor: str | None, limit: int
    ) -> list[stored.DocumentEntry]:
        rows = read(dsn, workspace, grant, cursor, limit)
        assert rows[0].source_key == "private"
        study.allow([(study.workspace, "manuals", ["other"])])
        return rows

    monkeypatch.setattr(catalog, "list_documents", revoke)
    result = study.http.get(study.base + "/collections/manuals/documents")
    assert result.status_code == 403 and "private" not in result.text


def test_catalog_reads_with_source_only_grants_recheck_expiry(
    study: Study, monkeypatch: pytest.MonkeyPatch
) -> None:
    study.publish(study.workspace, "manuals", "note", "Private revision.")
    run = _insert_run(
        study.dsn, study.workspace, ["manuals"], ["note"], "private-study", datetime.now(UTC)
    )
    study.allow([(study.workspace, "manuals", ["note"])])
    policy = json.loads(study.policy.read_text())
    credential = policy["credentials"][0]
    credential["role"] = "reader"
    credential["grants"][0]["providers"] = {}
    study.policy.write_text(json.dumps(policy))
    docs = study.base + "/collections/manuals/documents"
    runs = study.base + "/evaluations"
    assert [row["source_key"] for row in study.http.get(docs).json()["documents"]] == ["note"]
    assert study.http.get(docs + "/note/revisions").json()["revisions"][0]["revision"] == 1
    assert study.http.get(runs + f"/{run}").status_code == 200
    assert study.http.put(docs + "/note", content=b"Denied").status_code == 403

    def expire(
        dsn: str, scope: AuthorizedScope, cursor: tuple[datetime, UUID] | None, limit: int
    ) -> list[stored.RunEntry]:
        rows = stored.list_runs(dsn, scope, cursor, limit)
        assert [row.run_id for row in rows] == [run]
        credential["expires_at"] = "2000-01-01T00:00:00Z"
        study.policy.write_text(json.dumps(policy))
        return rows

    monkeypatch.setattr(catalog, "list_runs", expire)
    result = study.http.get(runs)
    assert result.status_code == 401 and "private-study" not in result.text
    for path in (docs, docs + "/note/revisions", runs + f"/{run}"):
        assert study.http.get(path).status_code == 401


def test_upgrade_reads_existing_m4_run_without_rewriting_archived_bytes(
    study: Study,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    namespace = "catalog_" + uuid4().hex
    schema = sql.Identifier(namespace)
    dsn = make_conninfo(study.dsn, options=f"-c search_path={namespace},public")
    with psycopg.connect(study.dsn) as conn:
        conn.execute(sql.SQL("CREATE SCHEMA {}").format(schema))
    try:
        # The migration installer deliberately resolves its ledger relative to search_path.
        with psycopg.connect(dsn) as conn:
            conn.execute("""CREATE TABLE atlas_schema_migration (
                version integer PRIMARY KEY,fingerprint text NOT NULL,
                installed_at timestamptz NOT NULL DEFAULT current_timestamp)""")
            resources = files("atlas_knowledge.infrastructure.storage")
            for version, filename in enumerate(
                (
                    "0001_index.sql",
                    "0002_lexical.sql",
                    "0003_embeddings.sql",
                    "0004_evaluations.sql",
                ),
                start=1,
            ):
                schema_text = resources.joinpath(filename).read_text(encoding="utf-8")
                conn.execute(sql.SQL(schema_text))
                conn.execute(
                    "INSERT INTO atlas_schema_migration (version, fingerprint) VALUES (%s, %s)",
                    (version, hashlib.sha256(schema_text.encode("utf-8")).hexdigest()),
                )
        t = datetime(2025, 1, 5, tzinfo=UTC)
        rid = _insert_run(dsn, study.workspace, ["manuals"], ["before-m5"], "legacy-result", t)
        with psycopg.connect(dsn) as conn:
            before = conn.execute(
                "SELECT report_json, report_digest FROM atlas_evaluation_run"
            ).fetchone()
        migrate.migrate(dsn)
        migrate.migrate(dsn)
        monkeypatch.setenv("ATLAS_DATABASE_URL", dsn)
        url = study.base + "/evaluations"
        reply = study.http.get(url).json()
        assert reply["next_cursor"] is None and reply["runs"][0]["dataset_id"] == "legacy-result"
        assert reply["runs"][0]["run_id"] == str(rid)
        assert before is not None
        raw = study.http.get(f"{url}/{rid}").content
        assert raw == before[0] and hashlib.sha256(raw).hexdigest() == before[1]
    finally:
        with psycopg.connect(study.dsn) as conn:
            conn.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(schema))
