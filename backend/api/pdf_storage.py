"""Transactional storage of immutable PDF bytes shared by jobs and revisions."""

import base64
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import uuid4

PDF_LIMIT = 100 * 1024 * 1024
PDF_PAGE_LIMIT = 1000
PART_SIZE = 1024 * 1024


def chunks(stream):
    return iter(lambda: stream.read(PART_SIZE), b"")


def store_blob(conn, stream, size, digest):
    inserted = conn.execute("""INSERT INTO pdf_blobs(sha256,size) VALUES (%s,%s)
                               ON CONFLICT DO NOTHING RETURNING sha256""", (digest, size)).fetchone()
    if inserted:
        stream.seek(0)
        with conn.cursor().copy("COPY pdf_blob_parts(sha256,part,data) FROM STDIN") as copy:
            for number, part in enumerate(chunks(stream)):
                copy.write_row((digest, number, part))


def blob_chunks(conn, digest):
    with conn.cursor(name="pdf_" + uuid4().hex) as cursor:
        cursor.itersize = 4
        cursor.execute("SELECT data FROM pdf_blob_parts WHERE sha256=%s ORDER BY part", (digest,))
        for row in cursor:
            yield row["data"]


def revision_source(conn, revision):
    return conn.execute("SELECT name,base64,pdf_hash FROM document_files WHERE id=%s", (revision,)).fetchone()


def job_source(conn, job):
    if job.get("pdf_hash"):
        return {"pdf_hash": job["pdf_hash"]}
    return job["file"] or revision_source(conn, job["body"].get("baseRevision"))


def source_chunks(conn, source):
    if source.get("pdf_hash"):
        yield from blob_chunks(conn, source["pdf_hash"])
    else:
        yield base64.b64decode(source["base64"], validate=True)


def source_digest(source):
    return source.get("pdf_hash") or sha256(base64.b64decode(source["base64"], validate=True)).hexdigest()


def promote_legacy_source(conn, revision, source, digest):
    if source.get("pdf_hash"):
        return
    from io import BytesIO

    pdf = base64.b64decode(source["base64"], validate=True)
    store_blob(conn, BytesIO(pdf), len(pdf), digest)
    conn.execute("UPDATE document_files SET pdf_hash=%s,base64=NULL WHERE id=%s AND pdf_hash IS NULL",
                 (digest, revision))


def pdf_response(conn, source):
    from starlette.background import BackgroundTask
    from starlette.responses import FileResponse, Response

    headers = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
    if not source.get("pdf_hash"):
        return Response(next(source_chunks(conn, source)), media_type="application/pdf", headers=headers)
    with NamedTemporaryFile(suffix=".pdf", delete=False) as temporary:
        path = Path(temporary.name)
        try:
            for part in source_chunks(conn, source):
                temporary.write(part)
        except BaseException:
            temporary.close()
            path.unlink(missing_ok=True)
            raise
    return FileResponse(path, media_type="application/pdf", headers=headers,
                        background=BackgroundTask(path.unlink, missing_ok=True))
