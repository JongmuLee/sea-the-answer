"""Stream immutable PDFs into and out of portable workspace archives."""

from hashlib import sha256
import json
import re
from shutil import copyfileobj
from tempfile import TemporaryFile
from zipfile import BadZipFile, ZipFile

from .errors import ApiError, require
from .pdf_storage import PART_SIZE, PDF_LIMIT, blob_chunks, chunks, store_blob

MANIFEST = "workspace.json"
MANIFEST_LIMIT = 100 * 1024**2


def referenced_blobs(tables):
    references = set()
    for table in ("document_files", "document_extractions"):
        for row in tables.get(table, []):
            require(isinstance(row, dict), "백업의 PDF 참조 형식이 올바르지 않습니다.")
            digest = row.get("pdf_hash")
            if digest is not None:
                require(isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest),
                        "백업의 PDF 참조 형식이 올바르지 않습니다.")
                references.add(digest)
    return references


def pdf_member(digest):
    return "pdf/" + digest + ".pdf"


def write_archive(path, snapshot, connection):
    with ZipFile(path, "w") as archive:
        archive.writestr(MANIFEST, json.dumps(snapshot, ensure_ascii=False).encode("utf-8"))
        for digest in snapshot["pdfs"]:
            with archive.open(pdf_member(digest), "w") as member:
                for part in blob_chunks(connection, digest):
                    member.write(part)


def read_manifest(archive):
    try:
        require(archive.getinfo(MANIFEST).file_size <= MANIFEST_LIMIT, "백업 문서 정보가 너무 큽니다.")
        return json.loads(archive.read(MANIFEST))
    except (KeyError, BadZipFile, ValueError, RuntimeError) as exc:
        raise ApiError(400, "INVALID_BACKUP", "백업 ZIP의 문서 정보를 읽을 수 없습니다.") from exc


def validate_catalogue(snapshot):
    files = snapshot.get("pdfs")
    require(isinstance(files, dict) and all(
        isinstance(key, str) and re.fullmatch(r"[0-9a-f]{64}", key)
        and type(size) is int and 0 < size <= PDF_LIMIT for key, size in files.items()
    ), "백업의 PDF 목록이 올바르지 않습니다.")
    require(set(files) == referenced_blobs(snapshot["tables"]), "백업에 필요한 PDF 원본이 없습니다.")


def check_archive(archive, snapshot, connection=None):
    validate_catalogue(snapshot)
    expected = [MANIFEST, *(pdf_member(key) for key in snapshot["pdfs"])]
    require(sorted(archive.namelist()) == sorted(expected), "백업 ZIP의 파일 목록이 올바르지 않습니다.")
    try:
        for digest, size in snapshot["pdfs"].items():
            name = pdf_member(digest)
            require(archive.getinfo(name).file_size == size, "백업 PDF 크기가 일치하지 않습니다.")
            with archive.open(name) as source, TemporaryFile() as temporary:
                require(source.peek(5).startswith(b"%PDF-"), "백업 PDF 형식이 올바르지 않습니다.")
                checksum = sha256()
                received = 0
                for part in chunks(source):
                    received += len(part)
                    require(received <= size, "백업 PDF 크기가 일치하지 않습니다.")
                    checksum.update(part)
                    if connection is not None:
                        temporary.write(part)
                require(received == size and checksum.hexdigest() == digest, "백업 PDF 해시가 일치하지 않습니다.")
                if connection is not None:
                    store_blob(connection, temporary, size, digest)
    except (BadZipFile, RuntimeError, OSError) as exc:
        raise ApiError(400, "INVALID_BACKUP", "백업 PDF를 읽을 수 없습니다.") from exc


def copy_archive(source, target):
    source.seek(0)
    with target.open("wb") as output:
        copyfileobj(source, output, PART_SIZE)
