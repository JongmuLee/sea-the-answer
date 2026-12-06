"""Page-level approval rules shared by the workspace and offline operator."""

from collections import defaultdict
from hashlib import sha256
import json

from .docling_chunks import damaged
from .errors import require


STRUCTURE_WARNING = "CHECK_UNRECOVERED_TABLE_STRUCTURE"
BLANK_SOURCE_PAGE = "BLANK_SOURCE_PAGE"


def digest(value):
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                             separators=(",", ":")).encode()).hexdigest()


def validate_result(result, source_hash):
    require(result["pdf_sha256"] == source_hash, "원본 PDF 해시가 다릅니다.")
    count = result["page_count"]
    require(type(count) is int and 1 <= count <= 1000 and result["pages"] == list(range(1, count + 1)),
            "전 페이지 추출 결과가 필요합니다.")
    require(result["pipeline"].startswith(tuple(
        f"docling-structure-v{version}/" for version in (1, 2, 3, 4, 5, 6, 7, 8, "9.1", 10, "10.1", "10.2", "10.3")
    )), "지원하지 않는 전처리 버전입니다.")


def by_page(chunks):
    grouped = defaultdict(list)
    for chunk in chunks:
        if type(chunk["page"]) is int:
            grouped[chunk["page"]].append({key: chunk[key] for key in ("page", "heading", "text")})
    return grouped


def valid_chunks(chunks):
    return bool(chunks) and all(
        0 < len(chunk["heading"].strip()) <= 200 and 0 < len(chunk["text"].strip()) <= 20000
        and "\x00" not in chunk["heading"] + chunk["text"]
        and not damaged(chunk["heading"] + chunk["text"]) for chunk in chunks
    )


def blocked(result, page):
    return bool(result["errors"].get(str(page))) or STRUCTURE_WARNING in result["review"].get(str(page), [])


def automatic_chunks(result, existing, *, changed_pages=None):
    fresh, previous = by_page(result["chunks"]), by_page(existing)
    selected, decisions, omissions = [], {}, {}
    for page in result["pages"]:
        if changed_pages is not None and page not in changed_pages:
            selected.extend(previous[page])
            continue
        key = str(page)
        reasons = list(result["errors"].get(key, []))
        if STRUCTURE_WARNING in result["review"].get(key, []):
            reasons.append(STRUCTURE_WARNING)
        if reasons:
            candidates = result.get("salvaged", {}).get(key, [])
        else:
            candidates = fresh[page]
        if not reasons and not candidates and BLANK_SOURCE_PAGE in result["review"].get(key, []):
            decisions[key] = "blank"
            continue
        safe = [chunk for chunk in candidates if type(chunk["page"]) is int and chunk["page"] == page
                and valid_chunks([chunk])]
        if len(safe) != len(candidates):
            reasons.append("INVALID_SEARCH_CHUNK")
        if not safe and not reasons:
            reasons.append("NO_SEARCHABLE_TEXT")
        selected.extend(safe)
        decisions[key] = ("partial" if reasons else "new") if safe else "exclude"
        if reasons:
            omissions[key] = reasons
    return selected, decisions, omissions


def select_chunks(result, existing, mode, decisions=None, *, changed_pages=None):
    pages = result["pages"]
    require(mode in ("full", "partial"), "전체 또는 부분 적용을 선택해 주세요.")
    fresh, previous = by_page(result["chunks"]), by_page(existing)
    require(not (fresh.keys() - set(pages)) and all(type(chunk["page"]) is int for chunk in result["chunks"]),
            "추출 청크의 물리 페이지가 올바르지 않습니다.")
    affected = set(pages if changed_pages is None else changed_pages)
    if mode == "full":
        require(not decisions and not result["errors"], "추출 오류 페이지를 원본과 대조해 주세요.")
        decisions = {str(page): "new" for page in pages if page in affected}
    require(isinstance(decisions, dict) and set(decisions) == {str(page) for page in affected},
            "변경할 모든 페이지의 적용 방식을 선택해 주세요.")
    decisions = dict(decisions)
    selected = []
    for page in pages:
        if page not in affected:
            selected.extend(previous[page])
            continue
        key = str(page)
        choice = decisions[key]
        blank = (not fresh[page] and not blocked(result, page)
                 and BLANK_SOURCE_PAGE in result["review"].get(key, []))
        if choice == "new":
            require(not blocked(result, page), f"{page}페이지의 오류 또는 표 구조를 먼저 해결해 주세요.")
            chunks = fresh[page]
            require(valid_chunks(chunks) or blank or (not chunks and
                    "NO_SEARCHABLE_TEXT" in result["review"].get(key, [])),
                    f"{page}페이지의 추출 청크를 확인해 주세요.")
            if not chunks:
                decisions[key] = "blank" if blank else "exclude"
            selected.extend(chunks)
        elif choice == "keep":
            require(mode == "partial" and valid_chunks(previous[page]),
                    f"{page}페이지에 유지할 수 있는 기존 청크가 없습니다.")
            selected.extend(previous[page])
        else:
            require(mode == "partial" and choice == "exclude", "페이지의 적용 방식을 확인해 주세요.")
            if blank:
                decisions[key] = "blank"
    require(selected and sum(len(chunk["text"]) for chunk in selected) <= 2_000_000,
            "검색에 적용할 청크가 없거나 본문 한도를 넘었습니다.")
    return selected, decisions
