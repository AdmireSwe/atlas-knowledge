CREATE TABLE atlas_document (
    id uuid PRIMARY KEY,
    workspace_id text NOT NULL,
    collection_id text NOT NULL,
    source_key text NOT NULL,
    active_revision bigint,
    UNIQUE (workspace_id, collection_id, source_key)
);

CREATE TABLE atlas_content_version (
    id uuid PRIMARY KEY,
    document_id uuid NOT NULL REFERENCES atlas_document,
    digest text NOT NULL CHECK (digest ~ '^[0-9a-f]{64}$'),
    UNIQUE (document_id, digest),
    UNIQUE (document_id, id)
);

CREATE TABLE atlas_representation (
    id uuid PRIMARY KEY,
    document_id uuid NOT NULL,
    content_version_id uuid NOT NULL,
    media_type text NOT NULL,
    profile_fingerprint text NOT NULL CHECK (profile_fingerprint ~ '^[0-9a-f]{64}$'),
    -- Retain the exact canonical profile encoding, including numeric JSON types.
    profile_json text NOT NULL,
    FOREIGN KEY (document_id, content_version_id) REFERENCES atlas_content_version (document_id, id),
    UNIQUE (content_version_id, profile_fingerprint),
    UNIQUE (document_id, id)
);

CREATE TABLE atlas_section (
    representation_id uuid NOT NULL REFERENCES atlas_representation,
    ordinal integer NOT NULL CHECK (ordinal >= 0),
    text_content text NOT NULL,
    page integer CHECK (page > 0),
    metadata json NOT NULL CHECK (json_typeof(metadata) = 'object'),
    PRIMARY KEY (representation_id, ordinal)
);

CREATE TABLE atlas_chunk (
    representation_id uuid NOT NULL,
    ordinal integer NOT NULL CHECK (ordinal >= 0),
    section_ordinal integer NOT NULL,
    start_offset integer NOT NULL CHECK (start_offset >= 0),
    end_offset integer NOT NULL CHECK (end_offset > start_offset),
    PRIMARY KEY (representation_id, ordinal),
    FOREIGN KEY (representation_id, section_ordinal)
        REFERENCES atlas_section (representation_id, ordinal)
);

CREATE TABLE atlas_publication (
    document_id uuid NOT NULL REFERENCES atlas_document,
    revision bigint NOT NULL CHECK (revision > 0),
    representation_id uuid NOT NULL,
    FOREIGN KEY (document_id, representation_id) REFERENCES atlas_representation (document_id, id),
    PRIMARY KEY (document_id, revision)
);

-- A document's current revision must be one of its own complete publications.
ALTER TABLE atlas_document ADD FOREIGN KEY (id, active_revision)
    REFERENCES atlas_publication (document_id, revision);
