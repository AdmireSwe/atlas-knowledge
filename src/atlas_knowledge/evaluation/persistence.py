"""Immutable evaluation results produced by the local runner and its review command."""

import hashlib
import json
from typing import Any
from uuid import UUID

import psycopg
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials
from psycopg.rows import TupleRow

from atlas_knowledge.application.indexing import DocumentNotFound, StorageUnavailable
from atlas_knowledge.domain.documents import Scope
from atlas_knowledge.evaluation.contracts import Corpus, Matrix, Split, digest
from atlas_knowledge.evaluation.report import build_report
from atlas_knowledge.evaluation.validation import EvaluationIntegrityError, Json, locator, require
from atlas_knowledge.infrastructure.storage.connection import transaction
from atlas_knowledge.infrastructure.storage.postgres import read_publication
from atlas_knowledge.presentation.access import (
    Credential,
    collection_grant,
    require_writer,
    resolve_credential,
)
from atlas_knowledge.presentation.responses import document


def _credential(token: str) -> Credential:
    try:
        return resolve_credential(
            HTTPAuthorizationCredentials(scheme="Bearer", credentials=token) if token else None
        )
    except HTTPException as error:
        error.headers = {**(error.headers or {}), "Cache-Control": "no-store"}
        raise


def _covers(
    credential: Credential, workspace: str, collections: list[str], sources: list[str]
) -> bool:
    required = set(sources)
    for collection in collections:
        grant = collection_grant(credential, workspace, collection)
        if grant is None or (grant.sources is not None and not required.issubset(grant.sources)):
            return False
    return True


def _missing() -> HTTPException:
    return HTTPException(404, "Evaluation result not found.", headers={"Cache-Control": "no-store"})


def read_run_bytes(dsn: str, workspace_id: str, run_id: UUID, token: str) -> bytes:
    """Read the small access manifest before fetching potentially private report content."""
    credential = _credential(token)
    if not any(grant.workspace_id == workspace_id for grant in credential.grants):
        raise _missing()
    try:
        with transaction(dsn, read_snapshot=True) as conn:
            header = conn.execute(
                """SELECT collection_ids, source_keys, report_digest FROM atlas_evaluation_run
                   WHERE workspace_id = %s AND run_id = %s""",
                (workspace_id, run_id),
            ).fetchone()
            if header is None or not _covers(credential, workspace_id, header[0], header[1]):
                raise _missing()
            row = conn.execute(
                """SELECT report_json FROM atlas_evaluation_run
                   WHERE workspace_id = %s AND run_id = %s""",
                (workspace_id, run_id),
            ).fetchone()
            if row is None or hashlib.sha256(row[0]).hexdigest() != header[2]:
                raise StorageUnavailable("Evaluation storage is unavailable.")
            payload: bytes = row[0]
    except psycopg.Error:
        raise StorageUnavailable("Evaluation storage is unavailable.") from None
    if not _covers(_credential(token), workspace_id, header[0], header[1]):
        raise _missing()
    return payload


def load_run(dsn: str, workspace_id: str, run_id: str | UUID, token: str) -> Json:
    """Load an authorized immutable result for the local review command."""
    result: Json = json.loads(read_run_bytes(dsn, workspace_id, UUID(str(run_id)), token))
    return result


def _verify_publications(
    conn: psycopg.Connection[TupleRow],
    workspace: str,
    corpus: Corpus,
    collections: list[str],
    sources: list[str],
    manifest: Json,
) -> None:
    require(set(manifest) == set(collections), "The publication collections differ from the run.")
    for collection in collections:
        docs = manifest[collection]
        require(set(docs) == set(sources), "The publication sources differ from the frozen split.")
        for key in sources:
            record = docs[key]
            snapshot = read_publication(conn, Scope(workspace, collection), key, record["revision"])
            require(
                snapshot.digest == hashlib.sha256(corpus.documents[key].text.encode()).hexdigest(),
                "The stored source differs from the frozen corpus.",
            )
            identity = conn.execute(
                """SELECT representation_id FROM atlas_publication
                   WHERE document_id = %s AND revision = %s""",
                (snapshot.document_id, snapshot.revision),
            ).fetchone()
            require(
                identity is not None
                and record
                == {
                    **document(snapshot).model_dump(mode="json"),
                    "representation_id": str(identity[0]),
                },
                "The recorded publication differs from its stored immutable revision.",
            )


def _verify_references(
    report: Json, corpus: Corpus, matrix: Matrix, split: Split, plan: dict[str, str]
) -> None:
    workspace, manifest = report["workspace_id"], report["publications"]
    variants = {v.name: plan[v.chunking] for v in matrix.variants}
    expected = {
        (v, q) for v in variants for q, query in corpus.queries.items() if query.split == split
    }
    for row in report["observations"]:
        cell = (row["variant"], row["query_id"])
        require(cell in expected, "Unknown or duplicate observation in the frozen split.")
        expected.remove(cell)
        collection = variants[row["variant"]]
        for result in (row["response"], row["retrieval_probe"]):
            if result is None:
                continue
            ranking = result["retrieval"]
            config = ranking["configuration"]
            require(
                config["workspace_id"] == workspace and config["collections"] == [collection],
                "Retrieved sources differ from the evaluation scope.",
            )
            stages = [
                ranking["hits"],
                *ranking["inputs"].values(),
                result.get("reranked") or [],
                result.get("evidence", []),
            ]
            for claim in result.get("claims", []):
                stages.append(claim["citations"])
            for stage in stages:
                for source in stage:
                    locator(source, manifest[collection], workspace, collection)
    require(not expected, "A query or variant is missing from the result.")
    expected_indexes: set[tuple[str, str, str | None]] = {
        (collection, key, None) for collection, docs in manifest.items() for key in docs
    }
    for variant in matrix.variants:
        if variant.embedding:
            collection = plan[variant.chunking]
            expected_indexes.update(
                (collection, key, variant.embedding) for key in manifest[collection]
            )
    for entry in report["indexing"]:
        collection, key = entry["collection_id"], entry["source_key"]
        require(
            collection == plan[entry["chunking"]] and key in manifest[collection],
            "Indexing references a source outside the evaluation scope.",
        )
        profile = entry.get("embedding_profile")
        identity = (collection, key, profile)
        require(
            identity in expected_indexes
            and entry["stage"] == ("embedding" if profile else "ingestion"),
            "Unknown or duplicate index operation.",
        )
        expected_indexes.remove(identity)
        build = entry.get("response")
        if build is not None:
            require(
                all(
                    build[k] == manifest[collection][key][k]
                    for k in (
                        "workspace_id",
                        "collection_id",
                        "source_key",
                        "representation_id",
                        "revision",
                    )
                ),
                "The embedding build references another publication.",
            )
    require(not expected_indexes, "Indexing evidence is incomplete.")


def save_run(
    dsn: str,
    workspace_id: str,
    corpus: Corpus,
    matrix: Matrix,
    split: Split,
    token: str,
    report: dict[str, Any],
) -> UUID:
    """Persist server-produced results. Derive their ACL from the frozen comparison inputs."""
    from atlas_knowledge.evaluation.runner import collection_plan

    plan = collection_plan(corpus, matrix, split)
    collections = sorted(plan.values())
    sources = sorted(k for k, doc in corpus.documents.items() if doc.split == split)

    def authorize() -> None:
        credential = _credential(token)
        require_writer(credential)
        if not _covers(credential, workspace_id, collections, sources):
            raise HTTPException(403, "The credential does not cover the full evaluation scope.")

    authorize()
    require(
        bool(sources)
        and bool(collections)
        and report["schema_version"] == 1
        and report["dataset_id"] == corpus.dataset_id
        and report["dataset_revision"] == corpus.revision
        and report["workspace_id"] == workspace_id
        and report["collections"] == collections
        and report["split"] == split
        and report["dataset_digest"] == matrix.dataset_digest == corpus.digest
        and report["matrix"] == matrix.model_dump(mode="json")
        and report["matrix_digest"] == digest(report["matrix"])
        and report["config_digest"] == digest(report["effective_configuration"]),
        "The result differs from the requested workspace, corpus or matrix.",
    )
    require(
        all(
            set(q.judgments) == set(sources) and set(q.evidence) <= set(sources)
            for q in corpus.queries.values()
            if q.split == split
        ),
        "Judgments reference another corpus split.",
    )
    rid = UUID(report["run_id"])
    parent = UUID(report["reviewed_run_id"]) if "reviewed_run_id" in report else None
    require(parent != rid, "Review must create a new result identity.")
    mutable = {"run_id", "reviewed_run_id", "review", "rate_card", "report"}
    raw_digest = digest({k: v for k, v in report.items() if k not in mutable})
    encoded = json.dumps(
        report, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":")
    ).encode()
    report_digest = hashlib.sha256(encoded).hexdigest()
    try:
        with transaction(dsn) as conn:
            if parent:
                previous = conn.execute(
                    """SELECT collection_ids, source_keys, observation_digest
                       FROM atlas_evaluation_run
                       WHERE workspace_id=%s AND run_id=%s""",
                    (workspace_id, parent),
                ).fetchone()
                require(
                    previous == (collections, sources, raw_digest),
                    "Review does not match the authorized original run.",
                )
            _verify_publications(
                conn, workspace_id, corpus, collections, sources, report["publications"]
            )
            _verify_references(report, corpus, matrix, split, plan)
            if "report" in report:
                review = report.get("review") or {}
                labels = review.get("outcome", {}).get("labels", {})
                require(
                    report["report"]
                    == build_report(report, corpus, labels, report.get("rate_card")),
                    "Recorded assessments differ from the frozen observations and judgments.",
                )
            conn.execute(
                """INSERT INTO atlas_evaluation_run
                   (workspace_id, run_id, collection_ids, source_keys, reviewed_run_id,
                    observation_digest, report_digest, report_json)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
                (
                    workspace_id,
                    rid,
                    collections,
                    sources,
                    parent,
                    raw_digest,
                    report_digest,
                    encoded,
                ),
            )
            previous_digest = conn.execute(
                """SELECT report_digest FROM atlas_evaluation_run
                   WHERE workspace_id=%s AND run_id=%s""",
                (workspace_id, rid),
            ).fetchone()
            require(
                previous_digest == (report_digest,),
                "The evaluation identity already contains a different immutable result.",
            )
            authorize()
    except (DocumentNotFound, KeyError, TypeError, IndexError):
        raise EvaluationIntegrityError("Evaluation evidence could not be resolved.") from None
    except psycopg.Error:
        raise StorageUnavailable("Evaluation storage is unavailable.") from None
    return rid
