"""Bounded multipart intake for document and backup files."""

from hashlib import sha256
import json
from threading import Lock

from python_multipart.exceptions import MultipartParseError
from starlette.formparsers import MultiPartException, MultiPartParser

from ..errors import ApiError, require
from ..pdf_storage import PDF_LIMIT, PDF_PAGE_LIMIT, chunks

BACKUP_LIMIT = 2 * 1024**3
MULTIPART_OVERHEAD = 128 * 1024
pdfium_lock = Lock()


class UploadTooLarge(MultiPartException):
    pass


class BoundedMultipart(MultiPartParser):
    def __init__(self, request, limit):
        self.limit = limit
        self.file_size = 0
        super().__init__(request.headers, self.bounded_stream(request), max_files=1, max_fields=1,
                         max_part_size=64 * 1024)

    async def bounded_stream(self, request):
        received = 0
        async for part in request.stream():
            received += len(part)
            if received > self.limit + MULTIPART_OVERHEAD:
                raise UploadTooLarge("요청이 너무 큽니다.")
            yield part

    def on_part_data(self, data, start, end):
        if self._current_part.file is not None:
            self.file_size += end - start
            if self.file_size > self.limit:
                raise UploadTooLarge("파일이 업로드 한도를 초과했습니다.")
        super().on_part_data(data, start, end)

    async def read(self):
        complete = False
        try:
            form = await self.parse()
            if not getattr(self, "completed", False):
                raise MultiPartException("Incomplete multipart upload.")
            complete = True
            return form
        except UploadTooLarge as exc:
            raise ApiError(413, "BODY_TOO_LARGE", exc.message) from exc
        except (MultipartParseError, MultiPartException, ValueError) as exc:
            raise ApiError(400, "INVALID_INPUT", "파일 업로드 형식을 확인해 주세요.") from exc
        finally:
            if not complete:
                for file in self._files_to_close_on_error:
                    file.close()

    def on_end(self):
        super().on_end()
        self.completed = True


def pdf_upload(form):
    from pypdfium2 import PdfDocument, PdfiumError

    upload = form.get("file")
    raw = form.get("metadata")
    require(hasattr(upload, "file") and isinstance(raw, str), "PDF와 문서 정보가 필요합니다.")
    require(0 < (upload.size or 0) <= PDF_LIMIT and upload.file.read(5) == b"%PDF-",
            "유효한 PDF 파일을 선택해 주세요.")
    upload.file.seek(0)
    try:
        metadata = json.loads(raw)
        with pdfium_lock, PdfDocument(upload.file) as pdf:
            require(1 <= len(pdf) <= PDF_PAGE_LIMIT, "PDF는 최대 1,000쪽까지 등록할 수 있습니다.",
                    "INVALID_PAGE_RANGE")
    except (ValueError, PdfiumError, OSError) as exc:
        raise ApiError(400, "INVALID_PDF", "PDF 파일과 문서 정보를 확인해 주세요.") from exc
    require(isinstance(metadata, dict) and "file" not in metadata, "문서 정보를 확인해 주세요.")
    upload.file.seek(0)
    digest = sha256()
    for part in chunks(upload.file):
        digest.update(part)
    upload.file.seek(0)
    return {**metadata, "file": {"name": (upload.filename or "document.pdf")[:200],
                                 "pdf_hash": digest.hexdigest()}}, upload
