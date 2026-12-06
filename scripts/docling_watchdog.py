"""Keep one warm extraction process until a page exceeds its deadline."""
import json
from multiprocessing import get_context
from time import monotonic
from uuid import uuid4

from docling_device import CudaExtractionError, cuda_failure


def worker(connection, pdf, models, device, forced, pages, options):
    from docling_extract import extract

    with connection:
        try:
            result = extract(pdf, models, device, forced, pages, notify=connection.send, **options)
        except (ValueError, RuntimeError, OSError, MemoryError) as exc:
            fatal = cuda_failure(exc) if device == "cuda" else None
            connection.send({"event": "worker_failed", "code": fatal or type(exc).__name__, "fatal_cuda": bool(fatal)})
            return
        connection.send({"event": "worker_finished", "peak_cuda_mib": result["peak_cuda_mib"]})


def extract_bounded(pdf, models, device, forced, pages=None, corrections=None, *, timeout, progress, **options):
    import pypdfium2 as pdfium
    from docling_extract import PDF_LIMIT, PDF_PAGE_LIMIT, pipeline_version
    from docling_source import pdf_digest, size_and_header

    size, header = size_and_header(pdf)
    if size > PDF_LIMIT or header != b"%PDF-":
        raise ValueError("INVALID_PDF")
    with pdfium.PdfDocument(pdf) as source:
        count = len(source)
    selected = sorted(set(pages or range(1, count + 1)))
    if count > PDF_PAGE_LIMIT or not selected or not set(selected + list(forced)) <= set(range(1, count + 1)):
        raise ValueError("INVALID_PAGE_RANGE")
    progress.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    context = get_context("spawn")
    run = uuid4().hex
    start = monotonic()
    results, reviews, errors, timings, salvaged = [], {}, {}, {}, {}
    peak, cuda, scan_seconds = 0, None, 0.

    def log(event, **fields):
        with progress.open("a", encoding="utf-8") as out:
            out.write(json.dumps({"event": event, "run": run, "elapsed": round(monotonic()-start, 3), **fields}) + "\n")

    pending = set(selected)
    while pending:
        receiving, sending = context.Pipe(duplex=False)
        process = context.Process(target=worker,
                                  args=(sending, pdf, models, device, forced, sorted(pending), options))
        process.start()
        sending.close()
        page, stage, reason, finished = None, "startup", None, False
        fatal = None
        deadline = monotonic() + max(timeout, 180)
        try:
            while receiving.poll(max(0., deadline - monotonic())):
                try:
                    record = receiving.recv()
                except EOFError:
                    break
                event = record.pop("event")
                record.pop("elapsed", None)
                record.pop("run", None)
                if event == "page_started":
                    page, stage = record["page"], "page_started"
                    deadline = monotonic() + timeout
                elif event == "stage_started":
                    stage = record["stage"]
                elif event == "page_result":
                    number = record["page"]
                    pending.remove(number)
                    results.extend(record["chunks"])
                    timings[number] = record["timing"]
                    if record["review"]:
                        reviews[number] = record["review"]
                    if record["errors"]:
                        errors[number] = record["errors"]
                    if record.get("salvaged"):
                        salvaged[number] = record["salvaged"]
                    page = None
                    deadline = monotonic() + max(timeout, 180)
                    continue
                elif event == "worker_finished":
                    peak_cuda = record["peak_cuda_mib"]
                    if peak_cuda is not None:
                        cuda = max(cuda or 0, peak_cuda)
                    finished = True
                    break
                elif event == "worker_failed":
                    reason = "WORKER_FAILED:" + record["code"]
                    if record["fatal_cuda"]:
                        fatal = record["code"]
                    break
                elif event == "run_started":
                    scan_seconds += record["text_layer_seconds"]
                peak = max(peak, record.get("peak_rss_mib", 0))
                log(event, **record)
            else:
                reason = "PAGE_TIMEOUT" if page is not None else "WORKER_STARTUP_TIMEOUT"
        finally:
            receiving.close()
            if finished:
                process.join(timeout=5)
            if process.is_alive():
                process.kill()
            process.join()
            process.close()
        if fatal:
            log("verification_failed", page=page, stage=stage, code=fatal)
            raise CudaExtractionError(fatal)
        if not finished:
            if page is None:
                raise RuntimeError(reason or "WORKER_EXIT_BETWEEN_PAGES")
            pending.remove(page)
            errors[page] = [reason or "PAGE_WORKER_EXIT"]
            timings[page] = {"seconds": timeout if reason == "PAGE_TIMEOUT" else None, "last_stage": stage}
            log("page_finished", page=page, status="failed", errors=errors[page], **timings[page])
    data = {"pipeline": pipeline_version(), "pdf_sha256": pdf_digest(pdf), "review_sha256": None,
            "page_count": count, "pages": selected, "force_ocr": sorted(set(forced)),
            "chunks": sorted(results, key=lambda chunk: chunk["page"]), "review": reviews, "errors": errors,
            "page_timings": timings, "reused_pages": sum(bool(t.get("reused")) for t in timings.values()),
            "text_layer_seconds": round(scan_seconds, 3), "device": device,
            "seconds": round(monotonic()-start, 2), "peak_rss_mib": peak, "peak_cuda_mib": cuda}
    if options.get("salvage_loss"):
        data["salvaged"] = salvaged
    log("verification_finished", pages=len(selected), failed_pages=len(errors), peak_rss_mib=peak)
    return data
