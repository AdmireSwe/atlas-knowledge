import json
from pathlib import Path

import pytest

from atlas_knowledge.application.retrieval import EmbeddingUnavailable
from atlas_knowledge.infrastructure.embeddings import get_provider, minilm


def profile(directory: Path) -> dict[str, object]:
    return {
        "kind": "minilm",
        "model": minilm.MODEL,
        "revision": minilm.REVISION,
        "dimensions": 384,
        "model_directory": str(directory),
    }


def configure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, entry: dict[str, object]) -> None:
    config = tmp_path / "profiles.json"
    config.write_text(json.dumps({"profiles": {"encoder": entry}}))
    monkeypatch.setenv("ATLAS_EMBEDDING_PROFILES_FILE", str(config))


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("model", "other"),
        ("revision", "main"),
        ("dimensions", 256),
        ("model_directory", "relative/path"),
    ],
)
def test_transformer_profile_requires_pinned_space_and_local_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, field: str, value: str | int
) -> None:
    entry = profile(tmp_path)
    entry[field] = value
    configure(tmp_path, monkeypatch, entry)
    with pytest.raises(EmbeddingUnavailable):
        get_provider("encoder")


def test_transformer_checks_artifacts_before_loading_a_runtime(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Capability metadata is isolated so the default tests need no binary inference dependencies.
    monkeypatch.setattr(minilm, "version", lambda _: "test-version")
    configure(tmp_path, monkeypatch, profile(tmp_path))
    provider = get_provider("encoder")
    assert provider.space.model == minilm.MODEL
    assert provider.space.revision == minilm.REVISION
    assert "single-maskmean256-v1" in provider.space.provider
    assert provider.space.dimensions == 384
    (tmp_path / minilm.GRAPH).write_bytes(b"not the pinned graph")
    with pytest.raises(EmbeddingUnavailable, match="checksum"):
        provider.embed(["test"], purpose="query")
    with pytest.raises(EmbeddingUnavailable, match="bounded"):
        provider.embed(["x" * 8193], purpose="document")


def test_replacement_artifacts_of_right_size_are_rejected(tmp_path: Path) -> None:
    tokenizer = tmp_path / "tokenizer.json"
    with tokenizer.open("wb") as stream:
        stream.truncate(minilm.TOKENIZER_BYTES)
    with pytest.raises(EmbeddingUnavailable, match="checksum"):
        minilm._artifact(tokenizer, minilm.TOKENIZER_BYTES, minilm.TOKENIZER_SHA256)
