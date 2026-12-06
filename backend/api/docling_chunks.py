"""Convert page-local Docling items to the existing search chunk contract."""
from __future__ import annotations

import re
import unicodedata

from .rag_preprocessing import preprocess_sections


def damaged(text):
    return "\ufffd" in text or any(unicodedata.category(c) == "Co" for c in text)


def complete_formula(value):
    stripped = re.sub(r"\\(?:displaystyle|textstyle)\b|\\[,;! ]|\s", "", value)
    if (not stripped or damaged(stripped)
            or re.search(r"(?<!\\)\{\}|(?:^|[=<>])(?:[=<>]|$)|"
                         r"^\\(?:leq|geq|approx|equiv)\b|[+×÷*/]$|\\(?:times|div|cdot|pm)$", stripped)):
        return False
    opened, groups = [], {}
    for match in re.finditer(r"(?<!\\)[{}]", stripped):
        if match[0] == "{":
            opened.append(match.start())
        elif opened:
            groups[opened.pop()] = match.end()
        else:
            return False
    if opened:
        return False
    return all(groups.get(groups.get(match.end(), -1)) is not None
               for match in re.finditer(r"\\[dt]?frac\b", stripped))


def table_chunks(item, doc, heading, limit=900, *, caption=None, local_notes=()):
    """Repeat column names (including units) and caption on every row group."""
    caption = caption or item.caption_text(doc).strip() or heading
    notes = [ref.resolve(doc).text for ref in item.footnotes]
    prefix = "\n".join(dict.fromkeys([caption, *notes, *local_notes]))
    grid = item.data.grid
    if not grid or not grid[0]:
        raise ValueError("EMPTY_TABLE")
    headers = []
    for row in grid:
        if not any(cell.column_header for cell in row):
            break
        headers.append(row)

    def cell_text(cell):
        formulas = re.findall(r"\\\((.*?)\\\)|\\\[(.*?)\\\]", cell.text, re.S)
        if any(not complete_formula(inline or display) for inline, display in formulas):
            raise ValueError("INCOMPLETE_TABLE_FORMULA")
        return cell.text.strip().replace("|", r"\|").replace("\n", "<br>")

    labels = [" / ".join(dict.fromkeys(cell_text(cell) for cell in column if cell.text.strip()))
              for column in zip(*headers)]
    rows = [[cell_text(cell) if i == cell.start_col_offset_idx or cell.col_span == 1 else ""
             for i, cell in enumerate(row)] for row in grid[len(headers):]]
    return pack_table(prefix, labels, rows, limit)


def pack_table(prefix, labels, rows, limit=900):
    def line(values):
        return "| " + " | ".join(values) + " |"

    if labels:
        prefix += "\n" + line(labels) + "\n" + line(["---"] * len(labels))
    if not rows:
        raise ValueError("NO_TABLE_BODY")
    chunks = []
    group = prefix
    for values in rows:
        if labels and len(values) != len(labels):
            raise ValueError("TABLE_WIDTH_MISMATCH")
        row = line(values)
        if len(group) + 1 + len(row) > limit and group != prefix:
            if not labels:
                raise ValueError("MISSING_TABLE_HEADERS")
            chunks.append(group)
            group = prefix
        group += "\n" + row
    return chunks + [group]


def reviewed_chunks(page, blocks):
    """Human transcription of a complete physical page, bound to its PDF digest by the caller."""
    chunks = []
    for block in blocks:
        section = {"page": page, "heading": block["heading"]}
        if block["kind"] == "text":
            chunks.extend(preprocess_sections([{**section, "text": block["text"]}]))
        elif block["kind"] == "formula":
            chunks.append({**section, "text": r"\[" + block["latex"] + r"\]"})
        elif block["kind"] == "table":
            chunks.extend({**section, "text": value} for value in
                          pack_table(block["heading"], block["headers"], block["rows"]))
        else:
            raise ValueError("UNKNOWN_REVIEW_BLOCK")
    if not chunks or any(not c["text"].strip() or damaged(c["heading"]+c["text"]) for c in chunks):
        raise ValueError("INVALID_REVIEWED_PAGE")
    return chunks


def page_chunks(doc, page, *, recoverable_prose=None):
    chunks, prose, review, errors = [], [], set(), set()
    heading = f"페이지 {page}"

    def flush():
        if prose:
            chunks.extend(preprocess_sections([{"page": page, "heading": heading,
                                                "text": "\n".join(prose)}]))
            prose.clear()

    items = [item for item, _level in doc.iterate_items()
             if any(p.page_no == page for p in getattr(item, "prov", []))]
    structural = [p.bbox.to_top_left_origin(page_height=doc.pages[page].size.height)
                  for item in items if item.label.value in ("table", "formula", "picture", "code")
                  for p in item.prov if p.page_no == page] if recoverable_prose is not None else []

    for item in items:
        prov = getattr(item, "prov", [])
        if not prov or page not in {p.page_no for p in prov}:
            continue
        if len({p.page_no for p in prov}) != 1:
            errors.add("AMBIGUOUS_PAGE")
            continue
        label = item.label.value
        value = getattr(item, "text", "").strip()
        if label in {"section_header", "title"} and value:
            flush()
            heading = value[:200]
        if label == "table":
            flush()
            review.add("CHECK_TABLE_CELLS_AND_UNITS")
            try:
                for block in table_chunks(item, doc, heading):
                    chunks.append({"page": page, "heading": (item.caption_text(doc) or heading)[:200],
                                   "text": block})
            except ValueError as exc:
                errors.add(str(exc))
        elif label == "formula":
            flush()
            review.add("CHECK_FORMULA_STRUCTURE")
            if not complete_formula(value):
                errors.add("INCOMPLETE_FORMULA")
            else:
                chunks.append({"page": page, "heading": heading, "text": r"\[" + value + r"\]"})
        elif value:
            prose.append(value)
            if (recoverable_prose is not None and structural
                    and not damaged(value) and len(re.findall(r"[A-Za-z가-힣]{2,}", value)) >= 2
                    and not re.search(r"[=<>×÷√∫∑]|[\U0001d400-\U0001d7ff]", value)):
                areas = [p.bbox.to_top_left_origin(page_height=doc.pages[page].size.height) for p in prov]
                if all(not (a.l < b.r and a.r > b.l and a.t < b.b and a.b > b.t)
                       for a in areas for b in structural):
                    recoverable_prose.extend(preprocess_sections([{"page": page, "heading": heading, "text": value}]))
    flush()
    if any(damaged(c["text"] + c["heading"]) for c in chunks):
        errors.add("UNMAPPED_GLYPH")
    if any(len(c["text"]) > 20000 for c in chunks):
        errors.add("STRUCTURE_TOO_LARGE")
    if not chunks:
        review.add("NO_SEARCHABLE_TEXT")
    return chunks, review, errors
