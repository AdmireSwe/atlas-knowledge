"""One active-chunk projection and access predicate for all PostgreSQL retrieval strategies."""

from psycopg import sql
from psycopg.rows import TupleRow
from psycopg.types.json import Jsonb

from atlas_knowledge.domain.retrieval import AuthorizedScope, Candidate

CANDIDATE_COLUMNS = sql.SQL("""
    hit.workspace_id, hit.collection_id, hit.source_key, hit.document_id, hit.content_version_id,
    hit.revision, hit.representation_id, hit.chunk_ordinal, hit.section_ordinal, hit.start_offset,
    hit.end_offset, hit.page, hit.chunk_text, hit.metadata, hit.digest, hit.profile_fingerprint
""")


def eligibility(
    scope: AuthorizedScope, metadata: dict[str, str]
) -> tuple[sql.Composable, list[object]]:
    """Build the WHERE clause for atlas_active_chunk AS hit. Every caller value is bound."""
    collections = []
    params: list[object] = [scope.workspace_id]
    for grant in scope.grants:
        if grant.sources is None:
            collections.append(sql.SQL("hit.collection_id = %s"))
            params.append(grant.collection_id)
        elif grant.sources:
            collections.append(
                sql.SQL("(hit.collection_id = %s AND hit.source_key = ANY(%s::text[]))")
            )
            params.extend((grant.collection_id, list(grant.sources)))
    if not collections:
        return sql.SQL("FALSE"), []
    predicate = sql.SQL("hit.workspace_id = %s AND ({})").format(sql.SQL(" OR ").join(collections))
    if metadata:
        predicate += sql.SQL(" AND hit.metadata::jsonb @> %s")
        params.append(Jsonb(metadata))
    return predicate, params


def candidate(row: TupleRow) -> Candidate:
    """Decode CANDIDATE_COLUMNS followed by the strategy-specific score."""
    return Candidate(*row)
