"""Process PostgreSQL PDF jobs in the separate Docling environment."""

from contextlib import closing
import os
import re
from hashlib import sha256
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import sleep
from uuid import uuid4

import psycopg
from pypdfium2 import PdfDocument, PdfiumError
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from docling_device import CudaExtractionError
from docling_watchdog import extract_bounded
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from api.docling_review import BLANK_SOURCE_PAGE
from api.pdf_blank_pages import has_no_page_content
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


def copy_verified_source(db, job, pdf):
    source = job_source(db, job)
    if not source:
        raise ValueError("SOURCE_MISSING")
    digest = sha256()
    with pdf.open("wb") as output:
        for part in source_chunks(db, source):
            digest.update(part)
            output.write(part)
    if digest.hexdigest() != job["body"]["pdfSha256"]:
        raise ValueError("SOURCE_CHANGED")


def extract(db, job, models, device="cpu"):
    body = job["body"]
    page = body.get("requestedPage")
    with TemporaryDirectory() as directory:
        pdf = Path(directory) / "source.pdf"
        copy_verified_source(db, job, pdf)
        db.commit()
        result = extract_bounded(pdf, models, device, [page] if page and body.get("forceOcr") else [],
                                 pages=[page] if page else None, batch_size=1, page_batch_size=1, timeout=180,
                                 progress=Path(directory) / "progress.jsonl", salvage_loss=True)
    print(f"PDF extraction {job['id']} device={device} pages={len(result['pages'])} "
          f"peak_cuda_mib={result['peak_cuda_mib']}", flush=True)
    if page:
        previous = job["result"]
        prior_pipeline = re.sub(r"^docling-structure-v10(?:\.[12])?/", "docling-structure-v10.3/", previous["pipeline"])
        if prior_pipeline != result["pipeline"] or previous["page_count"] != result["page_count"]:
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
        if (number not in searchable and key not in result["errors"]
                and BLANK_SOURCE_PAGE not in result["review"].get(key, [])):
            flags = set(result["review"].get(key, [])) | {"NO_SEARCHABLE_TEXT"}
            result["review"][key] = sorted(flags)
    body.update(pageCount=result["page_count"], requestedPage=None, forceOcr=False,
                error=None, issues={key: {"review": result["review"].get(key, []),
                                        "errors": result["errors"].get(key, [])}
                                    for key in result["review"].keys() | result["errors"].keys()})
    if not page:
        body["blankPagesChecked"] = True
    return result


def reconcile_blank_pages(db):
    """Check the original of one older job without changing published chunks."""
    job = db.execute("""SELECT * FROM document_extractions
        WHERE state IN ('applied','failed') AND result IS NOT NULL AND NOT (body ? 'blankPagesChecked')
          AND (body @? '$.omissions.* ? (@.size() == 1 && @[0] == "NO_SEARCHABLE_TEXT")'
            OR body @? '$.pendingSelection.omissions.* ? (@.size() == 1 && @[0] == "NO_SEARCHABLE_TEXT")')
        ORDER BY updated_at,id LIMIT 1 FOR UPDATE SKIP LOCKED""").fetchone()
    if not job:
        db.commit()
        return False
    body, result = job["body"], job["result"]
    selections = (body, body.get("pendingSelection", {}))
    extracted = {str(chunk["page"]) for chunk in result["chunks"]}
    candidates = {key for selection in selections for key, reasons in selection.get("omissions", {}).items()
                  if reasons == ["NO_SEARCHABLE_TEXT"] and key not in extracted and not result["errors"].get(key)}
    blank = set()
    try:
        if candidates:
            with TemporaryDirectory() as directory:
                pdf = Path(directory) / "source.pdf"
                copy_verified_source(db, job, pdf)
                with PdfDocument(pdf) as source:
                    for key in candidates:
                        number = int(key)
                        if 1 <= number <= len(source):
                            with closing(source[number - 1]) as page:
                                if has_no_page_content(page):
                                    blank.add(key)
    except (OSError, ValueError, PdfiumError):
        # Keep the existing diagnostics when the source cannot be verified.
        blank.clear()
    for key in blank:
        result["review"][key] = [BLANK_SOURCE_PAGE]
        body.setdefault("issues", {})[key] = {"review": [BLANK_SOURCE_PAGE], "errors": []}
        for selection in selections:
            if selection.get("omissions", {}).get(key) == ["NO_SEARCHABLE_TEXT"]:
                del selection["omissions"][key]
                selection.setdefault("decisions", {})[key] = "blank"
    body["blankPagesChecked"] = True
    db.execute("UPDATE document_extractions SET body=%s,result=%s,version=version+1 WHERE id=%s",
               (Jsonb(body), Jsonb(result), job["id"]))
    db.commit()
    return True


def process_one(db, models, device="cpu"):
    job = claim(db)
    if not job:
        return False
    body = job["body"]
    try:
        try:
            result = extract(db, job, models, device)
            state = "prepared"
        except (OSError, ValueError, RuntimeError, MemoryError) as exc:
            code = str(exc)
            body["error"] = code if isinstance(exc, CudaExtractionError) or code in {
                "SOURCE_MISSING", "SOURCE_CHANGED", "PIPELINE_CHANGED", "INVALID_PDF", "INVALID_PAGE_RANGE",
            } else "EXTRACTION_FAILED"
            print(f"PDF extraction {job['id']} device={device} failed code={body['error']}", flush=True)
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


def check_worker_device(device):
    if device == "cpu":
        return "cpu"
    if device != "cuda":
        raise SystemExit("HAEDAP_DOCLING_DEVICE must be cpu or cuda.")

    import torch

    if not torch.version.cuda:
        raise SystemExit("CUDA_UNAVAILABLE: this worker image has CPU-only PyTorch.")
    if not torch.cuda.is_available():
        raise SystemExit("CUDA_UNAVAILABLE: PyTorch cannot access an NVIDIA GPU. Check Docker GPU access and the driver.")
    try:
        gpu = torch.cuda.get_device_properties(0)
    except RuntimeError as exc:
        raise SystemExit(f"CUDA_UNAVAILABLE: {exc}") from exc
    return f"cuda torch_cuda={torch.version.cuda} gpu={gpu.name} vram_mib={gpu.total_memory // (1024**2)}"


if __name__ == "__main__":
    models = Path(os.environ["HAEDAP_DOCLING_MODELS"])
    device = os.getenv("HAEDAP_DOCLING_DEVICE", "cpu")
    print(f"Docling PDF worker device={check_worker_device(device)}", flush=True)
    while True:
        try:
            with psycopg.connect(os.environ["DATABASE_URL"], row_factory=dict_row, connect_timeout=5) as connection:
                if process_one(connection, models, device) or reconcile_blank_pages(connection):
                    continue
        except psycopg.Error:
            print("PDF extraction queue temporarily unavailable", flush=True)
        sleep(2)
