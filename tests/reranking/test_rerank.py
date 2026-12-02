from dataclasses import replace
from pathlib import Path
from typing import cast
from uuid import UUID

import pytest

from atlas_knowledge.application.answering import (
    InvalidModelOutput,
    ModelIdentity,
    ProviderUnavailable,
)
from atlas_knowledge.application.reranking import MAX_PAIRS, rerank
from atlas_knowledge.domain.retrieval import Candidate, RankedHit
from atlas_knowledge.infrastructure.reranking import LocalCrossEncoder, get_reranker

IDENTITY = ModelIdentity("fixture", "cross-encoder", "r1")


class RecordingEncoder:
    identity = IDENTITY
    max_pair_tokens = 256

    def __init__(self, scores: tuple[float, ...]) -> None:
        self.scores = scores
        self.calls: list[tuple[str, tuple[str, ...]]] = []

    def score(self, query: str, passages: tuple[str, ...]) -> tuple[float, ...]:
        self.calls.append((query, passages))
        return self.scores


def hit(index: int) -> RankedHit:
    key = UUID(int=index)
    text = f"Passage {index}."
    candidate = Candidate(
        "w",
        "c",
        f"source-{index}",
        key,
        key,
        index,
        key,
        0,
        0,
        0,
        len(text),
        2,
        text,
        {"title": "Notes"},
        "dd",
        "ff",
        0.9 / index,
    )
    return RankedHit(candidate, candidate.score, index, None)


def test_bounded_joint_scores_preserve_ranks_provenance_and_ties() -> None:
    inputs = tuple(hit(i) for i in [1, 2, 3, 4])
    encoder = RecordingEncoder((-1.5, 4.0, 4.0))
    ranked = rerank(encoder, "question?", inputs, 3)
    assert encoder.calls == [("question?", ("Passage 1.", "Passage 2.", "Passage 3."))]
    assert [r.hit for r in ranked] == [inputs[1], inputs[2], inputs[0]]
    assert [r.retrieval_rank for r in ranked] == [2, 3, 1]
    assert [r.rank for r in ranked] == [1, 2, 3]
    assert [r.score for r in ranked] == [4.0, 4.0, -1.5]
    assert ranked[0].hit is inputs[1]
    assert inputs[1].candidate.page == 2


def test_empty_hits_skip_provider() -> None:
    encoder = RecordingEncoder(())
    assert rerank(encoder, "question", (), 5) == () and encoder.calls == []


@pytest.mark.parametrize("depth", [0, MAX_PAIRS + 1, False])
def test_bad_shortlist_rejected_before_provider(depth: int) -> None:
    encoder = RecordingEncoder(())
    with pytest.raises(ValueError):
        rerank(encoder, "x", (hit(1),), depth)
    assert encoder.calls == []


@pytest.mark.parametrize("score", [None, "1", float("nan"), float("inf"), True, 10**400])
def test_malformed_provider_scores(score: object) -> None:
    with pytest.raises(InvalidModelOutput):
        rerank(RecordingEncoder((cast(float, score),)), "x", (hit(1),), 1)


def test_score_count_and_identity_mismatch() -> None:
    with pytest.raises(InvalidModelOutput):
        rerank(RecordingEncoder(()), "x", (hit(1),), 1)

    class Unstable(RecordingEncoder):
        def score(self, query: str, passages: tuple[str, ...]) -> tuple[float, ...]:
            self.identity = replace(self.identity, revision="r2")
            return self.scores

    with pytest.raises(InvalidModelOutput):
        rerank(Unstable((1.0,)), "x", (hit(1),), 1)


def test_operator_chooses_artifact_and_only_registered_alias(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ATLAS_RERANKER_MODEL_FILE", raising=False)
    with pytest.raises(ProviderUnavailable):
        get_reranker("tinybert")
    archive = tmp_path / "fixture.zip"
    monkeypatch.setenv("ATLAS_RERANKER_MODEL_FILE", str(archive))
    with pytest.raises(ProviderUnavailable):
        get_reranker(str(archive))
    archive.write_bytes(b"Wrong artifact")
    with pytest.raises(ProviderUnavailable):
        LocalCrossEncoder(IDENTITY, archive).score("x", ("brief passage",))


def test_input_limits_before_reranking() -> None:
    encoder = RecordingEncoder((1.0,))
    with pytest.raises(ValueError):
        rerank(encoder, " " * 10, (hit(1),), 1)
    with pytest.raises(ValueError):
        rerank(encoder, "x" * 4097, (hit(1),), 1)
    candidate = replace(hit(1).candidate, text="y" * 8193)
    with pytest.raises(ValueError):
        rerank(encoder, "x", (replace(hit(1), candidate=candidate),), 1)
    assert encoder.calls == []


def test_timeout_and_worker_failures_release_capacity(tmp_path: Path) -> None:
    import subprocess
    from unittest.mock import patch

    from atlas_knowledge.application.answering import InferenceTimeout

    encoder = LocalCrossEncoder(IDENTITY, tmp_path / "unused.zip")
    for failure, expected in [
        (subprocess.TimeoutExpired("worker", 1), InferenceTimeout),
        (FileNotFoundError(), ProviderUnavailable),
        (subprocess.TimeoutExpired("worker", 1), InferenceTimeout),
    ]:
        with patch("atlas_knowledge.infrastructure.reranking.subprocess.run", side_effect=failure):
            with pytest.raises(expected):
                encoder.score("where?", ("passage",))


def test_whitespace_chunk_retains_its_span_and_retrieval_rank() -> None:
    from atlas_knowledge.application.grounding import build_evidence

    first, second = hit(1), hit(2)
    spaces = " \t "
    first = replace(first, candidate=replace(first.candidate, text=spaces, end=len(spaces)))
    encoder = RecordingEncoder((-2.0, 3.0))
    ranked = rerank(encoder, "question?", (first, second), 2)
    assert encoder.calls == [("question?", (spaces, second.candidate.text))]
    assert ranked[1].hit is first and ranked[1].retrieval_rank == 1 and ranked[1].rank == 2
    evidence = build_evidence(tuple(item.hit.candidate for item in ranked), 2, 100)
    assert [item.candidate for item in evidence] == [second.candidate]


def test_x64_precision_is_bound_to_the_worker_and_model_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import subprocess
    from unittest.mock import patch

    from atlas_knowledge.infrastructure import reranking

    monkeypatch.setenv("ATLAS_RERANKER_MODEL_FILE", str(tmp_path / "model.zip"))
    monkeypatch.setattr(reranking, "version", lambda _: "test-version")
    monkeypatch.setattr("platform.machine", lambda: "x86_64")
    monkeypatch.delenv("ATLAS_RERANKER_X64_QUANT_PRECISION", raising=False)
    native = get_reranker("tinybert")
    assert native.identity.provider == (
        "joint-wordpiece-256-v1/onnxruntime-cpu@test-version/tokenizers@test-version"
    )
    monkeypatch.setenv("ATLAS_RERANKER_X64_QUANT_PRECISION", "1")
    precise = get_reranker("tinybert")
    assert precise.identity.revision == native.identity.revision
    assert "/x64-u8u8/" in precise.identity.provider
    for encoder, flag in ((native, "0"), (precise, "1")):
        with patch.object(subprocess, "run", side_effect=FileNotFoundError) as dispatch:
            with pytest.raises(ProviderUnavailable):
                encoder.score("fixture", ("fixture passage",))
            assert dispatch.call_args.args[0][-1] == flag
    monkeypatch.setenv("ATLAS_RERANKER_X64_QUANT_PRECISION", "invalid")
    with pytest.raises(ProviderUnavailable):
        get_reranker("tinybert")


def test_benchmark_emulator_is_pinned_before_execution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from atlas_knowledge.infrastructure import reranking

    emulator = tmp_path / "emulator"
    emulator.write_bytes(b"fixture")
    monkeypatch.setattr(reranking, "version", lambda _: "fixture")
    monkeypatch.setattr("platform.machine", lambda: "x86_64")
    monkeypatch.setenv("ATLAS_RERANKER_MODEL_FILE", str(tmp_path / "model.zip"))
    monkeypatch.setenv("ATLAS_BENCHMARK_TINYBERT_QEMU", str(emulator))
    monkeypatch.delenv("ATLAS_RERANKER_X64_QUANT_PRECISION", raising=False)
    native = get_reranker("tinybert")
    assert isinstance(native, LocalCrossEncoder) and native.emulator is None
    assert native.identity.provider == (
        "joint-wordpiece-256-v1/onnxruntime-cpu@fixture/tokenizers@fixture"
    )
    monkeypatch.setenv("ATLAS_RERANKER_X64_QUANT_PRECISION", "1")
    encoder = get_reranker("tinybert")
    assert "/qemu-7.2.22-Haswell-v1/" in encoder.identity.provider
    with pytest.raises(ProviderUnavailable, match="differs from its pin"):
        encoder.score("fixture", ("fixture passage",))
