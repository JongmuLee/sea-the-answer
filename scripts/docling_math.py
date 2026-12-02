"""Local, image-based recovery for math fonts without a Unicode mapping."""
from contextlib import closing
from collections import defaultdict, deque
import re

from api.docling_chunks import damaged


def ruled_bounds(ink, center_x, center_y, table_box, scale):
    """Expand an OCR word box only where four printed table rules enclose it."""
    import numpy as np

    left, top, right, bottom = table_box
    region = ink[top:bottom, left:right]
    if not region.size:
        return None
    x, y = center_x * scale - left, center_y * scale - top
    lines = np.flatnonzero(region.mean(axis=1) >= .75)
    above, below = lines[lines < y], lines[lines > y]
    if not (len(above) and len(below)):
        return None
    first, last = above[-1] + 1, below[0]
    if last - first < 4:
        return None
    cols = np.flatnonzero(region[first:last].mean(axis=0) >= .9)
    before, after = cols[cols < x], cols[cols > x]
    if not (len(before) and len(after)):
        return None
    return ((left + before[-1] + 1)/scale, (top + first)/scale,
            (left + after[0])/scale, (top + last)/scale)


def recover_regions(pdf, page_num, doc, converter, source_text):
    import pypdfium2 as pdfium
    import numpy as np
    from PIL import ImageOps
    from docling.models.inference_engines.vlm import VlmEngineInput
    from docling.models.stages.code_formula.code_formula_vlm_model import CodeFormulaVlmModel

    items = [item for item, _ in doc.iterate_items()
             if any(p.page_no == page_num for p in getattr(item, "prov", ()))]
    prose_only = not any(item.label.value in ("table", "formula") for item in items)
    scale = 6 if prose_only else 2.5
    with pdfium.PdfDocument(pdf) as source, closing(source[page_num-1]) as page:
        height = page.get_height()
        image = page.render(scale=scale).to_pil().copy()
        with closing(page.get_textpage()) as layer:
            chars = []
            for i in range(layer.count_chars()):
                ch = layer.get_text_range(i, 1)
                if not ch.strip():
                    continue
                left, bottom, right, top = layer.get_charbox(i)
                if right > left and top > bottom:
                    chars.append((ch, (left, height-top, right, height-bottom)))

    # Use the already loaded offline formula stage with the same processor
    # and device as display equations. This adapter is pinned to Docling 2.80.
    pipeline = next(iter(converter.initialized_pipelines.values()))
    stage = next(m for m in pipeline.enrichment_pipe if isinstance(m, CodeFormulaVlmModel))

    def recognize(box, token_limit):
        crop = image.crop(tuple(round(v*scale) for v in box)).convert("RGB")
        inputs = [VlmEngineInput(image=ImageOps.expand(crop, border=8, fill="white"),
                                 prompt="<formula>", temperature=0.0, max_new_tokens=token_limit,
                                 extra_generation_config={"skip_special_tokens": False})]
        output = stage.engine.predict_batch(inputs)[0].text
        return stage._post_process([output])[0].strip()

    if prose_only:
        # Keep intact prose from the PDF layer. Recognize each ambiguous glyph
        # at its own position; never share a PUA dictionary across fonts/PDFs.
        readings = defaultdict(deque)
        for char, box in chars:
            if damaged(char):
                chip = image.crop(tuple(round(v*scale) for v in box)).convert("L")
                result = pipeline.ocr_model.reader.recognize(np.asarray(ImageOps.expand(chip, border=8, fill=255)))
                symbol = char
                if len(result) == 1:
                    _, value, confidence = result[0]
                    if len(value.strip()) == 1 and confidence >= .95:
                        symbol = value.strip()
                readings[char].append(symbol)
        if all(len(readings[c]) == source_text.count(c) for c in source_text if damaged(c)):
            return "".join(readings[c].popleft() if damaged(c) else c for c in source_text)
        return None

    ink = np.asarray(image.convert("L")) < 140
    for item in items:
        if item.label.value != "table":
            continue
        table = item.prov[0].bbox.to_top_left_origin(page_height=height)
        table_box = (max(0, int(table.l*scale)-8), max(0, int(table.t*scale)-8),
                     min(image.width, int(table.r*scale)+8), min(image.height, int(table.b*scale)+8))
        for cell in item.data.table_cells:
            if not cell.bbox:
                continue
            bounds = cell.bbox.to_top_left_origin(page_height=height)
            region = ruled_bounds(ink, (bounds.l+bounds.r)/2, (bounds.t+bounds.b)/2, table_box, scale)
            l,t,r,bottom = region or (bounds.l, bounds.t, bounds.r, bounds.b)
            inside = [(c,b) for c,b in chars if l <= (b[0]+b[2])/2 <= r
                      and t <= (b[1]+b[3])/2 <= bottom]
            if not any(damaged(c) for c, _ in inside) or any(re.search("[가-힣]", c) for c, _ in inside):
                continue
            boxes = [b for _, b in inside]
            box = (min(b[0] for b in boxes)-1, min(b[1] for b in boxes)-1,
                   max(b[2] for b in boxes)+1, max(b[3] for b in boxes)+1)
            result = recognize(box, 128)
            if result and not damaged(result) and result.count("{") == result.count("}"):
                cell.text = r"\(" + result + r"\)"
    return None
