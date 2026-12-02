"""Drive the public CLI and SDK together through a local wire fixture."""

import io
import json
import stat
import sys
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

from atlas_knowledge.cli import main

_SESSION = {
    "principal": "analyst",
    "role": "reader",
    "workspaces": [
        {
            "id": "demo",
            "name": "Reading room",
            "can_admin": False,
            "can_write": False,
            "scope_revision": "test-revision",
            "collections": [{"id": "manuals", "name": "Field notes"}],
        }
    ],
}


@dataclass
class Wire:
    status: int = 200
    delay: float = 0.0
    reply: dict[str, Any] = field(default_factory=lambda: dict(_SESSION))
    requests: list[tuple[str, str, str | None, bytes]] = field(default_factory=list)
    url: str = ""


@pytest.fixture
def wire(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Wire]:
    data = Wire()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            pass

        def do_GET(self) -> None:
            raw = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            data.requests.append((self.command, self.path, self.headers.get("Authorization"), raw))
            if data.delay:
                time.sleep(data.delay)
            self.send_response(data.status)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            try:
                self.wfile.write(json.dumps(data.reply).encode())
            except BrokenPipeError:
                pass

        do_POST = do_GET
        do_PUT = do_GET

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, args=(0.03,), daemon=True)
        thread.start()
        data.url = f"http://127.0.0.1:{server.server_port}"
        for key in ("ATLAS_TOKEN_FILE", "ATLAS_TIMEOUT", "ATLAS_DATABASE_URL"):
            monkeypatch.delenv(key, raising=False)
        monkeypatch.setenv("ATLAS_TOKEN", "fixture-bearer")
        monkeypatch.setenv("ATLAS_API_URL", data.url)
        monkeypatch.setenv("ATLAS_CONFIG", str(tmp_path / "atlas.json"))
        try:
            yield data
        finally:
            server.shutdown()
            thread.join()


def test_session_and_navigation_use_live_grants(
    wire: Wire, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["--json", "session"]) == 0
    assert json.loads(capsys.readouterr().out) == _SESSION
    assert main(["collections", "--workspace", "demo"]) == 0
    text = capsys.readouterr().out
    assert "manuals" in text and "Field notes" in text
    assert main(["--json", "collections", "--workspace", "closed"]) == 4
    captured = capsys.readouterr()
    assert captured.out == "" and json.loads(captured.err)["error"] == "authorization"
    assert wire.requests == [("GET", "/api/v1/session", "Bearer fixture-bearer", b"")] * 3


def test_private_configuration_and_credential_precedence(
    wire: Wire,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    override = tmp_path / "override.token"
    override.write_text("flag-token\n")
    override.chmod(0o600)
    config = tmp_path / "private" / "config.json"
    assert (
        main(
            ["--config", str(config), "--token-file", str(override), "--json", "auth", "configure"]
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out) == {"configured": True}
    assert stat.S_IMODE(config.stat().st_mode) == 0o600 and "flag-token" in config.read_text()
    monkeypatch.setenv("ATLAS_CONFIG", str(config))
    assert main(["session"]) == 0 and wire.requests[-1][2] == "Bearer fixture-bearer"
    monkeypatch.delenv("ATLAS_TOKEN")
    assert main(["session"]) == 0 and wire.requests[-1][2] == "Bearer flag-token"
    size = len(wire.requests)
    assert main(["--api-url", "https://invalid.example", "session"]) == 2
    assert len(wire.requests) == size
    monkeypatch.setenv("ATLAS_TOKEN_FILE", str(override))
    monkeypatch.setenv("ATLAS_TOKEN", "ambiguous-token")
    assert main(["session"]) == 2
    assert main(["--token-file", str(override), "session"]) == 0
    output = capsys.readouterr()
    assert "flag-token" not in output.out + output.err and "ambiguous-token" not in output.err
    override.chmod(0o644)
    assert main(["--token-file", str(override), "session"]) == 2
    override.chmod(0o600)
    link = tmp_path / "symlink"
    link.symlink_to(override)
    assert main(["--token-file", str(link), "session"]) == 2
    config.chmod(0o644)
    assert main(["--token-file", str(override), "session"]) == 2


def test_piped_token_constraints_and_private_parser_errors(
    wire: Wire,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(b"pipe-secret\n")))
    assert main(["--token-stdin", "session"]) == 0
    assert wire.requests[-1][2] == "Bearer pipe-secret"
    assert main(["--token-stdin", "citation", "-"]) == 2
    assert (
        main(["--token-stdin", "search", "-", "--workspace", "demo", "--collection", "maps"]) == 2
    )
    assert main(["--json", "--token", "private-argument", "session"]) == 2
    assert "private-argument" not in capsys.readouterr().err
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(b"a\nb\n")))
    assert main(["--token-stdin", "session"]) == 2
    for invalid in ("0", "121", "nan", "inf", "-1"):
        assert main(["--timeout", invalid, "session"]) == 2
    assert len(wire.requests) == 1


@pytest.mark.parametrize(
    ("http", "exit_code", "category"),
    [
        (400, 2, "invalid_input"),
        (401, 3, "authentication"),
        (403, 4, "authorization"),
        (404, 5, "not_found"),
        (409, 6, "conflict"),
        (413, 2, "invalid_input"),
        (415, 2, "invalid_input"),
        (422, 2, "invalid_input"),
        (429, 7, "rate_limit"),
        (502, 9, "provider"),
        (504, 8, "timeout"),
    ],
)
def test_sdk_http_exit_codes_and_error_redaction(
    wire: Wire,
    capsys: pytest.CaptureFixture[str],
    http: int,
    exit_code: int,
    category: str,
) -> None:
    wire.status = http
    wire.reply = {"message": "fixture-bearer private-document", "code": "private-query"}
    assert main(["--json", "session"]) == exit_code
    captured = capsys.readouterr()
    assert captured.out == "" and json.loads(captured.err)["error"] == category
    assert all(
        value not in captured.err
        for value in ("fixture-bearer", "private-document", "private-query")
    )
    assert len(wire.requests) == 1


def test_failed_ingest_is_sent_once_and_escaped_for_output(
    wire: Wire,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    source = tmp_path / "notes.txt"
    source.write_bytes(b"fixture-private-contents")
    wire.status = 409
    args = [
        "ingest",
        str(source),
        "--workspace",
        "demo",
        "--collection",
        "maps",
        "--source",
        "note",
        "--expected-revision",
        "2",
    ]
    assert main(args) == 6
    assert len(wire.requests) == 1
    method, path, auth, body = wire.requests[0]
    assert method == "PUT" and auth == "Bearer fixture-bearer" and body == source.read_bytes()
    parsed = urlsplit(path)
    assert parsed.path == "/api/v1/workspaces/demo/collections/maps/documents/note"
    assert parse_qs(parsed.query)["expected_revision"] == ["2"]
    captured = capsys.readouterr()
    assert "fixture-private-contents" not in captured.err + captured.out
    wire.status = 200
    wire.reply = {**_SESSION, "principal": "reader\x1b[2J\u202e"}
    assert main(["session"]) == 0
    assert "\x1b" not in capsys.readouterr().out


def test_request_validation_and_operator_checks_are_local(wire: Wire, tmp_path: Path) -> None:
    assert (
        main(
            [
                "search",
                "query",
                "--workspace",
                "demo",
                "--collection",
                "maps",
                "--strategy",
                "semantic",
            ]
        )
        == 2
    )
    assert (
        main(["search", "query", "--workspace", "demo", "--collection", "maps", "--filter", "bad"])
        == 2
    )
    assert main(["citation", str(tmp_path / "missing.json")]) == 2
    assert main(["citation", "-", "--claim", "0"]) == 2
    assert (
        main(
            [
                "evaluations",
                "run",
                "--workspace",
                "study",
                "--matrix",
                "m",
                "--split",
                "development",
                "--dataset",
                "d",
            ]
        )
        == 2
    )
    assert not wire.requests


def test_transport_deadline_and_origin_validation(
    wire: Wire, capsys: pytest.CaptureFixture[str]
) -> None:
    for origin in ("", "http://example.test", "https://name:private-url-secret@example.test"):
        assert main(["--json", "--api-url", origin, "session"]) == 2
    assert not wire.requests
    wire.delay = 0.2
    assert main(["--json", "--timeout", "0.05", "session"]) == 8
    outputs = capsys.readouterr()
    assert outputs.out == "" and "private-url-secret" not in outputs.err
    assert json.loads(outputs.err.splitlines()[-1])["error"] == "timeout"


def test_private_query_from_stdin_never_appears_in_diagnostics(
    wire: Wire,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    wire.status = 403
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(b"private map notes\n")))
    assert main(["--json", "search", "-", "--workspace", "demo", "--collection", "maps"]) == 4
    assert json.loads(wire.requests[0][-1])["query"] == "private map notes"
    diagnostic = capsys.readouterr()
    assert diagnostic.out == "" and "private map notes" not in diagnostic.err
