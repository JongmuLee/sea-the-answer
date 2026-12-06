-- migrate:up
CREATE FUNCTION adopt_legacy_pdf_content(content text) RETURNS text LANGUAGE plpgsql AS $$
DECLARE
    pdf bytea := decode(content, 'base64');
    identity text := encode(sha256(pdf), 'hex');
    bytes integer := octet_length(pdf);
BEGIN
    INSERT INTO pdf_blobs(sha256,size) VALUES(identity,bytes) ON CONFLICT DO NOTHING;
    IF FOUND THEN
        INSERT INTO pdf_blob_parts(sha256,part,data)
        SELECT identity,n,substring(pdf FROM n * 1048576 + 1 FOR 1048576)
        FROM generate_series(0,(bytes - 1) / 1048576) AS n;
    END IF;
    RETURN identity;
END;
$$;

CREATE FUNCTION adopt_legacy_pdfs() RETURNS void LANGUAGE plpgsql AS $$
DECLARE
    item record;
BEGIN
    FOR item IN SELECT id,base64 FROM document_files WHERE base64 IS NOT NULL FOR UPDATE LOOP
        UPDATE document_files SET pdf_hash=adopt_legacy_pdf_content(item.base64),base64=NULL
        WHERE id=item.id;
    END LOOP;
    FOR item IN SELECT id,file FROM document_extractions WHERE file IS NOT NULL FOR UPDATE LOOP
        UPDATE document_extractions
        SET pdf_hash=adopt_legacy_pdf_content(item.file->>'base64'),
            body=body || jsonb_build_object('sourceName', COALESCE(item.file->>'name','document.pdf'),
                                           'uploaded',true), file=NULL
        WHERE id=item.id;
    END LOOP;
END;
$$;

SELECT adopt_legacy_pdfs();

-- migrate:down
DROP FUNCTION adopt_legacy_pdfs();
DROP FUNCTION adopt_legacy_pdf_content(text);
