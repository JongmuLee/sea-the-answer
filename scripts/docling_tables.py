"""Read a ruled table containing stacked panels with different column headings."""
import re

from api.docling_chunks import damaged, pack_table


def table_note_start(value):
    return re.match(r"^(?:\(\s*비\s*고\s*\)|비\s*고(?=\s|$)|Notes?\b)", value.strip().lstrip("\\"), re.I)


def numeric_grid_chunks(table, caption):
    """A textual first row can be a header when the original grid is numeric below it."""
    if len(table.rows) < 4 or len(table.columns) < 2:
        return None
    header, *body = table.extract()
    number = re.compile(r"[+−-]?\d+(?:[.,]\d+)*\s*%?")
    if not (all(value and any(c.isalpha() for c in value) and not damaged(value) for value in header)
            and all(len(row) == len(header) and all(value and number.fullmatch(value.strip()) for value in row)
                    for row in body)):
        return None
    labels = [value.strip().replace("|", r"\|").replace("\n", "<br>") for value in header]
    return pack_table(caption, labels, [[value.strip() for value in row] for row in body])


def ruled_header_chunks(table, caption, glyphs, render, *, allow_flat=False, missing=None, figures=()):
    """Read a physical grid with merged headings and an optional ruled note."""
    if not caption or len(table.rows) < 4:
        return None
    left, top, right, _ = table.bbox
    first = [box for box in table.rows[0].cells if box]
    last = [box for box in table.rows[-1].cells if box]
    if not first:
        return None
    body_top = max(box[3] for box in first)
    note_box = last[0] if len(last) == 1 and (last[0][0], last[0][2]) == (left, right) else None
    xs = sorted({x for box in table.cells for x in (box[0], box[2])})
    ys = sorted({y for box in table.cells for y in (box[1], box[3])})
    if len(xs) < (2 if allow_flat else 8) or len(xs)*len(ys)*len(table.cells) > 2_000_000:
        return None
    if not all(box[3] <= body_top or box[1] >= body_top for box in table.cells):
        return None
    selected = {box: [] for box in table.cells}
    for glyph in glyphs:
        owners = [box for box in table.cells if glyph.inside(box)]
        if len(owners) != 1:
            return None
        selected[owners[0]].append(glyph)
    illustrated = set()
    for figure in figures:
        owners = [box for box in table.cells if all(box[i]-.8 <= figure[i] for i in (0, 1))
                  and all(figure[i] <= box[i]+.8 for i in (2, 3))]
        if len(owners) != 1:
            return None
        illustrated.add(owners[0])
    values = {box: render(chars) if chars else "" for box, chars in selected.items() if box not in illustrated}
    unreadable = {box for box, value in values.items() if selected[box] and not value}
    if (missing is None and (unreadable or illustrated)
            or any(box[1] < body_top for box in unreadable | illustrated)):
        return None
    for box in illustrated:
        remaining = [g for g in selected[box] if not any(g.inside(figure) for figure in figures)]
        values[box] = "\n".join(filter(None, [render(remaining) if remaining else "", "그림 · 원본 참조"]))
    note = values[note_box] if note_box else ""
    if note_box and note_box not in unreadable and not table_note_start(note):
        # A checklist can have one column with all rows spanning its width.
        if len(xs) != 2:
            return None
        note_box, note = None, ""
    if not allow_flat and (not note_box or min(box[3] for box in first) == body_top):
        return None
    body_bottom = note_box[1] if note_box else table.bbox[3]
    if body_top >= body_bottom:
        return None

    grid = []
    for start, end in zip(ys, ys[1:]):
        if end > body_bottom:
            break
        row = []
        y = (start+end)/2
        row_boxes = [box for box in table.cells if box[1] < y < box[3]]
        for lo, hi in zip(xs, xs[1:]):
            x = (lo+hi)/2
            owners = [box for box in row_boxes if box[0] < x < box[2]]
            if len(owners) != 1:
                return None
            row.append(owners[0])
        grid.append((start, row))

    def cell(box):
        return values[box].replace("|", r"\|").replace("\n", "<br>")

    headers = [row for y, row in grid if top <= y < body_top]
    rows = [row for y, row in grid if y >= body_top and unreadable.isdisjoint(row)]
    if not headers or not rows:
        return None
    labels = [" / ".join(cell(box) for box in dict.fromkeys(column) if values[box])
              for column in zip(*headers)]
    if not all(labels):
        return None
    if missing is not None:
        missing.extend(sorted(unreadable | illustrated))
    # A single physical value spanning sibling columns applies to each column.
    prefix = caption + "\n" + note if note else caption
    return pack_table(prefix, labels, [[cell(box) for box in row] for row in rows])


def ruled_clause_rows(table, glyphs, render):
    """Recover physically paired section labels and prose in a two-column grid."""
    if len(table.columns) != 2 or len(table.rows) < 3:
        return [], 0
    output, skipped, anchored = [], 0, 0
    for left, right in (row.cells for row in table.rows):
        if left is None or right is None or left[1::2] != right[1::2]:
            return [], 0
        a, b = ([g for g in glyphs if g.inside(box)] for box in (left, right))
        label = " ".join(render(a).split()) if a else ""
        if a:
            if not re.fullmatch(r"(?:\d+(?:\.\d+)+|Appendix\s+(?:[IVX]+|\d+))(?:\s+[A-Za-z][^\n]*)?", label):
                return [], 0
            anchored += 1
        description = render(b) if b else ""
        if b and (not description or re.search(r"[=≈±≤≥∑∫√\\\U0001d400-\U0001d7ff]", description)
                  or len(re.findall(r"[A-Za-z]{2,}", description)) < 2):
            skipped += 1
            continue
        if label or description:
            output.append("\n".join(filter(None, (label, description))))
    return (output, skipped) if anchored and output else ([], 0)


def ruled_glossary(table, caption, glyphs, render):
    """Keep term–definition pairs and actual section titles without invented headers."""
    if len(table.columns) != 2 or not re.search(r"\b(?:abbreviations|glossary|symbols)\b", caption, re.I):
        return []
    output, pairs = [], 0
    for row in table.rows:
        values = [render([g for g in glyphs if g.inside(box)]) if box else "" for box in row.cells]
        key, description = values
        if not (key or description):
            if any(g.inside(box) for box in row.cells if box for g in glyphs):
                return []
            continue
        if key and row.cells[1] is None:
            output.append(key)
        elif (key and description and len(key.split()) <= 4 and len(description.split()) >= 1
              and not re.search(r"[=<>∫∑]", description)):
            output.append(key + " — " + description)
            pairs += 1
        else:
            return []
    return output if pairs >= 3 else []


def blank_measurement_rows(table, glyphs, render):
    """Keep printed labels and units in blank reporting forms with merged panels."""
    if len(table.columns) < 3 or len(table.rows) < 5:
        return []
    units = re.compile(r"(?:%|ppmC?|kPa|kW|Nm|rpm|°[CF]|g/g (?:total )?fuel|% \(of the mass of [^\d]+\))", re.I)
    fields = re.compile(r"(?:Manufacturer|Model|Measurement ranges|Calibration|Span gas conc\.|"
                        r"Deviation of calibration|Before measurement|After measurement)", re.I)
    selected = {box: [] for box in table.cells}
    for glyph in glyphs:
        owners = [box for box in table.cells if glyph.inside(box)]
        if len(owners) != 1:
            return []
        selected[owners[0]].append(glyph)
    values = {box: " ".join(render(chars).split()) if chars else "" for box, chars in selected.items()}
    if any(chars and not values[box] for box, chars in selected.items()):
        return []
    rows, printed_units, empty_fields = [], 0, 0
    for row in table.rows:
        first, *remaining = row.cells
        label = values.get(first, "")
        names = [values[box] for box in remaining if box and values[box]]
        if names and all(units.fullmatch(value) for value in names) and label:
            rows.append(label + " — " + " / ".join(dict.fromkeys(names)))
            printed_units += 1
        elif names and all(fields.fullmatch(value) for value in names):
            rows.append(" / ".join(filter(None, [label, *names])))
        elif names:
            return []
        elif label:
            rows.append(label)
        empty_fields += sum(bool(box) and not values[box] for box in remaining)
    return rows if printed_units >= 2 and empty_fields >= 4 else []


def nearby_caption(box, glyphs, render):
    """Recover a numbered caption immediately above the left table edge."""
    left, top, right, _ = box
    candidates = [g for g in glyphs if g.baseline is not None and g.text.strip()
                  and left-5 <= g.box[0] and g.box[2] <= right+6 and 1 <= top-g.baseline <= 16]
    lines = []
    for g in sorted(candidates, key=lambda g: g.baseline):
        if not lines or abs(g.baseline-lines[-1][0].baseline) > 1.4:
            lines.append([])
        lines[-1].append(g)
    captions = []
    for line in lines:
        line.sort(key=lambda g: g.box[0])
        if abs(line[0].box[0]-left) > 10:
            continue
        value = render(line)
        if not value and all(a.box[0] < b.box[0] and a.box[2] < b.box[2] + 1 for a, b in zip(line, line[1:])):
            # Edition years are often printed in a different face on the same baseline.
            parts = [line[0].symbol or line[0].text]
            for previous, glyph in zip(line, line[1:]):
                if glyph.box[0]-previous.box[2] > 2:
                    parts.append(" ")
                parts.append(glyph.symbol or glyph.text)
            value = "".join(parts)
        if damaged(value):
            continue
        if re.match(r"^(?:표|Table)\s*[0-9]+(?:[.-][0-9]+)*(?:\s|$)", value, re.I):
            captions.append(value)
    return captions[0] if len(captions) == 1 else ""


def recover_headers(table, cells, glyphs, rect, render):
    """Use physical header cells to corroborate ambiguous Docling labels."""
    if len(table.rows) < 3 or not cells or any(cell.column_header for cell in cells):
        return
    first = table.rows[0].cells
    diagonal_recovered = False
    for cell in cells:
        if cell.start_row_offset_idx != 0 or cell.bbox is None:
            continue
        # A diagonal can divide one ruled cell into two labels without a
        # vertical grid rule. Keep both labels in that original cell.
        l, t, r, b = rect(cell.bbox)
        owners = [box for box in first if box and box[0] <= l <= r <= box[2] and box[1] <= t <= b <= box[3]]
        if len(owners) != 1:
            continue
        left, top, right, bottom = owners[0]
        if not any(left-1 <= line["x0"] < line["x1"] <= right+1
                   and top-1 <= line["top"] < line["bottom"] <= bottom+1
                   and line["x1"]-line["x0"] > .8*(right-left)
                   and line["bottom"]-line["top"] > .5*(bottom-top) for line in table.page.lines):
            continue
        if any(other is not cell and other.bbox and other.start_row_offset_idx == 0
               and left <= (rect(other.bbox)[0]+rect(other.bbox)[2])/2 <= right for other in cells):
            continue
        value = render([g for g in glyphs if g.inside(owners[0])])
        if value and "\n" in value and re.sub(r"\s+", "", cell.text) in re.sub(r"\s+", "", value):
            cell.text = " / ".join(value.splitlines())
            diagonal_recovered = True

    # If a ruled label spans the first two rows, identify the header break
    # only when the remaining physical rows carry numeric values.
    leading = [box for box in first if box]
    header_depth = 1 if diagonal_recovered else 0
    third_top = min((box[1] for box in table.rows[2].cells if box), default=None)
    if (len(leading) >= 2 and len(table.rows) >= 4
            and max(b[3] for b in leading) == third_top
            and len({b[3] for b in leading}) > 1
            and max(c.end_row_offset_idx for c in cells) == len(table.rows)):
        body_rows = [[c.text.strip() for c in cells if c.start_row_offset_idx == row]
                     for row in range(2, len(table.rows))]
        if all(sum(bool(re.search(r"\d", value)) for value in row) >= 2 for row in body_rows):
            header_depth = 2
    for cell in cells:
        if cell.end_row_offset_idx <= header_depth:
            cell.column_header = True


def panel_chunks(table, caption, notes, glyphs):
    """Expand physically merged cells; accept multiline values only on aligned baselines."""
    boxes = table.cells
    xs = sorted({x for box in boxes for x in (box[0], box[2])})
    ys = sorted({y for box in boxes for y in (box[1], box[3])})
    if len(xs)*len(ys)*len(boxes) > 2_000_000:
        return None
    grid = []
    for top, bottom in zip(ys, ys[1:]):
        row = []
        for left, right in zip(xs, xs[1:]):
            owners = [box for box in boxes if box[0] <= (left+right)/2 <= box[2]
                      and box[1] <= (top+bottom)/2 <= box[3]]
            if len(owners) != 1:
                return None
            row.append(owners[0])
        grid.append(row)
    panels = [i for i,row in enumerate(grid) if len(set(row)) == 1]
    if len(panels) < 2 or panels[0] != 0 or len(xs) < 5:
        return None
    # This path handles numeric panels with a row label and a second key.
    # Footnote rows and unrecognised layouts retain the normal review path.
    selected = {box: [] for box in boxes}
    for g in glyphs:
        if not g.text.strip():
            continue
        owners = [box for box in boxes if g.inside(box)]
        if len(owners) != 1:
            return None
        selected[owners[0]].append(g)
    lines = {}
    for box, chars in selected.items():
        groups = []
        for g in sorted(chars, key=lambda g: (g.baseline if g.baseline is not None else g.box[3], g.box[0])):
            if g.baseline is None:
                return None
            if not groups or abs(g.baseline - groups[-1][0].baseline) > 1:
                groups.append([])
            groups[-1].append(g)
        lines[box] = []
        for group in groups:
            group.sort(key=lambda g: g.box[0])
            text = ""
            for i,g in enumerate(group):
                if (i and g.box[0] - group[i-1].box[2] > 2
                        and (re.search("[가-힣]", g.text) or re.search("[가-힣]", group[i-1].text))):
                    text += " "
                text += g.symbol or g.text
            lines[box].append((group[0].baseline, text.strip()))

    def label(box):
        return " ".join(value for _,value in lines[box])

    chunks = []
    for start, end in zip(panels, panels[1:] + [len(grid)]):
        title = label(grid[start][0])
        if not re.match(r"^\(\s*\d+\s*\)", title):
            return None
        def is_numeric(box):
            return lines[box] and all(re.fullmatch(r"\d+(?:\.\d+)?", value) for _,value in lines[box])
        first = next((i for i in range(start+1,end)
                      if grid[i][0] != grid[i][1] and label(grid[i][0]) and is_numeric(grid[i][2])), end)
        headers = grid[start+1:first]
        if not headers or first == end:
            return None
        keys = [" / ".join(dict.fromkeys(label(box) for box in col if label(box)))
                for col in zip(*headers)]
        prefix = "\n".join([caption, title, *notes])
        for row in grid[first:end]:
            # The longest numeric column defines the physical subrows.
            anchors = max((lines[b] for b in row), key=len)
            for box in row[2:]:
                if lines[box] and not is_numeric(box):
                    return None
                # A solitary number aligned with just one subrow is ambiguous.
                # Repeat only a visibly centred value in a merged physical cell.
                if len(anchors) > 1 and len(lines[box]) == 1:
                    mid = (anchors[0][0] + anchors[-1][0]) / 2
                    if abs(lines[box][0][0] - mid) > 1.5:
                        return None
            records = []
            for j,(baseline,_) in enumerate(anchors):
                values = []
                for box in row:
                    cell = lines[box]
                    if len(cell) > 1:
                        if len(cell) != len(anchors) or abs(cell[j][0]-baseline) > 1.5:
                            return None
                        values.append(cell[j][1])
                    else:
                        values.append(label(box))
                for col,value in enumerate(values[2:],2):
                    if value:
                        records.append([values[0], values[1], keys[col], value])
            if not records:
                return None
            # A horizontally merged first header names the dimension of the numbered columns.
            axis = keys[0] if headers[0][0] == headers[0][1] else ""
            chunks.extend(pack_table(prefix, ["구분", keys[1] if not axis else "행 항목",
                                              axis or "열 조건", "값"], records))
    return chunks
