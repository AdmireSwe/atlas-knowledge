"""Public v1 wire models. New response fields survive JSON round trips."""

from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

type Strategy = Literal["lexical", "semantic", "hybrid"]
type Split = Literal["development", "held_out"]
IDENTIFIER_PATTERN = r"^[a-zA-Z0-9_~-][a-zA-Z0-9._~-]{0,199}$"
Identifier = Annotated[str, Field(pattern=IDENTIFIER_PATTERN)]


class WireModel(BaseModel):
    model_config = ConfigDict(
        extra="allow", strict=True, hide_input_in_errors=True, allow_inf_nan=False
    )


class SearchRequest(BaseModel):
    model_config = ConfigDict(
        extra="forbid", strict=True, hide_input_in_errors=True, allow_inf_nan=False
    )
    collections: list[Identifier] = Field(min_length=1, max_length=64)
    query: str = Field(min_length=1, max_length=4096)
    strategy: Strategy = "lexical"
    limit: int = Field(default=10, ge=1, le=100)
    lexical_depth: int = Field(default=50, ge=1, le=500)
    semantic_depth: int = Field(default=50, ge=1, le=500)
    rrf_k: int = Field(default=60, ge=1, le=10000)
    metadata: dict[
        Annotated[str, Field(min_length=1, max_length=128)], Annotated[str, Field(max_length=2048)]
    ] = Field(default_factory=dict, max_length=32)
    embedding_profile: Identifier | None = None

    @model_validator(mode="after")
    def check_request(self) -> Self:
        if len(set(self.collections)) != len(self.collections):
            raise ValueError("Select each collection only once.")
        if self.strategy != "lexical" and self.embedding_profile is None:
            raise ValueError("Semantic and hybrid search require an embedding profile.")
        if not self.query.strip() or any(not k.strip() for k in self.metadata):
            raise ValueError("Query and metadata keys must contain text.")
        for text in [self.query, *self.metadata, *self.metadata.values()]:
            if "\x00" in text:
                raise ValueError("Null characters are not supported.")
            text.encode("utf-8")
        return self


class RerankRequest(SearchRequest):
    reranker_profile: Identifier
    rerank_depth: int = Field(default=10, ge=1, le=32)


class AnswerRequest(SearchRequest):
    generation_profile: Identifier
    reranker_profile: Identifier | None = None
    rerank_depth: int = Field(default=10, ge=1, le=32)
    max_passages: int = Field(default=5, ge=1, le=16)
    max_context_chars: int = Field(default=12000, ge=1, le=32768)
    max_output_tokens: int = Field(default=384, ge=1, le=2048)
    temperature: float = Field(default=0, ge=0, le=2)


class Collection(WireModel):
    id: str
    name: str


class Workspace(Collection):
    can_admin: bool
    can_write: bool
    scope_revision: str
    collections: list[Collection]


class Session(WireModel):
    principal: str
    role: Literal["reader", "writer", "admin"]
    workspaces: list[Workspace]


class Defaults(WireModel):
    strategy: Strategy
    limit: int
    embedding_profile: str | None
    reranker_profile: str | None
    generation_profile: str | None
    chunk_strategy: Literal["fixed", "word"]
    chunk_size: int
    chunk_overlap: int


class Profiles(WireModel):
    embeddings: list[str]
    rerankers: list[str]
    generators: list[str]


class Settings(WireModel):
    revision: int
    defaults: Defaults
    profiles: Profiles


class ProfileResponse(WireModel):
    parser_id: str
    parser_version: str
    chunker_id: str
    chunker_version: str
    configuration: dict[str, object]
    fingerprint: str


class Publication(WireModel):
    workspace_id: str
    collection_id: str
    source_key: str
    document_id: str
    version_id: str
    revision: int
    media_type: str
    digest: str
    profile: ProfileResponse


class SectionResponse(WireModel):
    ordinal: int
    text: str
    page: int | None
    metadata: dict[str, object]


class ChunkResponse(WireModel):
    section_ordinal: int
    start: int
    end: int
    text: str


class Document(Publication):
    sections: list[SectionResponse]
    chunks: list[ChunkResponse]


class DocumentEntry(WireModel):
    source_key: str
    document_id: str
    version_id: str
    representation_id: str
    revision: int
    digest: str
    media_type: str
    profile_fingerprint: str
    section_count: int
    chunk_count: int
    is_current: bool


class RunEntry(WireModel):
    run_id: str
    dataset_id: str | None
    split: str | None
    started_at: str | None
    status: str | None
    recorded_at: str
    reviewed_run_id: str | None


class DocumentsPage(WireModel):
    documents: list[DocumentEntry]
    next_cursor: str | None


class RevisionsPage(WireModel):
    revisions: list[DocumentEntry]
    next_cursor: str | None


class RunsPage(WireModel):
    runs: list[RunEntry]
    next_cursor: str | None


class SpaceResponse(WireModel):
    provider: str
    model: str
    revision: str
    dimensions: int
    fingerprint: str


class BuildResponse(WireModel):
    workspace_id: str
    collection_id: str
    source_key: str
    revision: int
    representation_id: str
    embedding_profile: str
    embedding_space: SpaceResponse
    chunk_count: int
    reused: bool
    embedding_tokens: int | None = Field(default=None, ge=0, strict=True)
    inferred_chunks: int | None = Field(default=None, ge=0, strict=True)


class ChunkLocator(WireModel):
    workspace_id: str
    collection_id: str
    source_key: str
    document_id: str
    version_id: str
    revision: int
    representation_id: str
    chunk_ordinal: int
    digest: str
    profile_fingerprint: str


class RankedSource(ChunkLocator):
    rank: int
    score: float


class SearchHit(RankedSource):
    section_ordinal: int
    start: int
    end: int
    page: int | None
    text: str
    metadata: dict[str, object]
    lexical_rank: int | None
    semantic_rank: int | None


class RankedInputs(WireModel):
    lexical: list[RankedSource]
    semantic: list[RankedSource]


class SearchConfiguration(WireModel):
    query: str
    scoring: dict[str, dict[str, str]]
    workspace_id: str
    collections: list[str]
    metadata: dict[str, str]
    strategy: Strategy
    limit: int
    lexical_depth: int
    semantic_depth: int
    rrf_k: int
    embedding_profile: str | None
    embedding_space: SpaceResponse | None


class SearchResponse(WireModel):
    configuration: SearchConfiguration
    inputs: RankedInputs
    hits: list[SearchHit]
    embedding_tokens: int | None = Field(default=None, ge=0, strict=True)


class SourceSpan(ChunkLocator):
    section_ordinal: int
    page: int | None
    start: int
    end: int


class RerankedSource(SourceSpan):
    rank: int
    score: float
    retrieval_rank: int
    retrieval_score: float


class EvidenceReference(SourceSpan):
    evidence_id: str


class Citation(EvidenceReference):
    quote: str


class ClaimResponse(WireModel):
    text: str
    citations: list[Citation]
    support_judgement: Literal["not_assessed"] = "not_assessed"


class ModelResponse(WireModel):
    provider: str
    model: str
    revision: str


class UsageResponse(WireModel):
    input_tokens: int | None
    output_tokens: int | None
    cached_input_tokens: int | None


class RerankConfiguration(WireModel):
    reranker_profile: str | None
    reranker: ModelResponse | None
    max_pair_tokens: int | None
    rerank_depth: int
    reranked_count: int


class AnswerConfiguration(RerankConfiguration):
    generation_profile: str
    generator: ModelResponse | None
    max_passages: int
    max_context_chars: int
    max_output_tokens: int
    temperature: float
    evidence_passages: int
    evidence_documents: int
    evidence_chars: int
    prompt_revision: str | None


class RerankResponse(WireModel):
    configuration: RerankConfiguration
    retrieval: SearchResponse
    reranked: list[RerankedSource]
    latency_ms: dict[str, float]


class AnswerResponse(RerankResponse):
    configuration: AnswerConfiguration
    status: Literal["answered", "insufficient_evidence"]
    claims: list[ClaimResponse]
    evidence: list[EvidenceReference]
    usage: UsageResponse


class ResolvedCitation(WireModel):
    citation: Citation
    quote: str
    section_text: str


class EvaluationRun(WireModel):
    schema_version: Literal[1]
    run_id: str
    workspace_id: str
    collections: list[str]
    dataset_id: str
    dataset_digest: str
    matrix_digest: str
    config_digest: str
    split: Split
    status: Literal["complete", "completed_with_errors"]
    observations: list[dict[str, object]]
    report: dict[str, object]
