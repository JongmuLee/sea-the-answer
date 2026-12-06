"""Reconstruct equations supported by source glyphs and a physical fraction rule."""

import re
import unicodedata
from collections import Counter


def adobe_symbol(value, family):
    if re.fullmatch(r"(?:[A-Z]{6}\+)?Symbol(?:MT)?", family, re.I):
        # Adobe Standard Symbol glyphs. Extensible bracket pieces retain
        # their original codes until their geometry can be verified.
        return {"\uf064": "δ", "\uf065": "ε", "\uf0d7": "⋅"}.get(value)
    return None


def styled_math_letter(value):
    return len(value) == 1 and 0x1D400 <= ord(value) <= 0x1D7FF


def math_symbol(glyph):
    value = glyph.symbol or glyph.text
    # Ordinary italic indicates a variable. Preserve other styles such as
    # blackboard bold, which can carry independent mathematical meaning.
    if len(value) == 1 and (value == "ℎ" or 0x1D434 <= ord(value) <= 0x1D467):
        return unicodedata.normalize("NFKC", value)
    return value


def matches_encoded_symbols(value, glyphs):
    """Compare an image result with the letters and digits still readable in the PDF."""
    if not any(styled_math_letter(g.text) for g in glyphs):
        return True
    # Rule out dropped or substituted operands. Geometry supplies the actual
    # numerator, denominator and index relationships in the native path.
    source = Counter(c for glyph in glyphs for c in math_symbol(glyph) if c.isalnum())
    readable = re.sub(r"\\[A-Za-z]+", "", value)
    return not (source - Counter(c for c in readable if c.isalnum()))


def positioned_term(glyphs, reference=None):
    if not glyphs or any(g.baseline is None or not g.size for g in glyphs):
        return ""
    reference = reference or max(glyphs, key=lambda g: g.size)
    size = reference.size
    ordered = sorted(glyphs, key=lambda g: g.box[0])
    pieces, script, base = [], [], None
    direction = ""
    previous = None
    for glyph in ordered:
        value = math_symbol(glyph)
        if not styled_math_letter(value) and not re.fullmatch(r"[A-Za-z0-9α-ωΑ-Ω.,+−*/⋅×÷=<>≤≥()%\[\]-]", value):
            return ""
        if previous and not -.35*size <= glyph.box[0]-previous.box[2] <= .8*size:
            return ""
        shift = glyph.baseline - reference.baseline
        if glyph.size >= .86*size and abs(shift) <= .15*size:
            if script:
                pieces.append(direction + "{" + "".join(script) + "}")
                script.clear()
            if previous and value.isalpha() and math_symbol(previous).isalpha() and glyph.box[0]-previous.box[2] > .34*size:
                pieces.append(r"\ ")
            pieces.append({"×": r"\times ", "⋅": r"\cdot ", "÷": r"\div ", "%": r"\%", "−": "-"}.get(value, value))
            base = glyph
        else:
            if (not base or not math_symbol(base).isalnum() or not value.isalnum()
                    or glyph.size > .88*size or abs(shift) > .78*size):
                return ""
            middle = (glyph.box[1]+glyph.box[3]-base.box[1]-base.box[3])/2
            if abs(middle) < .15*size:
                return ""
            position = "_" if middle > 0 else "^"
            if script and position != direction:
                return ""
            direction = position
            script.append(value)
        previous = glyph
    if script:
        pieces.append(direction + "{" + "".join(script) + "}")
    return "".join(pieces)


def positioned_equation(glyphs, rules):
    glyphs = sorted(glyphs, key=lambda g: g.box[0])
    # A right-aligned equation number is a separate printed label.
    label = re.search(r"\(\d+\)$", "".join(math_symbol(g) for g in glyphs))
    tag = ""
    if label and label.start() and len(glyphs) > len(label[0]):
        split = len(glyphs) - len(label[0])
        if glyphs[split].box[0]-glyphs[split-1].box[2] >= 1.8*glyphs[split].size:
            glyphs, tag = glyphs[:split], r"\tag{" + label[0][1:-1] + "}"
    relations = [g for g in glyphs if math_symbol(g) in ("=", "≤", "≥", "<", ">")]
    if len(relations) != 1:
        return ""
    relation = relations[0]
    left = [g for g in glyphs if g.box[0] < relation.box[0]]
    right = [g for g in glyphs if g is not relation and g.box[0] >= relation.box[0]]
    lhs = positioned_term(left, relation)
    if not lhs or not right or not any(c.isalnum() for c in lhs):
        return ""
    # A printed rule belongs to a fraction only when it spans the right-hand
    # operand and every glyph can be assigned to one side of the rule.
    candidates = [box for box in rules if box[0] >= relation.box[2] and all(
        box[0]-.8 <= (g.box[0]+g.box[2])/2 <= box[2]+.8 for g in right
    )]
    if len(candidates) == 1:
        _, top, _, bottom = candidates[0]
        above = [g for g in right if g.box[3] <= top+.35]
        below = [g for g in right if g.box[1] >= bottom-.35]
        if not above or not below or len(above)+len(below) != len(right):
            return ""
        num, den = positioned_term(above), positioned_term(below)
        rhs = r"\frac{" + num + "}{" + den + "}" if num and den else ""
    elif candidates:
        return ""
    else:
        rhs = positioned_term(right, relation)
    if not rhs or not any(c.isalnum() for c in rhs):
        return ""
    operator = {"≤": r"\leq ", "≥": r"\geq "}.get(math_symbol(relation), math_symbol(relation))
    return lhs + operator + rhs + tag
