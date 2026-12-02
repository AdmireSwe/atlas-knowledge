"""Workspace management against the public ASGI API, live grants and real PostgreSQL."""

import hashlib
import json
import os
import re
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from fastapi.security import HTTPAuthorizationCredentials
from fastapi.testclient import TestClient

from atlas_knowledge.api import app
from atlas_knowledge.infrastructure import generation
from atlas_knowledge.presentation import documents, management
from atlas_knowledge.presentation.access import Credential, check_document, resolve_credential

type Json = dict[str, Any]


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@dataclass
class Study:
    client: TestClient
    workspace: str
    other: str
    access: Path
    models: Path

    @property
    def url(self) -> str:
        return "/api/v1/workspaces/" + self.workspace

    def get_settings(self) -> Json:
        reply = self.client.get(self.url + "/settings", headers=auth("member"))
        assert reply.status_code == 200 and reply.headers["Cache-Control"] == "no-store"
        data: Json = reply.json()
        return data


@pytest.fixture
def study(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Study]:
    workspace, other = "team-" + uuid4().hex, "room-" + uuid4().hex
    grants: list[Json] = [
        {"workspace_id": workspace, "collection_id": "maps", "sources": ["public-map"]},
        {"workspace_id": workspace, "collection_id": "maps", "sources": ["public-note"]},
        {"workspace_id": workspace, "collection_id": "inbox"},
        {"workspace_id": workspace, "collection_id": "restricted", "sources": []},
        {"workspace_id": other, "collection_id": "papers"},
    ]
    for grant in grants:
        grant["providers"] = {"embedding": ["vector"], "generation": ["writer"]}
    principal = {
        "sha256": hashlib.sha256(b"admin").hexdigest(),
        "principal": "librarian",
        "grants": grants,
        "role": "admin",
    }
    member = {
        "sha256": hashlib.sha256(b"member").hexdigest(),
        "principal": "reader",
        "role": "reader",
        "grants": grants[:3],
    }
    access = tmp_path / "access.json"
    legacy = {key: value for key, value in member.items() if key != "role"}
    legacy.update(
        principal="editor",
        sha256=hashlib.sha256(b"legacy").hexdigest(),
        grants=[{k: v for k, v in grant.items() if k != "providers"} for grant in grants[:3]],
    )
    access.write_text(json.dumps({"credentials": [principal, member, legacy]}))
    models = tmp_path / "generation.json"
    models.write_text(
        json.dumps(
            {
                "profiles": {
                    "writer": {
                        "kind": "openai-compatible",
                        "model": "private-deployment-name",
                        "revision": "revision",
                        "base_url": "https://private.example/v1",
                        "api_key_env": "PRIVATE_CREDENTIAL",
                    }
                }
            }
        )
    )
    vectors = tmp_path / "embeddings.json"
    vectors.write_text(
        json.dumps(
            {
                "profiles": {
                    "vector": {
                        "kind": "openai-compatible",
                        "model": "encoder",
                        "revision": "1",
                        "dimensions": 2,
                        "base_url": "https://private.example/v1",
                    }
                }
            }
        )
    )
    monkeypatch.setenv("ATLAS_GENERATION_PROFILES_FILE", str(models))
    monkeypatch.setenv("ATLAS_EMBEDDING_PROFILES_FILE", str(vectors))
    monkeypatch.delenv("ATLAS_RERANKER_MODEL_FILE", raising=False)
    monkeypatch.setenv("ATLAS_ACCESS_FILE", str(access))
    monkeypatch.setenv("ATLAS_DATABASE_URL", os.environ["ATLAS_TEST_DATABASE_URL"])
    with TestClient(app) as client:
        yield Study(client, workspace, other, access, models)


def test_discovery_labels_and_legacy_source_grants(study: Study) -> None:
    url = "/api/v1/session"
    assert study.client.get(url).status_code == 401
    first = study.client.get(url, headers=auth("admin"))
    assert first.status_code == 200 and first.headers["Cache-Control"] == "no-store"
    ws = {w["id"]: w for w in first.json()["workspaces"]}
    assert first.json()["principal"] == "librarian" and set(ws) == {study.workspace, study.other}
    assert re.fullmatch(r"[a-f0-9]{64}", ws[study.workspace]["scope_revision"])
    assert ws[study.workspace] == {
        "id": study.workspace,
        "name": study.workspace,
        "can_admin": True,
        "can_write": True,
        "scope_revision": ws[study.workspace]["scope_revision"],
        "collections": [{"id": k, "name": k} for k in ("inbox", "maps")],
    }
    assert ws[study.other]["can_admin"] and first.json()["role"] == "admin"
    for path in (study.url, study.url + "/collections/maps"):
        assert (
            study.client.put(path, headers=auth("member"), json={"name": "label"}).status_code
            == 403
        )
        assert (
            study.client.put(path, headers=auth("admin"), json={"name": " \t "}).status_code == 422
        )
    for target in (
        "/api/v1/workspaces/forbidden",
        study.url + "/collections/restricted",
        study.url + "/collections/ungranted",
    ):
        assert (
            study.client.put(target, headers=auth("admin"), json={"name": "label"}).status_code
            == 403
        )
    assert study.client.put(
        study.url, headers=auth("admin"), json={"name": " Cartography "}
    ).json() == {"id": study.workspace, "name": "Cartography"}
    collection = study.url + "/collections/maps"
    assert study.client.put(
        collection, headers=auth("admin"), json={"name": "City maps"}
    ).json() == {"id": "maps", "name": "City maps"}
    seen = study.client.get(url, headers=auth("member")).json()
    assert seen == {
        "principal": "reader",
        "role": "reader",
        "workspaces": [
            {
                "id": study.workspace,
                "name": "Cartography",
                "can_admin": False,
                "can_write": False,
                "scope_revision": seen["workspaces"][0]["scope_revision"],
                "collections": [
                    {"id": "inbox", "name": "inbox"},
                    {"id": "maps", "name": "City maps"},
                ],
            }
        ],
    }
    assert (
        study.client.get(collection + "/documents/confidential", headers=auth("admin")).status_code
        == 403
    )
    assert (
        study.client.get(collection + "/documents/public-map", headers=auth("admin")).status_code
        == 404
    )


def test_reader_write_denial_and_legacy_writer_role(study: Study) -> None:
    doc = study.url + "/collections/maps/documents/public-map"
    build = {"expected_revision": 1, "embedding_profile": "missing"}
    for role, expected in (("member", 403), ("legacy", 200), ("admin", 200)):
        response = study.client.put(
            doc,
            content=b"Chart.",
            headers={**auth(role), "Content-Type": "text/plain"},
        )
        assert response.status_code == expected
        # Only the legacy writer has an implicit grant for this unconfigured profile.
        index = study.client.post(doc + "/embeddings", headers=auth(role), json=build)
        assert index.status_code == (503 if role == "legacy" else 403)
    assert study.client.get(doc, headers=auth("member")).status_code == 200
    legacy = study.client.get("/api/v1/session", headers=auth("legacy")).json()
    assert legacy["role"] == "writer"
    assert all(w["can_write"] and not w["can_admin"] for w in legacy["workspaces"])
    assert (
        study.client.put(study.url, headers=auth("legacy"), json={"name": "New"}).status_code == 403
    )


def test_unknown_policy_fields_and_expired_credentials_fail_closed(study: Study) -> None:
    config = json.loads(study.access.read_text())
    admin = config["credentials"][0]
    admin["expires_at"] = "2020-01-01T00:00:00Z"
    study.access.write_text(json.dumps(config))
    for path in ("/api/v1/session", study.url + "/settings"):
        assert study.client.get(path, headers=auth("admin")).status_code == 401
    assert study.client.get("/api/v1/session", headers=auth("member")).status_code == 200
    admin["admin_workspaces"] = [study.workspace]
    study.access.write_text(json.dumps(config))
    assert study.client.get("/api/v1/session", headers=auth("member")).status_code == 503


def test_document_write_rolls_back_if_writer_role_is_revoked_before_commit(
    study: Study,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    checks = 0

    def revoke(
        workspace: str,
        collection: str,
        source: str,
        authorization: HTTPAuthorizationCredentials | None,
        *,
        write: bool = False,
    ) -> str:
        nonlocal checks
        if write:
            checks += 1
            if checks == 4:
                policy = json.loads(study.access.read_text())
                policy["credentials"][0]["role"] = "reader"
                study.access.write_text(json.dumps(policy))
        return check_document(workspace, collection, source, authorization, write=write)

    monkeypatch.setattr(documents, "check_document", revoke)
    target = study.url + "/collections/maps/documents/public-map"
    response = study.client.put(
        target, headers={**auth("admin"), "Content-Type": "text/plain"}, content=b"Chart."
    )
    assert checks == 4 and response.status_code == 403
    assert study.client.get(target, headers=auth("admin")).status_code == 404


def test_scope_revision_tracks_effective_visibility_and_is_bound_to_the_bearer(
    study: Study,
) -> None:
    config = json.loads(study.access.read_text())
    admin = config["credentials"][0]
    twin = {**admin, "sha256": hashlib.sha256(b"alternate").hexdigest()}
    config["credentials"].append(twin)

    def revisions(token: str = "admin") -> dict[str, str]:
        study.access.write_text(json.dumps(config))
        response = study.client.get("/api/v1/session", headers=auth(token))
        response.raise_for_status()
        assert "public-note" not in response.text and "public-map" not in response.text
        return {w["id"]: w["scope_revision"] for w in response.json()["workspaces"]}

    original = revisions()
    assert revisions("alternate")[study.workspace] != original[study.workspace]
    admin["grants"] = list(reversed(admin["grants"])) + [dict(admin["grants"][0])]
    assert revisions() == original
    for grant in admin["grants"]:
        if grant.get("sources") == ["public-note"]:
            grant["sources"] = []
    narrowed = revisions()
    assert narrowed[study.workspace] != original[study.workspace]
    assert narrowed[study.other] == original[study.other]
    admin["role"] = "writer"
    downgraded = revisions()
    assert downgraded[study.workspace] != narrowed[study.workspace]
    assert downgraded[study.other] != narrowed[study.other]


def test_settings_are_bounded_versioned_and_do_not_disclose_operator_secrets(study: Study) -> None:
    path = study.url + "/settings"
    initial = study.get_settings()
    assert (
        study.client.get(path, params={"collection_id": "maps"}, headers=auth("member")).json()
        == initial
    )
    assert (
        study.client.get(
            path, params={"collection_id": "restricted"}, headers=auth("admin")
        ).status_code
        == 403
    )
    expected = {
        "strategy": "lexical",
        "limit": 10,
        "embedding_profile": None,
        "generation_profile": None,
        "reranker_profile": None,
        "chunk_strategy": "fixed",
        "chunk_size": 800,
        "chunk_overlap": 0,
    }
    assert initial == {
        "revision": 0,
        "defaults": expected,
        "profiles": {"embeddings": ["vector"], "rerankers": [], "generators": ["writer"]},
    }
    assert (
        study.client.get("/api/v1/workspaces/forbidden/settings", headers=auth("admin")).status_code
        == 403
    )
    updated = {
        **expected,
        "strategy": "hybrid",
        "limit": 4,
        "embedding_profile": "vector",
        "generation_profile": "writer",
        "chunk_strategy": "word",
        "chunk_overlap": 40,
    }
    request = {"expected_revision": 0, "defaults": updated}
    assert study.client.put(path, headers=auth("member"), json=request).status_code == 403
    bad_defaults: list[Json] = [
        {"limit": 0},
        {"limit": True},
        {"strategy": "semantic", "embedding_profile": None},
        {"chunk_overlap": 800},
        {"reranker_profile": "missing"},
        {"generation_profile": "other"},
        {"base_url": "https://untrusted.example"},
        {"grants": []},
        {"admin_workspaces": []},
    ]
    for diff in bad_defaults:
        invalid = study.client.put(
            path, headers=auth("admin"), json={**request, "defaults": {**updated, **diff}}
        )
        assert invalid.status_code == 422 and "untrusted.example" not in invalid.text
    result = study.client.put(path, headers=auth("admin"), json=request)
    assert result.status_code == 200 and result.json() == {
        **initial,
        "revision": 1,
        "defaults": updated,
    }
    assert study.get_settings() == result.json()
    assert study.client.put(path, headers=auth("admin"), json=request).status_code == 409
    untouched = study.client.get(
        "/api/v1/workspaces/" + study.other + "/settings", headers=auth("admin")
    )
    assert untouched.json() == initial
    study.models.write_text('{"profiles":{}}')
    retired = study.get_settings()
    assert (
        retired["profiles"]["generators"] == []
        and retired["defaults"]["generation_profile"] is None
    )
    assert (
        study.client.put(
            path, headers=auth("admin"), json={**request, "expected_revision": 1}
        ).status_code
        == 422
    )


def test_concurrent_settings_edits_and_revocation_rollback(
    study: Study, monkeypatch: pytest.MonkeyPatch
) -> None:
    initial = study.get_settings()
    path = study.url + "/settings"

    def save(limit: int) -> int:
        return study.client.put(
            path,
            headers=auth("admin"),
            json={"expected_revision": 0, "defaults": {**initial["defaults"], "limit": limit}},
        ).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(save, (3, 5))) == [200, 409]
    current = study.get_settings()
    assert current["revision"] == 1 and current["defaults"]["limit"] in (3, 5)
    checks = 0

    def revoke(auth: HTTPAuthorizationCredentials | None) -> Credential:
        nonlocal checks
        checks += 1
        if checks == 2:
            contents = json.loads(study.access.read_text())
            contents["credentials"][0]["role"] = "reader"
            study.access.write_text(json.dumps(contents))
        return resolve_credential(auth)

    monkeypatch.setattr(management, "resolve_credential", revoke)
    denied = study.client.put(
        path,
        headers=auth("admin"),
        json={"expected_revision": 1, "defaults": {**current["defaults"], "limit": 9}},
    )
    assert denied.status_code == 403 and study.get_settings() == current


def test_per_source_model_grants_scope_settings_and_session_revision(study: Study) -> None:
    path = study.url + "/settings"
    initial = study.get_settings()
    selected = {
        **initial["defaults"],
        "strategy": "hybrid",
        "embedding_profile": "vector",
        "generation_profile": "writer",
    }
    assert (
        study.client.put(
            path,
            headers=auth("admin"),
            json={"expected_revision": 0, "defaults": selected},
        ).status_code
        == 200
    )
    config = json.loads(study.access.read_text())
    member = config["credentials"][1]
    admin = config["credentials"][0]
    for credential in (member, admin):
        maps, notes, inbox = credential["grants"][:3]
        maps["providers"] = {"embedding": ["vector"]}
        notes["providers"] = {"generation": ["writer"]}
        inbox["providers"] = {}
    study.access.write_text(json.dumps(config))

    def scope_revision() -> str:
        workspace = study.client.get("/api/v1/session", headers=auth("member")).json()[
            "workspaces"
        ][0]
        return str(workspace["scope_revision"])

    first_scope = scope_revision()
    for collection in ("maps", "inbox"):
        answer = study.client.get(
            path, params={"collection_id": collection}, headers=auth("member")
        )
        assert answer.status_code == 200
        data = answer.json()
        assert data["defaults"]["generation_profile"] is None
        if collection == "maps":
            assert data["profiles"] == initial["profiles"]
            assert data["defaults"]["strategy"] == "hybrid"
        else:
            assert data["profiles"] == {"embeddings": [], "generators": [], "rerankers": []}
            assert data["defaults"]["embedding_profile"] is None
            assert data["defaults"]["strategy"] == "lexical"
        saved = study.client.put(
            path,
            params={"collection_id": collection},
            headers=auth("admin"),
            json={"expected_revision": 1, "defaults": selected},
        )
        assert saved.status_code == 422

    # Swap the allowed purposes across sources; the independently visible alias lists do not change.
    maps, notes = member["grants"][:2]
    maps["providers"], notes["providers"] = notes["providers"], maps["providers"]
    study.access.write_text(json.dumps(config))
    assert scope_revision() != first_scope
    assert study.get_settings()["revision"] == 1

    # An empty source grant cannot contribute a model alias to discovery. Legacy credentials
    # retain development compatibility when both role and provider bindings were omitted.
    maps["sources"] = []
    study.access.write_text(json.dumps(config))
    assert study.get_settings()["profiles"]["generators"] == []
    legacy = study.client.get(path, headers=auth("legacy")).json()
    assert legacy["defaults"] == selected


def test_revoking_model_grant_prevents_commit_and_stale_settings_response(
    study: Study,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = study.url + "/settings"
    initial = study.get_settings()
    first = resolve_credential
    checks = 0

    def revoke(auth: HTTPAuthorizationCredentials | None) -> Credential:
        nonlocal checks
        checks += 1
        if checks == 2:
            config = json.loads(study.access.read_text())
            for grant in config["credentials"][0]["grants"]:
                grant["providers"] = {}
            study.access.write_text(json.dumps(config))
        return first(auth)

    monkeypatch.setattr(management, "resolve_credential", revoke)
    request = {
        "expected_revision": 0,
        "defaults": {**initial["defaults"], "generation_profile": "writer"},
    }
    policy = study.access.read_text()
    assert study.client.put(path, headers=auth("admin"), json=request).status_code == 422
    assert study.get_settings()["revision"] == 0
    study.access.write_text(policy)
    checks = 0
    denied = study.client.get(path, headers=auth("admin"))
    assert denied.status_code == 403 and "writer" not in denied.text


def test_settings_edit_rolls_back_if_policy_changes_while_loading_profiles(
    study: Study,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    initial = study.get_settings()
    original = generation.configured_aliases
    loads = 0

    def revoke_during_precommit() -> list[str]:
        nonlocal loads
        loads += 1
        if loads == 2:
            policy = json.loads(study.access.read_text())
            for grant in policy["credentials"][0]["grants"]:
                grant["providers"] = {}
            study.access.write_text(json.dumps(policy))
        return original()

    monkeypatch.setattr(generation, "configured_aliases", revoke_during_precommit)
    reply = study.client.put(
        study.url + "/settings",
        headers=auth("admin"),
        json={
            "expected_revision": 0,
            "defaults": {**initial["defaults"], "generation_profile": "writer"},
        },
    )
    assert reply.status_code == 403
    assert study.get_settings() == initial
