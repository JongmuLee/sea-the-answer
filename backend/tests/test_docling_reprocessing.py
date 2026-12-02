from copy import deepcopy

import pytest

from api.docling_chunks import damaged, pack_table, reviewed_chunks
from api.errors import ApiError
from api.store.documents import DocumentStore
from scripts.reprocess_document import inspect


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
