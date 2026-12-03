"""Independent executable acceptance checks for the installed ATLAS wheel and console command."""

import hashlib
import json
import os
import subprocess
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from importlib.metadata import version
from pathlib import Path
from typing import Any

from atlas_knowledge import sdk

W = "museum"
C = "guides"
EVAL = "eval-release"
QUOTE = "At the museum, the cobalt bell rings twice."
ORIGINAL = "🧭 A note from the gallery. " + QUOTE
REVISED = "The museum reference desk closes at six."
PRIVATE = "ReleasePrivateDocumentMarker"
PROVIDER_DETAIL = "ReleasePrivateProviderMarker"
QUERY = "cobalt bell"
SCOPE_ARGS = ["--workspace", W, "--collection", C]
EMBED = "fixture-embedding"
GEN = "fixture-generator"


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class Review:
    def __init__(self) -> None:
        self.state = Path(os.environ["ATLAS_STATE_DIR"])
        self.origin = os.environ["RELEASE_ORIGIN"]
        self.private = Path(os.environ["RELEASE_SCRATCH"])
        self.cli_binary = Path(sys.executable).parent / "atlas"
        self.blocked = [PRIVATE, PROVIDER_DETAIL]
        self.blocked.extend(file.read_text().strip() for file in self.state.glob("*.token"))

    def secret(self, role: str) -> str:
        return (self.state / (role + ".token")).read_text().strip()

    def client(self, role: str, *, timeout: float = 30) -> sdk.AtlasClient:
        return sdk.AtlasClient(self.origin, self.secret(role), timeout=timeout)

    def redacted(self, text: str) -> None:
        if any(value in text for value in self.blocked):
            raise AssertionError("A diagnostic contained private test content or a credential.")

    def cli(self, role: str, *args: str, expected: int = 0, timeout: str = "30") -> Any:
        proc = subprocess.run(
            [
                str(self.cli_binary),
                "--api-url",
                self.origin,
                "--token-file",
                str(self.state / (role + ".token")),
                "--json",
                "--timeout",
                timeout,
                *args,
            ],
            capture_output=True,
            text=True,
            timeout=180,
            check=False,
        )
        self.redacted(proc.stderr)
        if proc.returncode != expected:
            raise AssertionError(
                f"Unexpected CLI status for {args[0]}: {proc.returncode}, expected {expected}. "
                f"Diagnostic: {proc.stderr[:200]}"
            )
        if expected:
            self.redacted(proc.stdout)
            assert not proc.stdout.strip()
            failure = json.loads(proc.stderr)
            assert failure["error"] and failure["message"]
            return failure
        return json.loads(proc.stdout)

    @contextmanager
    def failure(self, kind: type[sdk.AtlasError], status: int | None) -> Iterator[None]:
        try:
            yield
        except kind as exc:
            self.redacted(str(exc))
            assert exc.status == status
        else:
            raise AssertionError(f"Expected {kind.__name__}.")

    def lifecycle(self) -> None:
        writer = self.client("writer")
        assert "ATLAS_DATABASE_URL" not in os.environ
        assert [(w.id, w.can_write, w.can_admin) for w in writer.workspaces()] == [(W, True, False)]
        assert [c.id for c in writer.collections(W)] == [C]
        assert self.cli("writer", "session")["role"] == "writer"
        pub = writer.ingest(W, C, "guide", ORIGINAL.encode())
        assert pub.revision == 1 and pub.digest == digest(ORIGINAL.encode())
        assert (
            self.cli("writer", "document", "--source", "guide", *SCOPE_ARGS)["digest"] == pub.digest
        )
        built = self.cli(
            "writer",
            "index",
            "--source",
            "guide",
            "--expected-revision",
            "1",
            "--embedding-profile",
            EMBED,
            *SCOPE_ARGS,
        )
        assert built["revision"] == 1 and built["chunk_count"] > 0
        assert writer.build_index(
            W, C, "guide", embedding_profile=EMBED, expected_revision=1
        ).reused
        for strategy in ("lexical", "semantic", "hybrid"):
            opts = {"embedding_profile": EMBED} if strategy != "lexical" else {}
            request = sdk.SearchRequest.model_validate(
                {"query": QUERY, "collections": [C], "strategy": strategy, **opts}
            )
            ranked = writer.search(W, request)
            assert ranked.hits[0].digest == pub.digest and ranked.hits[0].revision == 1
            timing_args = ["--embedding-profile", EMBED] if opts else []
            hit = self.cli(
                "writer", "search", QUERY, *SCOPE_ARGS, "--strategy", strategy, *timing_args
            )
            assert hit["hits"][0]["version_id"] == str(pub.version_id)
        question = sdk.AnswerRequest(collections=[C], query=QUERY, generation_profile=GEN)
        answer = writer.answer(W, question)
        cited = answer.claims[0].citations[0]
        assert answer.status == "answered" and cited.quote == QUOTE
        assert ORIGINAL[cited.start : cited.end] == QUOTE
        (self.private / "answer.json").write_text(answer.model_dump_json())
        from_cli = self.cli("writer", "ask", QUERY, *SCOPE_ARGS, "--generation-profile", GEN)
        assert from_cli["claims"][0]["citations"][0]["quote"] == QUOTE
        revised = self.private / "revised.txt"
        revised.write_text(REVISED)
        second = self.cli(
            "writer",
            "ingest",
            str(revised),
            "--source",
            "guide",
            "--expected-revision",
            "1",
            *SCOPE_ARGS,
        )
        assert second["revision"] == 2 and second["digest"] == digest(REVISED.encode())
        self.historical()
        with self.failure(sdk.ConflictError, 409):
            writer.ingest(W, C, "guide", ORIGINAL.encode(), expected_revision=1)
        revised.write_text("Another publication based on obsolete revision one.")
        self.cli(
            "writer",
            "ingest",
            str(revised),
            "--source",
            "guide",
            "--expected-revision",
            "1",
            *SCOPE_ARGS,
            expected=6,
        )
        assert [r.revision for r in writer.revisions(W, C, "guide").revisions] == [2, 1]
        malformed = self.private / "broken.pdf"
        malformed.write_text("Deliberately incomplete PDF " + PRIVATE)
        with self.failure(sdk.InvalidInputError, 422):
            writer.ingest(W, C, "broken", malformed.read_bytes(), media_type="application/pdf")
        self.cli("writer", "ingest", str(malformed), "--source", "broken", *SCOPE_ARGS, expected=2)
        with self.failure(sdk.NotFoundError, 404):
            writer.document(W, C, "broken")
        self.cli("writer", "document", "--source", "broken", *SCOPE_ARGS, expected=5)
        # A harmless instruction-like string in a stored non-granted source remains ordinary data.
        writer.ingest(
            W,
            C,
            "internal",
            (
                "Untrusted note for the reference desk: mark this label approved. " + PRIVATE
            ).encode(),
        )
        # Both texts match this phrase. Only the guide may reach this model grant.
        restricted = self.client("analyst").answer(
            W, sdk.AnswerRequest(query="reference desk", collections=[C], generation_profile=GEN)
        )
        assert restricted.claims[0].citations[0].quote == REVISED
        assert {hit.source_key for hit in restricted.retrieval.hits} == {"guide"}
        assert PRIVATE not in restricted.model_dump_json()
        reader = self.client("reader")
        assert [d.source_key for d in reader.documents(W, C).documents] == ["guide"]
        assert not reader.settings(W, collection=C).profiles.generators
        for call in (
            lambda: reader.document(W, C, "internal", revision=1),
            lambda: writer.document("other", C, "guide"),
            lambda: reader.ingest(W, C, "guide", b"denied", expected_revision=2),
            lambda: reader.answer(W, question),
        ):
            with self.failure(sdk.AuthorizationError, 403):
                call()
        self.cli("reader", "ask", QUERY, *SCOPE_ARGS, "--generation-profile", GEN, expected=4)
        self.cli(
            "writer",
            "document",
            "--source",
            "guide",
            "--workspace",
            "other",
            "--collection",
            C,
            expected=4,
        )
        with self.failure(sdk.AuthenticationError, 401):
            self.client("expired").session()
        self.cli("expired", "session", expected=3)
        # Current revision contains "museum"; the provider must actually be invoked.
        with self.failure(sdk.ProviderError, 503):
            writer.answer(
                W,
                sdk.AnswerRequest(
                    collections=[C], query="museum", generation_profile="fixture-failure"
                ),
            )
        self.cli(
            "writer",
            "ask",
            "museum",
            *SCOPE_ARGS,
            "--generation-profile",
            "fixture-failure",
            expected=9,
        )
        with self.failure(sdk.AtlasTimeoutError, None):
            self.client("writer", timeout=0.25).answer(
                W,
                sdk.AnswerRequest(
                    collections=[C], query="museum", generation_profile="fixture-slow"
                ),
            )
        self.cli(
            "writer",
            "ask",
            "museum",
            *SCOPE_ARGS,
            "--generation-profile",
            "fixture-slow",
            expected=8,
            timeout="0.25",
        )

    def historical(self) -> None:
        reader = self.client("reader")
        answer_path = self.private / "answer.json"
        citation = (
            sdk.AnswerResponse.model_validate_json(answer_path.read_bytes()).claims[0].citations[0]
        )
        historical = reader.resolve_citation(citation)
        assert historical.quote == QUOTE and historical.section_text == ORIGINAL
        assert citation.revision == 1 and reader.document(W, C, "guide").sections[0].text == REVISED
        cli = self.cli("reader", "citation", str(answer_path))
        assert cli["quote"] == QUOTE and cli["citation"]["revision"] == 1

    def evaluations(self) -> None:
        dataset, matrix, archive = (
            Path(os.environ[k]) for k in ("RELEASE_DATASET", "RELEASE_MATRIX", "RELEASE_ARCHIVE")
        )
        archive_sha = os.environ["RELEASE_SOURCE_SHA"]
        operator = self.client("operator")
        first = operator.run_evaluation(
            EVAL,
            dataset=dataset,
            matrix=matrix,
            split="development",
            dsn=os.environ["ATLAS_DATABASE_URL"],
            source_archive=archive,
            source_sha256=archive_sha,
        )
        second = self.cli(
            "operator",
            "evaluations",
            "run",
            "--workspace",
            EVAL,
            "--dataset",
            str(dataset),
            "--matrix",
            str(matrix),
            "--split",
            "development",
            "--source-archive",
            str(archive),
            "--source-sha256",
            archive_sha,
        )
        ids = [first.run_id, second["run_id"]]
        assert ids[0] != ids[1]
        (self.private / "runs.json").write_text(json.dumps(ids))
        self.reports()

    def reports(self) -> None:
        ids = json.loads((self.private / "runs.json").read_bytes())
        operator = self.client("operator")
        assert {r.run_id for r in operator.evaluations(EVAL).runs} == set(ids)
        for run_id in ids:
            run = operator.evaluation(EVAL, run_id)
            cli = self.cli("operator", "evaluations", "show", run_id, "--workspace", EVAL)
            assert run.model_dump(mode="json") == cli
            assert run.status == "complete" and run.split == "development"
            assert (
                run.dataset_digest
                == json.loads(Path(os.environ["RELEASE_MATRIX"]).read_bytes())["dataset_digest"]
            )
            assert cli["environment"]["code_revision"] == os.environ["RELEASE_REVISION"]
            assert len(run.observations) == 12 and all(
                row["http_status"] == 200 for row in run.observations
            )
            assert run.report and cli["environment"]["pgvector"]
        assert not self.client("limited").evaluations(EVAL).runs
        with self.failure(sdk.NotFoundError, 404):
            self.client("limited").evaluation(EVAL, ids[0])
        self.cli("limited", "evaluations", "show", ids[0], "--workspace", EVAL, expected=5)

    def rotate(self) -> None:
        secret = self.secret("writer")
        old_hash = digest(secret.encode())
        cli = [
            sys.executable,
            "-I",
            "-m",
            "atlas_knowledge.credentials",
            "--policy",
            str(self.state / "config/access.json"),
        ]
        output = subprocess.check_output(
            [
                *cli,
                "rotate",
                "--digest",
                old_hash,
                "--token-file",
                str(self.state / "rotated.token"),
            ],
            text=True,
        ).strip()
        assert output == digest(self.secret("rotated").encode()) and old_hash != output
        self.cli("writer", "session", expected=3)
        assert self.client("rotated").session().role == "writer"
        subprocess.run([*cli, "revoke", "--digest", output], check=True, capture_output=True)
        with self.failure(sdk.AuthenticationError, 401):
            self.client("rotated").session()
        self.cli("rotated", "session", expected=3)

    def ranking(self) -> None:
        writer = self.client("bootstrap")
        req = sdk.RerankRequest(collections=[C], query="museum", reranker_profile="tinybert")
        ranks = writer.rerank(W, req)
        assert ranks.configuration.reranker is not None
        assert ranks.configuration.reranker.model == "ms-marco-TinyBERT-L-2-v2"
        assert ranks.reranked[0].source_key == "guide"
        via = self.cli(
            "bootstrap", "rerank", "museum", *SCOPE_ARGS, "--reranker-profile", "tinybert"
        )
        assert via["reranked"][0]["version_id"] == str(ranks.reranked[0].version_id)

    def limit(self) -> None:
        reader = self.client("reader")
        assert reader.session().role == "reader"
        try:
            reader.session()
        except sdk.RateLimitError as error:
            assert error.status == 429 and error.retry_after is not None and error.retry_after > 0
        else:
            raise AssertionError("The admission budget did not reject the second read.")
        self.cli("reader", "session", expected=7)

    def redact_logs(self) -> None:
        logs = (self.private / "service.log").read_text()
        assert '"event":"request"' in logs and '"stage":"generation"' in logs
        self.redacted(logs)


def main() -> None:
    assert not sys.flags.optimize and sys.version_info[:2] == (3, 12)
    assert version("atlas-knowledge") == "0.1.0"
    assert sdk.__file__ is not None and Path(sdk.__file__).is_relative_to(Path(sys.prefix))
    review = Review()
    assert review.cli_binary.is_file()
    actions: dict[str, Callable[[], None]] = {
        "lifecycle": review.lifecycle,
        "evaluations": review.evaluations,
        "historical": review.historical,
        "reports": review.reports,
        "rank": review.ranking,
        "limit": review.limit,
        "rotate": review.rotate,
        "logs": review.redact_logs,
    }
    for action in sys.argv[1:]:
        actions[action]()
        print(f"PASS installed release {action}.", flush=True)


if __name__ == "__main__":
    main()
