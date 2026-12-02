"""Publications from M1 are searchable by their exact visible chunk spans."""

import hashlib
import os
from collections.abc import Iterator
from importlib.resources import files
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo

from atlas_knowledge.domain.documents import (
    ChunkDraft,
    IndexProfile,
    IndexSnapshot,
    JsonObject,
    ParsedSection,
    Scope,
)
from atlas_knowledge.domain.retrieval import AuthorizedScope, CollectionGrant
from atlas_knowledge.infrastructure.retrieval.eligible import CANDIDATE_COLUMNS, eligibility
from atlas_knowledge.infrastructure.retrieval.lexical import LEXICAL_SELECT, lexical
from atlas_knowledge.infrastructure.storage import PostgresIndexStore
from atlas_knowledge.infrastructure.storage.migrate import migrate

PROFILE = IndexProfile("plain", "1", "fixture", "1", {})


@pytest.fixture
def dsn() -> str:
    return os.environ["ATLAS_TEST_DATABASE_URL"]


@pytest.fixture
def private_schema(dsn: str) -> Iterator[str]:
    namespace = "lexical_" + uuid4().hex
    schema = sql.Identifier(namespace)
    with psycopg.connect(dsn) as conn:
        conn.execute(sql.SQL("CREATE SCHEMA {}").format(schema))
    try:
        yield make_conninfo(dsn, options=f"-c search_path={namespace},public")
    finally:
        with psycopg.connect(dsn) as conn:
            conn.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(schema))


def publish(
    store: PostgresIndexStore,
    scope: Scope,
    key: str,
    parts: tuple[str, ...],
    metadata: JsonObject,
    expected: int = 0,
) -> IndexSnapshot:
    text = " ".join(parts)
    chunks = []
    offset = 0
    for part in parts:
        chunks.append(ChunkDraft(0, offset, offset + len(part), part))
        offset += len(part) + 1
    return store.publish(
        scope,
        key,
        hashlib.sha256(text.encode()).hexdigest(),
        PROFILE,
        (ParsedSection(0, text, page=4, metadata=metadata),),
        chunks,
        expected,
        media_type="text/plain",
    )


def test_retrieval_scopes_metadata_and_source_locators(dsn: str) -> None:
    scope = Scope(str(uuid4()), "legal")
    other = Scope(str(uuid4()), "legal")
    archive = Scope(scope.workspace_id, "archive")
    store = PostgresIndexStore(dsn)
    publish(store, scope, "open", ("oldneedle evidence",), {"category": "blue"})
    actual = publish(
        store, scope, "open", ("Préface 📖", "Zephyr guidance"), {"category": "blue"}, 1
    )
    publish(store, scope, "private", ("zephyr " * 20,), {"category": "blue"})
    publish(store, scope, "filtered", ("zephyr " * 20,), {"category": "red"})
    publish(store, other, "open", ("zephyr " * 20,), {"category": "blue"})
    publish(store, archive, "open", ("zephyr " * 20,), {"category": "blue"})
    permitted = AuthorizedScope(
        scope.workspace_id, (CollectionGrant("legal", ("open", "filtered")),)
    )
    with psycopg.connect(dsn) as conn:
        hits = lexical(conn, permitted, {"category": "blue"}, "ZEPHYR", 1)
        assert len(hits) == 1
        hit = hits[0]
        assert (hit.workspace_id, hit.collection_id, hit.source_key) == (
            scope.workspace_id,
            "legal",
            "open",
        )
        assert (hit.document_id, hit.content_version_id, hit.revision) == (
            actual.document_id,
            actual.content_version_id,
            2,
        )
        assert (hit.chunk_ordinal, hit.section_ordinal, hit.page) == (1, 0, 4)
        assert (hit.start, hit.end, hit.text) == (
            actual.chunks[1].start,
            actual.chunks[1].end,
            actual.chunks[1].text,
        )
        assert (hit.digest, hit.profile_fingerprint, hit.metadata) == (
            actual.digest,
            PROFILE.fingerprint,
            {"category": "blue"},
        )
        assert hit.score > 0
        assert lexical(conn, permitted, {}, "oldneedle", 5) == ()
        assert lexical(conn, permitted, {}, "préface zephyr", 5) == ()
        assert lexical(conn, AuthorizedScope(scope.workspace_id, ()), {}, "zephyr", 5) == ()


def test_ties_and_plaintext_query_semantics(dsn: str) -> None:
    scope = Scope(str(uuid4()), "catalogue")
    store = PostgresIndexStore(dsn)
    a = publish(store, scope, "a", ("the forecast code42",), {"edition": "2"})
    b = publish(store, scope, "b", ("the forecast code42",), {"edition": "2"})
    publish(store, scope, "c", ("the forecast code42",), {"edition": 2})
    allowed = AuthorizedScope(scope.workspace_id, (CollectionGrant("catalogue", None),))
    with psycopg.connect(dsn) as conn:
        ties = lexical(conn, allowed, {"edition": "2"}, "THE code42", 2)
        assert [hit.document_id for hit in ties] == sorted((a.document_id, b.document_id))
        assert ties[0].score == ties[1].score
        assert lexical(conn, allowed, {"edition": "2"}, "THE code42", 1) == ties[:1]
        assert lexical(conn, allowed, {}, "forecasting", 2) == ()
        assert lexical(conn, allowed, {}, "!!!", 2) == ()


@pytest.mark.parametrize("depth", [0, 501, True])
def test_direct_lexical_depth_is_bounded(dsn: str, depth: int) -> None:
    with psycopg.connect(dsn) as conn, pytest.raises(ValueError, match="depth"):
        lexical(conn, AuthorizedScope("none", ()), {}, "caliper", depth)


def test_frequency_changes_lexical_rank(dsn: str) -> None:
    scope = Scope(str(uuid4()), "glossary")
    store = PostgresIndexStore(dsn)
    publish(store, scope, "single", ("caliper",), {})
    publish(store, scope, "repeated", ("caliper caliper caliper",), {})
    allowed = AuthorizedScope(scope.workspace_id, (CollectionGrant("glossary", None),))
    with psycopg.connect(dsn) as conn:
        hits = lexical(conn, allowed, {}, "caliper", 5)
    assert [hit.source_key for hit in hits] == ["repeated", "single"]
    assert hits[0].score > hits[1].score


def test_upgrade_populated_m1_and_detect_ledger_drift(private_schema: str) -> None:
    # Install exactly the released M1 schema and its ledger, with no M2 columns or triggers.
    m1 = files("atlas_knowledge.infrastructure.storage").joinpath("0001_index.sql").read_text()
    with psycopg.connect(private_schema) as conn:
        conn.execute(sql.SQL(m1))
        conn.execute("""
            CREATE TABLE atlas_schema_migration (
                version integer PRIMARY KEY, fingerprint text NOT NULL,
                installed_at timestamptz NOT NULL DEFAULT current_timestamp)
        """)
        conn.execute(
            "INSERT INTO atlas_schema_migration (version, fingerprint) VALUES (1,%s)",
            (hashlib.sha256(m1.encode()).hexdigest(),),
        )
    store = PostgresIndexStore(private_schema)
    scope = Scope(str(uuid4()), "guides")
    saved = publish(store, scope, "guide", ("Preview", "Café launch"), {"edition": "3"})
    migrate(private_schema)
    migrate(private_schema)
    assert store.read(scope, "guide") == saved
    grants = AuthorizedScope(scope.workspace_id, (CollectionGrant("guides", None),))
    with psycopg.connect(private_schema) as conn:
        hits = lexical(conn, grants, {}, "café", 2)
        assert [(hit.chunk_ordinal, hit.text) for hit in hits] == [(1, "Café launch")]
        # Unknown or modified histories must fail closed even if all the SQL tables exist.
        conn.execute(
            "UPDATE atlas_schema_migration SET fingerprint = 'incorrect' WHERE version = 2"
        )
    with pytest.raises(RuntimeError, match="migration history"):
        migrate(private_schema)


def test_representative_lexical_plans(private_schema: str) -> None:
    """Run with pytest -s to inspect the access path selected for each workload."""
    migrate(private_schema)
    store = PostgresIndexStore(private_schema)
    for n in range(128):
        parts = [f"manual {n} field {i} standard instruction" for i in range(80)]
        if n % 11 == 0:
            parts[15] += " zephyrcaliper"
        publish(
            store,
            Scope(f"plan-{n % 4}", f"collection-{n // 4 % 2}"),
            f"source-{n}",
            tuple(parts),
            {"class": ["public", "internal"][n // 5 % 2]},
        )
    grants = AuthorizedScope(
        "plan-0",
        (
            CollectionGrant("collection-0", None),
            CollectionGrant("collection-1", None),
        ),
    )
    with psycopg.connect(private_schema, autocommit=True) as conn:
        for name in (
            "atlas_chunk",
            "atlas_document",
            "atlas_content_version",
            "atlas_section",
            "atlas_publication",
            "atlas_representation",
        ):
            conn.execute(sql.SQL("VACUUM (ANALYZE) {}").format(sql.Identifier(name)))
        assert conn.execute(
            "SELECT indisvalid FROM pg_index WHERE indexrelid = 'atlas_chunk_lexical_gin'::regclass"
        ).fetchone() == (True,)
        workloads: list[tuple[str, dict[str, str], int]] = [
            ("zephyrcaliper", {}, 3),
            ("zephyrcaliper", {"class": "public"}, 2),
            ("manual", {}, 5),
        ]
        for term, metadata, count in workloads:
            predicate, params = eligibility(grants, metadata)
            statement = sql.SQL("EXPLAIN (ANALYZE, BUFFERS) ") + LEXICAL_SELECT.format(
                columns=CANDIDATE_COLUMNS, eligible=predicate
            )
            plan = conn.execute(statement, (term, *params, 5))
            print(f"Lexical plan for {term!r}, filters {metadata}:")
            print("\n".join(row[0] for row in plan))
            assert len(lexical(conn, grants, metadata, term, 5)) == count
