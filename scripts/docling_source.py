"""File-backed worker input with support for offline byte inputs."""

from hashlib import file_digest, sha256
from io import BytesIO
from pathlib import Path


def size_and_header(pdf):
    if isinstance(pdf, Path):
        with pdf.open("rb") as stream:
            return pdf.stat().st_size, stream.read(5)
    return len(pdf), pdf[:5]


def pdf_digest(pdf):
    if isinstance(pdf, Path):
        with pdf.open("rb") as stream:
            return file_digest(stream, "sha256").hexdigest()
    return sha256(pdf).hexdigest()


def pdf_input(pdf):
    return pdf if isinstance(pdf, Path) else BytesIO(pdf)
