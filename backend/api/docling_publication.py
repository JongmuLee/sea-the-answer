"""Stage Docling revisions and activate them after both workers verify their indexes."""

from . import rag_jobs, rag_lexical, rag_lexical_jobs
from .docling_review import automatic_chunks, digest, select_chunks, validate_result
from .errors import ApiError, require
from .routes.document_extractions import check_source, existing_chunks, update


def retry_indexes(store, revision_id):
    store.one("SELECT id FROM documents WHERE id=%s AND pending_index FOR UPDATE", (revision_id,))
    rag_jobs.enqueue(store, revision_id)
    rag_lexical_jobs.enqueue(store, revision_id)


def stage(store, job):
    body, result = job["body"], job["result"]
    validate_result(result, body["pdfSha256"])
    require(all(type(c["page"]) is int and 1 <= c["page"] <= result["page_count"] for c in result["chunks"]),
            "추출 청크의 물리 페이지가 올바르지 않습니다.")
    previous = existing_chunks(store, job)
    changed = body.get("changedPages")
    chunks, decisions, omissions = automatic_chunks(result, previous, changed_pages=changed)
    if manual := body.pop("manualSelection", None):
        chunks, decisions = select_chunks(result, previous, manual["mode"], manual["decisions"], changed_pages=changed)
        omissions = {page: omissions.get(page, ["REVIEW_EXCLUDED"]) for page, choice in decisions.items()
                     if choice == "exclude"}
    all_omissions = {page: reasons for page, reasons in body.get("omissions", {}).items() if page not in decisions}
    all_omissions.update(omissions)
    selection = {"decisions": {**body.get("decisions", {}), **decisions}, "omissions": all_omissions}
    if not chunks:
        body.update(selection)
        raise ApiError(400, "NO_SEARCHABLE_TEXT", "검색할 수 있는 청크가 없습니다.")
    require(sum(len(chunk["text"]) for chunk in chunks) <= 2_000_000, "검색 본문 한도를 넘었습니다.")
    payload = {"document": {**body["document"], "id": job["logical_id"], "sections": chunks},
               "meta": body["meta"], "expectedId": body.get("baseRevision") or ""}
    if job["file"]:
        payload["file"] = job["file"]
    key = digest([job["id"], body.get("baseRevision"), body["pdfSha256"], result["pipeline"], chunks])
    pdf_ref = (body["sourceName"], job["pdf_hash"]) if job.get("pdf_hash") else None
    saved = store.save_document(payload, reprocessing_key=key, stage=True, pdf_ref=pdf_ref)
    body.update(pendingId=saved["id"], pendingSelection=selection, error=None, failurePhase=None)
    update(store, job, "indexing", body, result)


def finish(store, job):
    body, result = job["body"], job["result"]
    pending = body["pendingId"]
    candidate = store.one("SELECT id FROM documents WHERE id=%s AND pending_index FOR UPDATE", (pending,))
    require(candidate, "색인 중인 개정을 찾을 수 없습니다.", "VERSION_CONFLICT", 409)
    lexical = store.one("SELECT state,fingerprint,attempts FROM rag_lexical_jobs WHERE document_id=%s FOR UPDATE",
                        (pending,))
    vector = store.one("""SELECT state,attempts FROM rag_index_jobs
                           WHERE document_id=%s AND fingerprint=%s FOR UPDATE""", (pending, rag_jobs.fingerprint()))
    if not lexical or lexical["state"] == "done" and lexical["fingerprint"] != rag_lexical.fingerprint():
        rag_lexical_jobs.enqueue(store, pending)
        return
    if not vector:
        rag_jobs.enqueue(store, pending)
        return
    if any(index["state"] == "failed" and index["attempts"] >= rag_jobs.MAX_ATTEMPTS
           for index in (lexical, vector)) or vector["state"] == "cancelled":
        body.update(error="INDEXING_FAILED", failurePhase="indexing")
        update(store, job, "failed", body, result)
        return
    if lexical["state"] == vector["state"] == "done":
        store.publish_staged_document(job["logical_id"], pending, body.get("baseRevision"))
        body.update(body.pop("pendingSelection"))
        body.pop("pendingId")
        body.update(publishedId=pending, baseRevision=pending, basePdfSha256=body["pdfSha256"],
                    changedPages=[], meta=store.document_meta(pending), sameSource=True, uploaded=False)
        store.run("UPDATE document_extractions SET file=NULL WHERE id=%s", (job["id"],))
        update(store, job, "applied", body, result)


def process_one(store):
    job = store.one("""SELECT j.* FROM document_extractions j
        LEFT JOIN rag_lexical_jobs l ON l.document_id=j.body->>'pendingId'
        LEFT JOIN rag_index_jobs v ON v.document_id=j.body->>'pendingId' AND v.fingerprint=%s
        WHERE j.state='prepared' OR (j.state='indexing' AND (
            l.state IS NULL OR v.state IS NULL OR v.state='cancelled'
            OR (l.state='done' AND (v.state='done' OR l.fingerprint IS DISTINCT FROM %s))
            OR (l.state='failed' AND l.attempts >= %s) OR (v.state='failed' AND v.attempts >= %s)))
        ORDER BY j.updated_at,j.id LIMIT 1 FOR UPDATE OF j SKIP LOCKED""",
        (rag_jobs.fingerprint(), rag_lexical.fingerprint(), rag_jobs.MAX_ATTEMPTS, rag_jobs.MAX_ATTEMPTS))
    if not job:
        return False
    body = job["body"]
    try:
        with store.db.transaction():
            check_source(store, job)
            if job["state"] == "prepared":
                stage(store, job)
            else:
                finish(store, job)
    except ApiError as exc:
        if pending := body.pop("pendingId", None):
            store.discard_staged_document(pending)
            body.pop("pendingSelection", None)
        body.update(error=exc.code, failurePhase="publication")
        update(store, job, "failed", body, job["result"])
    return True
