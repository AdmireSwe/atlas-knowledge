"""Lexical ranking of eligible active chunks through PostgreSQL full-text search."""

from psycopg import Connection, sql
from psycopg.rows import TupleRow

from atlas_knowledge.domain.retrieval import AuthorizedScope, Candidate

from .eligible import CANDIDATE_COLUMNS, candidate, eligibility

# Bound the ranked IDs before reading potentially large section text to build the returned spans.
LEXICAL_SELECT = sql.SQL("""
    WITH top AS MATERIALIZED (
        SELECT hit.document_id, hit.representation_id, hit.chunk_ordinal,
               ts_rank_cd(hit.lexical_terms, terms.query) AS score
        FROM atlas_active_chunk hit
        CROSS JOIN plainto_tsquery('pg_catalog.simple', %s) AS terms(query)
        WHERE {eligible} AND hit.lexical_terms @@ terms.query
        ORDER BY score DESC, hit.document_id, hit.representation_id, hit.chunk_ordinal
        LIMIT %s
    )
    SELECT {columns}, top.score FROM top JOIN atlas_active_chunk hit
      USING (document_id, representation_id, chunk_ordinal)
    ORDER BY top.score DESC, hit.document_id, hit.representation_id, hit.chunk_ordinal
""")


def lexical(
    conn: Connection[TupleRow],
    scope: AuthorizedScope,
    metadata: dict[str, str],
    query: str,
    depth: int,
) -> tuple[Candidate, ...]:
    if type(depth) is not int or not 1 <= depth <= 500:
        raise ValueError("Lexical depth must be between 1 and 500.")
    predicate, params = eligibility(scope, metadata)
    query_sql = LEXICAL_SELECT.format(columns=CANDIDATE_COLUMNS, eligible=predicate)
    return tuple(candidate(row) for row in conn.execute(query_sql, (query, *params, depth)))
