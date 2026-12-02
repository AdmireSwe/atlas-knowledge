ALTER TABLE atlas_chunk ADD COLUMN lexical_terms tsvector;

-- M1 stored Unicode code-point offsets into the immutable section. PostgreSQL substring is
-- one-based and counts characters. Index exactly the chunk span, including on upgrade.
UPDATE atlas_chunk c
SET lexical_terms = to_tsvector('pg_catalog.simple',
    substring(s.text_content FROM c.start_offset + 1 FOR c.end_offset - c.start_offset))
FROM atlas_section s
WHERE s.representation_id = c.representation_id AND s.ordinal = c.section_ordinal;

CREATE FUNCTION atlas_index_chunk_terms() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    SELECT to_tsvector('pg_catalog.simple',
        substring(s.text_content FROM NEW.start_offset + 1 FOR NEW.end_offset - NEW.start_offset))
    INTO STRICT NEW.lexical_terms
    FROM atlas_section s
    WHERE s.representation_id = NEW.representation_id AND s.ordinal = NEW.section_ordinal;
    RETURN NEW;
END;
$$;

CREATE TRIGGER atlas_chunk_lexical_write BEFORE INSERT OR UPDATE ON atlas_chunk
FOR EACH ROW EXECUTE FUNCTION atlas_index_chunk_terms();

ALTER TABLE atlas_chunk ALTER COLUMN lexical_terms SET NOT NULL;
CREATE INDEX atlas_chunk_lexical_gin ON atlas_chunk USING gin (lexical_terms);
-- Metadata filtering can start from a section. Locate its chunks directly, even in a
-- representation with thousands of distinct sections.
CREATE INDEX atlas_chunk_section ON atlas_chunk (representation_id, section_ordinal);

CREATE VIEW atlas_active_chunk AS
SELECT d.workspace_id, d.collection_id, d.source_key, d.id AS document_id,
       v.id AS content_version_id, p.revision, r.id AS representation_id,
       c.ordinal AS chunk_ordinal, c.section_ordinal, c.start_offset, c.end_offset,
       s.page, substring(s.text_content FROM c.start_offset + 1 FOR c.end_offset - c.start_offset)
           AS chunk_text,
       s.metadata, v.digest, r.profile_fingerprint, c.lexical_terms
FROM atlas_document d
JOIN atlas_publication p ON p.document_id = d.id AND p.revision = d.active_revision
JOIN atlas_representation r ON r.id = p.representation_id
JOIN atlas_content_version v ON v.id = r.content_version_id
JOIN atlas_chunk c ON c.representation_id = r.id
JOIN atlas_section s ON s.representation_id = c.representation_id AND s.ordinal = c.section_ordinal;
