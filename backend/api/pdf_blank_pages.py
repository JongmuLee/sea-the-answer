"""Identify physically empty pages while retaining pages with images or annotations."""

from pypdfium2.raw import FPDFPage_CountObjects, FPDFPage_GetAnnotCount


def has_no_page_content(page):
    return FPDFPage_CountObjects(page) == 0 and FPDFPage_GetAnnotCount(page) == 0
