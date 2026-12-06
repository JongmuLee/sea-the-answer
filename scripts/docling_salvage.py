"""Recover native prose only where the PDF separates it from damaged structure."""

import re

from api.docling_chunks import damaged
from api.docling_equations import adobe_symbol
from docling_tables import table_note_start
from docling_source import pdf_input


UNSAFE = re.compile(r"[=≈±≤≥∑∫√^{}\\]|[\u0000\u2200-\u22ff\U0001d400-\U0001d7ff]|\(cid:\d+\)|\b[A-Za-z]\s*/\s*[A-Za-z]\b")


def overlaps(line, box):
    left, top, right, bottom = box
    return line["x0"] < right and line["x1"] > left and line["top"] < bottom and line["bottom"] > top


def prose_line(line):
    value = line["text"].strip()
    if damaged(value) or UNSAFE.search(value) or len(re.findall(r"[가-힣A-Za-z]{2,}", value)) < 2:
        return False
    chars = [char for char in line["chars"] if char["text"].strip()]
    return all(right["x0"] - left["x1"] <= 20 for left, right in zip(chars, chars[1:]))


def normalize_line(line):
    # Only replace when the code has one known meaning throughout the line.
    text = line["text"]
    for char in line["chars"]:
        value = char["text"]
        if damaged(value) and (mapped := adobe_symbol(value, char["fontname"])):
            if all(other["text"] != value or adobe_symbol(value, other["fontname"]) == mapped
                   for other in line["chars"]):
                text = text.replace(value, mapped)
    return {**line, "text": text}


def note_paragraphs(lines):
    groups = []
    for line in lines:
        if not groups or re.match(r"^\s*\(\d+\)", line["text"]):
            groups.append([])
        groups[-1].append(line)
    return groups


def pdfium_lines(page):
    """Keep original text lines and geometry when a PDF stores text in forms."""
    from docling_math import bounds, positioned_glyphs

    lines, group, pieces = [], [], []

    def finish():
        if group:
            x0, top, x1, bottom = bounds(group)
            chars = [{"text": g.symbol or g.text, "x0": g.box[0], "x1": g.box[2]} for g in group]
            lines.append({"text": "".join(pieces), "x0": x0, "x1": x1, "top": top, "bottom": bottom,
                          "chars": chars})
        group.clear()
        pieces.clear()

    for glyph in positioned_glyphs(page, {}):
        if glyph.text in ("\r", "\n"):
            finish()
        else:
            pieces.append(glyph.symbol or glyph.text)
            if glyph.text.strip():
                group.append(glyph)
    finish()
    return lines


def salvage(pdf, number, layout=None, *, text_only_error=False, verified_regions=(), unresolved_table=False):
    from contextlib import closing
    from pypdfium2 import PdfDocument
    import pdfplumber
    from pdfminer.pdfexceptions import PDFException

    try:
        with pdfplumber.open(pdf_input(pdf), pages=[number]) as document:
            page = document.pages[0]
            if page.rotation:
                return []
            lines = [normalize_line(line) for line in page.extract_text_lines()]
            with PdfDocument(pdf_input(pdf)) as native, closing(native[number-1]) as physical:
                alternate = pdfium_lines(physical)
            if sum(len(line["text"]) for line in alternate) > 1.2 * sum(len(line["text"]) for line in lines):
                lines = alternate
            tables = [table for table in page.find_tables() if len(table.columns) > 1]
            table_boxes, object_boxes, text_boxes = [table.bbox for table in tables], [], []
            pictures = []
            if layout:
                for item, _ in layout.iterate_items():
                    label = item.label.value
                    prose_labels = {"text", "paragraph", "list_item", "footnote", "section_header", "title", "caption"}
                    if label in {"table", "formula", "picture", "code"} | prose_labels:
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
                            if label in prose_labels:
                                text_boxes.append(bounds)
                            else:
                                (table_boxes if label == "table" else object_boxes).append(bounds)
                                if label == "picture":
                                    pictures.append(bounds)
            if unresolved_table and not (table_boxes or pictures):
                return []
            object_boxes.extend(box for box, _ in verified_regions)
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
    groups = []
    # Keep recovered structures in reading order among the prose.
    for box, _ in sorted(verified_regions, key=lambda region: (region[0][1], region[0][0])):
        before = [line for line in selections if line["bottom"] <= box[1]]
        selections = [line for line in selections if line["bottom"] > box[1]]
        if before:
            groups.append(("본문", before))
    groups.append(("본문", selections))
    groups.extend(("비고", paragraph) for paragraph in notes)
    ordered = [(group[0]["top"], [{"page": number, "heading": f"페이지 {number} · {label}",
                                  "text": "\n".join(line["text"].strip() for line in group)}])
               for label, group in groups if group]
    ordered.extend((box[1], chunks) for box, chunks in verified_regions)
    return [chunk for _, chunks in sorted(ordered, key=lambda entry: entry[0]) for chunk in chunks]
