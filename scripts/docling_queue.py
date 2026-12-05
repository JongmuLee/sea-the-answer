"""Process PostgreSQL PDF jobs in the separate CPU extraction environment."""

import os
import re
from hashlib import sha256
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import sleep
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from docling_watchdog import extract_bounded
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from api.pdf_storage import job_source, source_chunks


def claim(db):
    rows = db.execute("""SELECT id FROM document_extractions WHERE state IN ('queued','extracting')
                        ORDER BY updated_at,id""").fetchall()
    for row in rows:
        identity = row["id"]
        if not db.execute("""SELECT pg_try_advisory_lock(hashtextextended('document-extraction:' || %s,0)) AS locked""",
                          (identity,)).fetchone()["locked"]:
            continue
        job = db.execute("""UPDATE document_extractions SET state='extracting',claim_token=%s,
                            version=version+1,updated_at=now() WHERE id=%s AND state IN ('queued','extracting')
                            RETURNING *""", (uuid4().hex, identity)).fetchone()
        if job:
            db.commit()
            return job
        unlock(db, identity)
    db.commit()
    return None


def unlock(db, identity):
    db.execute("SELECT pg_advisory_unlock(hashtextextended('document-extraction:' || %s,0))", (identity,))
    db.commit()


def extract(db, job, models):
    body = job["body"]
    page = body.get("requestedPage")
    with TemporaryDirectory() as directory:
        pdf = Path(directory) / "source.pdf"
        source = job_source(db, job)
        if not source:
            raise ValueError("SOURCE_MISSING")
        digest = sha256()
        with pdf.open("wb") as output:
            for part in source_chunks(db, source):
                digest.update(part)
                output.write(part)
        db.commit()
        if digest.hexdigest() != body["pdfSha256"]:
            raise ValueError("SOURCE_CHANGED")
        result = extract_bounded(pdf, models, "cpu", [page] if page and body.get("forceOcr") else [],
                                 pages=[page] if page else None, batch_size=1, timeout=180,
                                 progress=Path(directory) / "progress.jsonl", salvage_loss=True)
    if page:
        previous = job["result"]
        if previous["pipeline"] != result["pipeline"] or previous["page_count"] != result["page_count"]:
            raise ValueError("PIPELINE_CHANGED")
        previous["chunks"] = sorted([c for c in previous["chunks"] if c["page"] != page] + result["chunks"],
                                    key=lambda chunk: chunk["page"])
        for key in ("errors", "review", "page_timings", "salvaged"):
            entries = previous.setdefault(key, {})
            entries.pop(str(page), None)
            entries.update({str(k): v for k, v in result[key].items()})
        result = previous
    result["review"] = {str(k): v for k, v in result["review"].items()}
    result["errors"] = {str(k): v for k, v in result["errors"].items()}
    result["page_timings"] = {str(k): v for k, v in result["page_timings"].items()}
    result["salvaged"] = {str(k): v for k, v in result["salvaged"].items()}
    searchable = {c["page"] for c in result["chunks"]}
    if body["document"]["language"] == "auto":
        body["document"]["language"] = "ko" if any(re.search(r"[가-힣]", c["text"]) for c in result["chunks"]) else "en"
    for number in result["pages"]:
        key = str(number)
        if number not in searchable and key not in result["errors"]:
            flags = set(result["review"].get(key, [])) | {"NO_SEARCHABLE_TEXT"}
            result["review"][key] = sorted(flags)
    body.update(pageCount=result["page_count"], requestedPage=None, forceOcr=False,
                error=None, issues={key: {"review": result["review"].get(key, []),
                                        "errors": result["errors"].get(key, [])}
                                    for key in result["review"].keys() | result["errors"].keys()})
    return result


def process_one(db, models):
    job = claim(db)
    if not job:
        return False
    body = job["body"]
    try:
        try:
            result = extract(db, job, models)
            state = "prepared"
        except (OSError, ValueError, RuntimeError, MemoryError) as exc:
            code = str(exc)
            body["error"] = code if code in {"SOURCE_MISSING", "SOURCE_CHANGED", "PIPELINE_CHANGED",
                                            "INVALID_PDF", "INVALID_PAGE_RANGE"} else "EXTRACTION_FAILED"
            body["failurePhase"] = "extraction"
            state, result = "failed", job["result"]
        db.execute("""UPDATE document_extractions SET state=%s,body=%s,result=%s,
                      version=version+1,updated_at=now(),claim_token=NULL
                      WHERE id=%s AND claim_token=%s AND state='extracting'""",
                   (state, Jsonb(body), Jsonb(result) if result else None, job["id"], job["claim_token"]))
        db.commit()
    finally:
        db.rollback()
        unlock(db, job["id"])
    return True


if __name__ == "__main__":
    models = Path(os.environ["HAEDAP_DOCLING_MODELS"])
    while True:
        try:
            with psycopg.connect(os.environ["DATABASE_URL"], row_factory=dict_row, connect_timeout=5) as connection:
                if process_one(connection, models):
                    continue
        except psycopg.Error:
            print("PDF extraction queue temporarily unavailable", flush=True)
        sleep(2)
