"""Operator credential changes take effect at the same auth boundary used by the API."""

import json
import stat
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials

from atlas_knowledge.presentation.access import authorize_admin, check_document, resolve_credential


def run_cli(policy: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "atlas_knowledge.credentials", "--policy", str(policy), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def bearer_from(path: Path) -> HTTPAuthorizationCredentials:
    return HTTPAuthorizationCredentials(scheme="Bearer", credentials=path.read_text().strip())


def test_issue_rotate_revoke_and_preserve_mounted_policy_mode(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    policy = tmp_path / "policy.json"
    grants = tmp_path / "grants.json"
    grants.write_text(
        json.dumps([{"workspace_id": "west", "collection_id": "rooms", "sources": ["bell"]}])
    )
    old, new = tmp_path / "old-token", tmp_path / "new-token"
    monkeypatch.setenv("ATLAS_ENVIRONMENT", "production")
    monkeypatch.setenv("ATLAS_ACCESS_FILE", str(policy))
    issue = run_cli(
        policy,
        "issue",
        "--principal",
        "operator",
        "--role",
        "admin",
        "--token-file",
        str(old),
        "--grants",
        str(grants),
    )
    assert issue.returncode == 0, issue.stderr
    auth = bearer_from(old)
    assert authorize_admin(auth) == "operator"
    assert stat.S_IMODE(policy.stat().st_mode) == stat.S_IMODE(old.stat().st_mode) == 0o600
    assert auth.credentials not in policy.read_text() + issue.stdout + issue.stderr
    assert check_document("west", "rooms", "bell", auth, write=True) == "operator"
    with pytest.raises(HTTPException) as outside:
        check_document("east", "rooms", "bell", auth)
    assert outside.value.status_code == 403
    policy.chmod(0o444)
    assert (
        run_cli(
            policy, "rotate", "--digest", issue.stdout.strip(), "--token-file", str(old)
        ).returncode
        != 0
    )
    assert authorize_admin(auth) == "operator"
    rotate = run_cli(policy, "rotate", "--digest", issue.stdout.strip(), "--token-file", str(new))
    assert rotate.returncode == 0, rotate.stderr
    assert stat.S_IMODE(policy.stat().st_mode) == 0o444
    assert (replacement := bearer_from(new)) != auth
    with pytest.raises(HTTPException) as revoked:
        resolve_credential(auth)
    assert revoked.value.status_code == 401
    assert authorize_admin(replacement) == "operator"
    assert run_cli(policy, "revoke", "--digest", rotate.stdout.strip()).returncode == 0
    with pytest.raises(HTTPException) as removed:
        resolve_credential(replacement)
    assert removed.value.status_code == 401


def test_expiry_roles_and_legacy_production_policy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import hashlib

    path = tmp_path / "access"
    monkeypatch.setenv("ATLAS_ACCESS_FILE", str(path))
    monkeypatch.setenv("ATLAS_ENVIRONMENT", "production")
    auth = HTTPAuthorizationCredentials(scheme="Bearer", credentials="fixture")
    record = {
        "principal": "operator",
        "sha256": hashlib.sha256(b"fixture").hexdigest(),
        "grants": [],
    }
    path.write_text(json.dumps({"credentials": [record]}))
    with pytest.raises(HTTPException) as invalid:
        resolve_credential(auth)
    assert invalid.value.status_code == 503
    for role in ("reader", "writer"):
        path.write_text(json.dumps({"credentials": [{**record, "role": role}]}))
        with pytest.raises(HTTPException) as ordinary:
            authorize_admin(auth)
        assert ordinary.value.status_code == 403
    path.write_text(
        json.dumps(
            {"credentials": [{**record, "role": "admin", "expires_at": "2000-01-01T00:00:00Z"}]}
        )
    )
    with pytest.raises(HTTPException) as expired:
        authorize_admin(auth)
    assert expired.value.status_code == 401
