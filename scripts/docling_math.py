"""Merge structured regions into the PDF text layer in source reading order."""
from contextlib import closing
from dataclasses import dataclass
from functools import cached_property
from hashlib import sha256
import re
from time import perf_counter

from api.docling_chunks import damaged, table_chunks
from api.rag_preprocessing import preprocess_sections


@dataclass
class Glyph:
    text: str
    box: tuple
    baseline: float | None = None
    size: float = 0.
    symbol: str | None = None

    def inside(self, box):
        left, top, right, bottom = self.box
        x, y = (left + right) / 2, (top + bottom) / 2
        return box[0] <= x <= box[2] and box[1] <= y <= box[3]


def bounds(glyphs):
    boxes = [g.box for g in glyphs]
    return min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)


def linear_math(chars):
    """Accept a single baseline with unambiguous, smaller raised/lowered glyphs.

    Overprinted numerators, radicals and multi-line expressions require vision.
    """
    if not chars or any(g.baseline is None or not g.size for g in chars):
        return ""
    base = max(chars, key=lambda g: g.size)
    height = max(1, base.box[3] - base.box[1])
    previous = None
    pieces = []
    for g in chars:
        symbol = g.symbol or g.text
        if not re.fullmatch(r"[A-Za-z0-9σ≤≥<>=+.()/]", symbol):
            return ""
        if previous and g.box[0] < previous.box[2] - .2 * height:
            # A lower index can sit below the overhang of an italic base.
            if not (g.size < .82*previous.size and g.box[0] > (previous.box[0]+previous.box[2])/2
                    and .18*height < abs(g.baseline-previous.baseline) < height):
                return ""
        dy = g.baseline - base.baseline
        if g.size >= .9 * base.size and abs(dy) <= .18 * height:
            pieces.append(symbol)
        elif (previous and previous.size >= .9 * base.size and g.size <= .82 * base.size
              and .18 * height < abs(dy) <= height and symbol.isalnum()
              and g.box[0] - previous.box[2] <= .5 * height):
            pieces.append(("^" if dy < 0 else "_") + "{" + symbol + "}")
        else:
            return ""
        previous = g
    return "".join(pieces)


def native_expression(chars):
    # For a typeset, parenthesised fraction require one explicit bar, material
    # fully above/below it, both tall delimiters, and a visibly raised exponent.
    bars = [g for g in chars if g.symbol == "―"]
    if not bars:
        return linear_math(chars)
    if len(bars) != 1 or any(g.baseline is None for g in chars):
        return ""
    bar = bars[0]
    left, top, right, bottom = bar.box
    if right-left < 5 * (bottom-top):
        return ""
    before, after, above, below = [], [], [], []
    for g in sorted(chars, key=lambda g: g.box[0]):
        if g is bar:
            continue
        if g.box[2] <= left:
            before.append(g)
        elif g.box[0] >= right:
            after.append(g)
        elif g.box[0] >= left and g.box[2] <= right and g.box[3] < top:
            above.append(g)
        elif g.box[0] >= left and g.box[2] <= right and g.box[1] > bottom:
            below.append(g)
        else:
            return ""
    if not (before and after and above and below):
        return ""
    opening, closing = before[-1], after[0]
    if (opening.symbol or opening.text, closing.symbol or closing.text) != ("(", ")"):
        return ""
    for delim in (opening, closing):
        if delim.box[1] > bounds(above)[1] or delim.box[3] < bounds(below)[3] - 1:
            return ""
    prefix = linear_math(before[:-1])
    num, den = linear_math(above), linear_math(below)
    if not num or not den or (before[:-1] and not prefix):
        return ""
    power = after[1:]
    exponent = linear_math(power)
    if power and (not re.fullmatch(r"\d+(\.\d+)?", exponent)
                  or any(g.box[3] >= top or g.size >= bar.size for g in power)):
        return ""
    return prefix + r"\left(\frac{" + num + "}{" + den + r"}\right)" + ("^{" + exponent + "}" if power else "")


def join_math_glyphs(glyphs):
    """Keep adjacent unmapped symbols and their subscripts in one OCR crop."""
    result = []
    run = []
    spaces = []

    def finish():
        if len(run) == 1:
            result.extend(run)
        elif run:
            value = linear_math(run)
            result.append(Glyph(value or "".join(g.text for g in run), bounds(run)))
        run.clear()

    for glyph in glyphs:
        if run and not glyph.text.strip():
            spaces.append(glyph)
            continue
        if run and damaged(glyph.text):
            a, b = run[-1].box, glyph.box
            height = max(a[3] - a[1], b[3] - b[1])
            if (a[0] <= b[0] <= a[2] + height * .45
                    and min(a[3], b[3]) + height*.15 >= max(a[1], b[1])):
                run.append(glyph)
                spaces.clear()
                continue
        finish()
        result.extend(spaces)
        spaces.clear()
        if damaged(glyph.text):
            run.append(glyph)
        else:
            result.append(glyph)
    finish()
    result.extend(spaces)
    return result


class RegionReader:
    """Lazy local models shared across pages of one conversion."""

    def __init__(self, models, device, batch_size=1):
        self.models = models
        self.device = device
        self.batch_size = batch_size
        self.times = {"model_load": 0., "glyph_ocr": 0., "formula": 0., "formula_regions": 0,
                      "formula_batches": 0, "formula_chars": 0, "formula_output_tokens": 0,
                      "chunking": 0.}

    @cached_property
    def reader(self):
        import easyocr
        start = perf_counter()
        model = easyocr.Reader(["ko", "en"], gpu=self.device == "cuda", detector=False,
                               download_enabled=False, model_storage_directory=str(self.models / "EasyOcr"))
        self.times["model_load"] += perf_counter() - start
        return model

    @cached_property
    def formula(self):
        from docling.datamodel.accelerator_options import AcceleratorOptions
        from docling.datamodel.pipeline_options import PdfPipelineOptions
        from docling.models.stages.code_formula.code_formula_vlm_model import CodeFormulaVlmModel
        start = perf_counter()
        model = CodeFormulaVlmModel(enabled=True, enable_remote_services=False, artifacts_path=self.models,
                                    options=PdfPipelineOptions().code_formula_options,
                                    accelerator_options=AcceleratorOptions(device=self.device))
        self.times["model_load"] += perf_counter() - start
        return model

    def read(self, image, single):
        from PIL import ImageOps
        import numpy as np
        if single:
            reader = self.reader
            start = perf_counter()
            result = reader.recognize(np.asarray(ImageOps.expand(image.convert("L"), border=8, fill=255)))
            self.times["glyph_ocr"] += perf_counter() - start
            if len(result) == 1 and result[0][2] >= .95 and len(result[0][1].strip()) == 1:
                return result[0][1].strip()
            return ""
        return self.read_batch([image])[0]

    def read_batch(self, images):
        from PIL import ImageOps
        from docling.models.inference_engines.vlm import VlmEngineInput
        import torch
        model = self.formula
        requests = [VlmEngineInput(image=ImageOps.expand(im.convert("RGB"), border=8, fill="white"),
                                   prompt="<formula>", temperature=0., max_new_tokens=256,
                                   extra_generation_config={"skip_special_tokens": False}) for im in images]
        start = perf_counter()
        self.times["formula_batches"] += 1
        try:
            outputs = model.engine.predict_batch(requests)
        except (MemoryError, torch.OutOfMemoryError):
            outputs = None
        except RuntimeError as exc:
            if not ("DefaultCPUAllocator" in str(exc) and "memory" in str(exc).lower()):
                raise
            outputs = None
        finally:
            self.times["formula"] += perf_counter() - start
        if outputs is None:
            if self.device == "cuda":
                torch.cuda.empty_cache()
            if len(images) == 1:
                return [""]
            split = len(images)//2
            return self.read_batch(images[:split]) + self.read_batch(images[split:])
        if len(outputs) != len(requests):
            raise ValueError("FORMULA_BATCH_RESULT_COUNT")
        results = []
        engine = getattr(model.engine, "actual_engine", model.engine)
        tokenizer = getattr(getattr(engine, "processor", None), "tokenizer", None)
        for output in outputs:
            raw = output.text
            value = model._post_process([raw])[0].strip()
            # A balanced but truncated prefix is not a complete expression.
            complete = ("</formula>" in raw or "<end_of_utterance" in raw) and output.stop_reason not in {
                "length", "timeout", "max_tokens", "error"}
            self.times["formula_regions"] += 1
            self.times["formula_chars"] += len(value)
            if tokenizer is not None:
                self.times["formula_output_tokens"] += len(tokenizer.encode(value, add_special_tokens=False))
            if not complete or damaged(value) or value.count("{") != value.count("}") or r"\pmod" in value:
                value = ""
            results.append(value)
        return results


def merge_regions(glyphs, regions, repair, prose):
    """Each positioned glyph belongs to at most one replacement; preserve other text."""
    blocks, pending, emitted = [], [], set()
    for glyph in glyphs:
        owners = [i for i, (box, _) in enumerate(regions) if glyph.text.strip() and glyph.inside(box)]
        if len(owners) > 1:
            raise ValueError("OVERLAPPING_STRUCTURES")
        if owners:
            i = owners[0]
            if i not in emitted:
                blocks.extend(prose("".join(pending)))
                pending.clear()
                blocks.extend(regions[i][1])
                emitted.add(i)
        else:
            pending.append(repair(glyph) if damaged(glyph.text) else glyph.text)
    blocks.extend(prose("".join(pending)))
    if len(emitted) != len(regions):
        raise ValueError("UNANCHORED_STRUCTURE")
    return blocks


def native_chunks(page, number, source, doc, reader, fonts=None, ruled=None):
    heading = f"페이지 {number}"
    review, errors = set(), set()
    def prose(text):
        start = perf_counter()
        result = preprocess_sections([{"page": number, "heading": heading, "text": text}]) if text.strip() else []
        reader.times["chunking"] += perf_counter() - start
        return result

    items = [item for item, _ in doc.iterate_items() if item.label.value in ("table", "formula")
             and any(p.page_no == number for p in item.prov)]
    if not items and not damaged(source):
        return prose(source), {"CHECK_NATIVE_READING_ORDER"}, errors

    height = page.get_height()
    glyphs = []
    from docling_native import metrics
    with closing(page.get_textpage()) as layer:
        for i in range(layer.count_chars()):
            char = layer.get_text_range(i, 1)
            l, b, r, t = layer.get_charbox(i)
            glyphs.append(Glyph(char, (l, height-t, r, height-b), *metrics(layer, i, char, fonts, height)))

    images, cache = {}, {}
    pending = {}
    def recognize(chars, single=False, *, collect=False, allow_linear=True):
        if allow_linear and (value := native_expression(chars)):
            return value
        # Cache identical raster crops only within the same physical page.
        scale = 6 if single else 2.5
        if scale not in images:
            with closing(page.render(scale=scale)) as bitmap:
                images[scale] = bitmap.to_pil().copy()
        box = bounds(chars)
        pixels = tuple(round(v * scale) for v in box)
        if pixels[0] >= pixels[2] or pixels[1] >= pixels[3]:
            return ""
        chip = images[scale].crop(pixels)
        if not single:
            from PIL import ImageOps
            chip = ImageOps.expand(chip, border=2, fill="white")
        key = (single, chip.size, sha256(chip.tobytes()).digest())
        if key not in cache:
            if collect:
                pending[key] = chip
                if len(pending) >= reader.batch_size:
                    flush()
                return ""
            cache[key] = reader.read(chip, single)
        return cache[key]

    def flush():
        if pending:
            cache.update(zip(pending, reader.read_batch(list(pending.values())), strict=True))
            pending.clear()

    def repair(g):
        if g.symbol:
            return g.symbol
        review.add("CHECK_OCR_AGAINST_PAGE")
        value = recognize([g], True) if len(g.text) == 1 else ""
        if not re.fullmatch("[A-Za-z]", value):
            latex = recognize([g])
            value = r"\(" + latex + r"\)" if latex else ""
        if not value:
            errors.add("UNMAPPED_GLYPH")
        return value or g.text

    def rect(bbox):
        box = bbox.to_top_left_origin(page_height=height)
        return box.l, box.t, box.r, box.b

    # Schedule only complex regions; use the same crop key when consuming results.
    for item in items:
        area = rect(item.prov[0].bbox)
        selected = [g for g in glyphs if g.text.strip() and g.inside(area)]
        if item.label.value == "formula" and selected:
            recognize(selected, collect=True, allow_linear=False)
        elif item.label.value == "table" and not (ruled and item.data.num_cols >= 6):
            for cell in item.data.table_cells:
                if cell.bbox:
                    inside = [g for g in selected if g.inside(rect(cell.bbox))]
                    if (len(inside) > 1 and any(damaged(g.text) for g in inside)
                            and not any(re.search("[가-힣]", g.text) for g in inside)):
                        recognize(inside, collect=True)
    flush()

    regions = []
    for item in items:
        if len({p.page_no for p in item.prov}) != 1:
            errors.add("AMBIGUOUS_PAGE")
            continue
        box = rect(item.prov[0].bbox)
        contained = [g for g in glyphs if g.text.strip() and g.inside(box)]
        if not contained:
            errors.add("UNANCHORED_STRUCTURE")
            continue
        if item.label.value == "formula":
            review.add("CHECK_FORMULA_STRUCTURE")
            value = recognize(contained, allow_linear=False)
            if not value or any(re.search("[가-힣]", g.text) for g in contained):
                errors.add("INCOMPLETE_FORMULA")
                continue
            units = re.findall(r"(?<![A-Za-z])(?:mm|MPa|kPa|kN)(?![A-Za-z])",
                               "".join(g.text for g in contained))
            if any(unit not in re.sub(r"\s+", "", value) for unit in units):
                errors.add("FORMULA_UNIT_LOSS")
            parts = [r"\[" + value + r"\]"]
            label = heading
        else:
            review.add("CHECK_TABLE_CELLS_AND_UNITS")
            label = item.caption_text(doc).strip() or heading
            if damaged(label):
                captions = []
                for ref in item.captions:
                    caption = ref.resolve(doc)
                    for provenance in caption.prov:
                        if provenance.page_no == number:
                            area = rect(provenance.bbox)
                            line = [g for g in glyphs if g.inside(area)]
                            captions.append("".join(repair(g) if damaged(g.text) else g.text
                                                    for g in join_math_glyphs(line)))
                label = " ".join(captions).strip() or label
            if ruled and item.data.num_cols >= 6:
                from docling_tables import panel_chunks
                candidates = [t for t in ruled() if max(abs(a-b) for a,b in zip(t.bbox,box)) < 8]
                if len(candidates) == 1:
                    table = candidates[0]
                    notes = [ref.resolve(doc).text for ref in item.footnotes]
                    parts = panel_chunks(table, label, notes, [g for g in glyphs if g.inside(table.bbox)])
                    if parts:
                        regions.append((table.bbox, [{"page":number, "heading":label[:200], "text":s}
                                                      for s in parts]))
                        continue
                    full_rows = [set(row.cells) - {None} for row in table.rows]
                    if sum(len(cells) == 1 and next(iter(cells))[0] == table.bbox[0]
                           and next(iter(cells))[2] == table.bbox[2] for cells in full_rows) >= 2:
                        errors.add(f"UNRESOLVED_TABLE_PANELS:{item.self_ref}")
            for cell in item.data.table_cells:
                if not cell.bbox:
                    continue
                selected = [g for g in contained if g.inside(rect(cell.bbox))]
                if selected and any(damaged(g.text) for g in selected):
                    if any(re.search("[가-힣]", g.text) for g in selected):
                        errors.add(f"CHECK_MIXED_TABLE_CELL:{item.self_ref}:r{cell.start_row_offset_idx+1}c{cell.start_col_offset_idx+1}")
                        continue
                    value = repair(selected[0]) if len(selected) == 1 else recognize(selected)
                    if value:
                        cell.text = value if len(selected) == 1 else r"\(" + value + r"\)"
                    else:
                        errors.add(f"INCOMPLETE_TABLE_FORMULA:{item.self_ref}:r{cell.start_row_offset_idx+1}c{cell.start_col_offset_idx+1}")
            try:
                parts = table_chunks(item, doc, heading, caption=label)
            except ValueError as exc:
                errors.add(str(exc))
                continue
            # Reject disappearing source words in a table (including merged note rows).
            source_table = "".join(g.text if g.inside(box) else " " for g in glyphs)
            visible = re.findall(r"[가-힣]{2,}", source_table)
            rendered = re.sub(r"\s", "", "".join(parts))
            if any(word not in rendered for word in visible):
                errors.add("TABLE_TEXT_LOSS")
                errors.add(f"TABLE_TEXT_LOSS:{item.self_ref}")
            # Docling may end the box at the data rows. Attach a ruled footer
            # only when its whole width and upper edge match the same table.
            if ruled:
                for t in ruled():
                    last = set(t.rows[-1].cells) - {None}
                    if len(last) != 1:
                        continue
                    footer = next(iter(last))
                    if (max(abs(a-b) for a,b in zip(t.bbox[:3], box[:3])) > 6
                            or abs(box[3]-footer[1]) > 6 or footer[1] <= box[1]
                            or footer[0] != t.bbox[0] or footer[2] != t.bbox[2]):
                        continue
                    chars = [g for g in glyphs if g.inside(footer)]
                    note = "".join(repair(g) if damaged(g.text) else g.text for g in join_math_glyphs(chars)).strip()
                    if re.match(r"^\(\s*비\s*고\s*\)|^Notes?\b", note, re.I):
                        parts = [s + "\n" + note for s in parts]
                        box = t.bbox
                        break
        regions.append((box, [{"page": number, "heading": label[:200], "text": s} for s in parts]))
    try:
        # Merge only outside replacements, never across cell/region boundaries.
        stream = []
        outside = []
        for glyph in glyphs:
            if any(glyph.inside(box) for box, _ in regions):
                stream.extend(join_math_glyphs(outside))
                outside.clear()
                stream.append(glyph)
            else:
                outside.append(glyph)
        stream.extend(join_math_glyphs(outside))
        blocks = merge_regions(stream, regions, repair, prose)
    except ValueError as exc:
        return prose(source), review, errors | {str(exc)}
    if any(damaged(c["text"] + c["heading"]) for c in blocks):
        errors.add("UNMAPPED_GLYPH")
    return blocks, review, errors
