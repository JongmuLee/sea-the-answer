"""Extract one local PDF into a private review file. Report only diagnostics on stdout."""
import argparse
from contextlib import closing
from functools import lru_cache
from hashlib import sha256
from importlib.metadata import version
from io import BytesIO
import json
import os
from pathlib import Path
import re
import sys
from time import perf_counter

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from api.docling_chunks import damaged, page_chunks, reviewed_chunks
from api.rag_preprocessing import preprocess_sections


def missing_source_words(source, blocks):
    words = set(re.findall(r"[가-힣A-Za-z0-9]{2,}", source))
    recovered = re.sub(r"\s+", "", "".join(c["text"] for c in blocks))
    return len(words) >= 8 and sum(w in recovered for w in words) < len(words) * 0.85


def extract(pdf, models, device, forced, pages=None, corrections=None):
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    import pypdfium2 as pdfium
    import torch
    from docling.datamodel.accelerator_options import AcceleratorOptions
    from docling.datamodel.base_models import DocumentStream, InputFormat
    from docling.datamodel.pipeline_options import EasyOcrOptions, PdfPipelineOptions
    from docling.document_converter import DocumentConverter, PdfFormatOption

    start = perf_counter()
    source_hash = sha256(pdf).hexdigest()
    edits = {}
    review_hash = None
    if corrections is not None:
        if corrections["pdf_sha256"] != source_hash:
            raise ValueError("REVIEW_SOURCE_MISMATCH")
        edits = {int(k): v for k, v in corrections["pages"].items()}
        review_hash = sha256(json.dumps(corrections, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    if not models.is_dir():
        raise ValueError("MODEL_DIRECTORY_MISSING")
    if device == "cuda" and not torch.cuda.is_available():
        raise ValueError("CUDA_UNAVAILABLE")
    if device == "cuda":
        torch.cuda.reset_peak_memory_stats()
    else:
        torch.set_num_threads(min(4, torch.get_num_threads()))
    if len(pdf) > 25 * 1024 * 1024 or not pdf.startswith(b"%PDF-"):
        raise ValueError("INVALID_PDF")
    with pdfium.PdfDocument(pdf) as source:
        count = len(source)
        selected = sorted(set(pages or range(1, count + 1)))
        if not set(edits) <= set(selected):
            raise ValueError("INVALID_REVIEW_PAGE")
        if count > 1000 or not selected or not set(selected + list(forced)) <= set(range(1, count+1)):
            raise ValueError("INVALID_PAGE_RANGE")
        ocr = set(forced)
        native_text = {}
        for number in selected:
            with closing(source[number-1]) as page, closing(page.get_textpage()) as layer:
                value = layer.get_text_bounded()
                native_text[number] = value
                if not value.strip() or damaged(value):
                    ocr.add(number)

    @lru_cache(maxsize=2)
    def converter(use_ocr):
        options = PdfPipelineOptions(
            artifacts_path=models, enable_remote_services=False, allow_external_plugins=False,
            do_ocr=use_ocr, do_table_structure=True, do_formula_enrichment=True,
            accelerator_options=AcceleratorOptions(device=device),
            ocr_options=EasyOcrOptions(lang=["ko", "en"], force_full_page_ocr=use_ocr,
                                       download_enabled=False, model_storage_directory=str(models / "EasyOcr")))
        return DocumentConverter(format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=options)})

    def convert(first, last, use_ocr):
        result = converter(use_ocr).convert(DocumentStream(name="source.pdf", stream=BytesIO(pdf)),
                                             page_range=(first, last))
        if result.status.value != "success" or set(result.document.pages) != set(range(first, last+1)):
            raise ValueError("INCOMPLETE_CONVERSION")
        return result.document

    chunks, reviews, failures = [], {}, {}
    # Bound the lifetime of Docling's page images/tables on large manuals.
    at = 0
    while at < len(selected):
        first = last = selected[at]
        use_ocr = first in ocr
        at += 1
        if first in edits:
            # The operator has transcribed the whole physical page from this
            # exact source. Avoid running the same failed inference again.
            chunks.extend(reviewed_chunks(first, edits[first]))
            reviews[first] = ["HUMAN_TRANSCRIPTION"]
            continue
        while (at < len(selected) and selected[at] == last + 1 and last-first < 7
               and selected[at] not in edits and (selected[at] in ocr) == use_ocr):
            last = selected[at]
            at += 1
        doc = convert(first, last, use_ocr)
        for number in range(first, last+1):
            recovered_prose = None
            if use_ocr and damaged(native_text[number]):
                from docling_math import recover_regions
                recovered_prose = recover_regions(pdf, number, doc, converter(True), native_text[number])
            blocks, review, errors = page_chunks(doc, number)
            if recovered_prose:
                blocks = preprocess_sections([{"page": number, "heading": f"페이지 {number}",
                                               "text": recovered_prose}])
                if damaged(recovered_prose):
                    errors.add("UNMAPPED_GLYPH")
                else:
                    errors.discard("UNMAPPED_GLYPH")
            if not use_ocr and ("UNMAPPED_GLYPH" in errors or not blocks):
                ocr.add(number)
                blocks, review, errors = page_chunks(convert(number, number, True), number)
            if number in ocr:
                review.add("CHECK_OCR_AGAINST_PAGE")
            if missing_source_words(native_text[number], blocks):
                structured = {"CHECK_FORMULA_STRUCTURE", "CHECK_TABLE_CELLS_AND_UNITS"} & review
                if not structured and not damaged(native_text[number]) and number not in forced:
                    blocks = preprocess_sections([{"page": number, "heading": f"페이지 {number}",
                                                   "text": native_text[number]}])
                    review.add("CHECK_NATIVE_READING_ORDER")
                else:
                    errors.add("SOURCE_TEXT_LOSS")
            if errors:
                failures[number] = sorted(errors)
            if review:
                reviews[number] = sorted(review)
            chunks.extend(blocks)
    return {"pipeline": "docling-structure-v1/" + version("docling") + "/" + version("docling-core"),
            "pdf_sha256": source_hash, "review_sha256": review_hash, "page_count": count, "pages": selected,
            "force_ocr": sorted(set(forced)), "chunks": chunks, "review": reviews, "errors": failures,
            "device": device, "seconds": round(perf_counter()-start, 2),
            "peak_cuda_mib": round(torch.cuda.max_memory_allocated()/2**20) if device == "cuda" else None}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--models", type=Path, required=True)
    parser.add_argument("--device", choices=["cpu", "cuda"], default="cpu")
    parser.add_argument("--ocr-page", type=int, action="append", default=[])
    parser.add_argument("--page", type=int, action="append")
    parser.add_argument("--pdf", type=Path)
    parser.add_argument("--reviewed-pages", type=Path, help="Verified local transcription for this PDF digest")
    parser.add_argument("--output", type=Path, required=True, help="New private local review file")
    args = parser.parse_args()
    data = extract(args.pdf.read_bytes() if args.pdf else sys.stdin.buffer.read(),
                   args.models.resolve(), args.device, args.ocr_page, args.page,
                   json.loads(args.reviewed_pages.read_text(encoding="utf-8-sig")) if args.reviewed_pages else None)
    with args.output.open("xb") as file:
        file.write(json.dumps(data, ensure_ascii=False).encode("utf-8"))
    print(json.dumps({key: data[key] for key in ("pages", "errors", "review", "seconds", "peak_cuda_mib")}))
