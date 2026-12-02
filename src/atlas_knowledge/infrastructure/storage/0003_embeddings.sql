CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public;

CREATE TABLE atlas_embedding_space (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    provider text NOT NULL CHECK (length(provider) BETWEEN 1 AND 256),
    model text NOT NULL CHECK (length(model) BETWEEN 1 AND 256),
    revision text NOT NULL CHECK (length(revision) BETWEEN 1 AND 256),
    dimensions integer NOT NULL CHECK (dimensions BETWEEN 1 AND 16000),
    UNIQUE (provider, model, revision, dimensions),
    UNIQUE (id, dimensions)
);

CREATE TABLE atlas_chunk_embedding (
    representation_id uuid NOT NULL,
    chunk_ordinal integer NOT NULL,
    space_id bigint NOT NULL,
    dimensions integer NOT NULL,
    embedding vector NOT NULL,
    PRIMARY KEY (representation_id, chunk_ordinal, space_id),
    FOREIGN KEY (representation_id, chunk_ordinal) REFERENCES atlas_chunk (representation_id, ordinal),
    FOREIGN KEY (space_id, dimensions) REFERENCES atlas_embedding_space (id, dimensions),
    CHECK (vector_dims(embedding) = dimensions),
    -- Validated provider outputs are unit-normalized, then rounded to float32 for pgvector.
    CHECK (vector_norm(embedding) BETWEEN 0.99999 AND 1.00001)
);

CREATE FUNCTION atlas_reject_embedding_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'Embedding identities and stored vectors are immutable' USING ERRCODE = '23514';
END;
$$;
CREATE TRIGGER atlas_embedding_space_immutable BEFORE UPDATE OR DELETE ON atlas_embedding_space
FOR EACH ROW EXECUTE FUNCTION atlas_reject_embedding_change();
CREATE TRIGGER atlas_chunk_embedding_immutable BEFORE UPDATE OR DELETE ON atlas_chunk_embedding
FOR EACH ROW EXECUTE FUNCTION atlas_reject_embedding_change();
