-- migrate:up
ALTER TABLE documents ADD COLUMN pending_index boolean NOT NULL DEFAULT false;
ALTER TABLE document_extractions DROP CONSTRAINT document_extractions_state_check;
ALTER TABLE document_extractions ADD CHECK
    (state IN ('queued','extracting','review','prepared','indexing','failed','applied'));
CREATE INDEX document_extractions_publication ON document_extractions(updated_at, id)
    WHERE state IN ('prepared','indexing');

DROP TRIGGER rag_lexical_documents ON documents;
CREATE TRIGGER rag_lexical_documents AFTER INSERT OR DELETE ON documents
    FOR EACH ROW EXECUTE FUNCTION rag_lexical_changed();
CREATE TRIGGER rag_lexical_document_update AFTER UPDATE ON documents
    FOR EACH ROW WHEN (NOT (OLD.pending_index AND NEW.active AND NOT NEW.pending_index
        AND (to_jsonb(OLD)-'active'-'pending_index') = (to_jsonb(NEW)-'active'-'pending_index')))
    EXECUTE FUNCTION rag_lexical_changed();

-- migrate:down
DROP TRIGGER rag_lexical_document_update ON documents;
DROP TRIGGER rag_lexical_documents ON documents;
CREATE TRIGGER rag_lexical_documents AFTER INSERT OR UPDATE OR DELETE ON documents
    FOR EACH ROW EXECUTE FUNCTION rag_lexical_changed();
DELETE FROM chunk_pages WHERE id IN
    (SELECT c.id FROM chunks c JOIN documents d ON d.id=c.document_id WHERE d.pending_index);
DELETE FROM chunks WHERE document_id IN (SELECT id FROM documents WHERE pending_index);
DELETE FROM document_meta WHERE id IN (SELECT id FROM documents WHERE pending_index);
DELETE FROM document_files WHERE id IN (SELECT id FROM documents WHERE pending_index);
DELETE FROM documents WHERE pending_index;
ALTER TABLE documents DROP COLUMN pending_index;
DROP INDEX document_extractions_publication;
UPDATE document_extractions SET state='review',body=body-'pendingId'-'pendingSelection'
    WHERE state IN ('prepared','indexing');
UPDATE document_extractions SET body=body-'pendingId'-'pendingSelection'
    WHERE state='failed' AND body ? 'pendingId';
ALTER TABLE document_extractions DROP CONSTRAINT document_extractions_state_check;
ALTER TABLE document_extractions ADD CHECK (state IN ('queued','extracting','review','failed','applied'));
