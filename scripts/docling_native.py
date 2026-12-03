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
