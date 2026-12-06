import asyncio

import pytest
from starlette.requests import Request

from api.errors import ApiError
from api.web.uploads import BoundedMultipart


PREFIX = (b"--upload\r\nContent-Disposition: form-data; name=\"file\"; filename=\"source.pdf\"\r\n"
          b"Content-Type: application/pdf\r\n\r\n")
SUFFIX = b"\r\n--upload--\r\n"


def request_from(*parts):
    pieces = iter(parts)
    received = []

    async def receive():
        data = next(pieces, None)
        received.append(data)
        return {"type": "http.request", "body": data or b"", "more_body": data is not None}

    request = Request({"type": "http", "headers": [
        (b"content-type", b"multipart/form-data; boundary=upload"),
    ]}, receive=receive)
    return request, received


def test_streamed_file_accepts_exact_size():
    pdf = b"%PDF-test"
    request, _ = request_from(PREFIX, pdf[:5], pdf[5:], SUFFIX)

    async def upload():
        form = await BoundedMultipart(request, len(pdf)).read()
        try:
            assert await form["file"].read() == pdf
        finally:
            await form.close()

    asyncio.run(upload())


def test_streaming_size_limit_checks_actual_bytes_before_end_of_request():
    request, received = request_from(PREFIX, b"%PDF-", b"x" * 32, SUFFIX, b"unused")
    parser = BoundedMultipart(request, 8)
    with pytest.raises(ApiError) as error:
        asyncio.run(parser.read())
    assert error.value.status == 413
    assert SUFFIX not in received
    assert all(file.closed for file in parser._files_to_close_on_error)


def test_truncated_body_does_not_create_an_upload():
    request, _ = request_from(PREFIX, b"%PDF-unfinished")
    parser = BoundedMultipart(request, 100)
    with pytest.raises(ApiError) as error:
        asyncio.run(parser.read())
    assert error.value.status == 400
    assert all(file.closed for file in parser._files_to_close_on_error)
