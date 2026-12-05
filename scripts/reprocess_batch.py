"""Plan, export, extract, review or apply an administrator's document list."""
import argparse
from getpass import getpass
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
from time import perf_counter

from docling_checkpoint import digest, write_json


def jobs(path, root):
    entries = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(entries, list) or not entries:
        raise ValueError("INVALID_DOCUMENT_LIST")
    seen = set()
    for entry in entries:
        if not isinstance(entry, (str, dict)):
            raise ValueError("INVALID_DOCUMENT_LIST")
        doc_id = entry if isinstance(entry, str) else entry.get("id")
        if not isinstance(doc_id, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,79}", doc_id) or doc_id in seen:
            raise ValueError("INVALID_OR_DUPLICATE_ID")
        if isinstance(entry, dict):
            pages = entry.get("ocr_pages", [])
            if not isinstance(pages, list) or any(type(p) != int or not 1 <= p <= 1000 for p in pages):
                raise ValueError("INVALID_OCR_PAGES")
        seen.add(doc_id)
        key = sha256(doc_id.encode()).hexdigest()
        yield doc_id, root/key, entry if isinstance(entry, dict) else {}


def run(args):
    items = list(jobs(args.manifest, args.work_dir))
    phase = args.phase
    page_batch_size = getattr(args, "page_batch_size", 1)
    accurate_tables = getattr(args, "accurate_tables", False)
    if phase == "plan":
        return [{"id": doc_id, "directory": str(work), "exported": (work/"snapshot.json").is_file(),
                 "extracted": (work/"extraction.json").is_file()} for doc_id,work,_ in items]
    password = getpass("Admin password: ") if phase != "extract" else None
    reader = None
    if phase == "extract":
        from docling_extract import extract, pipeline_version, RegionReader
        reader = RegionReader(args.models.resolve(), args.device, args.batch_size)
    else:
        from reprocess_document import process_document

    args.work_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    records = []
    # The OS releases SQLite's exclusive writer reservation on exit or crash.
    # Only a lock is stored here. Completed pages and reports are atomic files.
    db = sqlite3.connect(args.work_dir/"runner.lock", timeout=0)
    try:
        db.execute("BEGIN IMMEDIATE")
        for doc_id, work, entry in items:
            status_path = args.work_dir/"status"/work.name/(phase+".json")
            previous = json.loads(status_path.read_bytes()) if status_path.exists() else {}
            if args.only_failed and phase != "extract" and previous.get("status") == "ok":
                continue
            start = perf_counter()
            status = {"id": doc_id, "phase": phase}
            write_json(status_path, {**status, "status": "processing"})
            try:
                if phase == "extract":
                    pdf = (work/"source.pdf").read_bytes()
                    ticket = json.loads((work/"snapshot.json").read_bytes())
                    if ticket["logical_id"] != doc_id or ticket["pdf_sha256"] != sha256(pdf).hexdigest():
                        raise ValueError("SNAPSHOT_MISMATCH")
                    edited = work/"reviewed-pages.json"
                    corrections = json.loads(edited.read_bytes()) if edited.exists() else None
                    forced = entry.get("ocr_pages", [])
                    key = digest([ticket["pdf_sha256"], pipeline_version(), corrections, forced,
                                  args.device, args.batch_size, page_batch_size, accurate_tables])
                    output = work/"extraction.json"
                    if (previous.get("status") == "extracted" and previous.get("key") == key and output.is_file()
                            and sha256(output.read_bytes()).hexdigest() == previous["output_sha256"]):
                        status.update(previous, reused_document=True)
                    else:
                        data = extract(pdf, args.models.resolve(), args.device, forced, corrections=corrections,
                                       batch_size=args.batch_size, reader=reader, checkpoint=work/"pages",
                                       progress=work/"progress.jsonl", page_batch_size=page_batch_size,
                                       accurate_tables=accurate_tables)
                        write_json(output, data)
                        status.update(status="needs_review" if data["errors"] else "extracted", key=key,
                                      output_sha256=sha256(output.read_bytes()).hexdigest(),
                                      pages=data["page_count"], reused_pages=data["reused_pages"],
                                      review_pages=len(data["review"]), blocking_pages=len(data["errors"]),
                                      peak_rss_mib=data["peak_rss_mib"], errors=data["errors"])
                        del data
                    del pdf
                else:
                    approval = entry.get("approve")
                    decisions = entry.get("page_decisions")
                    extraction_status = status_path.with_name("extract.json")
                    if phase in {"review", "apply"} and extraction_status.exists():
                        allowed = {"extracted", "needs_review"} if decisions is not None else {"extracted"}
                        if json.loads(extraction_status.read_bytes())["status"] not in allowed:
                            raise ValueError("EXTRACTION_NOT_READY")
                    if phase == "apply" and not approval:
                        status["status"] = "awaiting_approval"
                    else:
                        options = argparse.Namespace(work_dir=work, document_id=doc_id, username=args.username,
                                                     export=phase=="export", apply=phase=="apply", approve=approval,
                                                     page_decisions=decisions)
                        result = process_document(options, password, reuse_export=True)
                        status["result"] = result
                        status["status"] = "needs_review" if result.get("applicable") is False else "ok"
            except Exception as exc:
                # Never log provider exception messages, PDF text, DSNs or secrets.
                code = getattr(exc, "code", None)
                if not code and isinstance(exc, ValueError) and re.fullmatch("[A-Z_]+", str(exc)):
                    code = str(exc)
                status.update(status="failed", reason=code or type(exc).__name__)
            status["seconds"] = round(perf_counter()-start, 3)
            write_json(status_path, status)
            print(json.dumps(status), flush=True)
            records.append(status)
    finally:
        db.close()
    return records


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("phase", nargs="?", default="plan", choices=["plan","export","extract","review","apply"])
    p.add_argument("--manifest", type=Path, required=True)
    p.add_argument("--work-dir", type=Path, required=True)
    p.add_argument("--username")
    p.add_argument("--models", type=Path)
    p.add_argument("--device", choices=["cpu","cuda"], default="cpu")
    p.add_argument("--batch-size", type=int, choices=range(1,9))
    p.add_argument("--page-batch-size", type=int, choices=range(1,9), default=1)
    p.add_argument("--accurate-tables", action="store_true", help="Use the table model on the Docling path")
    p.add_argument("--only-failed", action="store_true", help="Run outstanding or failed entries in this phase")
    args = p.parse_args()
    if args.phase == "extract" and not args.models:
        p.error("extract requires --models")
    if args.phase in {"export","apply","review"} and not args.username:
        p.error("DB operations require --username")
    if args.batch_size is None:
        args.batch_size = 1 if args.device == "cpu" else 4
    records = run(args)
    if args.phase == "plan":
        print(json.dumps(records, indent=2))
    return int(any(r.get("status") in {"failed", "needs_review"} for r in records))


if __name__ == "__main__":
    raise SystemExit(main())
