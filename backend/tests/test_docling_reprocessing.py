from copy import deepcopy
from types import SimpleNamespace

import pytest

from api.docling_chunks import damaged, pack_table, reviewed_chunks
from api.errors import ApiError
from api.store.documents import DocumentStore
from scripts.reprocess_document import inspect
from scripts.docling_math import Glyph, join_math_glyphs, merge_regions
from scripts.docling_math import linear_math, native_expression
from scripts.docling_checkpoint import digest, read_page, write_json
from scripts.docling_tables import panel_chunks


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
