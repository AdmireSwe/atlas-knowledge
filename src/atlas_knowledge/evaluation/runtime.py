"""Non-secret execution provenance from the runner's checkout and machine."""

import hashlib
import json as json_module
import os
import platform
import subprocess
import tomllib
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from importlib.metadata import distributions
from pathlib import Path
from typing import Any
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from atlas_knowledge.presentation.search import PRE_INFERENCE_REJECTION_HEADER


def environment(repo: Path) -> dict[str, object]:
    commit = subprocess.check_output(
        ["git", "-C", str(repo), "rev-parse", "HEAD"], text=True
    ).strip()
    changes = subprocess.check_output(
        [
            "git",
            "-C",
            str(repo),
            "status",
            "--porcelain",
            "--",
            "src",
            "scripts",
            "pyproject.toml",
            "uv.lock",
        ],
        text=True,
    )
    return environment_from_source(commit, bool(changes.strip()), (repo / "uv.lock").read_bytes())


def environment_from_source(commit: str, dirty: bool, lock: bytes) -> dict[str, object]:
    """Identify the measured checkout or an independently verified release archive."""
    packages = {
        p["name"].lower().replace("_", "-") for p in tomllib.loads(lock.decode())["package"]
    }
    cpuinfo = Path("/proc/cpuinfo")
    cpu = platform.processor()
    if cpuinfo.is_file():
        cpu = next(
            (
                line.split(":", 1)[1].strip()
                for line in cpuinfo.read_text().splitlines()
                if line.startswith("model name")
            ),
            cpu,
        )
    return {
        "code_revision": commit,
        "code_dirty": dirty,
        "uv_lock_sha256": hashlib.sha256(lock).hexdigest(),
        "started_utc": datetime.now(UTC).isoformat(),
        "python": platform.python_version(),
        "os": platform.system(),
        "kernel": platform.release(),
        "architecture": platform.machine(),
        "cpu": cpu,
        "logical_cpus": os.cpu_count(),
        "ram_bytes": os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE"),
        "packages": {
            d.metadata["Name"]: d.version
            for d in distributions()
            if d.metadata["Name"] and d.metadata["Name"].lower().replace("_", "-") in packages
        },
    }


@dataclass(frozen=True)
class Reply:
    status_code: int
    payload: bytes
    headers: dict[str, str] = field(default_factory=dict)

    def json(self) -> Any:
        return json_module.loads(self.payload)


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


class LocalAPI:
    """The operator process and the ATLAS API share an access file and a local database."""

    def __init__(
        self, base: str, *, timeout: float = 155, before_send: Callable[[], None] | None = None
    ) -> None:
        u = urlsplit(base)
        if (
            u.scheme != "http"
            or u.hostname not in {"127.0.0.1", "::1"}
            or u.username
            or u.password
            or u.path not in ("", "/")
            or u.query
            or u.fragment
        ):
            raise ValueError("Select a loopback ATLAS API origin.")
        self.timeout = timeout
        self.before_send = before_send
        self.base = base.rstrip("/")
        self.opener = build_opener(ProxyHandler({}), _NoRedirect)

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        json: object = None,
        content: bytes | None = None,
        follow_redirects: bool = False,
        params: dict[str, Any] | None = None,
    ) -> Reply:
        from urllib.parse import urlencode

        if follow_redirects:
            raise ValueError("Evaluation credentials cannot follow redirects.")
        if not url.startswith("/") or url.startswith("//") or "?" in url and params:
            raise ValueError("Invalid ATLAS route.")
        fields = dict(headers or {})
        if json is not None:
            content = json_module.dumps(json, allow_nan=False).encode()
            fields["Content-Type"] = "application/json"
        if params:
            url += "?" + urlencode(params)
        request = Request(self.base + url, data=content, headers=fields, method=method)
        if self.before_send is not None:
            self.before_send()
        try:
            response = self.opener.open(request, timeout=self.timeout)
        except HTTPError as exc:
            response = exc
        with response:
            payload = response.read(32 * 1024 * 1024 + 1)
            if len(payload) > 32 * 1024 * 1024:
                raise ValueError("The evaluation API response exceeds the byte limit.")
            rejection = response.headers.get(PRE_INFERENCE_REJECTION_HEADER)
            admission = {PRE_INFERENCE_REJECTION_HEADER: rejection} if rejection else {}
            return Reply(response.status, payload, admission)
