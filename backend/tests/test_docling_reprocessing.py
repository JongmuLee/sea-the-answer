from copy import deepcopy
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest

from api.docling_chunks import damaged, pack_table, reviewed_chunks
from api.docling_equations import adobe_symbol, positioned_equation, positioned_equation_group
from api.errors import ApiError
from api.store.documents import DocumentStore
from scripts.reprocess_document import inspect
from scripts import docling_math
from scripts.docling_math import Glyph, fraction_note, join_math_glyphs, merge_regions, positioned_cell_text
from scripts.docling_math import linear_math, native_expression
from scripts.docling_math import RegionReader, native_cell_text, native_dimension_lines
from scripts.docling_checkpoint import digest, read_page, write_json
from scripts.docling_tables import nearby_caption, numeric_grid_chunks, panel_chunks, recover_headers, ruled_header_chunks


def test_pdfium_restores_supplementary_operands_at_their_source_positions(monkeypatch):
    from pypdfium2 import PdfDocument

    monkeypatch.syspath_prepend(str(Path(docling_math.__file__).parent))
    pdf = Path(__file__).resolve().parents[1] / "knowledge/documents/MEPC.352(78).pdf"
    with PdfDocument(pdf) as source, closing(source[3]) as page:
        glyphs = docling_math.positioned_glyphs(page, {})
    equation = [g for g in glyphs if g.text.strip() and g.inside((211, 256, 390, 271))]
    assert positioned_equation(equation, []) == r"M=FC_{j}\times C_{Fj}\tag{2}"
    transport = [g for g in glyphs if g.text.strip() and g.inside((205.75, 573.89, 389.48, 584.06))]
    assert positioned_equation(transport, []) == r"W_{s}=C\times D_{t}\tag{3}"
    assert sum(g.text == "•" for g in glyphs) == 4


def test_late_painted_variables_stay_with_their_g1_definitions(monkeypatch):
    from pypdfium2 import PdfDocument

    monkeypatch.syspath_prepend(str(Path(docling_math.__file__).parent))
    path = Path(__file__).resolve().parents[1] / "knowledge/documents/MEPC.352(78).pdf"
    with PdfDocument(path) as source, closing(source[3]) as page:
        glyphs = docling_math.positioned_glyphs(page, {})
    ordered, ambiguous = docling_math.restore_inline_order(glyphs, ())
    text = ''.join(g.text for g in ordered)
    assert not ambiguous
    assert r"• \(j\) is the fuel oil type" in text
    assert r"• \(FC_{j}\) is the total mass" in text
    assert r"oil of type \(j\) in the calendar" in text
    assert r"• \(C_{Fj}\) represents the fuel oil mass" in text


def test_a_trailing_table_reference_does_not_signal_a_missing_table():
    assert not docling_math.has_table_caption("as indicated in\ntable 4); and")
    assert not docling_math.has_table_caption("as defined in\nTable 161.12(c) (VTS and VMRS Centers)")
    assert not docling_math.has_table_caption("the requirements of section 1.3 and\ntable 3 or table 4 of appendix IV")
    assert docling_math.has_table_caption("table 4: CII values")
    assert docling_math.has_table_caption("표 2.2.23-1 용접기량자격의 자세")


def test_raised_negative_index_and_grouped_equations_match_source(monkeypatch):
    from pypdfium2 import PdfDocument

    monkeypatch.syspath_prepend(str(Path(docling_math.__file__).parent))
    documents = Path(__file__).resolve().parents[1] / "knowledge/documents"

    def glyphs(file, index):
        with PdfDocument(documents / file) as source, closing(source[index]) as page:
            return [g for g in docling_math.positioned_glyphs(page, {}) if g.text.strip()]

    g2 = glyphs("MEPC.353(78).pdf", 2)
    region = [g for g in g2 if g.inside((185.83, 588.73, 456.36, 602.89))]
    assert positioned_equation(region, []) == r"𝑪𝑰𝑰_{𝒓𝒆𝒇}=𝒂𝑪𝒂𝒑𝒂𝒄𝒊𝒕𝒚^{-𝒄}\tag{1}"

    g4 = glyphs("MEPC.354(78).pdf", 4)
    first = [g for g in g4 if g.inside((233.35, 422.95, 455.99, 489.94))]
    second = [g for g in g4 if g.inside((197.86, 564.29, 461.75, 622.77))]
    assert r"d_{3}=\hat{δ}^{(0.65)}-\hat{δ}^{(0.50)}" in positioned_equation_group(first)
    assert r"exp(d_{4})" in positioned_equation_group(second)
    assert not positioned_equation_group([g for g in first if g.brace_piece != "middle"])


def test_parallel_fraction_bars_keep_operands_and_printed_equation_number(monkeypatch):
    from pypdfium2 import PdfDocument

    monkeypatch.syspath_prepend(str(Path(docling_math.__file__).parent))
    path = (Path(__file__).resolve().parents[1] / "knowledge/documents" /
            "MEPC 84-16-Add.1 - Report Of The Marine Environment Protection Committee On Its Eighty-Fourth Session (Secretariat).pdf")
    with PdfDocument(path) as source, closing(source[103]) as page:
        area = (157.1, 123.91, 413.73, 150.79)
        glyphs = [g for g in docling_math.positioned_glyphs(page, {}) if g.text.strip() and g.inside(area)]
    bars = [(313.2, 137.4, 346.0, 138.1), (359.1, 137.4, 391.9, 138.1)]
    latex = positioned_equation(glyphs, bars)
    assert r"\frac{c_{COd}}{18,522}+\frac{c_{HCw}}{17,355}\tag{3}" in latex
    assert not positioned_equation(glyphs, bars[:1])


def test_numeric_grid_uses_source_row_values_and_requires_textual_headers():
    rows = [["Year", "Reduction factor\nrelative to 2019"], ["2026", "11%"], ["2027", "13.625%"],
            ["2030", "21.500%"]]
    table = SimpleNamespace(rows=rows, columns=[0, 1], extract=lambda: rows)
    parts = numeric_grid_chunks(table, "Reduction factors")
    assert "| Year | Reduction factor<br>relative to 2019 |\n| --- | --- |" in parts[0]
    assert "| 2030 | 21.500% |" in parts[0]
    rows[0] = ["2025", "10%"]
    assert numeric_grid_chunks(table, "Reduction factors") is None


def test_symbol_font_codes_require_the_font_and_keep_unassembled_braces_unknown():
    assert adobe_symbol("\uf064", "SymbolMT") == "δ"
    assert adobe_symbol("\uf0d7", "BCDGEE+SymbolMT") == "⋅"
    assert adobe_symbol("\uf064", "AnyFont") is None
    assert adobe_symbol("\uf0fc", "SymbolMT") is None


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


def test_ruled_note_recovers_parallel_fractions_and_preserves_prose():
    def glyph(value, x, baseline):
        return Glyph(value, (x, baseline-5, x+3, baseline), baseline, 10)

    note = [glyph("앞", 0, 5), glyph("X", 0, 24), glyph("=", 4, 24), glyph("+", 22, 24),
            Glyph("\ue001", (10, 22, 20, 22.4), 27, 10, "―"),
            Glyph("\ue001", (28, 22, 38, 22.4), 27, 10, "―"),
            glyph("A", 13, 21), glyph("B", 31, 21), glyph("2", 13, 30), glyph("5", 31, 30),
            glyph("뒤", 0, 45)]
    assert fraction_note(note) == "앞\n" + r"\(X=\frac{A}{2}+\frac{B}{5}\)" + "\n뒤"
    assert not fraction_note([g for g in note if g.text != "2"])
    assert not fraction_note([*note, glyph("이", 39, 24)])


def test_positioned_cell_keeps_mixed_label_and_subscript():
    glyphs = [Glyph("경", (0, 0, 5, 7), 7, 10), Glyph("도", (5, 0, 10, 7), 7, 10),
              Glyph("H", (0, 12, 6, 19), 19, 10), Glyph("B", (5, 16, 8, 21), 21, 7),
              Glyph("W", (8, 16, 11, 21), 21, 7)]
    assert positioned_cell_text(glyphs) == "경도\n" + r"\(H_{BW}\)"
    assert not positioned_cell_text([*glyphs[:-1], Glyph("\ue005", (9, 16, 12, 21), 21, 7)])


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


def test_layout_must_confirm_all_source_grids_before_omitting_table_inference(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(docling_math.__file__).parent))
    left, top, right, bottom = (5, 30, 85, 70)
    box = (left, top, right, bottom)
    rows = [[(x, y, x+40, y+10) for x in (5, 45)] for y in (30, 40, 50, 60)]
    table = SimpleNamespace(bbox=box, cells=[cell for row in rows for cell in row],
                            rows=[SimpleNamespace(cells=row) for row in rows])
    title = Glyph("Table 1 Test limits", (5, 12, 58, 25), 25, 10)
    vals = ["Length (mm)", "Temperature (°C)", "10", "-20", "15", "-30", "20", "-40"]
    glyphs = [title, *[Glyph(value, (l+1, t+1, l+12, t+7), t+7, 10)
                      for value, (l,t,_,_) in zip(vals, table.cells, strict=True)]]
    monkeypatch.setattr(docling_math, "positioned_glyphs", lambda page, fonts: glyphs)
    page = SimpleNamespace(get_rotation=lambda: 0, get_height=lambda: 100)
    verified = docling_math.prepare_numbered_grids(page, {}, [table])
    assert verified is not None
    provenance = SimpleNamespace(page_no=6, bbox=SimpleNamespace(to_top_left_origin=lambda **kwargs:
                                 SimpleNamespace(l=left, t=top, r=right, b=bottom)))
    item = SimpleNamespace(label=SimpleNamespace(value="table"), prov=[provenance],
                           self_ref="#/tables/0")
    reader = docling_math.RegionReader(None, "cpu")

    def extract(items, physical=verified):
        doc = SimpleNamespace(iterate_items=lambda: ((i, 0) for i in items))
        return docling_math.native_chunks(page, 6, "", doc, reader, {}, lambda: [table],
                                          verified_grids=physical)

    chunks, review, errors = extract([item])
    assert not errors and "CHECK_TABLE_CELLS_AND_UNITS" in review
    assert any(c["page"] == 6 and "| 15 | -30 |" in c["text"] for c in chunks)
    with pytest.raises(docling_math.UnverifiedRuledTables):
        extract([])
    with pytest.raises(docling_math.UnverifiedRuledTables):
        extract([item, SimpleNamespace(label=item.label, prov=item.prov, self_ref="#/tables/1")])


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


def test_verified_glyphs_keep_italic_letters_and_multiletter_subscript_without_ocr():
    base = Glyph("\ue001", (0, 0, 7.5, 6.5), 6.5, 10, "C")
    italic = Glyph("\ue002", (6, 2, 10, 6.5), 6.5, 10, "r")
    lower = [Glyph("\ue003", (6, 4, 9, 9), 9, 7, "e"),
             Glyph("\ue004", (9, 4, 12, 9), 9, 7, "q")]
    assert join_math_glyphs([base, italic])[0].text == "Cr"
    assert join_math_glyphs([base, *lower])[0].text == r"\(C_{eq}\)"
    assert not linear_math([base, Glyph("\ue005", (1, 3, 5, 9), 9, 7, "q")])
    assert not linear_math([base, lower[0], Glyph("\ue004", (13, 4, 16, 9), 9, 7, "q")])


def test_native_numeric_fraction_requires_separate_operands_and_anchored_factor():
    bar = Glyph("\ue001", (0, 8, 8, 8.4), 10, 10, "―")
    numerator = Glyph("1", (2, 0, 5, 6), 6, 10)
    denominator = Glyph("8", (2, 10, 5, 15), 15, 10)
    factor = Glyph("L", (9, 6, 14, 12), 12, 10)
    assert native_expression([bar, numerator, denominator, factor]) == r"\frac{1}{8}L"
    assert not native_expression([bar, numerator, denominator, Glyph("L", (17, 6, 22, 12), 12, 10)])
    assert not native_expression([bar, numerator, factor])


def test_inline_fraction_uses_source_geometry_and_keeps_neighboring_text():
    bar = Glyph("\ue001", (10, 8, 18, 8.4), 11, 10, "―")
    denominator = Glyph("\ue002", (12, 10, 15, 15), 15, 10, "3")
    numerator = Glyph("2", (12, 0, 15, 6), 6, 10)
    prefix = Glyph("H", (0, 4, 5, 11), 11, 10)
    suffix = Glyph("D", (20, 4, 25, 11), 11, 10)
    parts = join_math_glyphs([prefix, bar, denominator, numerator, suffix])
    assert [p.text for p in parts] == ["H", r"\(\frac{2}{3}\)", "D"]
    assert any(g.symbol == "―" for g in join_math_glyphs([prefix, bar, denominator, suffix]))
    interfering = Glyph("7", (12, 5, 15, 12), 12, 10)
    assert any(g.symbol == "―" for g in join_math_glyphs([bar, numerator, denominator, interfering]))


def test_inline_raised_integer_keeps_its_native_base():
    base = Glyph("s", (0, 3, 4, 9), 9, 10)
    minus = Glyph("\ue001", (4.3, 4, 6, 4.3), 6, 6, "−")
    digit = Glyph("\ue002", (6.5, 2, 9, 6), 6, 6, "1")
    assert join_math_glyphs([base, minus, digit])[0].text == r"\(s^{−1}\)"
    assert join_math_glyphs([Glyph("s", (-8, 3, -4, 9), 9, 10), minus, digit])[0].text == "s"


def test_linear_math_keeps_exponent_on_a_visible_group():
    lhs, value, rhs = [Glyph(text, (x, 2, x+3, 10), 9, 10)
                       for x, text in zip((1, 5, 9), "(d)", strict=True)]
    exponent = Glyph("3", (13, 1, 16, 6), 6, 7)
    assert linear_math([lhs, value, rhs, exponent]) == "(d)^{3}"
    assert not linear_math([value, rhs, exponent])


def test_numbered_single_column_table_keeps_the_final_checklist_row():
    boxes = [(0, 10*i, 80, 10*(i+1)) for i in range(4)]
    table = SimpleNamespace(bbox=(0,0,80,40), cells=boxes,
                            rows=[SimpleNamespace(cells=[box]) for box in boxes])
    glyphs = [Glyph(value, (2,box[1]+1,5,box[1]+4))
              for value,box in zip(("Requirement", "Size", "Temperature", "Safety"), boxes, strict=True)]
    result = ruled_header_chunks(table, "Table 1", glyphs, lambda group: group[0].text, allow_flat=True)
    assert result == ["Table 1\n| Requirement |\n| --- |\n| Size |\n| Temperature |\n| Safety |"]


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
    assert join_math_glyphs(glyphs)[0].text == r"\(P_{i}\)"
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
