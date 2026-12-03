"""Read a ruled table containing stacked panels with different column headings."""
import re

from api.docling_chunks import pack_table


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
