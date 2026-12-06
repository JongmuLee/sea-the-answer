"""Merge structured regions into the PDF text layer in source reading order."""
from contextlib import closing
from dataclasses import dataclass
from functools import cached_property
from hashlib import sha256
import re
from collections import Counter, OrderedDict, defaultdict
from time import perf_counter

from api.docling_chunks import complete_formula, damaged, table_chunks
from api.docling_equations import (matches_encoded_symbols, positioned_equation, positioned_equation_group,
                                 positioned_term, styled_math_letter)
from api.rag_preprocessing import preprocess_sections


@dataclass
class Glyph:
    text: str
    box: tuple
    baseline: float | None = None
    size: float = 0.
    symbol: str | None = None
    brace_piece: str | None = None

    def inside(self, box):
        left, top, right, bottom = self.box
        x, y = (left + right) / 2, (top + bottom) / 2
        return box[0] <= x <= box[2] and box[1] <= y <= box[3]


def bounds(glyphs):
    boxes = [g.box for g in glyphs]
    return min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)


def positioned_glyphs(page, fonts):
    from docling_native import metrics
    from pypdfium2.raw import FPDFText_GetUnicode

    height = page.get_height()
    glyphs = []
    with closing(page.get_textpage()) as layer:
        trailing_surrogate = None
        for i in range(layer.count_chars()):
            if i == trailing_surrogate:
                continue
            char = layer.get_text_range(i, 1)
            l, b, r, t = layer.get_charbox(i)
            if not char:
                code = FPDFText_GetUnicode(layer, i)
                if 0x10000 <= code <= 0x10FFFF:
                    char = chr(code)
                elif 0xD800 <= code <= 0xDBFF and i+1 < layer.count_chars():
                    low = FPDFText_GetUnicode(layer, i+1)
                    if 0xDC00 <= low <= 0xDFFF and layer.get_charbox(i+1) == (l, b, r, t):
                        char = chr(0x10000 + (code-0xD800)*1024 + low-0xDC00)
                        trailing_surrogate = i+1
                if not char and 0xD800 <= code <= 0xDFFF:
                    char = "\ufffd"
            glyphs.append(Glyph(char, (l, height-t, r, height-b), *metrics(layer, i, char, fonts, height)))
    visible = [g for g in glyphs if g.text.strip()]
    for glyph in visible:
        if glyph.symbol != "•":
            continue
        line = [g for g in visible if g.baseline is not None and glyph.baseline is not None
                and abs(g.baseline-glyph.baseline) <= glyph.size*.25]
        if len(line) > 1 and min(g.box[0] for g in line) == glyph.box[0]:
            glyph.text = "•"
        glyph.symbol = None
    return glyphs


def fraction_note(chars):
    """Restore horizontal runs of simple fractions from explicit font rules."""
    bars = sorted((g for g in chars if g.symbol == "―"), key=lambda g: g.box[1])
    if not bars:
        return ""
    groups = []
    for bar in bars:
        if not groups or abs(bar.box[1] - groups[-1][0].box[1]) > 1:
            groups.append([])
        groups[-1].append(bar)

    placed = []
    remaining = list(chars)
    for group in groups:
        top = min(g.box[1] for g in group)
        bottom = max(g.box[3] for g in group)
        if len(group) < 2:
            return ""
        row = [g for g in remaining if g.baseline is not None and top-8 <= g.baseline <= bottom+12]
        if not all(any(g is bar for g in row) for bar in group):
            return ""
        pieces = []
        used = set()
        for bar in group:
            left, y, right, end = bar.box
            if right-left < 5 * (end-y):
                return ""
            # Italic glyph overhang can extend across the bar edge, its center cannot.
            operands = [g for g in row if g.symbol != "―" and left < (g.box[0]+g.box[2])/2 < right]
            above = [g for g in operands if g.box[3] < y]
            below = [g for g in operands if g.box[1] > end]
            if not above or not below or len(above)+len(below) != len(operands):
                return ""

            def term(glyphs):
                return linear_math(sorted(glyphs, key=lambda g: g.box[0]))

            numerator, denominator = term(above), term(below)
            current = {id(g) for g in operands}
            factor = r"(?:\d+|[A-Za-z](?:_\{[A-Za-z0-9]+\})?)"
            if (not numerator or used & current
                    or not re.fullmatch(f"{factor}(?:[+−-]{factor})*", denominator)):
                return ""
            used.update(current)
            pieces.append((left, r"\frac{" + numerator + "}{" + denominator + "}"))
        baseline = sorted((g for g in row if g.symbol != "―" and id(g) not in used), key=lambda g: g.box[0])
        anchors = [g for g in baseline if (g.symbol or g.text) == "="]
        if not anchors:
            return ""
        boundaries = sorted((bar.box[0], bar.box[2]) for bar in group)
        if any(right > next_left for (_,right),(next_left,_) in zip(boundaries, boundaries[1:])):
            return ""
        consumed = 0
        for left, right in zip([-float("inf"), *(b[1] for b in boundaries)],
                               [*(b[0] for b in boundaries), float("inf")]):
            segment = [g for g in baseline if left < (g.box[0]+g.box[2])/2 < right]
            if not segment:
                continue
            if not any(abs(g.baseline-a.baseline) <= 1.3 for g in segment for a in anchors):
                return ""
            value = linear_math(segment)
            if not value or any(abs(g.baseline-a.baseline) > 6 for g in segment for a in anchors):
                return ""
            pieces.append((segment[0].box[0], value))
            consumed += len(segment)
        if consumed != len(baseline):
            return ""
        placed.append((top, r"\(" + "".join(value for _, value in sorted(pieces)) + r"\)"))
        remove = {id(g) for g in row}
        remaining = [g for g in remaining if id(g) not in remove]
    # Keep the original note paragraphs before, between and after the equations.
    output = []
    for top, equation in placed:
        before = [g for g in remaining if g.baseline is not None and g.baseline < top]
        if before and not (value := native_cell_text(before) or positioned_lines(before)):
            return ""
        if before:
            output.append(value)
            remove = {id(g) for g in before}
            remaining = [g for g in remaining if id(g) not in remove]
        output.append(equation)
    if remaining:
        if not (value := native_cell_text(remaining) or positioned_lines(remaining)):
            return ""
        output.append(value)
    return "\n".join(output)


def simple_radical(chars):
    """Read a single operand only when the root and its rule bound it."""
    symbols = [g.symbol or g.text for g in chars]
    if len(chars) != 3 or symbols[:2] != ["√", "―"] or not re.fullmatch("[A-Za-z0-9]", symbols[2]):
        return ""
    root, rule, operand = chars
    left, top, right, bottom = rule.box
    tolerance = .2 * (root.box[3] - root.box[1])
    if (abs(root.box[2] - left) > tolerance or abs(root.box[1] - top) > tolerance
            or operand.box[0] < left or abs(operand.box[2] - right) > tolerance
            or operand.box[1] < bottom or operand.box[3] > root.box[3] + tolerance):
        return ""
    return r"\sqrt{" + symbols[2] + "}"


SUPERSCRIPT = str.maketrans("0123456789−", "⁰¹²³⁴⁵⁶⁷⁸⁹⁻")


def raised_reference(value):
    return re.fullmatch(r"(?:\([0-9]+\))+", value) is not None


def native_cell_text(chars):
    """Preserve mapped cell text, small integer exponents and verified radicals."""
    if not chars or any(g.baseline is None or not g.size or damaged(g.symbol or g.text) for g in chars):
        return ""
    heights = sorted(g.box[3] - g.box[1] for g in chars)
    height = max(1., heights[len(heights)//2])
    lines = []
    for g in chars:
        if not lines or g.baseline - lines[-1][0].baseline > height:
            lines.append([])
        elif g.baseline < lines[-1][0].baseline - height * .75:
            return ""
        lines[-1].append(g)

    wrapped_note = ""
    if len(lines) == 2 and lines[0][-1].text == "(":
        opening = lines[0][-1]
        tail = lines[1]
        value = "(" + "".join(g.symbol or g.text for g in tail)
        first = lines[0][0]
        if (raised_reference(value) and opening.size <= .82 * first.size
                and .22 * height < first.baseline - opening.baseline < .85 * height
                and all(g.size == opening.size and abs(g.baseline-tail[0].baseline) < 1
                        and first.box[0]-height <= g.box[0] <= opening.box[2] for g in tail)
                and tail[0].baseline - first.baseline <= 2.5 * height):
            wrapped_note = " " + r"\(^{" + value + r"}\)"
            lines = [lines[0][:-1]]

    result = []
    for line in lines:
        size = max((g.size for g in line if g.symbol not in ("√", "―")), default=0)
        main = next((g for g in line if g.size >= .9 * size and g.symbol not in ("√", "―")), None)
        if main is None:
            return ""
        pieces, previous, i = [], None, 0
        while i < len(line):
            g = line[i]
            symbol = g.symbol or g.text
            if (symbol == "\u00ad" and i == 0
                    and i+1 < len(line) and line[i+1].text.isdigit() and g.box[2] > g.box[0]
                    and 0 <= line[i+1].box[0] - g.box[2] <= .3 * height):
                symbol = "−"
            gap = g.box[0] - previous.box[2] if previous else 0.
            if previous and gap < -.3 * height:
                return ""
            if symbol == "√":
                radical = simple_radical(line[i:i+3])
                if not radical or abs(g.baseline - main.baseline) > .22 * height:
                    return ""
                pieces.append(radical)
                previous = line[i+2]
                i += 3
                continue
            if g.size <= .82 * size and .22 * height < main.baseline - g.baseline < .85 * height:
                exponent = []
                shift = g.baseline
                if not previous or gap > .85 * height:
                    return ""
                reference_base = pieces[-1][-1].isalnum() or pieces[-1][-1] in ")}"
                while i < len(line):
                    small = line[i]
                    if small.size > .82 * size or abs(small.baseline - shift) > .23 * height:
                        break
                    exponent.append(small.symbol or small.text)
                    i += 1
                power = "".join(exponent)
                if reference_base and raised_reference(power):
                    pieces.append("^{" + power + "}")
                elif pieces[-1][-1].isalnum() and gap <= .4 * height and re.fullmatch(r"−?[0-9]+", power):
                    pieces.append(power.translate(SUPERSCRIPT))
                else:
                    return ""
                previous = line[i-1]
                continue
            if symbol == "―" or g.size < .84 * size or abs(g.baseline - main.baseline) > .22 * height:
                return ""
            number_gap = pieces and pieces[-1][-1].isdigit() and symbol[0].isdigit() and gap <= .6 * height
            if pieces and gap > .3 * height and not number_gap:
                pieces.append(" ")
            pieces.append(symbol)
            previous = g
            i += 1
        # A full stop between a powered unit and an inverse unit is a product.
        text = re.sub(r"(?<=[²³])\s*[.\u2024]\s*(?=[A-Za-z]+⁻[⁰¹²³⁴⁵⁶⁷⁸⁹])", "·", "".join(pieces))
        result.append(r"\(" + text + r"\)" if r"\sqrt" in text or "^{" in text else text)
    return "\n".join(result) + wrapped_note


def positioned_cell_text(chars):
    """Read mixed faces and physically attached letter indexes within one cell."""
    if value := native_cell_text(chars) or fraction_note(chars):
        return value
    if value := linear_math(chars):
        if "_{" in value or "^{" in value:
            return r"\(" + value + r"\)"
    return positioned_lines(chars)


def positioned_lines(chars):
    if not chars or any(g.baseline is None or damaged(g.symbol or g.text) or g.symbol in ("―", "√", "∑")
                        for g in chars):
        return ""
    lines = []
    for glyph in sorted(chars, key=lambda g: (g.baseline, g.box[0])):
        if not lines or glyph.baseline-lines[-1][0].baseline > 1:
            lines.append([])
        lines[-1].append(glyph)
    for line in lines:
        line.sort(key=lambda g: g.box[0])
    attached = {}
    for i, line in enumerate(lines):
        value = "".join(g.symbol or g.text for g in line)
        if not re.fullmatch(r"[A-Za-z]+", value):
            continue
        for previous in filter(None, reversed(lines[:i])):
            height = max(g.box[3]-g.box[1] for g in previous)
            shift = line[0].baseline - previous[0].baseline
            if shift > .65*height:
                continue
            if shift < .18*height:
                break
            # A lower index tracks the right edge of its base. Reject an
            # ambiguous match rather than attaching it to a neighboring label.
            groups = []
            for glyph in line:
                if not groups or glyph.box[0]-groups[-1][-1].box[2] > .5*height:
                    groups.append([])
                groups[-1].append(glyph)
            resolved = []
            for group in groups:
                start = group[0]
                bases = [g for g in previous if (g.symbol or g.text).isascii()
                         and (g.symbol or g.text).isalpha()
                         and -.42*height <= start.box[0]-g.box[2] <= .24*height
                         and max(c.size for c in group) <= .82*g.size]
                if len(group) > 5 or len(bases) != 1 or id(bases[0]) in attached:
                    break
                resolved.append((id(bases[0]), "".join(c.symbol or c.text for c in group)))
            if resolved and len(resolved) == len(groups):
                attached.update(resolved)
                line.clear()
                break
            if any(base.box[0] <= g.box[0] <= base.box[2] for base in previous for g in line):
                return ""
    parts = []
    for line in filter(None, lines):
        pieces = []
        height = max(g.box[3]-g.box[1] for g in line)
        for index, glyph in enumerate(line):
            symbol = glyph.symbol or glyph.text
            if index:
                previous = line[index-1]
                gap = glyph.box[0] - previous.box[2]
                if gap < -.32*height:
                    return ""
                if gap > .34*height:
                    pieces.append(" ")
            index_label = attached.get(id(glyph))
            pieces.append(r"\(" + symbol + "_{" + index_label + r"}\)" if index_label else symbol)
        parts.append("".join(pieces))
    return "\n".join(parts)


def linear_math(chars):
    """Accept a single baseline with unambiguous, smaller raised/lowered glyphs.

    Overprinted numerators, radicals and multi-line expressions require vision.
    """
    if not chars or any(g.baseline is None or not g.size for g in chars):
        return ""
    base = max(chars, key=lambda g: g.size)
    height = max(1, max(g.box[3]-g.box[1] for g in chars
                        if g.size >= .9*base.size and abs(g.baseline-base.baseline) <= 1))
    previous = None
    index = []
    index_y = None
    pieces = []

    def attach_index():
        value = "".join(index)
        if not re.fullmatch(r"[A-Za-z0-9αβγσ−-]+|\d+[./]\d+|(?:\(\d+\))+", value):
            return False
        pieces.append(("^" if index_y < base.baseline else "_") + "{" + value + "}")
        index.clear()
        return True

    for g in chars:
        symbol = g.symbol or g.text
        if not re.fullmatch(r"[A-Za-z0-9ασβγ≤≥<>=+,−.()/%°․\[\]{}*-]", symbol):
            return ""
        if previous and (g.box[0] <= previous.box[0] or g.box[2] <= previous.box[2] - .12*height
                         or g.box[0] < previous.box[2] - (.40 if index else .34)*height):
            return ""
        dy = g.baseline - base.baseline
        if g.size >= .9 * base.size and abs(dy) <= .18 * height:
            if index and not attach_index():
                return ""
            pieces.append({"․": r"\cdot ", "%": r"\%", "{": r"\{", "}": r"\}"}.get(symbol, symbol))
        elif (previous and g.size <= .82 * base.size
              and .18 * height < abs(dy) <= .85*height and (symbol.isalnum() or symbol in "−-./()")
              and g.box[0] - previous.box[2] <= .46 * height):
            if index:
                if abs(g.baseline-index_y) > .12*height:
                    return ""
            else:
                preceding = previous.symbol or previous.text
                opening = {")": "(", "]": "["}.get(preceding)
                if not preceding.isalnum() and not (dy < 0 and opening in pieces):
                    return ""
                index_y = g.baseline
            index.append(symbol)
        else:
            return ""
        previous = g
    if index and not attach_index():
        return ""
    return "".join(pieces)


def native_expression(chars, *, allow_linear=True):
    # Require one explicit fraction bar, material fully above/below it,
    # both tall delimiters and geometrically verified scripts.
    radical = next((i for i,g in enumerate(chars) if g.symbol == "√"), None)
    if radical is not None:
        # PDF content order can put a fraction numerator after its denominator.
        # Consume the roof beside the root, leaving a separate fraction bar.
        root = simple_radical(chars[radical:radical+3])
        if root:
            original = chars[radical:radical+3]
            radical_glyph = Glyph(root, bounds(original), original[-1].baseline, original[-1].size, root)
            chars = chars[:radical] + [radical_glyph] + chars[radical+3:]
    bars = [g for g in chars if g.symbol == "―"]
    if not bars:
        return linear_math(chars) if allow_linear else ""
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
    if not above or not below:
        return ""
    # A single ruled fraction followed by a baseline factor, as printed in
    # dimension cells. Keep the ordinary grouped-fraction rule below for
    # delimiters and powers.
    if not before and not any(g.symbol == "√" for g in chars):
        num, den = linear_math(above), linear_math(below)
        suffix = linear_math(after)
        if (re.fullmatch(r"\d+", num) and re.fullmatch(r"\d+", den)
                and (not after or (re.fullmatch(r"[A-Za-z]", suffix)
                                   and after[0].box[0]-right < .7*(right-left)
                                   and top <= after[0].baseline <= bounds(below)[3]))):
            return r"\frac{" + num + "}{" + den + "}" + suffix
        return ""
    if not before or not after:
        return ""
    opening, closing = before[-1], after[0]
    if (opening.symbol or opening.text, closing.symbol or closing.text) != ("(", ")"):
        return ""
    for delim in (opening, closing):
        if delim.box[1] > bounds(above)[1] + .5 or delim.box[3] < bounds(below)[3] - 1:
            return ""
    prefix = linear_math(before[:-1])
    num = above[0].symbol if len(above) == 1 and above[0].text.startswith(r"\sqrt{") else linear_math(above)
    den = linear_math(below)
    if not num or not den or (before[:-1] and not prefix):
        return ""
    power = after[1:]
    exponent = linear_math(power)
    if power and (not re.fullmatch(r"[A-Za-z]|\d+(\.\d+)?", exponent)
                  or any(g.box[3] >= top or g.size >= bar.size for g in power)):
        return ""
    return prefix + r"\left(\frac{" + num + "}{" + den + r"}\right)" + ("^{" + exponent + "}" if power else "")


def native_dimension_lines(chars):
    """Read vertically stacked, independent dimension statements in a cell."""
    lines = []
    for glyph in chars:
        if glyph.baseline is None or not glyph.size:
            return ""
        if not lines or glyph.baseline - lines[-1][0].baseline > 6:
            lines.append([])
        elif abs(glyph.baseline - lines[-1][0].baseline) > 1:
            return ""
        lines[-1].append(glyph)
    if len(lines) < 2:
        return ""
    first_x = lines[0][0].box[0]
    values = []
    for line in lines:
        if (abs(line[0].box[0] - first_x) > 2 or min(g.size for g in line) < .85 * max(g.size for g in line)
                or any(a.box[2] > b.box[0] + 1 for a,b in zip(line, line[1:]))
                or any((a.symbol or a.text).isdigit() and (b.symbol or b.text).isdigit() and b.box[0]-a.box[2] > 2
                       for a,b in zip(line, line[1:]))):
            return ""
        value = "".join(g.symbol or g.text for g in line)
        # Require one explicit relation and an unambiguous single-line value
        # or unit per row. Raised marks, stacked operators and radicals fall back.
        match = re.fullmatch(r"([A-Za-z])([=<>≤≥≅])(?:([A-Za-z])|(\d+(?:\.\d+)?)(mm|cm|m)?)", value)
        if not match:
            return ""
        term, relation, variable, number, unit = match.groups()
        relation = {"≤": r"\leq", "≥": r"\geq", "≅": r"\cong"}.get(relation, relation)
        values.append(f"{term} & {relation} & {variable or number}" + (r"\,\mathrm{" + unit + "}" if unit else ""))
    return r"\begin{array}{lll}" + r" \\ ".join(values) + r"\end{array}"


def inline_structures(glyphs):
    """Replace only the glyphs owned by a verified inline root or fraction."""
    if not any(g.symbol in ("√", "―") for g in glyphs):
        return glyphs
    visible = [i for i,g in enumerate(glyphs) if g.text.strip()]
    replacements, consumed = {}, set()

    def replace(indexes, latex):
        if any(i in consumed for i in indexes):
            return
        box = bounds([glyphs[i] for i in indexes])
        replacements[min(indexes)] = Glyph(r"\(" + latex + r"\)", box)
        consumed.update(indexes)
        # PDFium inserts synthetic spaces between stacked glyphs.
        consumed.update(i for i in range(min(indexes), max(indexes))
                        if glyphs[i].text == " " and glyphs[i].inside(box))

    for j,(a,b,c) in enumerate(zip(visible, visible[1:], visible[2:])):
        if glyphs[a].symbol != "√":
            continue
        chars = [glyphs[i] for i in (a,b,c)]
        if not (latex := simple_radical(chars)):
            continue
        _, rule, operand = chars
        if j+3 < len(visible):
            next_glyph = glyphs[visible[j+3]]
            x = (next_glyph.box[0]+next_glyph.box[2])/2
            if rule.box[0] < x < rule.box[2] and next_glyph.inside(
                    (rule.box[0], rule.box[1], rule.box[2], operand.box[3]+1)):
                continue
        replace((a,b,c), latex)

    for i in visible:
        bar = glyphs[i]
        if bar.symbol != "―" or i in consumed or bar.baseline is None:
            continue
        left, top, right, bottom = bar.box
        width = right-left
        if not 0 < bottom-top < width/5:
            continue
        operands = [k for k in visible if k != i and k not in consumed
                    and glyphs[k].baseline is not None
                    and abs(glyphs[k].baseline-bar.baseline) <= min(1.8*width, 12)
                    and left < (glyphs[k].box[0]+glyphs[k].box[2])/2 < right
                    and glyphs[k].box[1] < bottom+width and glyphs[k].box[3] > top-width]
        above = [k for k in operands if glyphs[k].box[3] < top]
        below = [k for k in operands if glyphs[k].box[1] > bottom]
        if not above or not below or len(above)+len(below) != len(operands):
            continue
        if any(glyphs[k].symbol == "√" and abs(glyphs[k].box[2]-left) < 2
               and abs(glyphs[k].box[1]-top) < 2 for k in visible if k not in consumed):
            continue
        terms = [linear_math(sorted((glyphs[k] for k in band), key=lambda g:g.box[0]))
                 for band in (above, below)]
        if (width <= 3*max(glyphs[k].box[3]-glyphs[k].box[1] for k in above+below)
                and all(re.fullmatch(r"\d+", term) for term in terms)):
            replace([i,*above,*below], r"\frac{" + terms[0] + "}{" + terms[1] + "}")
    return [replacements[i] if i in replacements else glyph for i,glyph in enumerate(glyphs)
            if i not in consumed or i in replacements]


def join_math_glyphs(glyphs):
    """Keep adjacent unmapped symbols and their subscripts in one OCR crop."""
    result = []
    run = []
    spaces = []

    def finish():
        if any(styled_math_letter(g.text) for g in run):
            if term := positioned_term(run):
                result.append(Glyph(r"\(" + term + r"\)", bounds(run)))
                run.clear()
                return
        if run and result and re.fullmatch("[A-Za-z]", result[-1].text):
            base = result[-1]
            value = linear_math([base,*run])
            if value.startswith((base.text+"^{", base.text+"_{")):
                result[-1] = Glyph(r"\(" + value + r"\)", bounds([base,*run]))
                run.clear()
        if len(run) == 1:
            result.extend(run)
        elif run:
            value = linear_math(run)
            if value:
                # Keep plain chemical symbols searchable and make actual indices explicit.
                if "_{" in value or "^{" in value or "\\" in value:
                    value = r"\(" + value + r"\)"
                result.append(Glyph(value, bounds(run)))
            else:
                result.append(Glyph("".join(g.text for g in run), bounds(run)))
        run.clear()

    for glyph in inline_structures(glyphs):
        if run and not glyph.text.strip():
            spaces.append(glyph)
            continue
        math_letter = styled_math_letter(glyph.text)
        if run and (damaged(glyph.text) or math_letter):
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
        if damaged(glyph.text) or math_letter:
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
        self.crops = OrderedDict()
        self.times = {"model_load": 0., "glyph_ocr": 0., "formula": 0., "formula_regions": 0,
                      "formula_batches": 0, "formula_chars": 0, "formula_output_tokens": 0,
                      "chunking": 0., "glyph_calls": 0, "crop_cache_hits": 0, "glyph_formula_calls": 0}

    def cached_crop(self, key):
        if key in self.crops:
            self.crops.move_to_end(key)
            self.times["crop_cache_hits"] += 1
            return self.crops[key]
        return None

    def remember_crop(self, key, value):
        # Exact pixels, model/renderer fixed for the lifetime of the reader.
        # Empty recognitions are retried on a later page or a new run.
        if value:
            self.crops[key] = value
            if len(self.crops) > 1024:
                self.crops.popitem(last=False)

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
            self.times["glyph_calls"] += 1
            result = reader.recognize(np.asarray(ImageOps.expand(image.convert("L"), border=8, fill=255)))
            self.times["glyph_ocr"] += perf_counter() - start
            if len(result) == 1 and result[0][2] >= .95 and len(result[0][1].strip()) == 1:
                return result[0][1].strip()
            return ""
        return self.read_batch([image])[0]

    def read_batch(self, images):
        from PIL import ImageOps
        from docling.models.inference_engines.vlm import VlmEngineInput
        from docling_device import CudaExtractionError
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
                    raise CudaExtractionError("CUDA_OUT_OF_MEMORY")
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

    blocks, pending, emitted = [], [], set()
    for glyph in stream:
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


def restore_inline_order(glyphs, structured_boxes):
    """Put late-painted symbol runs back into uniquely anchored prose gaps."""
    lines = [[]]
    for index, glyph in enumerate(glyphs):
        if glyph.text in ('\r', '\n'):
            if lines[-1]:
                lines.append([])
        elif glyph.text.strip() and glyph.baseline is not None:
            lines[-1].append(index)
    prose_lines = []
    prose_floor = 0.
    insertions = defaultdict(list)
    ambiguous = set()
    for line in filter(None, lines):
        chars = [glyphs[index] for index in line]
        value = ''.join(glyph.symbol or glyph.text for glyph in chars)
        baseline = Counter(round(g.baseline, 1) for g in chars).most_common(1)[0][0]
        if len(value) >= 16 and re.search(r'[A-Za-z가-힣]{4}', value):
            prose_lines.append((line, baseline, max(g.size for g in chars)))
            prose_floor = max(prose_floor, baseline)
            continue
        if (not re.fullmatch(r'[^\W\d_]{1,6}', value) or not prose_lines
                or prose_floor - baseline < 24
                or any(g.inside(box) for box in structured_boxes for g in chars)):
            continue
        left, _, right, _ = bounds(chars)
        placements = []
        near_prose = False
        for host, host_baseline, size in prose_lines:
            if not size or abs(baseline - host_baseline) > .48*size:
                continue
            if (glyphs[host[0]].box[0] - 1.4*size <= left <= glyphs[host[-1]].box[2]
                    and right <= glyphs[host[-1]].box[2] + .12*size):
                near_prose = True
            # Treat the gap as bounded by consecutive glyphs in the original
            # line, so adjacent columns cannot get joined by sorting the page.
            for i, index in enumerate(host):
                next_glyph = glyphs[index]
                right_edge = next_glyph.box[0]
                prior = glyphs[host[i-1]] if i else None
                left_edge = prior.box[2] if prior else right_edge - 1.4*size
                if (left >= left_edge - .12*size and right <= right_edge + .12*size
                        and right_edge-right <= 1.4*size
                        and (not prior or prior.text == '•' or left-left_edge <= 1.4*size)
                        and not any(next_glyph.inside(box) for box in structured_boxes)):
                    placements.append(index)
        if len(placements) == 1:
            insertions[placements[0]].extend(line)
        elif placements or near_prose:
            ambiguous.update(line)

    relocated, replacements = set(), {}
    for anchor, indices in insertions.items():
        chars = [glyphs[index] for index in indices]
        if term := positioned_term(chars):
            previous = glyphs[anchor-1].text if anchor else ''
            prefix = ' ' if previous and not previous[-1].isspace() else ''
            suffix = '' if glyphs[anchor].text in ',.;:)]' else ' '
            replacements[anchor] = Glyph(prefix + r'\(' + term + r'\)' + suffix, bounds(chars))
            relocated.update(indices)
        else:
            ambiguous.update(indices)
    result = []
    removed = relocated | ambiguous
    for index, glyph in enumerate(glyphs):
        if index in replacements:
            result.append(replacements[index])
        if index not in removed:
            result.append(glyph)
    return result, bool(ambiguous)


def labelled_prose_rows(item, glyphs, box, rect):
    """Read unruled label–description lists with every source glyph accounted for."""
    if not 2 <= item.data.num_cols <= 3 or item.data.num_rows < 3:
        return []
    grid = defaultdict(list)
    for cell in item.data.table_cells:
        grid[cell.start_row_offset_idx].append(cell)
    rows, seen = [], set()
    for index in range(item.data.num_rows):
        row = sorted(grid[index], key=lambda cell: cell.start_col_offset_idx)
        if (len(row) != 2 or row[0].col_span != 1
                or row[0].end_col_offset_idx != row[1].start_col_offset_idx
                or any(cell.column_header or cell.row_span != 1 or not cell.bbox for cell in row)):
            return []
        cells = []
        for cell in row:
            area = rect(cell.bbox)
            chars = [g for g in glyphs if (g.text.strip() or g.text == ' ') and g.inside(area)]
            visible = {id(g) for g in chars if g.text.strip()}
            if not visible or seen & visible:
                return []
            if not (value := positioned_lines(chars)):
                return []
            seen.update(visible)
            cells.append(' '.join(value.split()))
        label, description = cells
        if len(re.findall(r'[A-Za-z가-힣]{2,}', description)) < 3:
            return []
        rows.append((re.sub(r'\s+', '', label), description, row[0].start_col_offset_idx))
    if seen != {id(g) for g in glyphs if g.text.strip() and g.inside(box)}:
        return []
    labels = [label for label, _, _ in rows]
    if all(re.fullmatch(r'\.?\d{1,3}', label) for label in labels):
        previous = {}
        for label, _, column in rows:
            number = int(label.lstrip('.'))
            if column in previous and number != previous[column] + 1:
                return []
            previous = {key: value for key, value in previous.items() if key <= column}
            previous[column] = number
    elif item.data.num_cols != 2 or len(set(labels)) != len(labels) or not all(re.fullmatch(
        r'[A-Z][A-Z0-9.-]*/[A-Za-z]+\.\d+(?:/[A-Za-z]+\.\d+)*', label
    ) for label in labels):
        return []
    return ['  '*column + label + ' ' + description for label, description, column in rows]


def native_numbered_prose(item, glyphs, rect):
    """Confirm nested prose when the model's inferred description boxes cut the lines."""
    if not 2 <= item.data.num_cols <= 3 or item.data.num_rows < 3:
        return False
    rows = defaultdict(list)
    for cell in item.data.table_cells:
        if cell.column_header or cell.row_span != 1 or not cell.bbox:
            return False
        rows[cell.start_row_offset_idx].append(cell)
    previous, last_y = {}, -1
    for index in range(item.data.num_rows):
        cells = sorted(rows[index], key=lambda cell: cell.start_col_offset_idx)
        if len(cells) != 2:
            return False
        marker, description = cells
        value = re.fullmatch(r"\.(\d{1,3})", marker.text.strip())
        if not value or len(re.findall(r"[A-Za-z가-힣]{2,}", description.text)) < 3:
            return False
        area = rect(marker.bbox)
        chars = [g for g in glyphs if g.inside(area)]
        if not chars or any(g.baseline is None for g in chars):
            return False
        text = "".join(g.symbol or g.text for g in sorted(chars, key=lambda g: g.box[0]))
        baseline = chars[0].baseline
        if text != value[0] or baseline <= last_y + 3 or any(abs(g.baseline-baseline) > 1 for g in chars):
            return False
        right = rect(description.bbox)
        if sum((g.symbol or g.text).isalpha() for g in glyphs
               if g.baseline is not None and abs(g.baseline-baseline) < 1 and right[0] <= g.box[0] < right[2]) < 6:
            return False
        column, number = marker.start_col_offset_idx, int(value[1])
        if column in previous and number != previous[column] + 1:
            return False
        previous = {key: n for key, n in previous.items() if key <= column}
        previous[column], last_y = number, baseline
    return True


def blank_form_headers(item, glyphs, ruled, rect):
    """Verify an empty form against the visible source grid and keep its field names."""
    cells = item.data.table_cells
    if item.data.num_cols < 2 or not cells or any(not cell.column_header or not cell.bbox for cell in cells):
        return None
    header_boxes = [rect(cell.bbox) for cell in cells]
    head = tuple((min if i < 2 else max)(box[i] for box in header_boxes) for i in range(4))
    candidates = [table for table in ruled() if len(table.columns) == item.data.num_cols and len(table.rows) >= 3
                  and table.bbox[0] <= head[0] < head[2] <= table.bbox[2]
                  and table.rows[0].bbox[1] <= head[1] < head[3] <= table.rows[0].bbox[3]]
    if len(candidates) != 1:
        return None
    grid = candidates[0].bbox
    if any(g.text.strip() and g.inside(grid) and not any(g.inside(box) for box in header_boxes) for g in glyphs):
        return None
    labels = []
    for cell, box in zip(cells, header_boxes, strict=True):
        chars = [g for g in glyphs if g.text.strip() and g.inside(box)]
        if not (value := positioned_lines(chars)):
            return None
        labels.append((cell.start_col_offset_idx, ' '.join(value.split()).replace('|', r'\|')))
    if sorted(column for column, _ in labels) != list(range(item.data.num_cols)):
        return None
    return grid, '| ' + ' | '.join(label for _, label in sorted(labels)) + ' |\n| ' + ' | '.join(['---'] * len(labels)) + ' |'


def has_table_caption(source):
    previous = ""
    for line in source.splitlines():
        match = re.match(r'^\s*(?:표|table)\s*\d+(?:[.-]\d+)*(.*)$', line, re.I)
        reference = re.search(r'\b(?:in|see|under|from|to|of|per)\s*$', previous, re.I)
        if match and not reference:
            tail = match[1]
            list_reference = re.match(r"\s+(?:(?:and|or)\s+table\s+\d|of\s+(?:the|this|appendix)\b)", tail, re.I)
            if not list_reference and not re.fullmatch(r'\s*[)\];,.]+\s*(?:and|or)?\s*', tail, re.I):
                return True
        if line.strip():
            previous = line
    return False


def native_ruled_page(page, number, fonts, ruled):
    """Bypass the layout model only for a verified, page-dominant ruled grid."""
    from pypdfium2.raw import FPDF_PAGEOBJ_IMAGE, FPDF_PAGEOBJ_PATH, FPDF_PAGEOBJ_TEXT
    from docling_tables import nearby_caption, ruled_header_chunks

    if page.get_rotation():
        return None
    objects = list(page.get_objects(max_depth=1))
    if sum(o.type == FPDF_PAGEOBJ_PATH for o in objects) < 18:
        return None
    tables = ruled()
    if len(tables) != 1:
        return None
    table = tables[0]
    left, top, right, bottom = table.bbox
    width, height = page.get_size()
    if right-left < .65*width or bottom-top < .55*height or len(table.columns) < 7:
        return None
    for obj in objects:
        if obj.type in (FPDF_PAGEOBJ_TEXT, FPDF_PAGEOBJ_PATH):
            continue
        if obj.type != FPDF_PAGEOBJ_IMAGE:
            return None
        l, b, r, t = obj.get_bounds()
        if r-l > .05*width or t-b > .03*height or (b < height-top and t > height-bottom):
            return None
    glyphs = positioned_glyphs(page, fonts())
    inside, outside = [], []
    for glyph in glyphs:
        if not glyph.text.strip():
            continue
        if glyph.inside(table.bbox):
            inside.append(glyph)
        else:
            outside.append(glyph)
    if any(top < (g.box[1]+g.box[3])/2 < bottom or damaged(g.symbol or g.text)
           or g.symbol == "―" for g in outside):
        return None
    caption = nearby_caption(table.bbox, glyphs, native_cell_text)
    if not caption:
        return None
    parts = ruled_header_chunks(table, caption, inside, positioned_cell_text)
    if not parts:
        return None

    def prose(value):
        return preprocess_sections([{"page": number, "heading": f"페이지 {number}", "text": value}]) if value.strip() else []

    table_blocks = [{"page": number, "heading": caption[:200], "text": value} for value in parts]
    return merge_regions(glyphs, [(table.bbox, table_blocks)], lambda g: g.symbol or g.text, prose)


class UnverifiedRuledTables(ValueError):
    """The layout result did not corroborate the physical tables."""


def prepare_numbered_grids(page, fonts, tables):
    """Require each detected physical grid to have its own caption and complete cells."""
    from docling_tables import nearby_caption, ruled_header_chunks

    if page.get_rotation() or not tables:
        return None
    glyphs = positioned_glyphs(page, fonts)
    grids = {}
    for table in tables:
        box = table.bbox
        caption = nearby_caption(box, glyphs, native_cell_text)
        inside = [g for g in glyphs if g.text.strip() and g.inside(box)]
        try:
            parts = ruled_header_chunks(table, caption, inside, positioned_cell_text, allow_flat=True)
        except ValueError:
            return None
        if not parts or box in grids:
            return None
        grids[box] = caption, parts
    return glyphs, grids


def native_chunks(page, number, source, doc, reader, fonts=None, ruled=None, *, event=None, verified_grids=None,
                  verified_regions=None):
    from docling_tables import (blank_measurement_rows, nearby_caption, numeric_grid_chunks, panel_chunks,
                                recover_headers, ruled_clause_rows, ruled_glossary, ruled_header_chunks, table_note_start)
    from pypdfium2.raw import FPDF_PAGEOBJ_IMAGE, FPDF_PAGEOBJ_PATH

    heading = f"페이지 {number}"
    review, errors = set(), set()
    def prose(text):
        start = perf_counter()
        result = preprocess_sections([{"page": number, "heading": heading, "text": text}]) if text.strip() else []
        reader.times["chunking"] += perf_counter() - start
        return result

    page_items = [item for item, _ in doc.iterate_items() if any(p.page_no == number for p in item.prov)]
    items = [item for item in page_items if item.label.value in ("table", "formula")]
    has_table = any(item.label.value == "table" for item in items)
    if verified_grids is not None and not has_table:
        raise UnverifiedRuledTables()
    if not has_table and has_table_caption(source) and not (
        any(item.label.value == "document_index" for item in page_items) and len(re.findall(r"\.{4,}\s*\d+", source)) >= 3
    ):
        review.add("CHECK_UNRECOVERED_TABLE_STRUCTURE")
    if not items and not damaged(source) and not review:
        return prose(source), review | {"CHECK_NATIVE_READING_ORDER"}, errors

    height = page.get_height()
    glyphs = positioned_glyphs(page, fonts) if verified_grids is None else verified_grids[0]
    fraction_rules = []
    if any(item.label.value == "formula" for item in items):
        for obj in page.get_objects(max_depth=2):
            if obj.type == FPDF_PAGEOBJ_PATH:
                left, bottom, right, top = obj.get_bounds()
                if 5 <= right-left <= 160 and 0 <= top-bottom <= min(1.6, (right-left)/8):
                    fraction_rules.append((left, height-top, right, height-bottom))
    original_formulas = {}
    confirmed_regions = []

    images, cache = {}, {}
    pending = {}

    def resolved_cell(chars):
        if value := native_dimension_lines(chars):
            return r"\(" + value + r"\)"
        if value := positioned_cell_text(chars):
            return value
        if value := native_expression(chars, allow_linear=False):
            return r"\(" + value + r"\)"
        return ""

    def recognize(chars, single=False, *, collect=False, allow_linear=True):
        if value := native_expression(chars, allow_linear=allow_linear):
            return value
        # Reuse repeated crops only if dimensions, mode and pixels all match.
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
            saved = reader.cached_crop(key)
            if saved is not None:
                cache[key] = saved
                return saved
            if collect:
                pending[key] = chip
                if len(pending) >= reader.batch_size:
                    flush()
                return ""
            if event:
                event("glyph_ocr" if single else "formula", crops=1, bounds=list(box))
            cache[key] = reader.read(chip, single)
            reader.remember_crop(key, cache[key])
        return cache[key]

    def flush():
        if pending:
            if event:
                event("formula", crops=len(pending))
            for key, value in zip(pending, reader.read_batch(list(pending.values())), strict=True):
                cache[key] = value
                reader.remember_crop(key, value)
            pending.clear()

    def repair(g, scope="prose"):
        if g.symbol:
            if g.symbol in ("√", "―", "∑"):
                flag_glyph(g, scope, "UNRESOLVED_FORMULA_REGION")
            return g.symbol
        review.add("CHECK_OCR_AGAINST_PAGE")
        if len(g.text) == 1:
            value = recognize([g], True)
            if re.fullmatch("[A-Za-z]", value):
                return value
        flag_glyph(g, scope, "UNMAPPED_GLYPH")
        return g.text

    def flag_glyph(glyph, scope, code):
        errors.add(code)
        if event:
            codes = sorted({f"U+{ord(c):04X}" for c in glyph.text if damaged(c)})
            event("glyph_unresolved", scope=scope, code=code, bounds=[round(x, 2) for x in glyph.box],
                  private_codes=codes)

    def flag_region(item, box, code, **details):
        errors.add(code)
        if event:
            event("structure_unresolved", scope=item.self_ref, code=code,
                  bounds=[round(x, 2) for x in box], **details)

    def has_korean(chars):
        return any(re.search("[가-힣]", g.text) for g in chars)

    def rect(bbox):
        box = bbox.to_top_left_origin(page_height=height)
        return box.l, box.t, box.r, box.b

    def numbered_grid(table):
        box = table.bbox
        caption = nearby_caption(box, glyphs, native_cell_text)
        if not caption:
            return None
        figures = []
        for image in page.get_objects(filter=[FPDF_PAGEOBJ_IMAGE], max_depth=2):
            x0, y0, x1, y1 = image.get_bounds()
            figure = (x0, height-y1, x1, height-y0)
            if figure[0] < box[2] and figure[2] > box[0] and figure[1] < box[3] and figure[3] > box[1]:
                figures.append(figure)
        missing = []

        def render(chars):
            value = positioned_cell_text(chars)
            if value and "=" in value and re.search(r"[∏∑√∫⁰¹²³⁴⁵⁶⁷⁸⁹]|\^(?!\{\(\d+\)\})", value):
                if native := native_dimension_lines(chars):
                    return r"\(" + native + r"\)"
                if not re.search(r"\b(?:Note|비고)\b", value, re.I):
                    return ""
            return value

        chars = [g for g in glyphs if g.text.strip() and g.inside(box)]
        parts = ruled_header_chunks(table, caption, chars, render, allow_flat=True, missing=missing, figures=figures)
        if parts:
            return (box, [{"page": number, "heading": caption[:200], "text": part} for part in parts]), missing
        return None

    def formula_text(item, chars):
        value = original_formulas.get(item.self_ref) or ("" if has_korean(chars) else recognize(chars, allow_linear=False))
        if not complete_formula(value):
            if event:
                event("formula_unresolved", scope=item.self_ref, code="INCOMPLETE_FORMULA",
                      bounds=[round(x, 2) for x in rect(item.prov[0].bbox)])
            errors.add("INCOMPLETE_FORMULA")
            return ""
        if item.self_ref not in original_formulas and not matches_encoded_symbols(value, chars):
            flag_region(item, rect(item.prov[0].bbox), "FORMULA_SOURCE_MISMATCH")
            return ""
        units = re.findall(r"(?<![A-Za-z])(?:mm|MPa|kPa|kN)(?![A-Za-z])", "".join(g.text for g in chars))
        if any(unit not in re.sub(r"\s+", "", value) for unit in units):
            errors.add("FORMULA_UNIT_LOSS")
            return ""
        return r"\[" + value + r"\]"

    def note_text(chars, area, item):
        # A footer can contain display equations independently identified by
        # Docling. Their source glyphs belong to the footer, exactly once.
        replacements, owned = [], set()
        for other in items:
            if other.label.value != "formula" or len(other.prov) != 1:
                continue
            l, t, r, b = box = rect(other.prov[0].bbox)
            if area[0] <= l < r <= area[2] and area[1] <= t < b <= area[3]:
                anchored = [g for g in chars if g.text.strip() and g.inside(box)]
                if anchored and (value := formula_text(other, anchored)):
                    replacements.append((box, ["\n" + value + "\n"]))
                    owned.add(other.self_ref)
        if replacements:
            try:
                values = merge_regions(chars, replacements, lambda g: repair(g, f"{item.self_ref}:note"),
                                       lambda value: [value] if value else [])
                return "".join(values).strip(), owned
            except ValueError as exc:
                errors.add(str(exc))
        value = positioned_cell_text([g for g in chars if g.text.strip()]) or "".join(
            repair(g, f"{item.self_ref}:note") if damaged(g.text) else g.text for g in join_math_glyphs(chars))
        return value.strip(), set()

    def note_end(item, footer):
        """Leave tables printed inside a note available as independent regions."""
        left, top, right, bottom = footer
        nested_tops = []
        for other in items:
            if other is item or other.label.value != "table" or len(other.prov) != 1:
                continue
            l, t, r, b = rect(other.prov[0].bbox)
            if left <= l < r <= right and top < t < b <= bottom:
                nested_tops.append(t)
        return min(nested_tops, default=bottom)

    used_grids = set()

    def ruled_table(item, box):
        if not ruled:
            return None
        candidates = []
        for table in ruled():
            if max(abs(a-b) for a,b in zip(table.bbox[:3],box[:3])) > 6:
                continue
            if abs(box[3]-table.bbox[3]) <= 6:
                candidates.append(table)
                continue
            last = set(table.rows[-1].cells) - {None}
            if len(last) != 1:
                continue
            footer = next(iter(last))
            if ((footer[0], footer[2]) != (table.bbox[0], table.bbox[2])
                    or not footer[1]-6 <= box[3] <= footer[3]+6):
                continue
            text = "".join(g.symbol or g.text for g in glyphs if g.inside(footer)).strip()
            if table_note_start(text):
                candidates.append(table)
        if len(candidates) != 1:
            return None
        table = candidates[0]
        numbered = nearby_caption(table.bbox, glyphs, native_cell_text)
        label = numbered or item.caption_text(doc).strip() or heading
        if damaged(label):
            return None
        numeric = numeric_grid_chunks(table, label) if not numbered and verified_grids is None else None
        if not (numbered or numeric or item.data.num_cols >= 7):
            return None
        last = set(table.rows[-1].cells) - {None}
        footer = next(iter(last)) if len(last) == 1 else None
        if footer and (footer[0], footer[2]) != (table.bbox[0], table.bbox[2]):
            footer = None
        end = note_end(item, footer) if footer else table.bbox[3]
        area = (*table.bbox[:3], end)
        if verified_grids is None:
            inside = [g for g in glyphs if g.text.strip() and g.inside(area)]
            parts = numeric or ruled_header_chunks(table, label, inside, positioned_cell_text, allow_flat=bool(numbered))
        else:
            if not numbered or area != table.bbox or area in used_grids or area not in verified_grids[1]:
                return None
            label, parts = verified_grids[1][area]
            used_grids.add(area)
        if parts:
            return area, [{"page": number, "heading": label[:200], "text": part} for part in parts]
        return None

    # An independently verified ruled grid includes any equations in its note.
    # Exclude those child regions before scheduling image inference.
    ruled_regions = {}
    for item in items:
        if item.label.value == "table" and len(item.prov) == 1:
            region = ruled_table(item, rect(item.prov[0].bbox))
            if region:
                ruled_regions[item.self_ref] = region
    if verified_grids is not None and (used_grids != verified_grids[1].keys() or any(
        item.label.value == "table" and item.self_ref not in ruled_regions for item in items
    )):
        raise UnverifiedRuledTables()
    items = [item for item in items if item.label.value != "formula" or len(item.prov) != 1
             or not any(box[0] <= l and box[1] <= t and r <= box[2] and b <= box[3]
                        for box, _ in ruled_regions.values() for l, t, r, b in [rect(item.prov[0].bbox)])]

    # Schedule only complex regions; use the same crop key when consuming results.
    for item in items:
        area = rect(item.prov[0].bbox)
        selected = [g for g in glyphs if g.text.strip() and g.inside(area)]
        if item.label.value == "formula" and selected and not has_korean(selected):
            rules = [r for r in fraction_rules if area[0]-1 <= r[0] < r[2] <= area[2]+1
                     and area[1] <= r[1] <= r[3] <= area[3]]
            if value := (native_expression(selected, allow_linear=False) or positioned_equation(selected, rules)
                         or positioned_equation_group(selected)):
                original_formulas[item.self_ref] = value
            else:
                recognize(selected, collect=True, allow_linear=False)
        elif item.label.value == "table" and item.self_ref not in ruled_regions and not (ruled and item.data.num_cols >= 6):
            for cell in item.data.table_cells:
                if cell.bbox:
                    inside = [g for g in selected if g.inside(rect(cell.bbox))]
                    if (len(inside) > 1 and any(damaged(g.text) for g in inside)
                            and not has_korean(inside)
                            and not resolved_cell(inside)):
                        recognize(inside, collect=True)
    flush()

    regions, embedded_formulas = [], set()
    if not has_table and review and ruled:
        physical = [numbered_grid(table) for table in ruled()]
        if physical and all(physical):
            for region, missing in physical:
                regions.append(region)
                confirmed_regions.append(region)
                if missing:
                    errors.add("TABLE_UNVERIFIED_CELLS")
            review.discard("CHECK_UNRECOVERED_TABLE_STRUCTURE")
            review.add("CHECK_TABLE_CELLS_AND_UNITS")

    for item in sorted(items, key=lambda item: item.label.value == "formula"):
        if item.self_ref in embedded_formulas:
            continue
        if len({p.page_no for p in item.prov}) != 1:
            errors.add("AMBIGUOUS_PAGE")
            continue
        box = rect(item.prov[0].bbox)
        contained = [g for g in glyphs if g.text.strip() and g.inside(box)]
        if not contained:
            if (item.label.value == "table" and not item.data.table_cells
                    and any(picture.label.value == "picture" and any(
                        outer[0]-1 <= box[0] < box[2] <= outer[2]+1
                        and outer[1]-1 <= box[1] < box[3] <= outer[3]+1
                        for p in picture.prov if p.page_no == number for outer in [rect(p.bbox)]
                    ) for picture in page_items)):
                continue
            flag_region(item, box, "UNANCHORED_STRUCTURE")
            continue
        if item.label.value == "formula":
            review.add("CHECK_FORMULA_STRUCTURE")
            value = formula_text(item, contained)
            if not value:
                continue
            parts = [value]
            label = heading
        else:
            review.add("CHECK_TABLE_CELLS_AND_UNITS")
            if region := ruled_regions.get(item.self_ref):
                if any(r"\frac" in c["text"] for c in region[1]):
                    review.add("CHECK_FORMULA_STRUCTURE")
                regions.append(region)
                confirmed_regions.append(region)
                continue
            label = item.caption_text(doc).strip() or nearby_caption(box, glyphs, native_cell_text) or heading
            physical = [t for t in ruled() if max(abs(a-b) for a, b in zip(t.bbox, box)) <= 10] if ruled else []
            if len(physical) == 1:
                table = physical[0]
                chars = [g for g in glyphs if g.text.strip() and g.inside(table.bbox)]
                rows = ruled_glossary(table, label, chars, positioned_cell_text)
                if not rows and any(len({cell for cell in row.cells if cell}) == 1 for row in table.rows):
                    rows = blank_measurement_rows(table, chars, positioned_cell_text)
                if rows:
                    region = (table.bbox, prose(label + "\n" + "\n".join(rows)))
                    regions.append(region)
                    confirmed_regions.append(region)
                    continue
            if len(physical) == 1 and not any(c.column_header for c in item.data.table_cells):
                table = physical[0]
                chars = [g for g in glyphs if g.text.strip() and g.inside(table.bbox)]
                clauses, skipped = ruled_clause_rows(table, chars, positioned_cell_text)
                if clauses:
                    region = (table.bbox, prose("\n\n".join(clauses)))
                    regions.append(region)
                    confirmed_regions.append(region)
                    if skipped:
                        flag_region(item, table.bbox, "TABLE_UNVERIFIED_CELLS")
                    continue
            if len(physical) == 1 and (item.data.num_rows <= 1 or any(
                damaged(g.text) and not g.symbol for g in contained
            ) or any(
                cell.bbox and (chars := [g for g in contained if g.inside(rect(cell.bbox))])
                and any(damaged(g.text) for g in chars) and not positioned_cell_text(chars)
                for cell in item.data.table_cells
            )):
                if recovered := numbered_grid(physical[0]):
                    region, missing = recovered
                    regions.append(region)
                    confirmed_regions.append(region)
                    if missing:
                        flag_region(item, region[0], "TABLE_UNVERIFIED_CELLS")
                    continue
            if damaged(label):
                captions = []
                for ref in item.captions:
                    caption = ref.resolve(doc)
                    for provenance in caption.prov:
                        if provenance.page_no == number:
                            area = rect(provenance.bbox)
                            line = [g for g in glyphs if g.inside(area)]
                            captions.append("".join(repair(g, f"{item.self_ref}:caption") if damaged(g.text) else g.text
                                                    for g in join_math_glyphs(line)))
                label = " ".join(captions).strip() or label
            if ruled and item.data.num_cols >= 6:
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
                    native = resolved_cell(selected)
                    if native:
                        cell.text = native
                        continue
                    scope = f"{item.self_ref}:r{cell.start_row_offset_idx+1}c{cell.start_col_offset_idx+1}"
                    if has_korean(selected):
                        code = "CHECK_MIXED_TABLE_CELL"
                        errors.add(f"{code}:{scope}")
                        if event:
                            event("cell_unresolved", scope=scope, code=code,
                                  bounds=[round(x, 2) for x in rect(cell.bbox)])
                        continue
                    value = repair(selected[0], scope) if len(selected) == 1 else recognize(selected)
                    if value:
                        cell.text = value if len(selected) == 1 else r"\(" + value + r"\)"
                    else:
                        errors.add(f"INCOMPLETE_TABLE_FORMULA:{item.self_ref}:r{cell.start_row_offset_idx+1}c{cell.start_col_offset_idx+1}")
            notes = []
            # Docling may end the box at the data rows. Attach a ruled footer
            # only when its whole width and upper edge match the same table.
            matched = []
            if ruled:
                matched = [t for t in ruled() if max(abs(a-b) for a,b in zip(t.bbox[:3], box[:3])) <= 6]
                if len(matched) == 1:
                    recover_headers(matched[0], item.data.table_cells, contained, rect, native_cell_text)
                for t in matched:
                    last = set(t.rows[-1].cells) - {None}
                    if len(last) != 1:
                        continue
                    footer = next(iter(last))
                    if (abs(box[3]-footer[1]) > 6 or footer[1] <= box[1]
                            or footer[0] != t.bbox[0] or footer[2] != t.bbox[2]):
                        continue
                    end = note_end(item, footer)
                    area = (*footer[:3], end)
                    chars = [g for g in glyphs if g.inside(area)]
                    note, owned = note_text(chars, area, item)
                    if table_note_start(note):
                        notes.append(note)
                        box = (*t.bbox[:3], end)
                        embedded_formulas.update(owned)
                        if owned:
                            review.add("CHECK_FORMULA_STRUCTURE")
                        break
            try:
                parts = table_chunks(item, doc, heading, caption=label, local_notes=notes)
            except ValueError as exc:
                if (str(exc) == 'MISSING_TABLE_HEADERS' and not matched
                        and (rows := labelled_prose_rows(item, contained, box, rect))):
                    region = (box, prose('\n'.join(rows)))
                    regions.append(region)
                    confirmed_regions.append(region)
                    continue
                if (str(exc) == 'MISSING_TABLE_HEADERS' and not matched
                        and native_numbered_prose(item, contained, rect)):
                    continue
                if str(exc) == 'NO_TABLE_BODY' and ruled and (form := blank_form_headers(item, glyphs, ruled, rect)):
                    area, fields = form
                    region = (area, [{'page': number, 'heading': label[:200], 'text': label + '\n' + fields}])
                    regions.append(region)
                    confirmed_regions.append(region)
                    continue
                flag_region(item, box, str(exc))
                continue
            # Validate after recovering physically anchored headers and note rows.
            source_table = "".join(g.text if g.inside(box) else " " for g in glyphs)
            visible = re.findall(r"[가-힣]{2,}", source_table)
            rendered = re.sub(r"\s", "", "".join(parts))
            missing = len({word for word in visible if word not in rendered})
            if missing:
                flag_region(item, box, "TABLE_TEXT_LOSS", missing_term_count=missing)
                errors.add(f"TABLE_TEXT_LOSS:{item.self_ref}")
        region = (box, [{"page": number, "heading": label[:200], "text": s} for s in parts])
        regions.append(region)
        if item.self_ref in original_formulas and not any(
            box[0] < other[2] and box[2] > other[0] and box[1] < other[3] and box[3] > other[1]
            for other in (rect(table.prov[0].bbox) for table in items if table.label.value == "table")
        ):
            confirmed_regions.append(region)
    protected = [rect(p.bbox) for item in page_items if item.label.value in ("table", "formula", "picture", "code")
                 for p in item.prov if p.page_no == number]
    ordered, ambiguous = restore_inline_order(glyphs, protected)
    if ambiguous:
        errors.add("UNPLACED_INLINE_SYMBOL")
    try:
        blocks = merge_regions(ordered, regions, repair, prose)
    except ValueError as exc:
        return prose(source), review, errors | {str(exc)}
    if any(damaged(c["text"] + c["heading"]) for c in blocks):
        errors.add("UNMAPPED_GLYPH")
    if verified_regions is not None:
        verified_regions.extend(confirmed_regions)
    return blocks, review, errors
