-- Report bytes, visibility manifests and parent references are immutable in the service.
CREATE TABLE atlas_evaluation_run (
    workspace_id text NOT NULL CHECK (workspace_id <> ''),
    run_id uuid NOT NULL,
    collection_ids text[] NOT NULL CHECK (
        cardinality(collection_ids) > 0 AND array_position(collection_ids, NULL) IS NULL
    ),
    source_keys text[] NOT NULL CHECK (
        cardinality(source_keys) > 0 AND array_position(source_keys, NULL) IS NULL
    ),
    recorded_at timestamptz NOT NULL DEFAULT current_timestamp,
    reviewed_run_id uuid CHECK (reviewed_run_id <> run_id),
    observation_digest text NOT NULL CHECK (observation_digest ~ '^[0-9a-f]{64}$'),
    report_digest text NOT NULL CHECK (report_digest ~ '^[0-9a-f]{64}$'),
    report_json bytea NOT NULL CHECK (octet_length(report_json) > 0),
    PRIMARY KEY (workspace_id, run_id),
    FOREIGN KEY (workspace_id, reviewed_run_id) REFERENCES atlas_evaluation_run
);
