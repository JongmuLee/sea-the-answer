"""Extract one local PDF into a private review file. Report only diagnostics on stdout."""
import argparse
from contextlib import closing
from functools import lru_cache
from hashlib import sha256
from importlib.metadata import version
import json
import os
from pathlib import Path
import re
import sys
from time import perf_counter
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from api.docling_chunks import damaged, page_chunks, reviewed_chunks
from api.docling_review import BLANK_SOURCE_PAGE
from api.pdf_blank_pages import has_no_page_content
from api.pdf_storage import PDF_LIMIT, PDF_PAGE_LIMIT
from api.rag_preprocessing import preprocess_sections
from docling_math import (RegionReader, UnverifiedRuledTables, native_chunks, native_ruled_page,
                          prepare_numbered_grids)
from docling_native import NativeFonts
from docling_checkpoint import digest, read_page, write_json
from docling_device import CudaExtractionError, cuda_failure
from docling_source import pdf_digest, pdf_input, size_and_header


def pipeline_version():
    return "docling-structure-v10.2/" + version("docling") + "/" + version("docling-core")


def page_group(pending, number, size):
    """Keep a contiguous physical range, stopping before a different path."""
    result = [number]
    while len(result) < size and result[-1] + 1 in pending:
        result.append(result[-1] + 1)
    return result


def has_table_image(page, tables, image_type):
    height = page.get_height()
    for obj in page.get_objects(max_depth=2):
        if obj.type == image_type:
            left, bottom, right, top = obj.get_bounds()
            if any(left < r and right > l and height-top < b and height-bottom > t
                   for l, t, r, b in (table.bbox for table in tables)):
                return True
    return False


@lru_cache(maxsize=3)
def converter(models, device, use_ocr, use_table_model=True):
    from docling.datamodel.accelerator_options import AcceleratorOptions
    from docling.datamodel.base_models import InputFormat
    from docling.datamodel.pipeline_options import EasyOcrOptions, PdfPipelineOptions
    from docling.document_converter import DocumentConverter, PdfFormatOption
    options = PdfPipelineOptions(
        artifacts_path=models, enable_remote_services=False, allow_external_plugins=False,
        do_ocr=use_ocr, do_table_structure=use_table_model, do_formula_enrichment=use_ocr,
        accelerator_options=AcceleratorOptions(device=device),
        ocr_options=EasyOcrOptions(lang=["ko", "en"], force_full_page_ocr=use_ocr,
                                   download_enabled=False, model_storage_directory=str(models / "EasyOcr")))
    return DocumentConverter(format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=options)})


def peak_rss_mib():
    if sys.platform == "win32":
        import psutil
        return round(psutil.Process().memory_info().peak_wset / 2**20)
    import resource
    return round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (2**20 if sys.platform == "darwin" else 1024))


def missing_source_words(source, blocks):
    words = set(re.findall(r"[가-힣A-Za-z0-9]{2,}", source))
    recovered = re.sub(r"\s+", "", "".join(c["text"] for c in blocks))
    return len(words) >= 8 and sum(w in recovered for w in words) < len(words) * 0.85


def extract(pdf, models, device, forced, pages=None, corrections=None, *, batch_size=None, reader=None,
            checkpoint=None, progress=None, page_batch_size=1, notify=None, accurate_tables=False,
            salvage_loss=False):
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    import pypdfium2 as pdfium
    from pypdfium2.raw import FPDF_PAGEOBJ_IMAGE
    import torch
    from docling.datamodel.base_models import DocumentStream
    from docling.datamodel.settings import settings
    from docling_native import prose_rejection
    from docling_salvage import salvage

    if not 1 <= page_batch_size <= 8:
        raise ValueError("INVALID_PAGE_BATCH_SIZE")
    if progress is None and notify is None:
        progress = checkpoint.with_suffix(".progress.jsonl") if checkpoint else None
    if progress:
        progress.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    run_id = uuid4().hex if progress else None

    def emit(event, **fields):
        if progress or notify:
            record = {"event": event, "run": run_id, "elapsed": round(perf_counter()-start, 3), **fields}
        if notify:
            notify(record)
        if progress:
            with progress.open("a", encoding="utf-8") as log:
                log.write(json.dumps(record, ensure_ascii=True) + "\n")

    start = perf_counter()
    source_hash = pdf_digest(pdf)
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
        raise CudaExtractionError("CUDA_UNAVAILABLE")
    if device == "cuda":
        torch.cuda.reset_peak_memory_stats()
    else:
        torch.set_num_threads(min(4, torch.get_num_threads()))
    size, header = size_and_header(pdf)
    if size > PDF_LIMIT or header != b"%PDF-":
        raise ValueError("INVALID_PDF")
    scan_start = perf_counter()
    emit("stage_started", stage="text_layer", pipeline=pipeline_version(), source=source_hash)
    with pdfium.PdfDocument(pdf) as source:
        count = len(source)
        selected = sorted(set(pages or range(1, count + 1)))
        if not set(edits) <= set(selected):
            raise ValueError("INVALID_REVIEW_PAGE")
        if count > PDF_PAGE_LIMIT or not selected or not set(selected + list(forced)) <= set(range(1, count+1)):
            raise ValueError("INVALID_PAGE_RANGE")
        ocr = set(forced)
        native_text = {}
        simple = set()
        blank_pages = set()
        prose_reasons = {}
        for number in selected:
            with closing(source[number-1]) as page, closing(page.get_textpage()) as layer:
                value = layer.get_text_bounded()
                native_text[number] = value
                if not value.strip():
                    if has_no_page_content(page):
                        blank_pages.add(number)
                        ocr.discard(number)
                    else:
                        ocr.add(number)
                elif number not in ocr:
                    reason = prose_rejection(page, layer, value)
                    if reason is None:
                        simple.add(number)
                    else:
                        prose_reasons[number] = reason

    scan_seconds = perf_counter() - scan_start
    batch_size = batch_size if batch_size is not None else (1 if device == "cpu" else 4)
    if not 1 <= batch_size <= 8:
        raise ValueError("INVALID_BATCH_SIZE")
    reader = reader or RegionReader(models, device, batch_size)
    fonts = NativeFonts(pdf)
    page_times = {}

    def convert(numbers, use_ocr, use_table_model=True):
        began = perf_counter()
        emit("stage_started", stage="conversion", pages=numbers, full_ocr=use_ocr, table_model=use_table_model)
        previous = settings.debug.profile_pipeline_timings
        settings.debug.profile_pipeline_timings = True
        try:
            document_input = pdf if isinstance(pdf, Path) else DocumentStream(name="source.pdf", stream=pdf_input(pdf))
            result = converter(models, device, use_ocr, use_table_model).convert(
                document_input, page_range=(numbers[0], numbers[-1]))
        finally:
            settings.debug.profile_pipeline_timings = previous
        if result.status.value != "success" or set(result.document.pages) != set(numbers):
            if device == "cuda":
                for error in result.errors:
                    if code := cuda_failure(error.error_message):
                        raise CudaExtractionError(code)
            raise ValueError("INCOMPLETE_CONVERSION")
        timings = {k: round(float(v.total()), 3) for k,v in result.timings.items()
                          if k in ("layout", "table_structure", "ocr", "doc_enrich")}
        scope = "page" if len(numbers) == 1 else "batch"
        emit("stage_finished", stage="conversion", pages=numbers, seconds=round(perf_counter()-began, 3),
             stages=timings, scope=scope, table_model=use_table_model)
        return result.document, timings if scope == "page" else {}

    chunks, reviews, failures = [], {}, {}
    policy = pipeline_version()
    def checkpoint_path(number):
        return checkpoint / digest([source_hash, policy, "table-warning", number, number in ocr, device, batch_size,
                                    page_batch_size, accurate_tables])

    pending = set(selected) - simple - ocr - blank_pages - edits.keys()
    if checkpoint and page_batch_size > 1:
        pending = {n for n in pending if not checkpoint_path(n).exists()}
    resumed = 0
    emit("run_started", selected_pages=len(selected), simple_pages=len(simple), full_ocr_pages=len(ocr & set(selected)),
         peak_rss_mib=peak_rss_mib(), text_layer_seconds=round(scan_seconds, 3))
    batch_pages = []
    with pdfium.PdfDocument(pdf) as source:
        for number in selected:
            start_page = perf_counter()
            emit("page_started", page=number, prose_rejection=prose_reasons.get(number))
            if number in edits:
                blocks = reviewed_chunks(number, edits[number])
                chunks.extend(blocks)
                reviews[number] = ["HUMAN_TRANSCRIPTION"]
                emit("page_finished", page=number, status="success", path="human",
                     seconds=round(perf_counter()-start_page, 3))
                if notify:
                    notify({"event": "page_result", "page": number, "chunks": blocks,
                            "review": reviews[number], "errors": [], "timing": {"path": "human"}})
                continue
            if number in blank_pages:
                reviews[number] = [BLANK_SOURCE_PAGE]
                page_times[number] = {"path": "blank", "seconds": round(perf_counter()-start_page, 3)}
                emit("page_finished", page=number, status="success", **page_times[number])
                if notify:
                    notify({"event": "page_result", "page": number, "chunks": [],
                            "review": reviews[number], "errors": [], "timing": page_times[number]})
                continue
            use_ocr = number in ocr
            cached = read_page(checkpoint_path(number)) if checkpoint else None
            if cached:
                chunks.extend(cached["chunks"])
                if cached["review"]:
                    reviews[number] = cached["review"]
                page_times[number] = {"seconds": round(perf_counter()-start_page, 3), "reused": True,
                                      "kind": cached["kind"]}
                emit("page_finished", page=number, status="review_needed" if cached["review"] else "success",
                     **page_times[number])
                if notify:
                    notify({"event": "page_result", "page": number, "chunks": cached["chunks"],
                            "review": cached["review"], "errors": [], "timing": page_times[number]})
                resumed += 1
                continue
            stages, layout_seconds = {}, 0.
            verified_regions = []
            ocr_prose = []
            grid_seconds = 0.
            layout_retry = False
            path = "native_text" if number in simple else "docling"
            structure_start = None
            before = reader.times.copy()
            @lru_cache(maxsize=1)
            def ruled():
                import pdfplumber
                with pdfplumber.open(pdf_input(pdf), pages=[number]) as document:
                    return document.pages[0].find_tables()

            @lru_cache(maxsize=1)
            def mappings():
                return fonts.page(number) if damaged(native_text[number]) else {}

            def chunks_from_layout(document, verified_grids=None):
                with closing(source[number-1]) as page:
                    return native_chunks(
                        page, number, native_text[number], document, reader, mappings(), ruled,
                        verified_grids=verified_grids,
                        verified_regions=verified_regions,
                        event=lambda stage, **data: emit("stage_started", page=number, stage=stage, **data))

            try:
                native_grid = None
                verified_grids = None
                if number not in simple and not use_ocr and page_batch_size == 1:
                    emit("stage_started", stage="native_grid", page=number)
                    tick = perf_counter()
                    with closing(source[number-1]) as page:
                        native_grid = native_ruled_page(page, number, mappings, ruled)
                        if (not native_grid and not accurate_tables and ruled.cache_info().currsize
                                and ruled() and not has_table_image(page, ruled(), FPDF_PAGEOBJ_IMAGE)):
                            verified_grids = prepare_numbered_grids(page, mappings(), ruled())
                    grid_seconds = perf_counter() - tick
                if number in simple:
                    emit("stage_started", stage="native_text", page=number)
                    tick = perf_counter()
                    blocks = preprocess_sections([{"page": number, "heading": f"페이지 {number}",
                                                   "text": native_text[number]}])
                    reader.times["chunking"] += perf_counter() - tick
                    review, errors = {"CHECK_NATIVE_READING_ORDER"}, set()
                elif native_grid:
                    path = "native_grid"
                    blocks, errors = native_grid, set()
                    review = {"CHECK_TABLE_CELLS_AND_UNITS", "CHECK_NATIVE_READING_ORDER"}
                    if any(r"\frac" in chunk["text"] for chunk in blocks):
                        review.add("CHECK_FORMULA_STRUCTURE")
                else:
                    if verified_grids is not None:
                        tick = perf_counter()
                        try:
                            candidate, stages = convert([number], False, False)
                        except (RuntimeError, ValueError, MemoryError) as exc:
                            if device == "cuda" and cuda_failure(exc):
                                raise
                            candidate = None
                        layout_seconds = perf_counter() - tick
                        if candidate is not None:
                            structure_start = perf_counter()
                            emit("stage_started", stage="structure", page=number)
                            try:
                                blocks, review, errors = chunks_from_layout(candidate, verified_grids)
                            except UnverifiedRuledTables:
                                pass
                            else:
                                path = "verified_grid"
                                batch_pages = [number]
                        layout_retry = path != "verified_grid"
                        if layout_retry:
                            emit("stage_failed", stage="conversion", pages=[number], code="UNVERIFIED_RULED_LAYOUT")
                    if path != "verified_grid" and number not in batch_pages:
                        group = [number] if use_ocr else page_group(pending, number, page_batch_size)
                        tick = perf_counter()
                        try:
                            doc, full_stages = convert(group, use_ocr)
                        except (RuntimeError, ValueError, MemoryError) as exc:
                            if len(group) == 1 or (device == "cuda" and cuda_failure(exc)):
                                raise
                            emit("stage_failed", stage="conversion", pages=group, code="BATCH_FALLBACK")
                            group = [number]
                            if device == "cuda":
                                torch.cuda.empty_cache()
                            doc, full_stages = convert(group, use_ocr)
                        batch_pages = group
                        layout_seconds += perf_counter() - tick
                        for stage, seconds in full_stages.items():
                            stages[stage] = round(stages.get(stage, 0.) + seconds, 3)
                    if path != "verified_grid":
                        structure_start = perf_counter()
                        emit("stage_started", stage="structure", page=number)
                        if use_ocr:
                            blocks, review, errors = page_chunks(doc, number, recoverable_prose=ocr_prose)
                            review.add("CHECK_OCR_AGAINST_PAGE")
                            if "CHECK_FORMULA_STRUCTURE" in review:
                                errors.add("VERIFY_OCR_FORMULA_AGAINST_SOURCE")
                            if missing_source_words(native_text[number], blocks):
                                errors.add("SOURCE_TEXT_LOSS")
                        else:
                            blocks, review, errors = chunks_from_layout(doc)
            except (ValueError, RuntimeError, OSError, MemoryError) as exc:
                if device == "cuda" and (code := cuda_failure(exc)):
                    raise CudaExtractionError(code) from exc
                blocks, review, errors = [], set(), {"PAGE_PROCESSING_FAILED:" + type(exc).__name__}
            structure_seconds = perf_counter()-structure_start if structure_start is not None else 0.
            page_times[number] = {"seconds": round(perf_counter()-start_page, 3),
                                  "kind": "formula" if "CHECK_FORMULA_STRUCTURE" in review else
                                          "table" if "CHECK_TABLE_CELLS_AND_UNITS" in review else
                                          "ocr" if use_ocr else "text",
                                  "conversion": round(layout_seconds, 3), "conversion_stages": stages,
                                  "structure": round(structure_seconds, 3),
                                  "conversion_pages": batch_pages if layout_seconds else [],
                                  "path": path, "native_grid": round(grid_seconds, 3), "layout_retry": layout_retry,
                                  "full_ocr": use_ocr,
                                  **{k: round(v-before[k], 3) for k,v in reader.times.items()}}
            if errors:
                failures[number] = sorted(errors)
            if review:
                reviews[number] = sorted(review)
            chunks.extend(blocks)
            if checkpoint and not errors:
                checkpoint_file = checkpoint_path(number)
                record = {"chunks": blocks, "review": sorted(review), "errors": [], "kind": page_times[number]["kind"]}
                write_json(checkpoint_file, {"page": record, "digest": digest([checkpoint_file.name, record])})
            emit("page_finished", page=number, status="failed" if errors else "review_needed" if review else "success",
                 errors=sorted(errors), review=sorted(review), peak_rss_mib=peak_rss_mib(), **page_times[number])
            if notify:
                recovered = []
                missing_structure = "CHECK_UNRECOVERED_TABLE_STRUCTURE" in review
                if salvage_loss and (errors or missing_structure):
                    layout = doc if path != "verified_grid" and number in batch_pages else None
                    scanned_formula_errors = {"INCOMPLETE_FORMULA", "VERIFY_OCR_FORMULA_AGAINST_SOURCE"}
                    if use_ocr and ocr_prose and errors and errors <= scanned_formula_errors:
                        recovered = ocr_prose
                    else:
                        recovered = salvage(pdf, number, layout, text_only_error=not missing_structure and
                                            errors <= {"UNMAPPED_GLYPH", "SOURCE_TEXT_LOSS"},
                                            verified_regions=verified_regions, unresolved_table=missing_structure)
                notify({"event": "page_result", "page": number, "chunks": blocks,
                        "review": sorted(review), "errors": sorted(errors), "timing": page_times[number],
                        "salvaged": recovered})
    emit("run_finished", pages=len(selected), failed_pages=len(failures), reused_pages=resumed,
         peak_rss_mib=peak_rss_mib())
    return {"pipeline": policy, "reused_pages": resumed,
            "pdf_sha256": source_hash, "review_sha256": review_hash, "page_count": count, "pages": selected,
            "force_ocr": sorted(set(forced)), "chunks": chunks, "review": reviews, "errors": failures,
            "page_timings": page_times, "text_layer_seconds": round(scan_seconds, 3),
            "device": device, "seconds": round(perf_counter()-start, 2), "peak_rss_mib": peak_rss_mib(),
            "peak_cuda_mib": round(torch.cuda.max_memory_allocated()/2**20) if device == "cuda" else None}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--models", type=Path, required=True)
    parser.add_argument("--device", choices=["cpu", "cuda"], default="cpu")
    parser.add_argument("--batch-size", type=int, help="Formula crops per inference (1–8)")
    parser.add_argument("--ocr-page", type=int, action="append", default=[])
    parser.add_argument("--page", type=int, action="append")
    parser.add_argument("--page-batch-size", type=int, choices=range(1,9), default=1)
    parser.add_argument("--accurate-tables", action="store_true", help="Use the table model on the Docling path")
    parser.add_argument("--checkpoint", type=Path)
    parser.add_argument("--page-timeout", type=int, help="Terminate and record a page exceeding this many seconds")
    parser.add_argument("--progress", type=Path)
    parser.add_argument("--pdf", type=Path)
    parser.add_argument("--reviewed-pages", type=Path, help="Verified local transcription for this PDF digest")
    parser.add_argument("--output", type=Path, required=True, help="New private local review file")
    args = parser.parse_args()
    if args.output.exists():
        parser.error("--output already exists")
    if args.page_timeout is not None:
        if args.page_timeout < 1 or args.page_batch_size != 1 or not args.checkpoint:
            parser.error("--page-timeout requires positive seconds, --checkpoint and single-page conversion")
        if args.reviewed_pages:
            parser.error("Apply reviewed pages separately from timeout-protected verification")
        from docling_watchdog import extract_bounded
        run = extract_bounded
        options = {"timeout": args.page_timeout}
    else:
        run = extract
        options = {}
    data = run(args.pdf if args.pdf else sys.stdin.buffer.read(PDF_LIMIT + 1),
               args.models.resolve(), args.device, args.ocr_page, args.page,
               json.loads(args.reviewed_pages.read_text(encoding="utf-8-sig")) if args.reviewed_pages else None,
               batch_size=args.batch_size, checkpoint=args.checkpoint,
               progress=args.progress or args.output.with_suffix(".progress.jsonl"),
               page_batch_size=args.page_batch_size, accurate_tables=args.accurate_tables, **options)
    with args.output.open("xb") as file:
        file.write(json.dumps(data, ensure_ascii=False).encode("utf-8"))
    print(json.dumps({key: data[key] for key in ("pages", "errors", "review", "seconds", "peak_cuda_mib")}))


if __name__ == "__main__":
    main()
