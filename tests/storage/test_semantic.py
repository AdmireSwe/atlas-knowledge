"""Exercise real PostgreSQL vector storage with an explicitly controlled provider fixture."""

import hashlib
import os
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier
from typing import Literal
from uuid import UUID, uuid4

import psycopg
import pytest

from atlas_knowledge.application.indexing import (
    DocumentLimitExceeded,
    DocumentNotFound,
    RevisionConflict,
)
from atlas_knowledge.application.retrieval import EmbeddingUnavailable, IncompleteIndex
from atlas_knowledge.domain.documents import ChunkDraft, IndexProfile, ParsedSection, Scope
from atlas_knowledge.domain.retrieval import (
    AuthorizedScope,
    CollectionGrant,
    EmbeddingBatch,
    EmbeddingSpace,
    Vector,
)
from atlas_knowledge.infrastructure.retrieval.semantic import build_index, semantic
from atlas_knowledge.infrastructure.storage import PostgresIndexStore


@pytest.fixture
def dsn() -> str:
    return os.environ["ATLAS_TEST_DATABASE_URL"]


def permit() -> None:
    pass


class DirectionFixture:
    def __init__(
        self, revision: str = "1", on_call: Callable[[], None] = permit, *, dimensions: int = 2
    ) -> None:
        self.space = EmbeddingSpace("direction-fixture", "directions", revision, dimensions)
        self.calls: list[tuple[str, ...]] = []
        self.on_call = on_call

    def embed(
        self, texts: Sequence[str], *, purpose: Literal["query", "document"]
    ) -> EmbeddingBatch:
        assert purpose == "document"
        self.calls.append(tuple(texts))
        self.on_call()
        values = {"east": (1.0, 0.0), "northeast": (1.0, 1.0), "north": (0.0, 1.0)}
        padding = (0.0,) * (self.space.dimensions - 2)
        return EmbeddingBatch(self.space, tuple(values[t] + padding for t in texts))


def publish(dsn: str, scope: Scope, key: str, texts: tuple[str, ...], revision: int = 0) -> UUID:
    snapshot = PostgresIndexStore(dsn).publish(
        scope,
        key,
        hashlib.sha256(";".join(texts).encode()).hexdigest(),
        IndexProfile("fixture", "1", "whole-section", "1", {}),
        tuple(ParsedSection(i, t, i + 1, {"direction": t}) for i, t in enumerate(texts)),
        tuple(ChunkDraft(i, 0, len(t), t) for i, t in enumerate(texts)),
        revision,
        media_type="text/plain",
    )
    return snapshot.document_id


def allowed(scope: Scope, *keys: str) -> AuthorizedScope:
    return AuthorizedScope(scope.workspace_id, (CollectionGrant(scope.collection_id, keys),))


def test_exact_cosine_eligibility_filter_completeness_and_reuse(dsn: str) -> None:
    scope = Scope(uuid4().hex, "charts")
    provider = DirectionFixture()
    document = publish(dsn, scope, "allowed", ("northeast", "north", "east", "east"))
    publish(dsn, scope, "hidden", ("east",))
    publish(dsn, Scope(uuid4().hex, "charts"), "allowed", ("east",))
    result = build_index(dsn, scope, "allowed", 1, provider, permit)
    assert result.chunk_count == 4 and not result.reused
    assert build_index(dsn, scope, "allowed", 1, provider, permit).reused
    assert provider.calls == [("northeast", "north", "east", "east")]
    grant = allowed(scope, "allowed")
    with psycopg.connect(dsn) as conn:
        hits = semantic(conn, grant, {}, provider.space, (2.0, 0.0), 4)
        assert [h.chunk_ordinal for h in hits] == [2, 3, 0, 1]
        assert [h.score for h in hits] == pytest.approx((1, 1, 2**-0.5, 0))
        assert all(
            h.document_id == document and h.representation_id == result.representation_id
            for h in hits
        )
        assert [(h.page, h.metadata, h.text[h.start : h.end]) for h in hits[-2:]] == [
            (1, {"direction": "northeast"}, "northeast"),
            (2, {"direction": "north"}, "north"),
        ]
        assert semantic(conn, grant, {}, provider.space, (2.0, 0.0), 1) == hits[:1]
        widened = allowed(scope, "allowed", "hidden")
        with pytest.raises(IncompleteIndex):
            semantic(conn, widened, {}, provider.space, (2.0, 0.0), 1)
        assert semantic(conn, widened, {"direction": "north"}, provider.space, (2.0, 0.0), 1) == (
            hits[-1],
        )
        assert (
            semantic(conn, grant, {"direction": "elsewhere"}, provider.space, (2.0, 0.0), 1) == ()
        )
        assert (
            semantic(
                conn, AuthorizedScope(scope.workspace_id, ()), {}, provider.space, (2.0, 0.0), 1
            )
            == ()
        )
        new = DirectionFixture("2")
        with pytest.raises(IncompleteIndex):
            semantic(conn, grant, {}, new.space, (1.0, 0.0), 1)
        assert not build_index(dsn, scope, "allowed", 1, new, permit).reused
        assert semantic(conn, grant, {}, new.space, (1.0, 0.0), 4) == hits


@pytest.mark.parametrize(
    "bad", [(0.0, 0.0), (float("nan"), 1.0), (1.0,), (1e300, 1.0), (0.0, 1e-100)]
)
def test_invalid_query_vector_rejected(dsn: str, bad: Vector) -> None:
    with psycopg.connect(dsn) as conn, pytest.raises(EmbeddingUnavailable):
        semantic(conn, AuthorizedScope("missing", ()), {}, DirectionFixture().space, bad, 1)


def test_conflicting_active_publication_even_after_revert(dsn: str) -> None:
    scope = Scope(uuid4().hex, "maps")
    publish(dsn, scope, "atlas", ("east",))

    def interleave() -> None:
        publish(dsn, scope, "atlas", ("north",), 1)
        publish(dsn, scope, "atlas", ("east",), 2)

    provider = DirectionFixture(on_call=interleave)
    with pytest.raises(RevisionConflict):
        build_index(dsn, scope, "atlas", 1, provider, permit)
    with psycopg.connect(dsn) as conn, pytest.raises(IncompleteIndex):
        semantic(conn, allowed(scope, "atlas"), {}, provider.space, (1.0, 0.0), 1)
    with pytest.raises(RevisionConflict):
        build_index(dsn, scope, "atlas", 1, provider, permit)
    with pytest.raises(DocumentNotFound):
        build_index(dsn, scope, "absent", 3, provider, permit)
    assert provider.calls == [("east",)]


def test_revoked_authority_rolls_back_all_batches(dsn: str) -> None:
    scope = Scope(uuid4().hex, "maps")
    publish(dsn, scope, "atlas", ("east",) * 33)
    provider = DirectionFixture()
    checks = 0

    def revoke_before_commit() -> None:
        nonlocal checks
        checks += 1
        if checks == 5:
            raise PermissionError("Grant removed")

    with pytest.raises(PermissionError):
        build_index(dsn, scope, "atlas", 1, provider, revoke_before_commit)
    assert [len(call) for call in provider.calls] == [32, 1]
    with psycopg.connect(dsn) as conn, pytest.raises(IncompleteIndex):
        semantic(conn, allowed(scope, "atlas"), {}, provider.space, (1.0, 0.0), 1)
    assert not build_index(dsn, scope, "atlas", 1, provider, permit).reused


def test_same_revision_concurrent_builders(dsn: str) -> None:
    scope = Scope(uuid4().hex, "concurrency")
    publish(dsn, scope, "atlas", ("north", "east"))
    barrier = Barrier(2, timeout=10)

    def wait_for_peer() -> None:
        barrier.wait()

    def build() -> bool:
        result = build_index(
            dsn, scope, "atlas", 1, DirectionFixture(on_call=wait_for_peer), permit
        )
        assert result.inferred_chunks == 2 and result.embedding_tokens is None
        return result.reused

    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [pool.submit(build) for _ in range(2)]
        assert sorted(job.result() for job in jobs) == [False, True]


@pytest.mark.parametrize("short_batch_tokens", [None, 0, 7])
def test_embedding_input_meter_covers_every_inferred_batch(
    dsn: str, short_batch_tokens: int | None
) -> None:
    class Metered(DirectionFixture):
        def embed(
            self, texts: Sequence[str], *, purpose: Literal["query", "document"]
        ) -> EmbeddingBatch:
            batch = super().embed(texts, purpose=purpose)
            return replace(batch, input_tokens=100 if len(texts) == 32 else short_batch_tokens)

    scope = Scope(uuid4().hex, "metering")
    publish(dsn, scope, "map", ("east",) * 33)
    provider = Metered()
    result = build_index(dsn, scope, "map", 1, provider, permit)
    assert result.inferred_chunks == 33 and not result.reused
    expected = None if short_batch_tokens is None else 100 + short_batch_tokens
    assert result.embedding_tokens == expected
    reused = build_index(dsn, scope, "map", 1, provider, permit)
    assert reused.reused and (reused.inferred_chunks, reused.embedding_tokens) == (0, 0)
    assert [len(call) for call in provider.calls] == [32, 1]


def test_partial_repair_and_database_integrity(dsn: str) -> None:
    scope = Scope(uuid4().hex, "manual-repair")
    provider = DirectionFixture(uuid4().hex)
    doc = publish(dsn, scope, "map", ("east", "north"))
    with psycopg.connect(dsn) as conn:
        resolved = conn.execute(
            """SELECT representation_id FROM atlas_publication
               WHERE document_id = %s AND revision = 1""",
            (doc,),
        ).fetchone()
        assert resolved
        rep = resolved[0]
        registered = conn.execute(
            """INSERT INTO atlas_embedding_space(provider,model,revision,dimensions)
               VALUES (%s,%s,%s,2) RETURNING id""",
            (provider.space.provider, provider.space.model, provider.space.revision),
        ).fetchone()
        assert registered
        sid = registered[0]
        insert = """INSERT INTO atlas_chunk_embedding
          (representation_id,chunk_ordinal,space_id,dimensions,embedding)
          VALUES (%s,%s,%s,%s,%s::vector)"""
        conn.execute(insert, (rep, 0, sid, 2, "[1,0]"))
        for dims, vec in [(2, "[0,0]"), (3, "[1,0,0]"), (2, "[1,0,0]")]:
            with pytest.raises(psycopg.IntegrityError), conn.transaction():
                conn.execute(insert, (rep, 1, sid, dims, vec))
        with pytest.raises(psycopg.IntegrityError), conn.transaction():
            conn.execute(
                "UPDATE atlas_chunk_embedding SET embedding='[0,1]' WHERE representation_id=%s",
                (rep,),
            )
        with pytest.raises(psycopg.IntegrityError), conn.transaction():
            conn.execute("UPDATE atlas_embedding_space SET revision='other' WHERE id=%s", (sid,))
        with pytest.raises(IncompleteIndex):
            semantic(conn, allowed(scope, "map"), {}, provider.space, (1.0, 0.0), 1)
    result = build_index(dsn, scope, "map", 1, provider, permit)
    assert result.chunk_count == 2 and not result.reused
    assert result.inferred_chunks == 1
    assert provider.calls == [("north",)]
    with psycopg.connect(dsn) as conn:
        assert [
            h.text for h in semantic(conn, allowed(scope, "map"), {}, provider.space, (1.0, 0.0), 2)
        ] == ["east", "north"]


def test_provider_error_has_no_partial_effect(dsn: str) -> None:
    scope = Scope(uuid4().hex, "atomic")
    doc = publish(dsn, scope, "map", ("east",) * 33)
    provider = DirectionFixture()

    def failure() -> None:
        if len(provider.calls) == 2:
            raise EmbeddingUnavailable("Fixture provider failed in the second batch")

    provider.on_call = failure
    with pytest.raises(EmbeddingUnavailable):
        build_index(dsn, scope, "map", 1, provider, permit)
    with psycopg.connect(dsn) as conn:
        row = conn.execute(
            """SELECT count(*) FROM atlas_chunk_embedding e
            JOIN atlas_publication p ON p.representation_id=e.representation_id
            WHERE p.document_id=%s""",
            (doc,),
        ).fetchone()
        assert row == (0,)


def test_staging_budget_checked_before_provider_calls(
    dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    scope = Scope(uuid4().hex, "staging")
    publish(dsn, scope, "atlas", ("east", "north"))
    # Each staged record has a four-byte ordinal and two float32 values.
    monkeypatch.setattr("atlas_knowledge.infrastructure.retrieval.semantic.MAX_STAGING_BYTES", 23)
    provider = DirectionFixture()
    with pytest.raises(DocumentLimitExceeded, match="staging byte limit"):
        build_index(dsn, scope, "atlas", 1, provider, permit)
    assert provider.calls == []


def test_publications_use_vectors_for_only_their_current_representation(dsn: str) -> None:
    scope = Scope(uuid4().hex, "archives")
    provider = DirectionFixture()
    publish(dsn, scope, "map", ("east",))
    original = build_index(dsn, scope, "map", 1, provider, permit)
    publish(dsn, scope, "map", ("north",), 1)
    with psycopg.connect(dsn) as conn, pytest.raises(IncompleteIndex):
        semantic(conn, allowed(scope, "map"), {}, provider.space, (1.0, 0.0), 1)
    updated = build_index(dsn, scope, "map", 2, provider, permit)
    assert updated.representation_id != original.representation_id
    publish(dsn, scope, "map", ("east",), 2)
    restored = build_index(dsn, scope, "map", 3, provider, permit)
    assert restored.reused and restored.representation_id == original.representation_id
    assert provider.calls == [("east",), ("north",)]
    with psycopg.connect(dsn) as conn:
        hits = semantic(conn, allowed(scope, "map"), {}, provider.space, (1.0, 0.0), 10)
        assert [(hit.text, hit.revision) for hit in hits] == [("east", 3)]


def test_distinct_dimensions_and_deterministic_interdocument_ties(dsn: str) -> None:
    scope = Scope(uuid4().hex, "dimensions")
    ids = []
    names = ("alpha", "beta")
    first, second = DirectionFixture(), DirectionFixture(dimensions=3)
    grant = allowed(scope, *names)
    for key in names:
        ids.append(publish(dsn, scope, key, ("east",)))
        build_index(dsn, scope, key, 1, first, permit)
    with psycopg.connect(dsn) as conn, pytest.raises(IncompleteIndex):
        semantic(conn, grant, {}, second.space, (1.0, 0.0, 0.0), 2)
    for key in names:
        build_index(dsn, scope, key, 1, second, permit)
    with psycopg.connect(dsn) as conn:
        for provider, vector in ((first, (1.0, 0.0)), (second, (1.0, 0.0, 0.0))):
            hits = semantic(conn, grant, {}, provider.space, vector, 2)
            assert [hit.document_id for hit in hits] == sorted(ids)
            assert semantic(conn, grant, {}, provider.space, vector, 1) == hits[:1]


def test_revocation_prevents_second_outbound_batch(dsn: str) -> None:
    scope = Scope(uuid4().hex, "access")
    publish(dsn, scope, "map", ("north",) * 33)
    provider = DirectionFixture()

    def permit_until_first_dispatch() -> None:
        if provider.calls:
            raise PermissionError("Grant removed after first batch")

    with pytest.raises(PermissionError):
        build_index(dsn, scope, "map", 1, provider, permit_until_first_dispatch)
    assert [len(call) for call in provider.calls] == [32]
    with psycopg.connect(dsn) as conn, pytest.raises(IncompleteIndex):
        semantic(conn, allowed(scope, "map"), {}, provider.space, (1.0, 0.0), 1)
