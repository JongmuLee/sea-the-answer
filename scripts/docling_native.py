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


def simple_text_page(page, layer, source):
    """Recognize plain, single-column native prose conservatively."""
    import pypdfium2.raw as raw

    if (page.get_rotation() != 0 or damaged(source) or len(source) < 250
            or re.search(r"\b(table|fig(?:ure)?|appendix)\b|(?:^|\s)(?:표|그림)\s*\d|[=<>≤≥√∑∫²³]", source, re.I)):
        return False
    for obj in page.get_objects(max_depth=1):
        if obj.type != raw.FPDF_PAGEOBJ_TEXT:
            return False
        matrix = obj.get_matrix()
        if matrix.a <= 0 or matrix.d <= 0 or abs(matrix.b) > .001 * matrix.a:
            return False
        if re.search(r"(math|eqn|symbol)", obj.get_font().get_base_name(), re.I):
            return False
    boxes = [layer.get_rect(i) for i in range(layer.count_rects())]
    lines = []
    for box in sorted(boxes, key=lambda b: (-(b[1]+b[3])/2, b[0])):
        if not lines or abs((box[1]+box[3]-lines[-1][0][1]-lines[-1][0][3])/2) > 2:
            lines.append([])
        lines[-1].append(box)
    if len(lines) < 5:
        return False
    for line in lines:
        ordered = sorted(line)
        if any(b[0]-a[2] > 18 for a,b in zip(ordered, ordered[1:])):
            return False
    # A common right margin allows indented paragraphs and numbered clauses.
    wide = [(min(b[0] for b in line), max(b[2] for b in line)) for line in lines]
    wide = [(left, right) for left, right in wide if right-left >= page.get_width()*.45]
    if len(wide) < 5 or len(wide) < .7*len(lines):
        return False
    lefts, rights = zip(*wide)
    return max(lefts)-min(lefts) <= page.get_width()*.08 and max(rights)-min(rights) <= 8


class NativeFonts:
    def __init__(self, pdf):
        self.pdf = pdf
        self.fonts = {}

    @cached_property
    def document(self):
        from pypdf import PdfReader
        return PdfReader(BytesIO(self.pdf))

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
        return None, 0, None
    mapped = None
    if fonts and len(text) == 1 and 0xE000 <= ord(text) <= 0xF8FF:
        name, flags = ctypes.create_string_buffer(256), ctypes.c_int()
        size = raw.FPDFText_GetFontInfo(layer, index, name, len(name), ctypes.byref(flags))
        if 0 < size <= len(name):
            mapped = fonts.get(name.value.decode("ascii", "replace"), {}).get(text)
    matrix = raw.FS_MATRIX()
    # Italic horizontal text can have nonzero c (shear). The baseline is (a,b).
    if (not raw.FPDFText_GetMatrix(layer, index, ctypes.byref(matrix))
            or matrix.a <= 0 or matrix.d <= 0 or abs(matrix.b) > .001 * matrix.a):
        return None, 0, None
    return height-y.value, raw.FPDFText_GetFontSize(layer, index), mapped
