from copy import deepcopy
from types import SimpleNamespace

import pytest

from api.docling_chunks import damaged, pack_table, reviewed_chunks
from api.errors import ApiError
from api.store.documents import DocumentStore
from scripts.reprocess_document import inspect
from scripts.docling_math import Glyph, join_math_glyphs, merge_regions
from scripts.docling_math import linear_math, native_expression
from scripts.docling_math import RegionReader, native_cell_text, native_dimension_lines
from scripts.docling_checkpoint import digest, read_page, write_json
from scripts.docling_tables import nearby_caption, panel_chunks, recover_headers, ruled_header_chunks


def test_native_cells_preserve_prose_and_require_visible_power_and_radical_bounds():
    def glyph(text, x, y, size=10, w=4, h=6, symbol=None):
        return Glyph(text, (x,y-h,x+w,y), y, size, symbol)

    cell = [glyph("길", 0, 10), glyph("이", 4, 10), glyph("\ue001", 14, 10, symbol="W"),
            glyph("(", 24, 10), glyph("m", 28, 10), glyph("m", 32, 10),
            glyph("2", 36, 7, size=7, w=3, h=4), glyph(")", 39, 10)]
    assert native_cell_text(cell) == "길이 W (mm²)"
    assert not native_cell_text([*cell[:-2], glyph("2", 43, 7, size=7, w=3), cell[-1]])

    root = [glyph("L", 0, 10), glyph("=", 5, 10),
            glyph("\ue010", 12, 11, w=6, h=10, symbol="√"),
            Glyph("\ue011", (18,1,23,1.5), 7, 10, "―"), glyph("A", 18.2, 10, w=5)]
    mixed = root + [glyph("참", 0, 25), glyph("고", 5, 25)]
    assert native_cell_text(mixed) == r"\(L=\sqrt{A}\)" + "\n참고"
    assert not native_cell_text([*root[:-1], glyph("A", 22.2, 10, w=5)])

    marker = [glyph("(", 7, 7, size=6, w=1), glyph("4", 2, 18, size=6, w=2),
              glyph(")", 4, 18, size=6, w=1)]
    assert native_cell_text([glyph("A", 1, 10), *marker]) == r"A \(^{(4)}\)"
    assert not native_cell_text([glyph("A", 1, 10), *marker[:-1]])


def test_ruled_headers_keep_merged_values_and_notes_attached_to_columns():
    primary = (0, 0, 10, 20)
    heading = (10, 0, 70, 10)
    subheads = [(x, 10, x+10, 20) for x in range(10, 70, 10)]
    body = [(0, 20, 10, 30), (10, 20, 30, 30), *[(x, 20, x+10, 30) for x in range(30, 70, 10)]]
    note = (0, 30, 70, 40)
    rows = [[primary, heading], subheads, body, [note]]
    table = SimpleNamespace(bbox=(0, 0, 70, 40), cells=[box for row in rows for box in row],
                            rows=[SimpleNamespace(cells=row) for row in rows])
    text = ["Grade", "Strength (MPa)", *list("ABCDEF"), "X", "235", "400", "20", "30", "40",
            "(비고)\n(1) Note"]
    glyphs = [Glyph(value, (l+1, t+1, l+2, t+2)) for value,(l,t,_,_) in zip(text, table.cells, strict=True)]
    parts = ruled_header_chunks(table, "Table 1", glyphs, lambda chars: "".join(g.text for g in chars))
    assert parts and "Strength (MPa) / A | Strength (MPa) / B" in parts[0]
    assert "| X | 235 | 235 | 400 |" in parts[0]
    assert "(1) Note" in parts[0]
    glyphs.append(Glyph("ambiguous", (8,23,12,25)))
    assert ruled_header_chunks(table, "Table 1", glyphs, lambda chars: "".join(g.text for g in chars)) is None

def test_ruled_diagonal_recovers_missing_header_without_moving_columns():
    table = SimpleNamespace(
        rows=[SimpleNamespace(cells=[(0,y,10,y+10), (10,y,20,y+10)]) for y in (0,10,20)],
        page=SimpleNamespace(lines=[{"x0": 0, "x1": 10, "top": 0, "bottom": 10}]),
    )
    first = SimpleNamespace(start_row_offset_idx=0, end_row_offset_idx=1, column_header=False,
                            bbox=(1,7,4,9), text="Row")
    second = SimpleNamespace(start_row_offset_idx=0, end_row_offset_idx=1, column_header=False,
                             bbox=(14,3,16,7), text="Value")
    glyphs = [Glyph("Column", (7,1,9,3)), Glyph("Row", (1,7,4,9)), Glyph("Value", second.bbox)]
    render = lambda chars: "\n".join(g.text for g in chars)
    recover_headers(table, [first, second], glyphs, lambda box: box, render)
    assert first.text == "Column / Row" and first.column_header
    assert second.text == "Value" and second.column_header


def test_nearby_caption_requires_number_and_table_alignment():
    box = (10, 30, 100, 90)
    title = Glyph("표 1.2 시험편 (단위 mm)", (11,15,96,22), 22)
    distant = Glyph("표 3 다른 표", (11,3,70,10), 10)
    inline = Glyph("표 4 참조", (25,15,64,22), 22)
    render = lambda chars: " ".join(g.text for g in chars)
    assert nearby_caption(box, [distant, title], render) == title.text
    assert not nearby_caption(box, [inline], render)


def test_native_dimension_lines_preserve_signs_values_units_and_order():
    def row(text, y):
        return [Glyph(ch, (i*5, y-6, i*5+4, y), y, 10) for i,ch in enumerate(text)]

    chars = row("W≥12.5mm", 10) + row("P≅60mm", 22)
    rendered = native_dimension_lines(chars)
    assert r"W & \geq & 12.5\,\mathrm{mm}" in rendered
    assert r"P & \cong & 60\,\mathrm{mm}" in rendered
    assert not native_dimension_lines(row("W=√x", 10) + row("P=60mm", 22))
    chars[-1].baseline -= 2
    assert not native_dimension_lines(chars)


def test_exact_crop_cache_is_mode_sensitive_bounded_and_retries_empty_results():
    reader = RegionReader(None, "cpu")
    crop = (True, (12, 12), b"fixture")
    reader.remember_crop(crop, "")
    assert reader.cached_crop(crop) is None
    reader.remember_crop(crop, "A")
    assert reader.cached_crop(crop) == "A"
    assert reader.cached_crop((False, *crop[1:])) is None
    for i in range(1024):
        reader.remember_crop(i, "value")
    assert len(reader.crops) == 1024
    assert reader.cached_crop(crop) is None


def test_native_text_surrounds_each_replacement_once():
    glyphs = [Glyph(letter, (x, 0, x+1, 2)) for x, letter in enumerate("ABCD")]
    region = (1, 0, 3, 2)
    prose = lambda value: [value] if value else []
    assert merge_regions(glyphs, [(region, ["formula"])], None, prose) == ["A", "formula", "D"]
    with pytest.raises(ValueError, match="OVERLAPPING_STRUCTURES"):
        merge_regions(glyphs, [(region, ["one"]), (region, ["two"])], None, prose)
    with pytest.raises(ValueError, match="UNANCHORED_STRUCTURE"):
        merge_regions(glyphs, [((8, 0, 10, 2), ["table"])], None, prose)


def test_adjacent_private_glyphs_keep_subscript_but_stop_at_new_line():
    letters = [Glyph("\ue001", (1, 0, 5, 7)), Glyph("\ue002", (5, 4, 8, 9)),
               Glyph("\ue003", (1, 12, 5, 20))]
    grouped = join_math_glyphs(letters)
    assert grouped == [Glyph("\ue001\ue002", (1, 0, 8, 9)), letters[-1]]


def test_table_breaks_between_rows_and_repeats_context():
    rows = [[str(i), "x" * 20] for i in range(8)]
    parts = pack_table("Table 1", ["Condition (mm)", "Value"], rows, limit=110)
    assert len(parts) > 1
    for part in parts:
        assert part.startswith("Table 1\n| Condition (mm) | Value |\n| --- | --- |")
    for i in range(8):
        assert sum(f"| {i} | {'x' * 20} |" in part for part in parts) == 1
    with pytest.raises(ValueError, match="MISSING_TABLE_HEADERS"):
        pack_table("Table 1", [], rows, limit=80)


def test_review_keeps_atomic_formula_and_physical_pages():
    latex = r"\sqrt{a_{i}^{2}+\frac{x}{y}}" * 45
    blocks = [{"kind": "text", "heading": "P", "text": "alpha beta. " * 120},
              {"kind": "formula", "heading": "F", "latex": latex}]
    result = reviewed_chunks(6, blocks)
    assert all(c["page"] == 6 for c in result)
    assert all(len(c["text"]) <= 900 for c in result[:-1])
    assert result[-1]["text"] == r"\[" + latex + r"\]"
    assert damaged("\U000f0001") and damaged("\ufffd") and not damaged("σ")


def test_review_bound_to_source_and_output_and_partial_extraction_rejected():
    ticket = {"pdf_sha256": "test", "revision": "r", "meta_revision": 1}
    result = {"pdf_sha256": "test", "pipeline": "docling-structure-v1/2/2", "page_count": 2,
              "pages": [1, 2], "chunks": [{"page": 1, "heading": "Rule", "text": "alpha"}],
              "review": {"2": ["NO_SEARCHABLE_TEXT"]}, "errors": {}, "review_sha256": None, "force_ocr": []}
    key, approval = inspect(ticket, result)
    other = deepcopy(result)
    other["chunks"][0]["text"] = "beta"
    assert inspect(ticket, other)[1] != approval
    assert inspect(ticket, {**result, "review_sha256": "corrected"})[0] != key
    for patch in ({"pages": [1]}, {"pdf_sha256": "other"}, {"errors": {"1": ["OCR_TEXT_LOSS"]}},
                  {"review": {}}, {"chunks": [{"page": 1, "heading": "Rule", "text": "\ue000"}]}):
        with pytest.raises(ApiError):
            inspect(ticket, {**result, **patch})


def test_web_hash_is_unchanged_but_parser_policy_can_create_a_revision():
    raw = {"id": "demo", "title": "Manual", "kind": "onboard", "reference": "R", "version": "2025",
           "reviewedAt": "2026-12-01", "sections": [{"page": 1, "heading": "R", "text": "value"}]}
    regular = DocumentStore._document_hash(raw)
    assert DocumentStore._document_hash({**raw, "reprocessing_key": "v2"}) == regular
    first = DocumentStore._document_hash(raw, reprocessing_key="v1")
    assert first != regular and first != DocumentStore._document_hash(raw, reprocessing_key="v2")
    assert first == DocumentStore._document_hash(deepcopy(raw), reprocessing_key="v1")


def test_native_math_requires_evidence_for_layout():
    glyphs = [Glyph("\ue000", (0, 0, 4, 7), 6, 10, "P"),
              Glyph("\ue001", (3, 5, 6, 8), 8, 7, "i")]
    assert linear_math(glyphs) == "P_{i}"
    assert join_math_glyphs(glyphs)[0].text == "P_{i}"
    assert not native_expression([Glyph("√", (0,0,4,5), 4, 10), *glyphs])
    # A bar without validated numerator, denominator and extent stays unresolved.
    assert not native_expression([*glyphs, Glyph("\ue020", (1,1,9,2), 4, 10, "―")])
    assert not linear_math([Glyph("\ue000", (0,0,4,7), 6, 10)])


def test_checkpoint_binds_page_source_and_rejects_partial_or_corrupt_records(tmp_path):
    path = tmp_path/"page-policy-key"
    page = {"chunks": [{"page":1, "text":"synthetic"}], "errors": []}
    write_json(path, {"page":page, "digest":digest([path.name,page])})
    assert read_page(path) == page
    other = tmp_path/"another-source"
    other.write_bytes(path.read_bytes())
    assert read_page(other) is None
    path.write_bytes(b"{")
    assert read_page(path) is None
    page["errors"] = ["INCOMPLETE_FORMULA"]
    write_json(path, {"page":page, "digest":digest([path.name,page])})
    assert read_page(path) is None


def test_stacked_table_changes_column_context_and_checks_subrow_alignment():
    cells, glyphs = [], []

    def add(x, y, w, text):
        cells.append((x, y, x+w, y+10))
        for i, value in enumerate(text.splitlines()):
            top = y+1+4*i
            if text == "3":
                top += 2
            glyphs.append(Glyph(value, (x+1,top,x+4,top+2), top+2, 10))

    for offset, title, unit in [(0,"(1) First","mm"), (30,"(2) Second","kg")]:
        add(0,offset,40,title)
        for i, header in enumerate(["Group","Count",unit,"B"]):
            add(i*10,offset+10,10,header)
        for i, value in enumerate(["Type","2\n4","7\n8","3"]):
            add(i*10,offset+20,10,value)
    table = SimpleNamespace(cells=cells)
    chunks = panel_chunks(table, "Table 1", ["note"], glyphs)
    assert len(chunks) == 2
    assert "(1) First" in chunks[0] and "| Type | 4 | mm | 8 |" in chunks[0]
    assert "(2) Second" in chunks[1] and "| Type | 2 | kg | 7 |" in chunks[1]
    assert all("note" in c for c in chunks)
    glyphs[-2].baseline += 2
    assert panel_chunks(table, "Table 1", [], glyphs) is None
