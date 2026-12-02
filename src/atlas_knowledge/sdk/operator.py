"""Opt-in local evaluation using the trusted runner, current grants and immutable persistence."""

import hashlib
import os
import re
import tarfile
import time
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryFile

from fastapi import HTTPException

from atlas_knowledge.evaluation.__main__ import read_object
from atlas_knowledge.evaluation.contracts import Matrix
from atlas_knowledge.evaluation.dataset import load_corpus
from atlas_knowledge.evaluation.persistence import save_run
from atlas_knowledge.evaluation.report import build_report
from atlas_knowledge.evaluation.runner import run_matrix
from atlas_knowledge.evaluation.runtime import LocalAPI, environment, environment_from_source
from atlas_knowledge.operations import AdmissionSettings

from .errors import (
    AtlasError,
    AuthenticationError,
    AuthorizationError,
    EvaluationError,
    InvalidInputError,
)
from .models import EvaluationRun, Split
from .transport import Transport

_MAX_ARCHIVE = 128 * 1024 * 1024
_MAX_UNPACKED = 512 * 1024 * 1024
_MAX_ITEM = 4 * 1024 * 1024


def _release_environment(archive: Path, expected_hash: str | None) -> dict[str, object]:
    if not expected_hash or not re.fullmatch(r"[a-f0-9]{64}", expected_hash):
        raise InvalidInputError(
            "Supply the release source archive's independently verified SHA-256."
        )
    prefix = f"atlas-knowledge-{version('atlas-knowledge')}/"
    source_prefix = prefix + "src/atlas_knowledge/"
    installed = Path(__file__).resolve().parents[1]
    expected_files = {
        str(path.relative_to(installed)): path
        for path in installed.rglob("*")
        if path.is_file() and "__pycache__" not in path.relative_to(installed).parts
    }
    lock = b""
    with archive.open("rb") as source, TemporaryFile() as stream:
        if not 0 < archive.stat().st_size <= _MAX_ARCHIVE:
            raise EvaluationError("Release source archive exceeds its size limit.")
        # Inspect a private copy of exactly the bytes authenticated by the release digest.
        checksum = hashlib.sha256()
        while block := source.read(1024 * 1024):
            if stream.tell() + len(block) > _MAX_ARCHIVE:
                raise EvaluationError("Release source archive exceeds its size limit.")
            checksum.update(block)
            stream.write(block)
        if checksum.hexdigest() != expected_hash:
            raise EvaluationError("Release source archive checksum mismatch.")
        stream.seek(0)
        with tarfile.open(fileobj=stream, mode="r|gz") as tar:
            commit = tar.pax_headers.get("comment", "")
            if not re.fullmatch(r"[a-f0-9]{40}", commit):
                raise EvaluationError("Release source archive does not identify a Git commit.")
            total = 0
            for index, member in enumerate(tar):
                total += member.size
                if index > 10000 or total > _MAX_UNPACKED:
                    raise EvaluationError("Release source archive exceeds inspection limits.")
                if not member.isfile() or not (
                    member.name == prefix + "uv.lock" or member.name.startswith(source_prefix)
                ):
                    continue
                handle = tar.extractfile(member)
                if member.size > _MAX_ITEM or handle is None:
                    raise EvaluationError("A required release source file is invalid.")
                data = handle.read(_MAX_ITEM + 1)
                if member.name == prefix + "uv.lock":
                    if lock:
                        raise EvaluationError("Release source archive repeats the lockfile.")
                    lock = data
                else:
                    path = expected_files.pop(member.name.removeprefix(source_prefix), None)
                    if path is None or path.read_bytes() != data:
                        raise EvaluationError(
                            "Installed package differs from the release source archive."
                        )
    if not lock or expected_files:
        raise EvaluationError(
            "Release archive does not contain the installed package and lockfile."
        )
    return {**environment_from_source(commit, False, lock), "source_archive_sha256": expected_hash}


class _DispatchPacer:
    """Minimum spacing between request starts in this sequential operator study."""

    def __init__(self) -> None:
        # Without synchronized operator settings, budget for the production API default.
        rpm = (
            AdmissionSettings.from_env().per_minute
            if "ATLAS_REQUESTS_PER_MINUTE" in os.environ
            else 240
        )
        self.interval = max(1 / 8, 60 / rpm)
        self.next_start: float | None = None

    def wait(self) -> None:
        now = time.monotonic()
        if self.next_start is not None and now < self.next_start:
            time.sleep(self.next_start - now)
        self.next_start = time.monotonic() + self.interval


def run_evaluation(
    transport: Transport,
    workspace: str,
    dataset: Path,
    matrix: Path,
    split: Split,
    dsn: str,
    checkout: Path | None,
    source_archive: Path | None,
    source_sha256: str | None,
    rate_card: Path | None,
) -> EvaluationRun:
    if transport.scheme != "http" or transport.host not in ("127.0.0.1", "::1"):
        raise InvalidInputError("Trusted evaluation requires a local loopback HTTP service.")
    if (
        checkout is not None
        and source_archive is not None
        or source_sha256
        and source_archive is None
    ):
        raise InvalidInputError(
            "Select a version-matched checkout or a verified release source archive."
        )
    host = "[::1]" if transport.host == "::1" else transport.host
    try:
        provenance = (
            _release_environment(source_archive, source_sha256)
            if source_archive is not None
            else environment(checkout if checkout is not None else Path.cwd())
        )
        pacer = _DispatchPacer()
        provenance["operator_min_request_interval_s"] = pacer.interval
        corpus = load_corpus(dataset)
        plan = Matrix.model_validate(read_object(matrix))
        card = read_object(rate_card) if rate_card is not None else None
        token = transport.token.get_secret_value()
        raw = run_matrix(
            corpus,
            plan,
            split,
            workspace_id=workspace,
            dsn=dsn,
            token=token,
            client=LocalAPI(
                f"http://{host}:{transport.port}", timeout=transport.timeout, before_send=pacer.wait
            ),
            environment=provenance,
        )
        raw["rate_card"] = card
        raw["report"] = build_report(raw, corpus, {}, card)
        result = EvaluationRun.model_validate(raw)
        save_run(dsn, workspace, corpus, plan, split, token, raw)
        return result
    except AtlasError:
        raise
    except HTTPException as error:
        failure: AtlasError
        if error.status_code == 401:
            failure = AuthenticationError("Evaluation authentication failed.", status=401)
        elif error.status_code == 403:
            failure = AuthorizationError("Evaluation access denied.", status=403)
        else:
            failure = EvaluationError(
                "The evaluation service rejected the run.", status=error.status_code
            )
    except Exception:
        # Original parser/database/provider errors can include credentials, DSNs or corpus contents.
        failure = EvaluationError(
            "Evaluation failed. Check operator grants, inputs, configuration and source provenance."
        )
    raise failure
