-- Labels and defaults describe operator-granted scopes. No row grants access to a scope.
CREATE TABLE atlas_workspace_label (
    workspace_id text PRIMARY KEY,
    name text NOT NULL CHECK (char_length(name) BETWEEN 1 AND 120)
);

CREATE TABLE atlas_collection_label (
    workspace_id text NOT NULL,
    collection_id text NOT NULL,
    name text NOT NULL CHECK (char_length(name) BETWEEN 1 AND 120),
    PRIMARY KEY (workspace_id, collection_id)
);

CREATE TABLE atlas_workspace_defaults (
    workspace_id text PRIMARY KEY,
    revision bigint NOT NULL CHECK (revision > 0),
    settings jsonb NOT NULL CHECK (jsonb_typeof(settings) = 'object')
);

-- Run discovery reads a small projection even when the evidence archive is large.
-- Preserve the M4 writer and the original bytes/digest when upgrading a populated database.
ALTER TABLE atlas_evaluation_run ADD COLUMN catalog_summary jsonb;
CREATE FUNCTION atlas_run_summary(evidence bytea) RETURNS jsonb
LANGUAGE sql STABLE STRICT AS $$
    SELECT to_jsonb(header) FROM json_to_record(convert_from(evidence, 'UTF8')::json)
        AS header(dataset_id text, split text, started_at text, status text)
$$;
UPDATE atlas_evaluation_run SET catalog_summary = atlas_run_summary(report_json);
ALTER TABLE atlas_evaluation_run ALTER COLUMN catalog_summary SET NOT NULL;
CREATE FUNCTION atlas_set_run_summary() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    NEW.catalog_summary = atlas_run_summary(NEW.report_json);
    RETURN NEW;
END
$$;
CREATE TRIGGER atlas_run_summary_insert BEFORE INSERT ON atlas_evaluation_run
    FOR EACH ROW EXECUTE FUNCTION atlas_set_run_summary();
CREATE INDEX atlas_run_catalog_order
    ON atlas_evaluation_run (workspace_id, recorded_at DESC, run_id DESC);
