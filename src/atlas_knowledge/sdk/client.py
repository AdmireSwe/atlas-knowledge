"""Synchronous client for the authenticated ATLAS v1 API."""

import json
import re
from pathlib import Path
from typing import Literal
from urllib.parse import urlencode
from uuid import UUID

from .errors import AuthorizationError, InvalidInputError, ProtocolError
from .models import (
    IDENTIFIER_PATTERN,
    AnswerRequest,
    AnswerResponse,
    BuildResponse,
    Citation,
    Collection,
    Document,
    DocumentsPage,
    EvaluationRun,
    Publication,
    RerankRequest,
    RerankResponse,
    ResolvedCitation,
    RevisionsPage,
    RunsPage,
    SearchRequest,
    SearchResponse,
    Session,
    Settings,
    Split,
    Workspace,
)
from .transport import Transport

_MAX_REVISION = 2**63 - 1
_MEDIA = {
    "text/plain",
    "text/markdown",
    "text/html",
    "application/json",
    "application/pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}


def _id(value: str) -> str:
    if not isinstance(value, str) or re.fullmatch(IDENTIFIER_PATTERN, value) is None:
        raise InvalidInputError("Invalid ATLAS path identifier.")
    return value


def _integer(value: int, low: int, high: int) -> int:
    if type(value) is not int or not low <= value <= high:
        raise InvalidInputError("An integer parameter is outside its supported range.")
    return value


def _workspace(workspace: str) -> str:
    return "/api/v1/workspaces/" + _id(workspace)


def _documents(workspace: str, collection: str) -> str:
    return _workspace(workspace) + "/collections/" + _id(collection) + "/documents"


def _page(limit: int, cursor: str | None) -> str:
    query = {"limit": str(_integer(limit, 1, 100))}
    if cursor is not None:
        if not isinstance(cursor, str) or not 1 <= len(cursor) <= 200:
            raise InvalidInputError("Invalid page cursor.")
        query["cursor"] = cursor
    return "?" + urlencode(query)


class AtlasClient:
    def __init__(self, base_url: str, token: str, *, timeout: float = 60.0) -> None:
        self._http = Transport(base_url, token, timeout)

    def session(self) -> Session:
        return self._http.request("GET", "/api/v1/session", Session)

    def workspaces(self) -> list[Workspace]:
        return self.session().workspaces

    def collections(self, workspace: str) -> list[Collection]:
        workspace = _id(workspace)
        for entry in self.workspaces():
            if entry.id == workspace:
                return entry.collections
        raise AuthorizationError("The session does not grant access to this workspace.")

    def settings(self, workspace: str, *, collection: str | None = None) -> Settings:
        path = _workspace(workspace) + "/settings"
        if collection is not None:
            path += "?" + urlencode({"collection_id": _id(collection)})
        return self._http.request("GET", path, Settings)

    def documents(
        self, workspace: str, collection: str, *, limit: int = 50, cursor: str | None = None
    ) -> DocumentsPage:
        return self._http.request(
            "GET", _documents(workspace, collection) + _page(limit, cursor), DocumentsPage
        )

    def ingest(
        self,
        workspace: str,
        collection: str,
        source_key: str,
        content: bytes,
        *,
        media_type: str = "text/plain",
        expected_revision: int = 0,
        strategy: Literal["fixed", "word"] = "fixed",
        size: int = 800,
        overlap: int = 0,
    ) -> Publication:
        """Publish the supplied bytes with optimistic concurrency on the active revision."""
        if (
            not isinstance(content, bytes)
            or media_type not in _MEDIA
            or strategy not in ("fixed", "word")
        ):
            raise InvalidInputError(
                "Supply document bytes and a supported media type and chunking strategy."
            )
        query = urlencode(
            {
                "expected_revision": _integer(expected_revision, 0, _MAX_REVISION - 1),
                "strategy": strategy,
                "size": _integer(size, 1, 8192),
                "overlap": _integer(overlap, 0, size - 1),
            }
        )
        path = f"{_documents(workspace, collection)}/{_id(source_key)}?{query}"
        return self._http.request("PUT", path, Publication, body=content, media_type=media_type)

    def document(
        self, workspace: str, collection: str, source_key: str, *, revision: int | None = None
    ) -> Document:
        path = _documents(workspace, collection) + "/" + _id(source_key)
        if revision is not None:
            path += f"/revisions/{_integer(revision, 1, _MAX_REVISION)}"
        return self._http.request("GET", path, Document)

    def revisions(
        self,
        workspace: str,
        collection: str,
        source_key: str,
        *,
        limit: int = 50,
        cursor: str | None = None,
    ) -> RevisionsPage:
        path = _documents(workspace, collection) + "/" + _id(source_key) + "/revisions"
        return self._http.request("GET", path + _page(limit, cursor), RevisionsPage)

    def build_index(
        self,
        workspace: str,
        collection: str,
        source_key: str,
        *,
        embedding_profile: str,
        expected_revision: int,
    ) -> BuildResponse:
        body = {
            "embedding_profile": _id(embedding_profile),
            "expected_revision": _integer(expected_revision, 1, _MAX_REVISION),
        }
        path = _documents(workspace, collection) + "/" + _id(source_key) + "/embeddings"
        return self._http.request("POST", path, BuildResponse, body=json.dumps(body).encode())

    def search(self, workspace: str, request: SearchRequest) -> SearchResponse:
        return self._http.request(
            "POST",
            _workspace(workspace) + "/search",
            SearchResponse,
            body=request.model_dump_json().encode(),
        )

    def rerank(self, workspace: str, request: RerankRequest) -> RerankResponse:
        return self._http.request(
            "POST",
            _workspace(workspace) + "/rerank",
            RerankResponse,
            body=request.model_dump_json().encode(),
        )

    def answer(self, workspace: str, request: AnswerRequest) -> AnswerResponse:
        return self._http.request(
            "POST",
            _workspace(workspace) + "/answers",
            AnswerResponse,
            body=request.model_dump_json().encode(),
        )

    def resolve_citation(self, citation: Citation) -> ResolvedCitation:
        """Read the exact immutable revision and validate all source and quote coordinates."""
        args = (citation.workspace_id, citation.collection_id, citation.source_key)
        rev = _integer(citation.revision, 1, _MAX_REVISION)
        document = self.document(*args, revision=rev)
        # Full document responses omit the representation UUID. Read the corresponding
        # descending catalog entry to check that identifier without browsing every revision.
        page = self.revisions(*args, limit=1, cursor=str(rev + 1) if rev < _MAX_REVISION else None)
        entry = page.revisions[0] if page.revisions else None
        if not (
            entry
            and document.workspace_id == citation.workspace_id
            and document.collection_id == citation.collection_id
            and document.source_key == entry.source_key == citation.source_key
            and document.document_id == entry.document_id == citation.document_id
            and document.version_id == entry.version_id == citation.version_id
            and document.revision == entry.revision == rev
            and entry.representation_id == citation.representation_id
            and document.digest == entry.digest == citation.digest
            and document.profile.fingerprint
            == entry.profile_fingerprint
            == citation.profile_fingerprint
            and 0 <= citation.section_ordinal < len(document.sections)
            and 0 <= citation.chunk_ordinal < len(document.chunks)
        ):
            raise ProtocolError("The citation does not match the immutable publication.")
        section, chunk = (
            document.sections[citation.section_ordinal],
            document.chunks[citation.chunk_ordinal],
        )
        if not (
            section.ordinal == chunk.section_ordinal == citation.section_ordinal
            and section.page == citation.page
            and 0 <= chunk.start <= citation.start < citation.end <= chunk.end <= len(section.text)
            and chunk.text == section.text[chunk.start : chunk.end]
            and section.text[citation.start : citation.end] == citation.quote
        ):
            raise ProtocolError("The citation does not match its historical source span.")
        return ResolvedCitation(citation=citation, quote=citation.quote, section_text=section.text)

    def evaluations(
        self, workspace: str, *, limit: int = 50, cursor: str | None = None
    ) -> RunsPage:
        return self._http.request(
            "GET", _workspace(workspace) + "/evaluations" + _page(limit, cursor), RunsPage
        )

    def evaluation(self, workspace: str, run_id: str | UUID) -> EvaluationRun:
        try:
            identifier = str(UUID(str(run_id)))
        except ValueError:
            raise InvalidInputError("Invalid evaluation run identifier.") from None
        return self._http.request(
            "GET", _workspace(workspace) + "/evaluations/" + identifier, EvaluationRun
        )

    def run_evaluation(
        self,
        workspace: str,
        *,
        dataset: Path,
        matrix: Path,
        split: Split,
        dsn: str,
        checkout: Path | None = None,
        source_archive: Path | None = None,
        source_sha256: str | None = None,
        rate_card: Path | None = None,
    ) -> EvaluationRun:
        """Run and persist a labelled study locally with explicit operator access."""
        from .operator import run_evaluation

        return run_evaluation(
            self._http,
            _id(workspace),
            dataset,
            matrix,
            split,
            dsn,
            checkout,
            source_archive,
            source_sha256,
            rate_card,
        )
