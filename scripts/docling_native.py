"""Resolve verified glyph outlines in embedded Identity-H TrueType fonts.

The dictionary contains hashes of outlines visually checked in the KR PDF.
It contains no font files. A private-use code point alone identifies nothing.
"""
import ctypes
from functools import cached_property
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re

from api.docling_chunks import damaged
from api.docling_equations import adobe_brace_piece, adobe_symbol


def simple_text_page(page, layer, source):
    """Recognize plain, single-column native prose conservatively."""
    return prose_rejection(page, layer, source) is None


def prose_rejection(page, layer, source, *, allow_margin=True):
    """Explain why a page needs the structural path."""
    import pypdfium2.raw as raw

    if page.get_rotation() != 0:
        return "rotated_page"
    if damaged(source):
        return "damaged_text"
    if len(source) < 250:
        return "short_text"
    # A prose reference to a numbered table is common even on pages with no grid.
    numbered = r"^\s*(?:표|그림)\s*\d" if allow_margin else r"(?:^|\s)(?:표|그림)\s*\d"
    if re.search(r"\b(table|fig(?:ure)?|appendix)\b|[=<>≤≥√∑∫²³]", source, re.I) or re.search(numbered, source, re.M):
        return "table_figure_or_math_marker"

    boxes = [layer.get_rect(i) for i in range(layer.count_rects())]
    width, height = page.get_size()
    illustrations = set()
    header_boundary = None
    for obj in page.get_objects(max_depth=1):
        if obj.type != raw.FPDF_PAGEOBJ_TEXT:
            if not allow_margin:
                return "nontext_object"
            left, bottom, right, top = obj.get_bounds()
            rule = (obj.type == raw.FPDF_PAGEOBJ_PATH and bottom >= .90*height
                    and right-left >= .55*width and 0 < top-bottom <= 5)
            logo = (obj.type == raw.FPDF_PAGEOBJ_IMAGE and top <= .07*height
                    and 0 < right-left <= .05*width and 0 < top-bottom <= .018*height)
            if (not (rule or logo) or obj.type in illustrations
                    or any(l < right and r > left and b < top and t > bottom for l,b,r,t in boxes)):
                return "nontext_object"
            illustrations.add(obj.type)
            if rule:
                header_boundary = bottom
            continue
        matrix = obj.get_matrix()
        if matrix.a <= 0 or matrix.d <= 0 or abs(matrix.b) > .001 * matrix.a:
            return "nonhorizontal_text"
        if re.search(r"(math|eqn|symbol)", obj.get_font().get_base_name(), re.I):
            return "math_font"
    lines = []
    if header_boundary is None:
        placed = [((b[1]+b[3])/2, b) for b in boxes]
    else:
        placed = []
        x, y = ctypes.c_double(), ctypes.c_double()
        for index in range(layer.count_chars()):
            if not layer.get_text_range(index, 1).strip():
                continue
            if not raw.FPDFText_GetCharOrigin(layer, index, ctypes.byref(x), ctypes.byref(y)):
                return "missing_baseline"
            if .07*height < y.value < header_boundary:
                placed.append((y.value, layer.get_charbox(index)))
    previous_y = None
    for baseline, box in sorted(placed, key=lambda p: (-p[0], p[1][0])):
        if previous_y is None or previous_y-baseline > 2:
            lines.append([])
            previous_y = baseline
        if box[2] <= box[0]:
            continue
        lines[-1].append(box)
    lines = [line for line in lines if line]
    if len(lines) < 5:
        return "few_lines"
    for line in lines:
        ordered = sorted(line)
        if any(b[0]-a[2] > 18 for a,b in zip(ordered, ordered[1:])):
            return "column_gap"
    # A common right margin allows indented paragraphs and numbered clauses.
    wide = [(min(b[0] for b in line), max(b[2] for b in line)) for line in lines]
    wide = [(left, right) for left, right in wide if right-left >= page.get_width()*.45]
    if len(wide) < 5:
        return "short_or_indented_lines"
    if header_boundary is not None:
        # Paragraph ends may stop well before the right margin.
        edge = max(r for _,r in wide)
        wide = [(l,r) for l,r in wide if r >= edge-8]
    minimum_share = .25 if header_boundary is not None else .7
    if len(wide) < 5 or len(wide) < minimum_share*len(lines):
        return "short_or_indented_lines"
    lefts, rights = zip(*wide)
    if max(lefts)-min(lefts) > width*.08 or max(rights)-min(rights) > 8:
        return "uneven_margins"
    return None


class NativeFonts:
    def __init__(self, pdf):
        self.pdf = pdf
        self.fonts = {}

    @cached_property
    def document(self):
        from pypdf import PdfReader
        from docling_source import pdf_input
        return PdfReader(pdf_input(self.pdf))

    @cached_property
    def outlines(self):
        return json.loads(Path(__file__).with_name("docling-glyph-outlines.json").read_text("utf-8"))

    def mapping(self, font):
        from fontTools.ttLib import TTFont
        from pypdf._cmap import get_encoding
        if font.get("/Encoding") != "/Identity-H" or "/ToUnicode" not in font:
            return {}
        descendant = font["/DescendantFonts"][0].get_object()
        if descendant.get("/CIDToGIDMap") != "/Identity":
            return {}
        data = descendant["/FontDescriptor"].get("/FontFile2")
        if not data:
            return {}
        result = {}
        with TTFont(BytesIO(data.get_object().get_data())) as tt:
            if "glyf" not in tt:
                return {}
            glyphs = tt["glyf"]
            names = tt.getGlyphOrder()
            for cid, char in get_encoding(font)[1].items():
                if not isinstance(cid, str) or len(cid) != 1 or ord(cid) >= len(names):
                    continue
                if len(char) != 1 or not 0xE000 <= ord(char) <= 0xF8FF:
                    continue
                coordinates, ends, flags = glyphs[names[ord(cid)]].getCoordinates(glyphs)
                key = (tt["head"].unitsPerEm, list(coordinates), list(ends), list(flags))
                symbol = self.outlines.get(sha256(repr(key).encode()).hexdigest())
                # An ambiguous ToUnicode map must go to image recognition.
                result[char] = symbol if result.get(char, symbol) == symbol else None
        return result

    def page(self, number):
        resources = self.document.pages[number-1]["/Resources"]
        objects = resources["/XObject"].values() if "/XObject" in resources else ()
        if any(o.get_object().get("/Subtype") == "/Form" for o in objects):
            return {}
        found = {}
        for ref in resources["/Font"].values() if "/Font" in resources else ():
            font = ref.get_object()
            if font.get("/Subtype") != "/Type0":
                continue
            name = str(font.get("/BaseFont", "")).lstrip("/")
            key = getattr(ref, "idnum", None)
            if key is None:
                continue
            if key not in self.fonts:
                self.fonts[key] = self.mapping(font)
            found[name] = {} if name in found else self.fonts[key]
        return found


def metrics(layer, index, text, fonts, height):
    import pypdfium2.raw as raw
    x, y = ctypes.c_double(), ctypes.c_double()
    if not raw.FPDFText_GetCharOrigin(layer, index, ctypes.byref(x), ctypes.byref(y)):
        return None, 0, None, None
    mapped = brace = None
    if len(text) == 1 and 0xE000 <= ord(text) <= 0xF8FF:
        name, flags = ctypes.create_string_buffer(256), ctypes.c_int()
        size = raw.FPDFText_GetFontInfo(layer, index, name, len(name), ctypes.byref(flags))
        if 0 < size <= len(name):
            family = name.value.decode("ascii", "replace")
            mapped = (fonts or {}).get(family, {}).get(text) or adobe_symbol(text, family)
            brace = adobe_brace_piece(text, family)
            if text == "\uf09e" and re.fullmatch(r"(?:[A-Z]{6}\+)?Wingdings(?:-Regular)?", family, re.I):
                mapped = "•"
    matrix = raw.FS_MATRIX()
    # Italic horizontal text can have nonzero c (shear). The baseline is (a,b).
    if (not raw.FPDFText_GetMatrix(layer, index, ctypes.byref(matrix))
            or matrix.a <= 0 or matrix.d <= 0 or abs(matrix.b) > .001 * matrix.a):
        return None, 0, None, None
    return height-y.value, raw.FPDFText_GetFontSize(layer, index), mapped, brace
