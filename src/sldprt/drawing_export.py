"""A sheet read by :mod:`sldprt.drawing`, written as SVG or as DXF R12. The
FreeCAD addon does without this module: it draws the sheet itself."""

from __future__ import annotations

import base64
import math
import re

from .drawing import Arc, Image, Polygon, Segment, Sheet, Text, View

#: The patterns (mm: dash, gap, dash…) of the line types a pen names, as the
#: ``LTYPE`` table of SolidWorks DXF files defines them. A name missing from
#: the table is drawn continuous.
LINE_TYPES = {
    "HIDDEN": (1.27, 0.635),
    "CENTER": (6.35, 1.27, 1.27, 1.27),
    # Missing from the tables: CHAIN strokes are, in the DXF, on the CENTER
    # layer, with type CENTER.
    "CHAIN": (6.35, 1.27, 1.27, 1.27),
    "PHANTOM": (6.35, 1.27, 1.27, 1.27, 1.27, 1.27),
}


# --- SVG ------------------------------------------------------------------------


def _f(v: float) -> str:
    return f"{v:.4f}".rstrip("0").rstrip(".")


def to_svg(sheet: Sheet) -> str:
    """The sheet as SVG, in millimetres, y flipped as on paper.

    Every stroke carries ``data-nom``: ``E<n>`` for a sheet element (its
    offset in ``DisplayLists``), ``A<n>`` for a view edge (its offset in
    ``VBLists``), the name used to point at a stroke.
    """
    w, h = sheet.width, sheet.height
    y = lambda v: _f(h - v)  # noqa: E731
    # The frame covers the sheet **and** what overflows it: SolidWorks lets a
    # table or a note sit off the paper, and it stays on screen.
    x0, y0, x1, y1 = _box(sheet)
    x0, y0, x1, y1 = min(x0, 0.0), min(y0, 0.0), max(x1, w), max(y1, h)
    vb = f"{_f(x0)} {_f(h - y1)} {_f(x1 - x0)} {_f(y1 - y0)}"
    # Colours and widths written in the file, so that it reads on its
    # own, outside the page (whose stylesheet takes precedence).
    out = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{vb}" '
        f'width="{_f(x1 - x0)}mm" height="{_f(y1 - y0)}mm" '
        f'data-feuille="{_esc(sheet.name)}" font-family="Century Gothic, sans-serif">',
        f'<rect class="papier" x="0" y="0" width="{_f(w)}" height="{_f(h)}" fill="#fff"/>',
    ]
    for el in sheet.elements:
        if isinstance(el, Image):
            out.append(
                f'<image data-nom="{el.name}" x="{_f(el.x0)}" y="{y(el.y1)}" '
                f'width="{_f(el.x1 - el.x0)}" height="{_f(el.y1 - el.y0)}" '
                f'preserveAspectRatio="none" href="data:image/png;base64,'
                f'{base64.b64encode(el.png).decode()}"/>')
    for k, view in enumerate(sheet.views):
        if view.shading:
            # A detail view paints only its circle.
            if view.circle:
                cx, cy, r = view.circle
                out.append(f'<clipPath id="detail{k}"><circle cx="{_f(cx)}" '
                           f'cy="{y(cy)}" r="{_f(r)}"/></clipPath>')
            section = f' clip-path="url(#detail{k})"' if view.circle else ""
            out.append(f'<g class="ombre" data-vue="{_esc(view.name)}"{section}>')
            out.extend(_shading(view, y))
            out.append("</g>")
    out.append('<g class="trait" fill="none" stroke="#000" stroke-width="0.25" '
               'stroke-linecap="round" stroke-linejoin="round">')
    for el in sheet.elements:
        c = _tint(el, "stroke")
        reason = LINE_TYPES.get(getattr(el, "line_type", None))
        if reason:
            c += f' stroke-dasharray="{" ".join(_f(v) for v in reason)}"'
        if isinstance(el, Segment):
            out.append(f'<line data-nom="{el.name}"{c} x1="{_f(el.x1)}" y1="{y(el.y1)}" '
                       f'x2="{_f(el.x2)}" y2="{y(el.y2)}"/>')
        elif isinstance(el, Arc):
            if el.circle:
                out.append(f'<circle data-nom="{el.name}"{c} cx="{_f(el.cx)}" '
                           f'cy="{y(el.cy)}" r="{_f(el.r)}"/>')
            else:
                x0 = el.cx + el.r * math.cos(el.a0)
                y0 = el.cy + el.r * math.sin(el.a0)
                x1 = el.cx + el.r * math.cos(el.a1)
                y1 = el.cy + el.r * math.sin(el.a1)
                large = 1 if (el.a1 - el.a0) > math.pi else 0
                # y flipped: counter-clockwise becomes clockwise.
                out.append(f'<path data-nom="{el.name}"{c} d="M{_f(x0)} {y(y0)} '
                           f'A{_f(el.r)} {_f(el.r)} 0 {large} 0 {_f(x1)} {y(y1)}"/>')
        elif isinstance(el, Polygon):
            pts = " ".join(f"{_f(px)},{y(py)}" for px, py in el.points)
            fill = _tint(el, "stroke", "fill") or ' fill="#000"'
            out.append(f'<polygon data-nom="{el.name}" class="plein"'
                       f'{fill} points="{pts}"/>')
    for view in sheet.views:
        out.append(f'<g class="vue" data-vue="{_esc(view.name)}">')
        for a in view.edges if view.with_edges else ():
            pts = " ".join(f"{_f(px)},{y(py)}" for px, py in a.points)
            out.append(f'<polyline data-nom="{a.name}" data-corps="{a.body}" '
                       f'points="{pts}"/>')
        out.append("</g>")
    out.append("</g>")
    # The stored point is the **bottom** of the text box, not its baseline
    # (the DXF's MTEXT top is 1.289 h above it): ``text-after-edge`` puts the
    # bottom of the box on the point.
    for el in sheet.elements:
        if isinstance(el, Text):
            family = (f' font-family="{_esc(el.font)}, sans-serif"'
                       if el.font else "")
            family += ' font-weight="bold"' if el.bold else ""
            family += ' font-style="italic"' if el.italic else ""
            # SVG counts its angles clockwise.
            turn = (f' transform="rotate({_f(-math.degrees(el.angle))} {_f(el.x)} '
                    f'{y(el.y)})"' if abs(el.angle) > 1e-9 else "")
            out.append(f'<text data-nom="{el.name}"{_tint(el, "fill")}{family} '
                       f'x="{_f(el.x)}" y="{y(el.y)}" font-size="{_f(el.height)}"{turn} '
                       f'dominant-baseline="text-after-edge">{_esc(el.text)}</text>')
    out.append("</svg>")
    return "\n".join(out)


def _shading(view: View, y) -> list[str]:
    """A shaded view's triangles, farthest first (painter's order). A
    triangle's tint is its stored colour, darkened by the angle of its
    normal with the view direction: a light at the eye, as the page's 3D
    view does; SolidWorks's lighting, also stored, is not replayed."""
    r = view.rotation
    depth = (r[0][2], r[1][2], r[2][2])
    triangles = []
    for face in view.shading:
        for k, tri in enumerate(face.triangles):
            z = sum(sum(p[a] * depth[a] for a in range(3)) for p in tri)
            if face.normals is not None:
                n = [sum(m[a] for m in face.normals[k]) for a in range(3)]
                long = math.sqrt(sum(c * c for c in n)) or 1.0
                lum = 0.35 + 0.65 * abs(sum(n[a] * depth[a] for a in range(3))) / long
            else:
                lum = 0.8
            triangles.append((z, tri, tuple(min(255, round(c * lum)) for c in face.colour)))
    triangles.sort(key=lambda t: t[0])
    out = []
    for _, tri, (cr, cg, cb) in triangles:
        pts = " ".join(f"{_f(px)},{y(py)}" for px, py in (view.project(p) for p in tri))
        tint = f"#{cr:02x}{cg:02x}{cb:02x}"
        # A stroke of the same tint closes the slits between triangles.
        out.append(f'<polygon fill="{tint}" stroke="{tint}" stroke-width="0.05" '
                   f'points="{pts}"/>')
    return out


def _tint(el, *attributes: str) -> str:
    """SVG colour attributes of an element; nothing for black."""
    if el.colour is None:
        return ""
    return "".join(f' {a}="{el.colour}"' for a in attributes)


def _box(sheet: Sheet) -> tuple[float, float, float, float]:
    """The box (mm) of everything the sheet shows, paper excluded."""
    xs: list[float] = []
    ys: list[float] = []
    for el in sheet.elements:
        if isinstance(el, Segment):
            xs += [el.x1, el.x2]
            ys += [el.y1, el.y2]
        elif isinstance(el, Arc):
            # An arc counts only for what it shows: an angle dimension has
            # some of 2 m radius, a few centimetres long.
            quarter = math.pi / 2
            a0, a1 = (0.0, 3 * quarter) if el.circle else (el.a0, el.a1)
            angles = [a0, a1, *(k * quarter for k in range(math.ceil(a0 / quarter),
                                                         math.floor(a1 / quarter) + 1))]
            xs += [el.cx + el.r * math.cos(t) for t in angles]
            ys += [el.cy + el.r * math.sin(t) for t in angles]
        elif isinstance(el, Polygon):
            xs += [p[0] for p in el.points]
            ys += [p[1] for p in el.points]
        elif isinstance(el, Text):
            xs += [el.x, el.x + 0.7 * el.height * len(el.text)]
            ys += [el.y, el.y + 1.3 * el.height]
        elif isinstance(el, Image):
            xs += [el.x0, el.x1]
            ys += [el.y0, el.y1]
    for view in sheet.views:
        for a in view.edges:
            xs += [p[0] for p in a.points]
            ys += [p[1] for p in a.points]
    if not xs:
        return 0.0, 0.0, sheet.width, sheet.height
    margin = 5.0
    return min(xs) - margin, min(ys) - margin, max(xs) + margin, max(ys) + margin


def _esc(s: str) -> str:
    return (s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;"))


#: AutoCAD colour index of the plain colours a DXF R12 can carry.
_ACI = {1: (255, 0, 0), 2: (255, 255, 0), 3: (0, 255, 0), 4: (0, 255, 255),
        5: (0, 0, 255), 6: (255, 0, 255), 7: (0, 0, 0), 8: (128, 128, 128),
        9: (192, 192, 192)}


def _aci(colour: str | None) -> int:
    """The nearest colour index; 7 (black on paper) for print black."""
    if colour is None:
        return 7
    rgb = tuple(int(colour[i:i + 2], 16) for i in (1, 3, 5))
    return min(_ACI, key=lambda k: sum((a - b) ** 2 for a, b in zip(_ACI[k], rgb, strict=True)))


def _layer(name: str) -> str:
    return re.sub(r"[^A-Z0-9_$-]", "_", name.upper())[:31] or "_"


def _dxf_text(s: str) -> str:
    """Text a cp1252 DXF can hold: other characters as ``\\U+XXXX``."""
    return "".join(c if c.encode("cp1252", "ignore") else f"\\U+{ord(c):04X}"
                   for c in s.replace("\n", " "))


def to_dxf(sheet: Sheet) -> str:
    """The sheet as DXF R12, in millimetres: encode it as cp1252.

    Sheet elements go on layer ``SHEET``, texts on ``TEXT``, each view's
    edges on a layer named after the view, the paper outline on ``PAPER``.
    Colours are the nearest of the nine plain ones; filled shapes
    (arrowheads) become closed outlines.
    """
    g = lambda v: f"{v:.10g}"  # noqa: E731
    out = ["0", "SECTION", "2", "HEADER", "9", "$ACADVER", "1", "AC1009",
           "9", "$DWGCODEPAGE", "3", "ANSI_1252", "9", "$INSUNITS", "70", "4",
           "9", "$EXTMIN", "10", "0", "20", "0", "30", "0",
           "9", "$EXTMAX", "10", g(sheet.width), "20", g(sheet.height),
           "30", "0", "0", "ENDSEC", "0", "SECTION", "2", "ENTITIES"]

    def polyline(points, layer, colour, closed):
        out.extend(["0", "POLYLINE", "8", layer, "62", str(colour), "66", "1",
                    "10", "0", "20", "0", "30", "0", "70", "1" if closed else "0"])
        for x, y in points:
            out.extend(["0", "VERTEX", "8", layer, "10", g(x), "20", g(y), "30", "0"])
        out.extend(["0", "SEQEND", "8", layer])

    w, h = sheet.width, sheet.height
    polyline([(0, 0), (w, 0), (w, h), (0, h)], "PAPER", 8, True)
    for el in sheet.elements:
        c = str(_aci(el.colour))
        if isinstance(el, Segment):
            out.extend(["0", "LINE", "8", "SHEET", "62", c, "10", g(el.x1),
                        "20", g(el.y1), "30", "0", "11", g(el.x2), "21", g(el.y2),
                        "31", "0"])
        elif isinstance(el, Arc):
            out.extend(["0", "CIRCLE" if el.circle else "ARC", "8", "SHEET",
                        "62", c, "10", g(el.cx), "20", g(el.cy), "30", "0",
                        "40", g(el.r)])
            if not el.circle:
                out.extend(["50", g(math.degrees(el.a0)), "51", g(math.degrees(el.a1))])
        elif isinstance(el, Polygon):
            polyline(el.points, "SHEET", c, True)
        elif isinstance(el, Text):
            # The stored point is the bottom of the text box; the baseline
            # sits 0.289 h above it (see to_svg).
            # For a turned text, "above" turns with it.
            lift = 0.289 * el.height
            out.extend(["0", "TEXT", "8", "TEXT", "62", c,
                        "10", g(el.x - lift * math.sin(el.angle)),
                        "20", g(el.y + lift * math.cos(el.angle)), "30", "0",
                        "40", g(el.height), "1", _dxf_text(el.text)])
            if abs(el.angle) > 1e-9:
                out.extend(["50", g(math.degrees(el.angle))])
    for view in sheet.views:
        layer = _layer(view.name)
        for a in view.edges:
            polyline(a.points, layer, 7, False)
    out.extend(["0", "ENDSEC", "0", "EOF"])
    return "\n".join(out) + "\n"
