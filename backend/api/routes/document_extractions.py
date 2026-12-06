"""Administrator-only intake and review of CPU Docling extraction jobs."""

import base64
import os
import re
from hashlib import sha256

from psycopg.types.json import Jsonb

from ..docling_chunks import reviewed_chunks
from ..docling_review import blocked, by_page, digest, select_chunks, valid_chunks, validate_result
from ..errors import ApiError, require
from ..pdf_storage import (job_source, pdf_response, promote_legacy_source, revision_source,
                           source_digest, store_blob)
from ..rag_jobs import fingerprint
from ..validation import iso_date, stamp, text


PATH = "document-extractions"
META_LIMITS = {"issuer": 200, "issuedAt": 10, "revisedAt": 10, "applicability": 1000}


def enabled():
    return os.getenv("HAEDAP_DOCLING_ENABLED") == "1"


def permit(ctx):
    ctx.db.permit(ctx.user)
    require(enabled(), "PDF 추출 작업 서비스를 확인해 주세요.", "DOCLING_DISABLED", 503)


def identifier(value):
    value = text(value, "작업 ID", 80)
    require(bool(re.fullmatch(r"[a-z0-9][a-z0-9-]*", value)), "작업 ID를 확인해 주세요.")
    return value


def pdf_bytes(file):
    try:
        data = base64.b64decode(file["base64"], validate=True)
    except (TypeError, KeyError, ValueError) as exc:
        raise ApiError(400, "INVALID_INPUT", "PDF 형식을 확인해 주세요.") from exc
    require(data.startswith(b"%PDF-") and len(data) <= 25 * 1024 * 1024,
            "PDF는 25MB 이하의 유효한 파일이어야 합니다.")
    return data


def can_read_job(ctx, body):
    revision = body.get("baseRevision")
    return not revision or ctx.db.can_read_document(ctx.user, revision)


def find(ctx, job_id, *, lock=False):
    job = ctx.db.one("SELECT * FROM document_extractions WHERE id=%s" + (" FOR UPDATE" if lock else ""),
                     (identifier(job_id),))
    require(job and can_read_job(ctx, job["body"]), "PDF 추출 작업을 찾을 수 없습니다.", "NOT_FOUND", 404)
    return job


def index_revision(job):
    return job["body"].get("pendingId") or (job["body"].get("publishedId") if job["state"] == "applied" else None)


def summary(db, job, indexes=None):
    body = job["body"]
    published = body.get("publishedId")
    indexes = indexes or {}
    state = job["state"]
    index_id = index_revision(job)
    if index_id:
        indexes = indexes or {
            "opensearch": db.one("SELECT state,error_code FROM rag_lexical_jobs WHERE document_id=%s", (index_id,)),
            "chroma": db.one("SELECT state,error_code FROM rag_index_jobs WHERE document_id=%s AND fingerprint=%s",
                             (index_id, fingerprint())),
        }
        if state == "applied" and "omissions" in body:
            state = "partial" if body["omissions"] else "done"
        elif state == "applied":
            states = {entry["state"] if entry else "pending" for entry in indexes.values()}
            state = "failed" if states & {"failed", "cancelled"} else "done" if states == {"done"} else "indexing"
            if body["meta"].get("status") == "retired":
                state = "done"
    document = body["document"]
    return {"id": job["id"], "logicalId": job["logical_id"], "title": document["title"],
            "kind": document.get("kind"), "reference": document.get("reference"),
            "baseRevision": body.get("baseRevision"), "uploaded": body.get("uploaded", False),
            "state": state, "extractionState": job["state"], "version": job["version"],
            "publishedId": published, "indexes": indexes, "error": body.get("error"),
            "pageCount": body.get("pageCount", 0), "changedPages": body.get("changedPages"),
            "issues": body.get("issues", {}), "decisions": body.get("decisions", {}),
            "omissions": body.get("pendingSelection", body).get("omissions", {}),
            "failurePhase": body.get("failurePhase")}


def list_jobs(ctx):
    permit(ctx)
    db = ctx.db
    rows = db.all("""SELECT j.id,j.logical_id,j.state,j.version,j.body FROM document_extractions j
                     LEFT JOIN documents d ON d.id=j.body->>'baseRevision'
                     LEFT JOIN document_meta m ON m.id=d.id
                     WHERE j.body->>'baseRevision' IS NULL
                        OR (d.id IS NOT NULL AND COALESCE(m.body->>'status','active')<>'deleted')
                     ORDER BY j.updated_at DESC,j.id""")
    ids = [revision for row in rows if (revision := index_revision(row))]
    index_jobs = {}
    if ids:
        index_jobs = {revision: {"opensearch": None, "chroma": None} for revision in ids}
        for row in db.all("""SELECT document_id,state,error_code,'opensearch' AS engine FROM rag_lexical_jobs
                             WHERE document_id=ANY(%s)
                             UNION ALL
                             SELECT document_id,state,error_code,'chroma' FROM rag_index_jobs
                             WHERE document_id=ANY(%s) AND fingerprint=%s""", (ids, ids, fingerprint())):
            index_jobs[row["document_id"]][row["engine"]] = {key: row[key] for key in ("state", "error_code")}
    return {"jobs": [summary(db, job, index_jobs.get(index_revision(job))) for job in rows]}


def intake_fields(raw, meta):
    require(isinstance(raw, dict) and isinstance(meta, dict), "문서 정보를 확인해 주세요.")
    document = {key: text(raw.get(key), label, size) for key, label, size in (
        ("title", "문서 제목", 200), ("reference", "출처 조항", 200), ("version", "버전", 100))}
    require(raw.get("kind") in ("official-summary", "onboard", "sample"), "문서 종류를 확인해 주세요.")
    require(raw.get("language", "ko") in ("ko", "en", "auto"), "문서 언어를 확인해 주세요.")
    url = raw.get("url")
    require(url is None or (isinstance(url, str) and len(url) <= 4000 and
            url.startswith(("https://", "http://"))), "원문 링크를 확인해 주세요.")
    require(raw["kind"] != "official-summary" or (url and url.startswith("https://")),
            "공식 안내 요약의 HTTPS 링크를 확인해 주세요.")
    iso_date(raw.get("reviewedAt"), "확인일")
    document.update(kind=raw["kind"], url=url, language=raw.get("language", "ko"),
                    reviewedAt=raw["reviewedAt"])
    scope, status = meta.get("scope", "all"), meta.get("status", "active")
    require(scope in ("all", "operator", "admin") and status in ("active", "retired"),
            "문서 열람 범위와 상태를 확인해 주세요.")
    metadata = {"scope": scope, "status": status}
    for key, limit in META_LIMITS.items():
        value = meta.get(key, "")
        require(isinstance(value, str) and len(value) <= limit, "문서 정보 길이를 확인해 주세요.")
        if key in ("issuedAt", "revisedAt") and value:
            iso_date(value, "문서 일자")
        metadata[key] = value
    return document, metadata


def enqueue(ctx):
    permit(ctx)
    db, request = ctx.db, ctx.body
    received = request.pop("_uploaded_pdf", None) if ctx.path == PATH + "/upload" else None
    require(ctx.path != PATH + "/upload" or received is not None, "PDF 파일을 선택해 주세요.")
    job_id = identifier(request.get("id"))
    db.one("SELECT pg_advisory_xact_lock(hashtextextended('document-extraction-intake:' || %s,0))", (job_id,))
    receipt = digest(request)
    prior = db.one("SELECT * FROM document_extractions WHERE id=%s", (job_id,))
    if prior:
        require(can_read_job(ctx, prior["body"]) and prior["body"].get("intake") == receipt,
                "이미 다른 PDF 등록에 사용한 작업입니다.", "VERSION_CONFLICT", 409)
        return {"job": summary(db, prior)}
    revision = request.get("revision")
    upload = request.get("file")
    if revision:
        row = db.one("SELECT * FROM documents WHERE id=%s AND active FOR UPDATE", (identifier(revision),))
        require(row and db.can_read_document(ctx.user, revision), "문서의 현재 개정을 확인해 주세요.",
                "VERSION_CONFLICT", 409)
        logical_id = row["logical_id"]
        meta = db.document_meta(revision)
        original = revision_source(db.db, revision)
        require(original or upload, "저장된 PDF가 없습니다.", "NOT_FOUND", 404)
        open_job = db.one("""SELECT * FROM document_extractions WHERE logical_id=%s
                             AND body->>'baseRevision'=%s AND file IS NULL AND body->>'uploaded' IS DISTINCT FROM 'true'
                             AND state IN ('queued','extracting','prepared','indexing')
                             ORDER BY updated_at DESC LIMIT 1""",
                          (logical_id, revision)) if not upload else None
        if open_job:
            return {"job": summary(db, open_job)}
        document = {key: row[key] for key in ("title", "reference", "version", "kind", "url", "language")}
        document["reviewedAt"] = stamp(row["reviewed_at"])
        if upload:
            document, next_meta = intake_fields(request.get("document"), request.get("meta"))
            next_meta["revision"] = meta["revision"]
            meta = next_meta
    else:
        document, meta = intake_fields(request.get("document"), request.get("meta"))
        logical_id, original = job_id, None
        require(upload, "PDF 파일을 선택해 주세요.")
    file = None
    pdf_hash = None
    if received:
        pdf_hash = upload["pdf_hash"]
    elif upload:
        require(isinstance(upload, dict), "PDF 형식을 확인해 주세요.")
        file = {"name": str(upload.get("name", "document.pdf"))[:200], "base64": upload.get("base64")}
    base_pdf_hash = source_digest(original) if original else None
    reference = pdf_hash
    if received:
        store_blob(db.db, received.file, received.size, pdf_hash)
    elif file:
        pdf_hash = sha256(pdf_bytes(file)).hexdigest()
    else:
        pdf_hash = reference = base_pdf_hash
        promote_legacy_source(db.db, revision, original, pdf_hash)
    body = {"document": document, "meta": meta, "baseRevision": revision, "pdfSha256": pdf_hash,
            "basePdfSha256": base_pdf_hash, "intake": receipt,
            "sameSource": not upload or pdf_hash == base_pdf_hash, "uploaded": bool(upload),
            "sourceName": (upload or original).get("name") or "document.pdf"}
    job = db.one("""INSERT INTO document_extractions(id,logical_id,state,body,file,pdf_hash)
                    VALUES(%s,%s,'queued',%s,%s,%s) RETURNING *""",
                 (job_id, logical_id, Jsonb(body), Jsonb(file) if file else None, reference))
    db.audit(ctx.user, "change", "PDF 추출 접수", job_id, {"revision": revision})
    return {"job": summary(db, job)}


def existing_chunks(db, job):
    body = job["body"]
    if not body.get("sameSource") or not body.get("baseRevision"):
        return []
    return db.all("""SELECT c.heading,c.text,p.page FROM chunks c JOIN chunk_pages p ON p.id=c.id
                     WHERE c.document_id=%s ORDER BY c.position""", (body["baseRevision"],))


def page_number(value, count):
    require(type(value) is int and 1 <= value <= count, "물리 페이지 번호를 확인해 주세요.")
    return value


def detail(ctx):
    permit(ctx)
    job_id, *parts = ctx.path.removeprefix(PATH + "/").split("/")
    job = find(ctx, job_id)
    if not parts:
        return {"job": summary(ctx.db, job)}
    if parts == ["pdf"]:
        source = job_source(ctx.db.db, job)
        require(source, "저장된 PDF가 없습니다.", "NOT_FOUND", 404)
        return pdf_response(ctx.db.db, source)
    if len(parts) == 2 and parts[0] == "page" and parts[1].isascii() and parts[1].isdigit() and len(parts[1]) <= 4:
        result = job["result"]
        require(result, "PDF 추출이 끝난 뒤 확인해 주세요.")
        page = page_number(int(parts[1]), result["page_count"])
        previous = by_page(existing_chunks(ctx.db, job))[page]
        return {"page": page, "chunks": by_page(result["chunks"])[page], "previous": previous,
                "canKeep": valid_chunks(previous), "blocked": blocked(result, page),
                "review": result["review"].get(str(page), []), "errors": result["errors"].get(str(page), [])}
    raise ApiError(404, "NOT_FOUND", "API 경로를 찾을 수 없습니다.")


def change(ctx, allowed):
    permit(ctx)
    job = find(ctx, ctx.body.get("id"), lock=True)
    require(job["version"] == ctx.body.get("version") and job["state"] in allowed,
            "추출 작업이 변경되었습니다. 다시 확인해 주세요.", "VERSION_CONFLICT", 409)
    return job


def check_source(db, job):
    body = job["body"]
    current = db.one("SELECT id FROM documents WHERE logical_id=%s AND active FOR UPDATE", (job["logical_id"],))
    revision = body.get("baseRevision")
    require((current or {}).get("id") == revision, "현재 개정이 바뀌었습니다.", "VERSION_CONFLICT", 409)
    if revision:
        require(db.document_meta(revision).get("revision") == body["meta"].get("revision"),
                "문서 정보가 바뀌었습니다.", "VERSION_CONFLICT", 409)
        original = revision_source(db.db, revision)
        current_hash = source_digest(original) if original else None
        expected = body.get("basePdfSha256", body["pdfSha256"] if not job["file"] else current_hash)
        require(current_hash == expected, "저장된 원본 PDF가 바뀌었습니다.", "VERSION_CONFLICT", 409)
    source = job_source(db.db, job)
    require(source and source_digest(source) == body["pdfSha256"],
            "원본 PDF가 바뀌었습니다.", "VERSION_CONFLICT", 409)


def update(db, job, state, body, result):
    return db.one("""UPDATE document_extractions SET state=%s,body=%s,result=%s,
                   version=version+1,updated_at=now(),claim_token=NULL WHERE id=%s RETURNING *""",
                  (state, Jsonb(body), Jsonb(result) if result else None, job["id"]))


def retry(ctx):
    job = change(ctx, {"review", "failed", "applied"})
    check_source(ctx.db, job)
    body, result = job["body"], job["result"]
    page = ctx.body.get("page")
    if page is None and body.get("pendingId") and body.get("failurePhase") == "indexing":
        from ..docling_publication import retry_indexes
        retry_indexes(ctx.db, body["pendingId"])
        body.update(error=None, failurePhase=None)
        return {"job": summary(ctx.db, update(ctx.db, job, "indexing", body, result))}
    if result and page is not None:
        page_number(page, result["page_count"])
    elif not result:
        require(page is None, "전체 PDF를 다시 추출해 주세요.")
    if body.get("pendingId"):
        ctx.db.discard_staged_document(body.pop("pendingId"))
        body.pop("pendingSelection", None)
    body.update(requestedPage=page, forceOcr=ctx.body.get("ocr") is True, error=None, failurePhase=None)
    if body.get("publishedId"):
        body["changedPages"] = sorted(set(body.get("changedPages") or []) | {page}) if page else None
    return {"job": summary(ctx.db, update(ctx.db, job, "queued", body, result))}


def correct(ctx):
    job = change(ctx, {"review", "applied", "failed"})
    check_source(ctx.db, job)
    body, result = job["body"], job["result"]
    require(result and (job["state"] != "failed" or body.get("error") == "NO_SEARCHABLE_TEXT"),
            "교정할 수 있는 추출 결과를 먼저 확인해 주세요.")
    page = page_number(ctx.body.get("page"), result["page_count"])
    blocks = ctx.body.get("blocks")
    require(isinstance(blocks, list) and 0 < len(blocks) <= 1000, "교정할 내용을 입력해 주세요.")
    try:
        for block in blocks:
            if block["kind"] == "formula":
                latex = block["latex"]
                if not latex.strip() or latex.count("{") != latex.count("}"):
                    raise ValueError("INVALID_FORMULA")
        chunks = reviewed_chunks(page, blocks)
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise ApiError(400, "INVALID_INPUT", "교정한 본문·표·수식 형식을 확인해 주세요.") from exc
    require(valid_chunks(chunks) and sum(len(chunk["text"]) for chunk in chunks) <= 2_000_000,
            "교정한 페이지의 본문을 확인해 주세요.")
    result["chunks"] = sorted([c for c in result["chunks"] if c["page"] != page] + chunks,
                              key=lambda chunk: chunk["page"])
    result["errors"].pop(str(page), None)
    result.get("salvaged", {}).pop(str(page), None)
    result["review"][str(page)] = ["HUMAN_TRANSCRIPTION"]
    body["issues"][str(page)] = {"review": ["HUMAN_TRANSCRIPTION"], "errors": []}
    if body.get("publishedId"):
        body["changedPages"] = sorted(set(body.get("changedPages") or []) | {page})
    ctx.db.audit(ctx.user, "change", "PDF 페이지 교정", job["id"], {"page": page})
    return {"job": summary(ctx.db, update(ctx.db, job, "prepared", body, result))}


def approve(ctx):
    permit(ctx)
    db, request = ctx.db, ctx.body
    job = find(ctx, request.get("id"), lock=True)
    body, result = job["body"], job["result"]
    approval = digest([request.get("version"), request.get("mode"), request.get("decisions")])
    if job["state"] in {"prepared", "indexing", "applied"} and body.get("approval") == approval:
        return {"job": summary(db, job)}
    require(job["state"] == "review" and job["version"] == request.get("version"),
            "검토 결과가 변경되었습니다.", "VERSION_CONFLICT", 409)
    check_source(db, job)
    validate_result(result, body["pdfSha256"])
    _, decisions = select_chunks(result, existing_chunks(db, job), request.get("mode"),
                                 request.get("decisions"), changed_pages=body.get("changedPages"))
    body.update(approval=approval, manualSelection={"mode": request.get("mode"), "decisions": request.get("decisions")})
    db.audit(ctx.user, "change", "PDF 추출 승인", job["id"],
             {"job": job["id"], "mode": request.get("mode"), "pages": decisions})
    return {"job": summary(db, update(db, job, "prepared", body, result))}


GET = {PATH: list_jobs}
GET_PREFIX = [(PATH + "/", detail)]
POST = {PATH: enqueue, PATH + "/upload": enqueue, PATH + "/retry": retry,
        PATH + "/correct": correct, PATH + "/approve": approve}
