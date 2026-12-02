"""Public v1 representations of a document publication."""

from uuid import UUID

from pydantic import BaseModel

from atlas_knowledge.domain.documents import IndexSnapshot


class ProfileResponse(BaseModel):
    parser_id: str
    parser_version: str
    chunker_id: str
    chunker_version: str
    configuration: dict[str, object]
    fingerprint: str


class Publication(BaseModel):
    workspace_id: str
    collection_id: str
    source_key: str
    document_id: UUID
    version_id: UUID
    revision: int
    media_type: str
    digest: str
    profile: ProfileResponse


class SectionResponse(BaseModel):
    ordinal: int
    text: str
    page: int | None
    metadata: dict[str, object]


class ChunkResponse(BaseModel):
    section_ordinal: int
    start: int
    end: int
    text: str


class DocumentResponse(Publication):
    sections: list[SectionResponse]
    chunks: list[ChunkResponse]


def publication(snapshot: IndexSnapshot) -> Publication:
    profile = snapshot.profile
    return Publication(
        workspace_id=snapshot.scope.workspace_id,
        collection_id=snapshot.scope.collection_id,
        source_key=snapshot.source_key,
        document_id=snapshot.document_id,
        version_id=snapshot.content_version_id,
        revision=snapshot.revision,
        media_type=snapshot.media_type,
        digest=snapshot.digest,
        profile=ProfileResponse(
            parser_id=profile.parser_id,
            parser_version=profile.parser_version,
            chunker_id=profile.chunker_id,
            chunker_version=profile.chunker_version,
            configuration=dict(profile.configuration),
            fingerprint=profile.fingerprint,
        ),
    )


def document(snapshot: IndexSnapshot) -> DocumentResponse:
    return DocumentResponse(
        **publication(snapshot).model_dump(),
        sections=[
            SectionResponse.model_validate(s, from_attributes=True) for s in snapshot.sections
        ],
        chunks=[ChunkResponse.model_validate(c, from_attributes=True) for c in snapshot.chunks],
    )
