-- migrate:up
CREATE TABLE document_extractions (
    id text PRIMARY KEY,
    logical_id text NOT NULL,
    state text NOT NULL CHECK (state IN ('queued','extracting','review','failed','applied')),
    version integer NOT NULL DEFAULT 1,
    claim_token text,
    body jsonb NOT NULL,
    file jsonb,
    result jsonb,
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX document_extractions_logical ON document_extractions(logical_id);
CREATE INDEX document_extractions_queue ON document_extractions(updated_at, id)
    WHERE state IN ('queued','extracting');

-- migrate:down
DROP TABLE document_extractions;
