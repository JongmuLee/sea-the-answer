"""Documents: revisions, chunks, access scope and BM25 search."""

from __future__ import annotations

import base64
import json
import re
from datetime import datetime, timezone

from psycopg.types.json import Jsonb

from ..errors import ApiError, require
from ..rag_preprocessing import preprocess_sections
from ..rag_search import retrieve
from ..rag_embeddings import content_hash
from ..rag_jobs import enqueue
from ..validation import iso_date, sha256, stamp, text


DOCUMENT_ROLES = ("admin", "operator", "viewer")


def role_can_read_scope(role, scope):
    return role == "admin" or scope == "all" or (scope == "operator" and role == "operator")


class DocumentStore:
    def document_meta(self, doc_id: str) -> dict:
        row = self.one("SELECT body FROM document_meta WHERE id=%s", (doc_id,))
        return row["body"] if row else {"scope": "all", "status": "active", "revision": 0}

    def can_read_document(self, user: dict, doc_id: str) -> bool:
        row = self.one("SELECT id FROM documents WHERE id=%s AND NOT pending_index", (doc_id,))
        if not row:
            return False
        meta = self.document_meta(doc_id)
        return meta.get("status") != "deleted" and role_can_read_scope(user["role"], meta.get("scope", "all"))

    def documents(self, user: dict) -> list[dict]:
        rows = self.all("SELECT * FROM documents WHERE NOT pending_index ORDER BY active DESC,title,imported_at DESC")
        result = []
        for row in rows:
            if not self.can_read_document(user, row["id"]):
                continue
            meta = self.document_meta(row["id"])
            sections = self.all("""SELECT c.id,c.heading,c.text,c.position,p.page FROM chunks c
                LEFT JOIN chunk_pages p ON p.id=c.id WHERE c.document_id=%s ORDER BY c.position""", (row["id"],))
            result.append({**{key: stamp(value) for key, value in row.items() if key != "pending_index"}, "meta": meta,
                           **({"accessRoles": [role for role in DOCUMENT_ROLES
                                               if role_can_read_scope(role, meta.get("scope", "all"))]}
                              if user["role"] == "admin" else {}),
                           "currentRevision": row["active"],
                           "active": row["active"] and meta.get("status", "active") == "active",
                           "hasPdf": bool(self.one("SELECT 1 FROM document_files WHERE id=%s", (row["id"],))),
                           "sections": sections})
        return result

    def document_access_impact(self, doc_id):
        document = self.one("SELECT logical_id FROM documents WHERE id=%s", (doc_id,))
        require(document, "문서를 찾을 수 없습니다.", "NOT_FOUND", 404)
        rows = self.all("""SELECT u.role, count(*) AS count FROM queries q
            JOIN query_owner o ON o.id=q.id
            JOIN users u ON u.id=o.owner AND u.active
            WHERE EXISTS (
                SELECT 1 FROM documents d WHERE d.logical_id=%s AND (
                    (q.response->'evidence') @> jsonb_build_array(jsonb_build_object('document_id', d.id))
                    OR (q.response->'relatedEvidence') @> jsonb_build_array(jsonb_build_object('document_id', d.id))
                    OR (q.response->'reportDraft'->'sources') @> jsonb_build_array(d.id)
                    OR (q.response->'reportContext'->'sources') @> jsonb_build_array(d.id)
                    OR (q.response->'catalog'->>'kind' = 'documents'
                        AND (q.response->'catalog'->'items') @> jsonb_build_array(jsonb_build_object('id', d.id)))
                )
            ) GROUP BY u.role""", (document["logical_id"],))
        return {row["role"]: row["count"] for row in rows}

    def document_titles(self, user):
        rows = self.all("SELECT id,title,reference FROM documents WHERE active ORDER BY title,id")
        return [row for row in rows if self.can_read_document(user,row['id'])
                and self.document_meta(row['id']).get('status','active')=='active']

    def allowed_document_ids(self, user: dict) -> list[str]:
        return [doc["id"] for doc in self.documents(user) if doc["active"]]

    @staticmethod
    def _document_hash(raw: dict, *, reprocessing_key: str | None = None) -> str:
        normalized = {"id": raw["id"], "title": raw["title"], "kind": raw["kind"],
                      "url": raw.get("url"), "reference": raw["reference"], "version": raw["version"],
                      "reviewedAt": raw["reviewedAt"], "language": raw.get("language", "ko"),
                      "sections": {"reprocessing": reprocessing_key} if reprocessing_key else raw["sections"]}
        payload = "haedap-chunk-v1\n" + json.dumps(normalized, ensure_ascii=False, separators=(",", ":"))
        return sha256(payload.encode("utf-8"))

    def save_document(self, payload: dict, *, reprocessing_key: str | None = None, stage=False, pdf_ref=None) -> dict:
        mode = payload.get("mode", "content")
        require(mode in ("content", "metadata"), "문서 저장 방식을 확인해 주세요.")
        if mode == "metadata":
            result = self._save_document_metadata(payload)
            # Keep source chunks intact, but repair missing/cancelled/model-stale
            # indexing after metadata-only saves (including reactivation).
            enqueue(self, result["id"])
            return result
        raw = payload.get("document")
        require(isinstance(raw, dict), "문서가 필요합니다.")
        logical_id = text(raw.get("id"), "문서 ID", 80)
        require(bool(re.fullmatch(r"[a-z0-9][a-z0-9-]*", logical_id)), "문서 ID가 올바르지 않습니다.")
        require(raw.get("kind") in ("official-summary", "onboard", "sample"), "문서 종류를 확인해 주세요.")
        require(isinstance(raw.get("sections"), list) and raw["sections"]
                and (reprocessing_key or len(raw["sections"]) <= 1500), "문서 절이 필요합니다.")
        for section in raw["sections"]:
            text(section.get("heading"), "절 제목", 200)
            text(section.get("text"), "본문", 20000)
        reviewed = iso_date(raw.get("reviewedAt"), "확인일")
        title = text(raw.get("title"), "문서 제목", 200)
        reference = text(raw.get("reference"), "출처 조항", 200)
        version = text(raw.get("version"), "버전", 100)
        meta = payload.get("meta") or {}
        require(meta.get("scope", "all") in ("all", "operator", "admin"), "문서 열람 범위를 확인해 주세요.")
        require(meta.get("status", "active") in ("active", "retired"), "문서 상태를 확인해 주세요.")
        current = self.one("SELECT id,hash FROM documents WHERE logical_id=%s AND active=true FOR UPDATE", (logical_id,))
        if "expectedId" in payload:
            require((current or {}).get("id", "") == payload["expectedId"], "문서가 변경되었습니다.", "VERSION_CONFLICT", 409)
        if current and "expectedMetaRevision" in payload:
            require(self.document_meta(current["id"]).get("revision") == payload["expectedMetaRevision"],
                    "문서 정보가 변경되었습니다.", "VERSION_CONFLICT", 409)
        # Only trusted extraction workflows supply this keyword after validation.
        # Uploaded payload fields cannot select the hash namespace.
        digest = self._document_hash(raw, reprocessing_key=reprocessing_key)
        revision_id = logical_id + "-" + digest[:16]
        unchanged = bool(current and current["hash"] == digest)
        if unchanged and reprocessing_key:
            return {"id": revision_id, "status": "unchanged"}
        existing_revision = self.one("SELECT id FROM documents WHERE id=%s", (revision_id,)) if not unchanged else None
        chunks = None
        if not unchanged and not existing_revision:
            chunks = raw["sections"] if reprocessing_key else preprocess_sections(raw["sections"])
            require(bool(chunks), "전처리 후 검색할 본문이 없습니다. 원문을 확인해 주세요.")
        if not unchanged and not stage:
            self.run("UPDATE documents SET active=false WHERE logical_id=%s AND active", (logical_id,))
        if not unchanged and existing_revision:
            if not stage:
                self.run("UPDATE documents SET active=true WHERE id=%s", (revision_id,))
        elif not unchanged:
            self.run("""INSERT INTO documents(id,logical_id,hash,title,kind,url,reference,version,
                reviewed_at,language,active,pending_index) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                (revision_id, logical_id, digest, title, raw["kind"], raw.get("url"), reference,
                 version, reviewed, raw.get("language", "ko"), not stage, stage))
            for position, chunk in enumerate(chunks, 1):
                chunk_id = f"{revision_id}-{position}"
                self.run("INSERT INTO chunks VALUES(%s,%s,%s,%s,%s)",
                         (chunk_id, revision_id, position, chunk["heading"], chunk["text"]))
                self.run("INSERT INTO chunk_pages VALUES(%s,%s)", (chunk_id, chunk["page"]))
        next_meta = {"scope": meta.get("scope", "all"), "status": meta.get("status", "active"),
                     "issuer": meta.get("issuer", ""), "issuedAt": meta.get("issuedAt", ""),
                     "revisedAt": meta.get("revisedAt", ""), "applicability": meta.get("applicability", ""),
                     "revision": int(datetime.now(timezone.utc).timestamp() * 1000)}
        self.run("INSERT INTO document_meta VALUES(%s,%s) ON CONFLICT(id) DO UPDATE SET body=excluded.body",
                 (revision_id, Jsonb(next_meta)))
        if not stage:
            self.update_historical_scope(logical_id, revision_id, next_meta["scope"])
        file = payload.get("file")
        if pdf_ref:
            self.run("""INSERT INTO document_files(id,name,pdf_hash) VALUES(%s,%s,%s)
                        ON CONFLICT(id) DO UPDATE SET name=excluded.name,pdf_hash=excluded.pdf_hash,base64=NULL""",
                     (revision_id, *pdf_ref))
        elif file:
            try:
                raw_bytes = base64.b64decode(file["base64"], validate=True)
            except (ValueError, KeyError) as exc:
                raise ApiError(400, "INVALID_INPUT", "PDF 형식을 확인해 주세요.") from exc
            require(len(raw_bytes) <= 25 * 1024 * 1024 and raw_bytes.startswith(b"%PDF-"), "PDF는 25MB 이하의 유효한 파일이어야 합니다.")
            self.run("""INSERT INTO document_files(id,name,base64) VALUES(%s,%s,%s)
                        ON CONFLICT(id) DO UPDATE SET name=excluded.name,base64=excluded.base64,pdf_hash=NULL""",
                     (revision_id, str(file.get("name", "document.pdf"))[:200], file["base64"]))
        elif current:
            self.run("""INSERT INTO document_files(id,name,base64,pdf_hash)
                        SELECT %s,name,base64,pdf_hash FROM document_files WHERE id=%s
                        ON CONFLICT(id) DO NOTHING""", (revision_id, current["id"]))
        enqueue(self, revision_id)
        return {"id": revision_id, "status": "unchanged" if unchanged else "updated" if current else "created"}

    def update_historical_scope(self, logical_id, revision_id, scope):
        for row in self.all("SELECT id FROM documents WHERE logical_id=%s AND NOT pending_index", (logical_id,)):
            if row["id"] == revision_id:
                continue
            meta = self.document_meta(row["id"])
            if meta.get("scope", "all") != scope:
                self.run("INSERT INTO document_meta VALUES(%s,%s) ON CONFLICT(id) DO UPDATE SET body=excluded.body",
                         (row["id"], Jsonb({**meta, "scope": scope})))

    def publish_staged_document(self, logical_id, revision_id, previous_id):
        if previous_id:
            self.run("UPDATE documents SET active=false WHERE id=%s", (previous_id,))
        self.run("UPDATE documents SET active=true,pending_index=false WHERE id=%s", (revision_id,))
        self.update_historical_scope(logical_id, revision_id, self.document_meta(revision_id)["scope"])

    def discard_staged_document(self, revision_id):
        if not self.one("SELECT id FROM documents WHERE id=%s AND pending_index FOR UPDATE", (revision_id,)):
            return
        self.run("DELETE FROM chunk_pages WHERE id IN (SELECT id FROM chunks WHERE document_id=%s)", (revision_id,))
        self.run("DELETE FROM chunks WHERE document_id=%s", (revision_id,))
        self.run("DELETE FROM document_meta WHERE id=%s", (revision_id,))
        self.run("DELETE FROM document_files WHERE id=%s", (revision_id,))
        self.run("DELETE FROM documents WHERE id=%s", (revision_id,))

    def _save_document_metadata(self, payload: dict) -> dict:
        """Update only metadata; stored chunks must never be treated as source text."""
        raw = payload.get("document")
        require(isinstance(raw, dict) and set(raw) == {"id"}, "정보 수정에는 문서 ID만 전달해 주세요.")
        require("file" not in payload, "PDF 교체는 본문·버전 개정을 이용해 주세요.")
        logical_id = text(raw.get("id"), "문서 ID", 80)
        require(bool(re.fullmatch(r"[a-z0-9][a-z0-9-]*", logical_id)), "문서 ID가 올바르지 않습니다.")
        require(isinstance(payload.get("expectedId"), str) and bool(payload["expectedId"])
                and type(payload.get("expectedMetaRevision")) is int, "현재 문서 버전 정보가 필요합니다.")
        patch = payload.get("meta")
        allowed = {"scope", "status", "issuer", "issuedAt", "revisedAt", "applicability"}
        require(isinstance(patch, dict) and bool(patch) and set(patch) <= allowed, "수정할 문서 정보를 확인해 주세요.")
        if "scope" in patch:
            require(patch["scope"] in ("all", "operator", "admin"), "문서 열람 범위를 확인해 주세요.")
        if "status" in patch:
            require(patch["status"] in ("active", "retired"), "문서 상태를 확인해 주세요.")
        for key, maximum in (("issuer", 200), ("applicability", 1000)):
            if key in patch:
                require(isinstance(patch[key], str) and len(patch[key]) <= maximum, "문서 정보 길이를 확인해 주세요.")
        for key in ("issuedAt", "revisedAt"):
            if key in patch and patch[key] != "":
                iso_date(patch[key], "문서 일자")
        current = self.one("SELECT id,hash FROM documents WHERE logical_id=%s AND active=true FOR UPDATE", (logical_id,))
        require(current and current["id"] == payload["expectedId"], "문서가 변경되었습니다.", "VERSION_CONFLICT", 409)
        old_meta = self.document_meta(current["id"])
        require(old_meta.get("revision", 0) == payload["expectedMetaRevision"],
                "문서 정보가 변경되었습니다.", "VERSION_CONFLICT", 409)
        if all(old_meta.get(key, "") == value for key, value in patch.items()):
            return {"id": current["id"], "status": "unchanged"}
        next_meta = {**old_meta, **patch,
                     "revision": max(int(datetime.now(timezone.utc).timestamp() * 1000),
                                     old_meta.get("revision", 0) + 1)}
        # Preserve the existing policy: access scope applies to historical revisions too.
        self.run("INSERT INTO document_meta VALUES(%s,%s) ON CONFLICT(id) DO UPDATE SET body=excluded.body",
                 (current["id"], Jsonb(next_meta)))
        self.update_historical_scope(logical_id, current["id"], next_meta.get("scope", "all"))
        return {"id": current["id"], "status": "updated"}

    def delete_document(self, doc_id: str) -> dict:
        row = self.one("SELECT id,logical_id,active FROM documents WHERE id=%s FOR UPDATE", (doc_id,))
        require(row and row["active"], "문서를 찾을 수 없습니다.", "VERSION_CONFLICT", 409)
        for item in self.all("SELECT id FROM documents WHERE logical_id=%s", (row["logical_id"],)):
            meta = self.document_meta(item["id"])
            meta["status"] = "deleted"
            self.run("INSERT INTO document_meta VALUES(%s,%s) ON CONFLICT(id) DO UPDATE SET body=excluded.body",
                     (item["id"], Jsonb(meta)))
        self.run("UPDATE documents SET active=false WHERE logical_id=%s AND active", (row["logical_id"],))
        return {"id": doc_id}

    def search(self, user: dict, question: str, kind: str = "all", document_ids: list[str] | None = None) -> list[dict]:
        text(question, "질문", 2000)
        candidates = self.search_candidates(user, kind, document_ids)
        # Filter before either retriever. OpenSearch uses global index statistics.
        # Keep scores internal; /search and /ask retain their evidence contract.
        results = retrieve(question, candidates, top_k=5)
        # Re-read current PG state after potentially slow embedding/remote IO,
        # including requests that fell back to BM25.
        current = {row["id"]: row for row in self.search_candidates(
            user, kind, document_ids, chunk_ids=[row["id"] for row in results])}
        results = [current[row["id"]] for row in results if row["id"] in current
                   and content_hash(row) == content_hash(current[row["id"]])]
        return [{key: value for key, value in row.items() if key != "score"}
                for row in results]

    def search_candidates(self, user: dict, kind: str = "all", document_ids: list[str] | None = None,
                          *, chunk_ids: list[str] | None = None) -> list[dict]:
        """Shared read-only candidate selection for API search and diagnostics."""
        require(kind in ("all", "imo", "manual"), "문서 필터가 올바르지 않습니다.")
        if document_ids is not None:
            require(isinstance(document_ids, list) and 0 < len(document_ids) <= 20
                    and all(isinstance(i, str) and 0 < len(i) <= 200 for i in document_ids)
                    and len(set(document_ids)) == len(document_ids), "선택 문서를 확인해 주세요.")
            allowed = set(self.allowed_document_ids(user))
            require(set(document_ids) <= allowed, "선택 문서를 사용할 수 없습니다. 문서 상태와 열람 권한을 확인해 주세요.",
                    "DOCUMENT_SCOPE_UNAVAILABLE", 403)
        scope_sql = " AND d.id = ANY(%s)" if document_ids is not None else ""
        params = [document_ids] if document_ids is not None else []
        if chunk_ids is not None:
            scope_sql += " AND c.id = ANY(%s)"
            params.append(chunk_ids)
        sql = """SELECT c.id,c.document_id,c.heading,c.text,p.page,d.title,d.kind,d.url,
            d.reference,d.version,d.reviewed_at,d.hash,m.body AS meta
            FROM chunks c JOIN documents d ON d.id=c.document_id
            LEFT JOIN chunk_pages p ON p.id=c.id LEFT JOIN document_meta m ON m.id=d.id
            WHERE d.active=true""" + scope_sql + " ORDER BY d.id,c.position"
        rows = self.all(sql, tuple(params)) if params else self.all(sql)
        candidates = []
        for row in rows:
            meta = row["meta"] or {"scope": "all", "status": "active"}
            if meta.get("status") != "active":
                continue
            scope = meta.get("scope", "all")
            if not role_can_read_scope(user["role"], scope):
                continue
            if kind == "imo" and row["kind"] != "official-summary" or kind == "manual" and row["kind"] == "official-summary":
                continue
            candidates.append({**row, "reviewed_at": stamp(row["reviewed_at"]), "meta": meta})
        return candidates
