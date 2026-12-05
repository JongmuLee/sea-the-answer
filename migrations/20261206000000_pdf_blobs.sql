-- migrate:up
CREATE TABLE pdf_blobs (
    sha256 text PRIMARY KEY CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    size integer NOT NULL CHECK (size BETWEEN 1 AND 104857600)
);
CREATE TABLE pdf_blob_parts (
    sha256 text NOT NULL REFERENCES pdf_blobs ON DELETE CASCADE,
    part integer NOT NULL CHECK (part >= 0),
    data bytea NOT NULL CHECK (octet_length(data) BETWEEN 1 AND 1048576),
    PRIMARY KEY (sha256, part)
);
ALTER TABLE document_files ALTER COLUMN base64 DROP NOT NULL;
ALTER TABLE document_files ADD COLUMN pdf_hash text REFERENCES pdf_blobs;
ALTER TABLE document_files ADD CONSTRAINT document_files_one_source
    CHECK ((base64 IS NULL) <> (pdf_hash IS NULL));
ALTER TABLE document_extractions ADD COLUMN pdf_hash text REFERENCES pdf_blobs;
CREATE INDEX document_files_pdf_hash ON document_files(pdf_hash);
CREATE INDEX document_extractions_pdf_hash ON document_extractions(pdf_hash);

-- migrate:down
ALTER TABLE document_files DROP CONSTRAINT document_files_one_source;
WITH encoded AS (
    SELECT sha256, replace(encode(string_agg(data, ''::bytea ORDER BY part), 'base64'), E'\n', '') AS base64
    FROM pdf_blob_parts GROUP BY sha256
)
UPDATE document_files f SET base64=e.base64 FROM encoded e WHERE f.pdf_hash=e.sha256;
WITH encoded AS (
    SELECT sha256, replace(encode(string_agg(data, ''::bytea ORDER BY part), 'base64'), E'\n', '') AS base64
    FROM pdf_blob_parts GROUP BY sha256
)
UPDATE document_extractions j SET file=jsonb_build_object(
    'name', COALESCE(j.body->>'sourceName', 'document.pdf'), 'base64', e.base64)
    FROM encoded e WHERE j.pdf_hash=e.sha256 AND j.state <> 'applied';
ALTER TABLE document_files ALTER COLUMN base64 SET NOT NULL;
ALTER TABLE document_files DROP COLUMN pdf_hash;
ALTER TABLE document_extractions DROP COLUMN pdf_hash;
DROP TABLE pdf_blob_parts;
DROP TABLE pdf_blobs;
