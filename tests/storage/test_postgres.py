"""Publication and isolation contracts against a migrated, disposable PostgreSQL database."""

import hashlib
import os
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo

from atlas_knowledge.application.indexing import (
    DocumentNotFound,
    RevisionConflict,
    StorageUnavailable,
)
from atlas_knowledge.domain.documents import (
    ChunkDraft,
    IndexProfile,
    IndexSnapshot,
    ParsedSection,
    Scope,
)
from atlas_knowledge.infrastructure.storage import PostgresIndexStore, connection
from atlas_knowledge.infrastructure.storage.migrate import migrate

KEY = "manual/revision"
PLAIN = "text/plain"
PROFILE = IndexProfile("plain", "1", "fixed", "1", {"size": 20})


@pytest.fixture
def dsn() -> str:
    value = os.environ.get("ATLAS_TEST_DATABASE_URL")
    if not value:
        pytest.fail(
            "Run scripts/check-database.sh or set ATLAS_TEST_DATABASE_URL to a migrated test DB."
        )
    return value


@pytest.fixture
def scope() -> Scope:
    return Scope(str(uuid4()), "manuals")


def publish(
    store: PostgresIndexStore,
    scope: Scope,
    text: str,
    expected: int,
    profile: IndexProfile = PROFILE,
    key: str = KEY,
) -> IndexSnapshot:
    first = ParsedSection(
        0, text, page=2, metadata={"heading": "Résumé", "tags": ["v1"], "scale": 1e20}
    )
    second = ParsedSection(1, "Second page", page=3)
    return store.publish(
        scope,
        key,
        hashlib.sha256(text.encode()).hexdigest(),
        profile,
        (first, second),
        (ChunkDraft(0, 0, len(text), text), ChunkDraft(1, 0, 6, "Second")),
        expected,
        media_type=PLAIN,
    )


def test_version_and_profile_lifecycle(dsn: str, scope: Scope) -> None:
    store = PostgresIndexStore(dsn)
    one = publish(store, scope, "Grüße 📄", 0)
    retry = publish(store, scope, "Grüße 📄", 0)
    assert retry == one
    assert one.revision == 1
    assert one.chunks[0].end == 7
    assert one.media_type == PLAIN
    assert one.sections[0].metadata == {"heading": "Résumé", "tags": ["v1"], "scale": 1e20}
    assert isinstance(one.sections[0].metadata["scale"], float)
    assert [section.page for section in one.sections] == [2, 3]

    new_profile = IndexProfile("plain", "1", "fixed", "1", {"size": 30})
    two = publish(store, scope, "Grüße 📄", 1, new_profile)
    three = publish(store, scope, "Changed", 2)
    four = publish(store, scope, "Grüße 📄", 3)
    assert two.content_version_id == one.content_version_id == four.content_version_id
    assert three.content_version_id != one.content_version_id
    assert len({record.document_id for record in (one, two, three, four)}) == 1
    assert [two.revision, three.revision, four.revision] == [2, 3, 4]
    assert three.chunks[0].text == "Changed"
    assert two.profile.fingerprint == new_profile.fingerprint
    fresh = PostgresIndexStore(dsn)
    assert [fresh.read(scope, KEY, i) for i in range(1, 5)] == [one, two, three, four]
    assert fresh.read(scope, KEY) == four
    with psycopg.connect(dsn) as conn:
        counts = conn.execute(
            """SELECT count(*), count(DISTINCT content_version_id)
               FROM atlas_representation WHERE document_id = %s""",
            (one.document_id,),
        ).fetchone()
        assert counts == (3, 2)


def test_scopes_and_distinct_source_keys(dsn: str, scope: Scope) -> None:
    store = PostgresIndexStore(dsn)
    one = publish(store, scope, "Same bytes", 0)
    other_workspace = Scope(str(uuid4()), scope.collection_id)
    other_collection = Scope(scope.workspace_id, "archive")
    for other in (other_workspace, other_collection):
        with pytest.raises(DocumentNotFound):
            store.read(other, KEY, one.revision)
    with pytest.raises(DocumentNotFound):
        store.read(scope, KEY, one.revision + 1)
    records = [
        one,
        publish(store, other_workspace, "Same bytes", 0),
        publish(store, other_collection, "Same bytes", 0),
        publish(store, scope, "Same bytes", 0, key="another-source"),
    ]
    assert len({record.document_id for record in records}) == 4
    assert len({record.content_version_id for record in records}) == 4
    for record in records:
        assert store.read(record.scope, record.source_key) == record


def test_concurrent_duplicate_and_conflicting_publications(dsn: str, scope: Scope) -> None:
    barrier = Barrier(2)

    def contender(text: str, expected: int) -> IndexSnapshot | None:
        barrier.wait(timeout=10)
        try:
            return publish(PostgresIndexStore(dsn), scope, text, expected)
        except RevisionConflict:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        initial = list(pool.map(contender, ["One", "One"], [0, 0]))
        assert initial[0] is not None
        assert initial[0] == initial[1]
        assert initial[0].revision == 1
        contenders = list(pool.map(contender, ["Left", "Right"], [1, 1]))
    assert contenders.count(None) == 1
    winner = next(value for value in contenders if value is not None)
    assert winner.revision == 2
    assert winner.chunks[0].text in {"Left", "Right"}
    store = PostgresIndexStore(dsn)
    assert store.read(scope, KEY) == winner
    assert store.read(scope, KEY, 1) == initial[0]
    with pytest.raises(RevisionConflict):
        publish(store, scope, "Stale", 1)
    with pytest.raises(DocumentNotFound):
        store.read(scope, KEY, 3)


def test_readers_see_only_complete_publications(dsn: str, scope: Scope) -> None:
    store = PostgresIndexStore(dsn)
    original = publish(store, scope, "Original", 0)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with psycopg.connect(dsn) as gate:
            # Pause the writer on its publication INSERT, after it has staged its new
            # representation and chunks. Ordinary reads remain possible.
            gate.execute("LOCK TABLE atlas_publication IN SHARE MODE")
            writer = pool.submit(publish, store, scope, "Replacement", 1)
            deadline = time.monotonic() + 10
            while not gate.execute(
                """SELECT 1 FROM pg_locks
                   WHERE relation = 'atlas_publication'::regclass AND NOT granted
                     AND mode = 'RowExclusiveLock' AND %s = ANY(pg_blocking_pids(pid))""",
                (gate.info.backend_pid,),
            ).fetchone():
                if time.monotonic() >= deadline:
                    pytest.fail("Writer did not reach the publication gate.")
                time.sleep(0.01)
            assert store.read(scope, KEY) == original
            with pytest.raises(DocumentNotFound):
                store.read(scope, KEY, 2)
        replacement = writer.result(timeout=10)
    assert replacement.revision == 2
    assert replacement.chunks[0].text == "Replacement"
    assert store.read(scope, KEY) == replacement


def test_stale_first_publish_does_not_create_a_source(dsn: str, scope: Scope) -> None:
    store = PostgresIndexStore(dsn)
    with pytest.raises(RevisionConflict):
        publish(store, scope, "Original", 5)
    with psycopg.connect(dsn) as conn:
        assert conn.execute(
            """SELECT count(*) FROM atlas_document
               WHERE workspace_id = %s AND collection_id = %s AND source_key = %s""",
            (scope.workspace_id, scope.collection_id, KEY),
        ).fetchone() == (0,)


def test_invalid_spans_leave_current_snapshot_intact(dsn: str, scope: Scope) -> None:
    store = PostgresIndexStore(dsn)
    original = publish(store, scope, "Good", 0)
    with pytest.raises(ValueError):
        store.publish(
            scope,
            KEY,
            hashlib.sha256(b"New").hexdigest(),
            PROFILE,
            (ParsedSection(0, "New"),),
            (ChunkDraft(0, 0, 3, "Bad"),),
            1,
            media_type=PLAIN,
        )
    assert store.read(scope, KEY) == original


def test_failed_final_publication_rolls_back_all_writes(dsn: str, scope: Scope) -> None:
    store = PostgresIndexStore(dsn)
    original = publish(store, scope, "Original", 0)
    constraint = sql.Identifier("rollback_" + uuid4().hex)
    # Force a *database* failure after the new version, representation, sections and chunks
    # are inserted. The condition applies only to our private document.
    with psycopg.connect(dsn) as conn:
        conn.execute(
            sql.SQL(
                "ALTER TABLE atlas_publication ADD CONSTRAINT {} CHECK "
                "(document_id <> {} OR revision <> 2)"
            ).format(constraint, sql.Literal(original.document_id))
        )
    try:
        with pytest.raises(StorageUnavailable):
            publish(store, scope, "Replacement", 1)
        assert store.read(scope, KEY) == original
        with psycopg.connect(dsn) as conn:
            assert conn.execute(
                "SELECT count(*) FROM atlas_content_version WHERE document_id = %s",
                (original.document_id,),
            ).fetchone() == (1,)
        with pytest.raises(DocumentNotFound):
            store.read(scope, KEY, 2)
    finally:
        with psycopg.connect(dsn) as conn:
            conn.execute(
                sql.SQL("ALTER TABLE atlas_publication DROP CONSTRAINT {}").format(constraint)
            )
    assert publish(store, scope, "Replacement", 1).revision == 2


def test_migration_is_repeatable_with_existing_data(dsn: str, scope: Scope) -> None:
    original = publish(PostgresIndexStore(dsn), scope, "Still here", 0)
    migrate(dsn)
    assert PostgresIndexStore(dsn).read(scope, KEY) == original


def test_two_connections_can_initialize_a_fresh_schema(dsn: str) -> None:
    namespace = "storage_" + uuid4().hex
    schema = sql.Identifier(namespace)
    isolated = make_conninfo(
        dsn,
        options=f"-c search_path={namespace},public -c default_transaction_isolation=serializable",
    )
    barrier = Barrier(2)

    def contender() -> None:
        barrier.wait(timeout=10)
        migrate(isolated)

    with psycopg.connect(dsn) as conn:
        conn.execute(sql.SQL("CREATE SCHEMA {}").format(schema))
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            installers = [pool.submit(contender) for _ in range(2)]
            for installer in installers:
                installer.result(timeout=10)
        with psycopg.connect(isolated) as conn:
            assert conn.execute(
                "SELECT version FROM atlas_schema_migration ORDER BY version"
            ).fetchall() == [(1,), (2,), (3,), (4,), (5,)]
    finally:
        with psycopg.connect(dsn) as conn:
            conn.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(schema))


def test_connection_and_statement_limits(dsn: str) -> None:
    with connection.transaction(dsn) as conn:
        assert conn.info.get_parameters()["connect_timeout"] == "5"
        settings = conn.execute(
            "SELECT current_setting('lock_timeout'), current_setting('statement_timeout')"
        ).fetchone()
        assert settings == ("5s", "30s")


def test_locked_source_times_out_and_preserves_history(
    dsn: str, scope: Scope, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(connection, "LOCK_TIMEOUT", "100ms")
    store = PostgresIndexStore(dsn)
    original = publish(store, scope, "Original", 0)
    with psycopg.connect(dsn) as blocker:
        blocker.execute(
            "SELECT id FROM atlas_document WHERE id = %s FOR UPDATE",
            (original.document_id,),
        )
        with pytest.raises(StorageUnavailable) as failed:
            publish(store, scope, "Replacement", 1)
        assert isinstance(failed.value.__cause__, psycopg.errors.LockNotAvailable)
        assert store.read(scope, KEY) == original
    assert publish(store, scope, "Replacement", 1).revision == 2
