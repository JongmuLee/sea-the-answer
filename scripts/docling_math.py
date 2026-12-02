"""Merge structured regions into the PDF text layer in source reading order."""
from contextlib import closing
from dataclasses import dataclass
from functools import cached_property
import re
from time import perf_counter

from api.docling_chunks import damaged, table_chunks
from api.rag_preprocessing import preprocess_sections


@dataclass
class Glyph:
    text: str
    box: tuple

    def inside(self, box):
        left, top, right, bottom = self.box
        x, y = (left + right) / 2, (top + bottom) / 2
        return box[0] <= x <= box[2] and box[1] <= y <= box[3]


def bounds(glyphs):
    boxes = [g.box for g in glyphs]
    return min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)


def join_math_glyphs(glyphs):
    """Keep adjacent unmapped symbols and their subscripts in one OCR crop."""
    result = []
    for glyph in glyphs:
        previous = result[-1] if result else None
        if previous and damaged(previous.text) and damaged(glyph.text):
            a, b = previous.box, glyph.box
            height = max(a[3] - a[1], b[3] - b[1])
            if (a[0] <= b[0] <= a[2] + height * .3
                    and min(a[3], b[3]) >= max(a[1], b[1])):
                result[-1] = Glyph(previous.text + glyph.text, bounds([previous, glyph]))
                continue
        result.append(glyph)
    return result


class RegionReader:
    """Lazy local models shared across pages of one conversion."""

    def __init__(self, models, device):
        self.models = models
        self.device = device
        self.times = {"model_load": 0., "glyph_ocr": 0., "formula": 0.}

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
        from docling.models.inference_engines.vlm import VlmEngineInput
        if single:
            reader = self.reader
            start = perf_counter()
            result = reader.recognize(np.asarray(ImageOps.expand(image.convert("L"), border=8, fill=255)))
            self.times["glyph_ocr"] += perf_counter() - start
            if len(result) == 1 and result[0][2] >= .95 and len(result[0][1].strip()) == 1:
                return result[0][1].strip()
            return ""
        model = self.formula
        start = perf_counter()
        request = VlmEngineInput(image=ImageOps.expand(image.convert("RGB"), border=8, fill="white"),
                                 prompt="<formula>", temperature=0., max_new_tokens=256,
                                 extra_generation_config={"skip_special_tokens": False})
        value = model._post_process([model.engine.predict_batch([request])[0].text])[0].strip()
        self.times["formula"] += perf_counter() - start
        if not value or damaged(value) or value.count("{") != value.count("}") or r"\pmod" in value:
            return ""
        return value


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


def native_chunks(page, number, source, doc, reader):
    heading = f"페이지 {number}"
    review, errors = set(), set()
    def prose(text):
        return preprocess_sections([{"page": number, "heading": heading, "text": text}]) if text.strip() else []

    items = [item for item, _ in doc.iterate_items() if item.label.value in ("table", "formula")
             and any(p.page_no == number for p in item.prov)]
    if not items and not damaged(source):
        return prose(source), {"CHECK_NATIVE_READING_ORDER"}, errors

    height = page.get_height()
    glyphs = []
    with closing(page.get_textpage()) as layer:
        for i in range(layer.count_chars()):
            char = layer.get_text_range(i, 1)
            l, b, r, t = layer.get_charbox(i)
            glyphs.append(Glyph(char, (l, height-t, r, height-b)))

    images, cache = {}, {}
    def recognize(chars, single=False):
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
        key = (single, chip.size, chip.tobytes())
        if key not in cache:
            cache[key] = reader.read(chip, single)
        return cache[key]

    def repair(g):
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
            value = recognize(contained)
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
            for cell in item.data.table_cells:
                if not cell.bbox:
                    continue
                selected = [g for g in contained if g.inside(rect(cell.bbox))]
                if selected and any(damaged(g.text) for g in selected):
                    if any(re.search("[가-힣]", g.text) for g in selected):
                        errors.add("CHECK_MIXED_TABLE_CELL")
                        continue
                    value = repair(selected[0]) if len(selected) == 1 else recognize(selected)
                    if value:
                        cell.text = value if len(selected) == 1 else r"\(" + value + r"\)"
                    else:
                        errors.add("INCOMPLETE_TABLE_FORMULA")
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
