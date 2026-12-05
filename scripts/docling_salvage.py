"""Recover native prose only where the PDF separates it from damaged structure."""

import re

from api.docling_chunks import damaged
from docling_tables import table_note_start
from docling_source import pdf_input


UNSAFE = re.compile(r"[=≈±≤≥∑∫√^{}\\]|[\u0000\u2200-\u22ff]|\(cid:\d+\)|\b[A-Za-z]\s*/\s*[A-Za-z]\b")


def overlaps(line, box):
    left, top, right, bottom = box
    return line["x0"] < right and line["x1"] > left and line["top"] < bottom and line["bottom"] > top


def prose_line(line):
    value = line["text"].strip()
    if damaged(value) or UNSAFE.search(value) or len(re.findall(r"[가-힣A-Za-z]{2,}", value)) < 2:
        return False
    chars = [char for char in line["chars"] if char["text"].strip()]
    return all(right["x0"] - left["x1"] <= 20 for left, right in zip(chars, chars[1:]))


def note_paragraphs(lines):
    groups = []
    for line in lines:
        if not groups or re.match(r"^\s*\(\d+\)", line["text"]):
            groups.append([])
        groups[-1].append(line)
    return groups


def salvage(pdf, number, layout=None, *, text_only_error=False):
    import pdfplumber
    from pdfminer.pdfexceptions import PDFException

    try:
        with pdfplumber.open(pdf_input(pdf), pages=[number]) as document:
            page = document.pages[0]
            if page.rotation:
                return []
            lines = page.extract_text_lines()
            tables = [table for table in page.find_tables() if len(table.columns) > 1]
            table_boxes, object_boxes, text_boxes = [table.bbox for table in tables], [], []
            if layout:
                for item, _ in layout.iterate_items():
                    label = item.label.value
                    if label in {"table", "formula", "picture", "code", "text", "paragraph", "list_item", "footnote"}:
                        for region in item.prov:
                            if region.page_no != number:
                                continue
                            box = region.bbox.to_top_left_origin(page_height=page.height)
                            bounds = (box.l, box.t, box.r, box.b)
                            # Layout sometimes labels a whole ruled table as a picture.
                            # The grid still masks its contents, including any non-prose notes.
                            if label == "picture" and any(all(abs(a-b) <= 3 for a, b in zip(bounds, table.bbox))
                                                          for table in tables):
                                continue
                            if label in {"text", "paragraph", "list_item", "footnote"}:
                                text_boxes.append(bounds)
                            else:
                                (table_boxes if label == "table" else object_boxes).append(bounds)
            bounded_structure = bool(table_boxes or object_boxes)
            if not bounded_structure and not (text_only_error and text_boxes):
                return []
            # A wide ruled table can have row labels extending beyond its border.
            bands = [(0, top, page.width, bottom) for _, top, _, bottom in table_boxes]
            selections = [line for line in lines if prose_line(line) and
                          (bounded_structure or any(overlaps(line, box) for box in text_boxes)) and
                          not any(overlaps(line, box) for box in bands + object_boxes)]
            notes = []
            for table in tables:
                last = set(table.rows[-1].cells) - {None}
                if len(last) != 1:
                    continue
                footer = next(iter(last))
                if (footer[0], footer[2]) != (table.bbox[0], table.bbox[2]):
                    continue
                local = [line for line in lines
                         if footer[0] <= line["x0"] <= line["x1"] <= footer[2]
                         and footer[1] <= line["top"] <= line["bottom"] <= footer[3]]
                if local and table_note_start(local[0]["text"].lstrip("\\")):
                    for paragraph in note_paragraphs(local[1:]):
                        if all(prose_line(line) and not any(overlaps(line, box) for box in object_boxes)
                               for line in paragraph):
                            notes.append(paragraph)
    except (PDFException, IndexError, ValueError, RuntimeError, OSError):
        return []
    groups = [("본문", selections), *(("비고", paragraph) for paragraph in notes)]
    return [{"page": number, "heading": f"페이지 {number} · {label}",
             "text": "\n".join(line["text"].strip() for line in group)} for label, group in groups if group]
