"""Review and apply one offline extraction to its original logical document."""
from __future__ import annotations

import argparse
from getpass import getpass
import hashlib
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend" if (ROOT / "backend/api").is_dir() else ROOT))
from api.docling_review import select_chunks, validate_result
from api.errors import ApiError, require
from api.passwords import verify_password
from api.pdf_storage import source_chunks
from api.store import Workspace
from api.validation import stamp


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()


def snapshot(store, username, password, document_id, *, lock=False):
    user = store.one("SELECT * FROM users WHERE active AND username=%s" + (" FOR SHARE" if lock else ""),
                     (username,))
    require(user and verify_password(password, user["password"]) and not user["must_change_password"],
            "활성 계정과 비밀번호를 확인해 주세요.", "LOGIN_FAILED", 401)
    store.permit(user)
    row = store.one("""SELECT d.*,f.base64,f.pdf_hash FROM documents d JOIN document_files f ON f.id=d.id
        WHERE d.active AND d.logical_id=%s""" + (" FOR UPDATE OF d" if lock else ""), (document_id,))
    require(row and store.can_read_document(user, row["id"]), "현재 개정과 원본 PDF를 확인해 주세요.")
    meta = store.document_meta(row["id"])
    source = {key: row.pop(key, None) for key in ("base64", "pdf_hash")}
    pdf = b"".join(source_chunks(store.db, source))
    ticket = {"logical_id": document_id, "revision": row["id"], "meta_revision": meta["revision"],
              "pdf_sha256": hashlib.sha256(pdf).hexdigest()}
    return user, row, meta, pdf, ticket


def inspect(ticket, result):
    validate_result(result, ticket["pdf_sha256"])
    chunks = result["chunks"]
    select_chunks(result, [], "full")
    # Identical source and policy retain the same revision even if inference
    # varies slightly on another device. Review binds to the exact output.
    key = digest([result["pipeline"], ticket["pdf_sha256"], result["force_ocr"], result["review_sha256"]])
    approval = digest([ticket, key, chunks, result["review"]])
    return key, approval


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--document-id", required=True, help="Exact logical_id")
    parser.add_argument("--username", required=True, help="Active administrator")
    parser.add_argument("--work-dir", type=Path, required=True, help="Private review directory")
    parser.add_argument("--export", action="store_true", help="Export source.pdf and snapshot.json only")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--approve", help="Digest of the reviewed dry-run")
    parser.add_argument("--page-decisions", type=Path, help="JSON map of page to new, keep or exclude for partial approval")
    args = parser.parse_args(argv)
    if args.export and args.apply or bool(args.approve) != args.apply:
        parser.error("--apply requires --approve and a completed export")
    args.page_decisions = json.loads(args.page_decisions.read_text(encoding="utf-8-sig")) if args.page_decisions else None
    return process_document(args, getpass("Admin password: "))


def process_document(args, password, *, reuse_export=False):
    work = args.work_dir
    with Workspace(os.environ.get("DATABASE_URL", "")) as store:
        if not args.apply:
            store.run("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        actor, row, meta, pdf, current = snapshot(store, args.username, password,
                                                 args.document_id, lock=args.apply)
        if args.export:
            if reuse_export and work.exists():
                require(json.loads((work/"snapshot.json").read_bytes()) == current and
                        hashlib.sha256((work/"source.pdf").read_bytes()).hexdigest() == current["pdf_sha256"],
                        "현재 개정을 새 작업 폴더로 내보내 주세요.", "VERSION_CONFLICT", 409)
                return {"exported": row["id"], "reused": True}
            work.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with TemporaryDirectory(dir=work.parent) as tmp:
                stage = Path(tmp)/"export"
                stage.mkdir(mode=0o700)
                (stage/"source.pdf").write_bytes(pdf)
                (stage/"snapshot.json").write_text(json.dumps(current), encoding="utf-8")
                if work.exists():
                    raise FileExistsError(work)
                stage.rename(work)
            return {"exported": row["id"], "bytes": len(pdf)}
        ticket = json.loads((work / "snapshot.json").read_text(encoding="utf-8"))
        result = json.loads((work / "extraction.json").read_text(encoding="utf-8"))
        require(ticket["logical_id"] == args.document_id and current["pdf_sha256"] == ticket["pdf_sha256"],
                "문서 ID 또는 원본이 변경되었습니다.", "VERSION_CONFLICT", 409)
        decisions = getattr(args, "page_decisions", None)
        if not args.apply and result["errors"] and decisions is None:
            return {"dry_run": True, "applicable": False, "errors": result["errors"], "review": result["review"]}
        chunks = result["chunks"]
        if decisions is None:
            key, approval = inspect(ticket, result)
        else:
            validate_result(result, ticket["pdf_sha256"])
            existing = store.all("""SELECT c.heading,c.text,p.page FROM chunks c JOIN chunk_pages p ON p.id=c.id
                                    WHERE c.document_id=%s ORDER BY c.position""", (row["id"],))
            chunks, decisions = select_chunks(result, existing, "partial", decisions)
            key = digest([result["pipeline"], ticket["pdf_sha256"], chunks, decisions])
            approval = digest([ticket, key, result["review"], result["errors"]])
        raw = {k: row[k] for k in ("title", "kind", "reference", "version", "language", "url")}
        raw.update(id=row["logical_id"], reviewedAt=stamp(row["reviewed_at"]), sections=chunks)
        target_hash = store._document_hash(raw, reprocessing_key=key)
        if args.apply:
            require(args.approve == approval, "검토한 추출 결과의 해시가 다릅니다.")
        if row["hash"] == target_hash:
            return {"id": row["id"], "status": "unchanged"}
        require(current == ticket, "검토 중 문서가 변경되었습니다. 다시 내보내 주세요.", "VERSION_CONFLICT", 409)
        if not args.apply:
            return {"dry_run": True, "chunks": len(chunks), "review": result["review"],
                    **({"pages": decisions, "errors": result["errors"]} if decisions is not None else {}),
                    "approve": approval, "seconds": result["seconds"], "peak_cuda_mib": result["peak_cuda_mib"]}
        saved = store.save_document({"document": raw, "meta": meta, "expectedId": ticket["revision"],
                                     "expectedMetaRevision": ticket["meta_revision"]}, reprocessing_key=key)
        store.audit(actor, "change", "문서 PDF 재처리", saved["id"],
                    {"previous": ticket["revision"], "pipeline": result["pipeline"], "review": approval,
                     **({"pages": decisions} if decisions is not None else {})})
        return {**saved, "indexing": "queued"}


if __name__ == "__main__":
    try:
        print(json.dumps(main(), ensure_ascii=True, indent=2))
    except (ApiError, ValueError, OSError, KeyError) as exc:
        sys.exit(str(exc))
