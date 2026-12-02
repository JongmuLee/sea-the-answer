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
from docling_math import RegionReader, native_chunks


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
    from docling.datamodel.settings import settings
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
    scan_start = perf_counter()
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
                if not value.strip():
                    ocr.add(number)

    scan_seconds = perf_counter() - scan_start
    reader = RegionReader(models, device)
    page_times = {}

    @lru_cache(maxsize=2)
    def converter(use_ocr):
        options = PdfPipelineOptions(
            artifacts_path=models, enable_remote_services=False, allow_external_plugins=False,
            do_ocr=use_ocr, do_table_structure=True, do_formula_enrichment=use_ocr,
            accelerator_options=AcceleratorOptions(device=device),
            ocr_options=EasyOcrOptions(lang=["ko", "en"], force_full_page_ocr=use_ocr,
                                       download_enabled=False, model_storage_directory=str(models / "EasyOcr")))
        return DocumentConverter(format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=options)})

    def convert(number, use_ocr):
        previous = settings.debug.profile_pipeline_timings
        settings.debug.profile_pipeline_timings = True
        try:
            result = converter(use_ocr).convert(DocumentStream(name="source.pdf", stream=BytesIO(pdf)),
                                                 page_range=(number, number))
        finally:
            settings.debug.profile_pipeline_timings = previous
        if result.status.value != "success" or set(result.document.pages) != {number}:
            raise ValueError("INCOMPLETE_CONVERSION")
        timings = {k: round(float(v.total()), 3) for k,v in result.timings.items()
                   if k in ("layout", "table_structure", "ocr")}
        return result.document, timings

    chunks, reviews, failures = [], {}, {}
    with pdfium.PdfDocument(pdf) as source:
        for number in selected:
            start_page = perf_counter()
            if number in edits:
                chunks.extend(reviewed_chunks(number, edits[number]))
                reviews[number] = ["HUMAN_TRANSCRIPTION"]
                continue
            use_ocr = number in ocr
            load_start = perf_counter()
            doc, stages = convert(number, use_ocr)
            layout_seconds = perf_counter() - load_start
            before = reader.times.copy()
            if use_ocr:
                blocks, review, errors = page_chunks(doc, number)
                review.add("CHECK_OCR_AGAINST_PAGE")
                if missing_source_words(native_text[number], blocks):
                    errors.add("SOURCE_TEXT_LOSS")
            else:
                with closing(source[number-1]) as page:
                    blocks, review, errors = native_chunks(page, number, native_text[number], doc, reader)
            page_times[number] = {"seconds": round(perf_counter()-start_page, 3),
                                  "conversion": round(layout_seconds, 3), "conversion_stages": stages,
                                  "full_ocr": use_ocr,
                                  **{k: round(v-before[k], 3) for k,v in reader.times.items()}}
            if errors:
                failures[number] = sorted(errors)
            if review:
                reviews[number] = sorted(review)
            chunks.extend(blocks)
    return {"pipeline": "docling-structure-v2/" + version("docling") + "/" + version("docling-core"),
            "pdf_sha256": source_hash, "review_sha256": review_hash, "page_count": count, "pages": selected,
            "force_ocr": sorted(set(forced)), "chunks": chunks, "review": reviews, "errors": failures,
            "page_timings": page_times, "text_layer_seconds": round(scan_seconds, 3),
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
