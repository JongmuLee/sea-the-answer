import pytest

from api.docling_review import STRUCTURE_WARNING, automatic_chunks, select_chunks, validate_result
from api.errors import ApiError


def chunk(page, text):
    return {"page": page, "heading": f"Page {page}", "text": text}


@pytest.fixture
def extraction():
    return {
        "pdf_sha256": "same",
        "pipeline": "docling-structure-v10/2.80.0/2.108.0",
        "page_count": 3,
        "pages": [1, 2, 3],
        "chunks": [chunk(1, "| Value (mm) |"), chunk(2, "\ue000"), chunk(3, "Unrecovered table")],
        "review": {"3": [STRUCTURE_WARNING]},
        "errors": {"2": ["UNMAPPED_GLYPH"]},
    }


def test_partial_approval_keeps_confirmed_old_page_and_excludes_unrecovered_table(extraction):
    validate_result(extraction, "same")
    previous = [chunk(2, "Old page 2"), chunk(3, "Old page 3"), chunk(None, "Unknown location")]
    result, choices = select_chunks(extraction, previous, "partial", {"1": "new", "2": "keep", "3": "exclude"})
    assert result == [extraction["chunks"][0], previous[0]]
    assert choices["3"] == "exclude"


@pytest.mark.parametrize("mode,decisions", [
    ("full", None),
    ("partial", {"1": "new", "2": "new", "3": "exclude"}),
    ("partial", {"1": "new", "2": "exclude", "3": "new"}),
    ("partial", {"1": "new", "2": "keep", "3": "exclude"}),
])
def test_blocked_results_or_missing_fallback_cannot_be_published(extraction, mode, decisions):
    with pytest.raises(ApiError):
        select_chunks(extraction, [], mode, decisions)


def test_follow_up_approval_preserves_untouched_pages(extraction):
    extraction["chunks"][2] = chunk(3, r"\[\frac{1}{2}\]")
    extraction["review"]["3"] = ["HUMAN_TRANSCRIPTION"]
    previous = [chunk(1, "Already reviewed"), chunk(2, "Retained")]
    result, _ = select_chunks(extraction, previous, "partial", {"3": "new"}, changed_pages=[3])
    assert result == [*previous, extraction["chunks"][2]]
    with pytest.raises(ApiError):
        select_chunks(extraction, previous, "partial", {"1": "exclude", "3": "new"}, changed_pages=[3])


def test_automatic_selection_excludes_unsafe_table_and_keeps_separately_recovered_notes(extraction):
    extraction["salvaged"] = {"3": [chunk(3, "Welding note above 25 mm"), chunk(3, "\ufffd")]}
    selected, decisions, omissions = automatic_chunks(extraction, [chunk(2, "Unverified old content")])
    assert selected == [extraction["chunks"][0], extraction["salvaged"]["3"][0]]
    assert decisions == {"1": "new", "2": "exclude", "3": "partial"}
    assert omissions == {"2": ["UNMAPPED_GLYPH"], "3": [STRUCTURE_WARNING, "INVALID_SEARCH_CHUNK"]}


def test_automatic_page_correction_preserves_other_published_chunks(extraction):
    extraction["chunks"][2] = chunk(3, "Verified correction")
    extraction["review"]["3"] = ["HUMAN_TRANSCRIPTION"]
    previous = [chunk(1, "Published page"), chunk(2, "Published note")]
    selected, decisions, omissions = automatic_chunks(extraction, previous, changed_pages=[3])
    assert selected == [*previous, extraction["chunks"][2]]
    assert decisions == {"3": "new"} and not omissions
