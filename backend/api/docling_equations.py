"""Reconstruct equations supported by source glyphs and a physical fraction rule."""

import re
import unicodedata
from collections import Counter


SYMBOL_FONT = re.compile(r"(?:[A-Z]{6}\+)?Symbol(?:MT)?", re.I)


def adobe_symbol(value, family):
    if SYMBOL_FONT.fullmatch(family):
        # Adobe Standard Symbol glyphs. Extensible bracket pieces retain
        # their original codes until their geometry can be verified.
        return {"\uf061": "α", "\uf064": "δ", "\uf065": "ε", "\uf068": "η",
                "\uf0b4": "×", "\uf0b8": "÷", "\uf0d7": "⋅"}.get(value)
    return None


def adobe_brace_piece(value, family):
    if SYMBOL_FONT.fullmatch(family):
        return {"\uf0fc": "top", "\uf0fd": "middle", "\uf0fe": "bottom", "\uf0ef": "extender"}.get(value)
    return None


def styled_math_letter(value):
    return len(value) == 1 and 0x1D400 <= ord(value) <= 0x1D7FF


def math_symbol(glyph):
    value = glyph.symbol or glyph.text
    # Ordinary italic indicates a variable. Preserve other styles such as
    # blackboard bold, which can carry independent mathematical meaning.
    if len(value) == 1 and (value == "ℎ" or 0x1D434 <= ord(value) <= 0x1D467
                            or 0x1D6E2 <= ord(value) <= 0x1D71B):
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
    accents = [g for g in glyphs if math_symbol(g) == "ˆ"]
    ordered = sorted((g for g in glyphs if math_symbol(g) != "ˆ"), key=lambda g: g.box[0])
    accent_bases = set()
    for accent in accents:
        bases = [g for g in ordered if math_symbol(g).isalpha() and abs(g.size - accent.size) < .1*size
                 and .15*size <= g.baseline-accent.baseline <= .45*size
                 and g.box[0]-.1*size <= (accent.box[0]+accent.box[2])/2 <= g.box[2]+.26*size]
        if len(bases) != 1 or id(bases[0]) in accent_bases:
            return ""
        accent_bases.add(id(bases[0]))
    pieces, script, base = [], [], None
    direction = ""
    previous = None
    for glyph in ordered:
        value = math_symbol(glyph)
        if not styled_math_letter(value) and not re.fullmatch(r"[A-Za-z0-9α-ωΑ-Ω.,+−*/⁄·⋅∗×÷=<>≤≥()%\[\]-]", value):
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
            value = {"×": r"\times ", "⋅": r"\cdot ", "·": r"\cdot ", "∗": r"\ast ",
                     "÷": r"\div ", "%": r"\%", "−": "-", "⁄": "/"}.get(value, value)
            pieces.append(r"\hat{" + value + "}" if id(glyph) in accent_bases else value)
            base = glyph
        else:
            if (not base or not math_symbol(base).isalnum() or not (value.isalnum() or value in "−-.()")
                    or glyph.size > .88*size or abs(shift) > .78*size):
                return ""
            if abs(shift) < .16*size:
                middle = (glyph.box[1]+glyph.box[3]-base.box[1]-base.box[3])/2
                if abs(middle) < .15*size:
                    return ""
                shift = middle
            position = "_" if shift > 0 else "^"
            if script and position != direction:
                return ""
            if not script and not (value.isalnum() or (position == "^" and value in "−-(")):
                return ""
            direction = position
            script.append("-" if value == "−" else value)
        previous = glyph
    if script:
        pieces.append(direction + "{" + "".join(script) + "}")
    return "".join(pieces)


def positioned_product(glyphs, rules, reference):
    """Render a baseline interrupted by disjoint, physically ruled fractions."""
    if not rules:
        return positioned_term(glyphs, reference)
    remaining = list(glyphs)
    values = []
    previous_edge = -float("inf")
    for left, top, right, bottom in sorted(rules):
        if left < previous_edge or abs((top+bottom)/2 - reference.box[1]) > .6*reference.size:
            return ""
        previous_edge = right
        before, above, below, rest = [], [], [], []
        for glyph in remaining:
            center = (glyph.box[0]+glyph.box[2])/2
            if center < left-.6:
                before.append(glyph)
            elif center > right+.6:
                rest.append(glyph)
            elif glyph.box[3] <= top+.35:
                above.append(glyph)
            elif glyph.box[1] >= bottom-.35:
                below.append(glyph)
            else:
                return ""
        numerator, denominator = positioned_term(above), positioned_term(below)
        prefix = positioned_term(before, reference)
        if not numerator or not denominator or (before and not prefix):
            return ""
        values.extend((prefix, r"\frac{" + numerator + "}{" + denominator + "}"))
        remaining = rest
    suffix = positioned_term(remaining, reference)
    return "".join([*values, suffix]) if suffix or not remaining else ""


def positioned_equation(glyphs, rules):
    glyphs = sorted(glyphs, key=lambda g: g.box[0])
    # A right-aligned equation number is a separate printed label.
    label = re.search(r"\(((?:eqn\.|eq\.)?)(\d+)\)$", "".join(math_symbol(g) for g in glyphs), re.I)
    tag = ""
    if label and label.start() and len(glyphs) > len(label[0]):
        split = len(glyphs) - len(label[0])
        first = glyphs[split]
        gap = first.box[0]-glyphs[split-1].box[2]
        after_fraction = any(
            .62*first.size <= first.box[0]-box[2] <= 1.8*first.size
            and all(g.box[0] < box[2] + .6 for g in glyphs[:split])
            for box in rules
        )
        arithmetic = any(math_symbol(g) in "+−·⋅∗×÷" for g in glyphs[:split])
        after_delimiter = (arithmetic and math_symbol(glyphs[split-1]) in ")]"
                           and glyphs[split-1].box[3]-glyphs[split-1].box[1] > 1.3*first.size
                           and gap >= .62*first.size)
        if gap >= 1.8*first.size or label[1] and gap >= .5*first.size or after_fraction or after_delimiter:
            printed = f"{label[1]} {label[2]}" if label[1] else label[2]
            glyphs, tag = glyphs[:split], r"\tag{" + printed + "}"
        elif gap >= .55*first.size:
            return ""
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
    else:
        local = [box for box in rules if box[0] >= relation.box[2]]
        rhs = positioned_product(right, local, relation)
    if not rhs or not any(c.isalnum() for c in rhs):
        return ""
    operator = {"≤": r"\leq ", "≥": r"\geq "}.get(math_symbol(relation), math_symbol(relation))
    return lhs + operator + rhs + tag


def positioned_equation_group(glyphs):
    """Verify a stack of equations enclosed by an assembled right brace."""
    brace = sorted((g for g in glyphs if g.brace_piece), key=lambda g: g.box[1])
    ends = [g.brace_piece for g in brace if g.brace_piece != "extender"]
    if ends != ["top", "middle", "bottom"]:
        return ""
    lf, rg = min(g.box[0] for g in brace), max(g.box[2] for g in brace)
    height = max(g.size for g in brace)
    if (rg-lf > .8*height
            or any(not -.62*height <= b.box[1]-a.box[3] <= .25*height
                   for a, b in zip(brace, brace[1:]))):
        return ""
    right = sorted((g for g in glyphs if not g.brace_piece and g.box[0] > rg), key=lambda g: g.box[0])
    label = re.fullmatch(r"\((\d+)\)", "".join(math_symbol(g) for g in right))
    if (not label or right[0].box[0]-rg < height
            or any(g.baseline is None or abs(g.baseline - right[0].baseline) > 1 for g in right)):
        return ""
    body = [g for g in glyphs if not g.brace_piece and g not in right]
    if any((g.box[0]+g.box[2])/2 > lf or g.baseline is None for g in body):
        return ""
    relations = sorted((g for g in body if math_symbol(g) == "="), key=lambda g: g.baseline)
    if len(relations) < 2 or any(b.baseline-a.baseline < 1.35*height for a, b in zip(relations, relations[1:])):
        return ""
    rows = {id(g): [] for g in relations}
    for glyph in body:
        owners = [anchor for anchor in relations if abs(anchor.baseline-glyph.baseline) <= .62*anchor.size]
        if len(owners) != 1:
            return ""
        rows[id(owners[0])].append(glyph)
    values = [positioned_equation(rows[id(anchor)], []) for anchor in relations]
    if not all(values):
        return ""
    return r"\left.\begin{gathered}" + r" \\ ".join(values) + r"\end{gathered}\right\}\tag{" + label[1] + "}"
