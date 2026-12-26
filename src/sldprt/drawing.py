"""Read a SolidWorks drawing (``.SLDDRW``) to **look at** it.

A drawing is the same container as a part (:func:`sldprt.open_container`
opens it as is), but nothing it shows is Parasolid. What a sheet shows comes
from three streams, all written **already computed** by SolidWorks: this
module recomputes nothing, it reads them and places them.

``Contents/DisplayLists``
    The sheets' display list: a flat sequence of items
    ``[code u32][type u32][body]``. Types read here:

    ====  ==========================================================
    4     segment: two ``(x, y, z)`` points in metres, then one byte
    2     arc or circle: start, end, centre, normal; a circle if
          start = end (type ``0x65``: the same, inside a symbol glyph)
    6     filled polygon: ``u32`` loops, then per loop ``u32 n`` and
          ``n`` points (dimension arrowheads)
    10    font: height in m (or −1 then ``u32`` points), style bits,
          font name; the code is ``0x62 + 2 × len(name)``
    12    pen: RGB, layer, line type name
    9     (code ``0x3C``) colour of the next text: a table cell's
          ``<FONT color=…>``
    18    text: base point, then the string
    19    symbol ``<MOD-DIAM>``: base point, library, name, then the
          number of glyph items that follow
    ====  ==========================================================

    It also carries, for each **model view**, its matrix: 3×3 rotation,
    translation, scale, and its position on the sheet.

``Contents/VBLists``
    The edges of each view, **in 3D, in the part's frame**, already
    tessellated: ``[body u32][kind u32][n u32][n × (x, y, z)]``, kind
    ``0x321`` edge, ``0x331`` silhouette (older versions write kind 0, some
    of them with ``float32`` points). A view projects them with its matrix: ``sheet = position + scale·(p·R) + t``.
    Edges precede the name of the view they belong to; a section view's
    come under another name (``…-SectionAssembly-1``).

``Contents/Definition``
    Only the order of names, in the body of the stream (which view sits on
    which sheet), and the colours set by hand on sketch entities.

What is **not** read, and :attr:`Drawing.unread` counts instead of hiding:
items of unknown type, centre marks, hatches. OLE images are shown as
SolidWorks keeps them. Dimensions and sketches placed *inside* a view are
read: they are written in sheet coordinates, before their view.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from itertools import pairwise
from pathlib import Path, PureWindowsPath
from struct import pack, unpack_from

from .container import Container, open_container

#: The eight bytes that open a PNG file.
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"

#: Prefix of an MFC UTF-16 CString (the fourth byte is the length).
UTF16 = b"\xff\xfe\xff"

#: Item types of ``DisplayLists`` read here, and the constant codes of those
#: whose code does not vary (text, font and symbol codes vary; their
#: structure identifies them).
LINE, ARC, POLYGON, FONT, PEN, TEXT, SYMBOL = 4, 2, 6, 10, 12, 18, 19
#: The ``(0x3C, 9)`` item that colours the next text.
TINT, TINT_CODE = 9, 0x3C
CODES = {LINE: 0x50, ARC: 0x80, POLYGON: 0x78, FONT: 0x7E, PEN: 0x4E}
#: The type of an arc inside a symbol **glyph**: same code, same body.
GLYPH_ARC = 0x65

#: The ``<MOD-…>`` symbols rendered as characters. Others stay drawn by
#: their glyph, which the file also carries.
SYMBOLS = {"DIAM": "Ø", "PM": "±", "DEG": "°"}
#: Those rendered as characters only for lack of a glyph, which older
#: versions do not write: counterbore, depth, perpendicularity, parallelism.
SYMBOLS_WITHOUT_GLYPH = {("HOLE", "SPOT"): "⌴", ("HOLE", "DEPTH"): "↧",
                        ("IGTOL", "PERP"): "⟂", ("IGTOL", "PARA"): "∥"}

#: Edge kinds of ``VBLists``; older versions write 0 for an edge.
EDGE, SILHOUETTE, OLD_EDGE = 0x321, 0x331, 0
#: Seen on a few edges of a file whose points are in single precision.
OLD_EDGE_1 = 1
#: A third kind of visible edge, with the same record body. What sets it
#: apart from a 0x321 edge is not established.
EDGE_301 = 0x301
#: A fourth, also visible outside a shaded view (the outline of a faucet
#: lever, cabinet_bath); a shaded view writes it for edges it hides.
EDGE_311 = 0x311
#: A fifth: the outline and holes of the top view of foodprocessor.
EDGE_323 = 0x323

#: Offset, after a view's matrix, of the record that repeats its position.
COMPANION = 410
#: How far back to look for the view of a distant companion record.
LOOK_BACK = 8192
IDENTITY = pack("<9d", 1, 0, 0, 0, 1, 0, 0, 0, 1)
IDENTITY_ROTATION = ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))

#: After a view's matrix, the byte of its display mode (``swDisplayMode_e``),
#: and the one that says whether a shaded view keeps its edges.
MODE_BYTE, EDGES_BYTE = 211, 227
#: ``swDisplayMode_e.swSHADED``.
SHADED = 3
#: The "hidden lines removed" mode (``swDisplayMode_e``).
HIDDEN_REMOVED = 2

#: Beyond this, a coordinate in metres is not a coordinate.
LIMIT_M = 100.0

#: A font point, in metres: the one the DXF export applies.
POINT_M = 0.0254 / 96

#: Style bits of a font item, ``u32`` at +28.
BOLD, ITALIC = 0x08, 0x01


@dataclass
class Segment:
    x1: float
    y1: float
    x2: float
    y2: float
    name: str
    #: ``#rrggbb``, or ``None`` for print black.
    colour: str | None = None
    #: The line type the pen names, ``None`` for a continuous stroke.
    line_type: str | None = None


@dataclass
class Arc:
    """An arc from ``a0`` to ``a1`` (radians, counter-clockwise)."""

    cx: float
    cy: float
    r: float
    a0: float
    a1: float
    circle: bool
    name: str
    colour: str | None = None
    line_type: str | None = None


@dataclass
class Polygon:
    points: list[tuple[float, float]]
    name: str
    colour: str | None = None


@dataclass
class Text:
    """A text: ``(x, y)`` the bottom-left of its box, ``height`` its font's."""

    x: float
    y: float
    height: float
    text: str
    name: str
    colour: str | None = None
    font: str | None = None
    bold: bool = False
    italic: bool = False
    #: The text direction, in radians from the sheet's x axis: π/2 for the
    #: dimension of a vertical edge.
    angle: float = 0.0


@dataclass
class Image:
    """An image placed on the sheet (an OLE object), rendered as SolidWorks
    kept it: ``(x0, y0)`` bottom-left corner, ``(x1, y1)`` top-right corner,
    in mm."""

    x0: float
    y0: float
    x1: float
    y1: float
    png: bytes
    name: str
    colour: str | None = None


@dataclass
class Polyline:
    """A view edge projected on the sheet."""

    points: list[tuple[float, float]]
    body: int
    silhouette: bool
    name: str


@dataclass
class ShadedFace:
    """A face of the display mesh: triangles in metres, in the part's frame;
    one normal per vertex when the file writes them."""

    triangles: list[tuple[tuple[float, float, float], ...]]
    normals: list[tuple[tuple[float, float, float], ...]] | None
    colour: tuple[int, int, int]


@dataclass
class View:
    name: str
    scale: float
    position: tuple[float, float]
    #: ``None`` for a projected view that keeps no rotation of its own.
    rotation: tuple[tuple[float, float, float], ...] | None
    translation: tuple[float, float, float]
    edges: list[Polyline] = field(default_factory=list)
    #: The stored display mode (``swDisplayMode_e``): 2 hidden lines
    #: removed, 3 shaded; 0 if it was not read.
    mode: int = 0
    #: Does a shaded view also show its edges?
    with_edges: bool = True
    #: For a shaded view: the faces of its part's display mesh, in the part's
    #: frame, with their colour.
    shading: list[ShadedFace] = field(default_factory=list)
    #: For a detail view: its circle on the sheet, ``(cx, cy, r)`` in mm,
    #: beyond which it shows nothing.
    circle: tuple[float, float, float] | None = None

    @property
    def shaded(self) -> bool:
        return self.mode == SHADED

    def project(self, p) -> tuple[float, float]:
        """A point of the part (m) on the sheet (mm)."""
        r = self.rotation
        q = [p[0] * r[0][j] + p[1] * r[1][j] + p[2] * r[2][j] for j in range(2)]
        return (
            1000 * (self.position[0] + self.scale * q[0] + self.translation[0]),
            1000 * (self.position[1] + self.scale * q[1] + self.translation[1]),
        )


@dataclass
class Sheet:
    name: str
    width: float
    height: float
    active: bool
    elements: list = field(default_factory=list)
    views: list[View] = field(default_factory=list)


@dataclass
class Drawing:
    sheets: list[Sheet]
    #: What was seen but not read, by reason: nothing is silently dropped.
    unread: dict[str, int] = field(default_factory=dict)

    @property
    def active(self) -> Sheet:
        return next((f for f in self.sheets if f.active), self.sheets[0])


class DrawingError(ValueError):
    """The file is not a drawing this module can read."""


#: The :attr:`Drawing.unread` reason for centre marks. The value means "at
#: least one": the class is declared once, whatever the number of marks.
CENTRE_MARK = "centre marks (Definition, not decoded)"


# --- low-level reading --------------------------------------------------------


def _doubles(d: bytes, at: int, n: int) -> tuple[float, ...] | None:
    if at + 8 * n > len(d):
        return None
    v = unpack_from(f"<{n}d", d, at)
    if all(math.isfinite(x) and abs(x) < LIMIT_M for x in v):
        return v
    return None


def _simple_end(d: bytes, at: int) -> bool:
    """What closes an edge whose points are in single precision:
    ``ff×4 00×8 [layer] ff×4 [colour]``. The layer is −1 or a small
    integer; the colour −1 or a ``COLORREF``."""
    if at + 24 > len(d) or not d.startswith(b"\xff" * 4 + bytes(8), at):
        return False
    layer, empty, colour = unpack_from("<3I", d, at + 12)
    return (empty == NO_BODY and (layer == NO_BODY or layer < 4096)
            and (colour == NO_BODY or colour < 1 << 24))


def _section_copy(vb: bytes, end: int) -> tuple[int, int] | None:
    """``(start, n)`` of the ``n`` edges that follow a group name ending at
    ``end``: 16 null bytes, a ``u32``, ``n``, four ``ff`` bytes. They are the
    section's hatching, which its group already carries."""
    if (end + 28 > len(vb) or vb[end:end + 16] != bytes(16)
            or vb[end + 24:end + 28] != b"\xff" * 4):
        return None
    flag, n = unpack_from("<2I", vb, end + 16)
    return (end + 28, n) if flag <= 1 and 0 < n < 100_000 else None


def _floats(d: bytes, at: int, n: int) -> tuple[float, ...] | None:
    """``n`` single-precision floats, the points of an edge; ``None`` if what
    follows is not the end of such a record: one byte, 18 more bytes if it
    is 1, the kind of the exact curve (0: none), for a curve its number of
    ``double`` and those ``double``, 12 bytes, and the end that
    :func:`_simple_end` recognises."""
    end = at + 4 * n
    if end >= len(d) or d[end] > 1:
        return None
    after = end + 1 + 18 * d[end]
    if after + 8 > len(d):
        return None
    curve, doubles = unpack_from("<2I", d, after)
    after += 8 + 8 * doubles if curve else 4
    if curve > 2 or not _simple_end(d, after + 12):
        return None
    v = unpack_from(f"<{n}f", d, at)
    return v if all(math.isfinite(x) and abs(x) < LIMIT_M for x in v) else None


def _cstring(d: bytes, at: int) -> tuple[str, int] | None:
    if d[at : at + 3] != UTF16 or at + 4 > len(d):
        return None
    n = d[at + 3]
    end = at + 4 + 2 * n
    if end > len(d):
        return None
    try:
        return d[at + 4 : end].decode("utf-16-le"), end
    except UnicodeDecodeError:
        return None


def _mm(v: float) -> float:
    return 1000.0 * v


# --- DisplayLists: the sheets' primitives ---------------------------------------


def _line(d, at, name):
    v = _doubles(d, at, 6)
    if v is None:
        return None
    return Segment(_mm(v[0]), _mm(v[1]), _mm(v[3]), _mm(v[4]), name)


def _arc(d, at, name):
    v = _doubles(d, at, 12)
    if v is None:
        return None
    (sx, sy, _), (ex, ey, _), (cx, cy, _), (nx, ny, nz) = (
        v[0:3], v[3:6], v[6:9], v[9:12])
    if abs(nx * nx + ny * ny + nz * nz - 1) > 1e-6:
        return None
    r = math.hypot(sx - cx, sy - cy)
    if r <= 0:
        return None
    a0, a1 = math.atan2(sy - cy, sx - cx), math.atan2(ey - cy, ex - cx)
    if nz < 0:  # clockwise: made counter-clockwise
        a0, a1 = a1, a0
    circle = math.hypot(sx - ex, sy - ey) < 1e-12
    if circle:
        a1 = a0 + 2 * math.pi
    elif a1 <= a0:
        a1 += 2 * math.pi
    return Arc(_mm(cx), _mm(cy), _mm(r), a0, a1, circle, name)


def _polygon(d, at, name):
    if at + 8 > len(d):
        return None
    loops, n = unpack_from("<II", d, at)
    if loops != 1 or not 2 <= n <= 1000:
        return None
    v = _doubles(d, at + 8, 3 * n)
    if v is None:
        return None
    return Polygon([(_mm(v[3 * i]), _mm(v[3 * i + 1])) for i in range(n)], name)


def _font(d, at):
    """``(height, name, style)`` of a font: height in m, or −1 followed by a
    ``u32`` of points; style at +28; name at +32."""
    v = _doubles(d, at, 1)
    read_ = _cstring(d, at + 32)
    if v is None or read_ is None or at + 32 > len(d):
        return None
    h = v[0]
    if h == -1.0:
        h = unpack_from("<I", d, at + 8)[0] * POINT_M
    if not 0 < h < 1:
        return None
    return h, read_[0] or None, unpack_from("<I", d, at + 28)[0]


def _pen(d, at):
    """``(r, g, b, layer)`` of a pen: RGB then a zero byte, two zero bytes,
    ``f32 −1``, ``i32`` layer (−1: none), four zero bytes, line type name."""
    if at + 22 > len(d) or d[at + 3] != 0 or _cstring(d, at + 18) is None:
        return None
    layer = unpack_from("<i", d, at + 10)[0]
    return d[at], d[at + 1], d[at + 2], layer >= 0


def _text_tint(d, at):
    """``#rrggbb`` of a text colour item: ``i32 −2``, ``u32 0x0B``, RGB, ``00``."""
    if at + 16 > len(d) or d[at + 11] != 0:
        return None
    mark, kind = unpack_from("<iI", d, at)
    if (mark, kind) != (-2, 0x0B):
        return None
    return "#{:02x}{:02x}{:02x}".format(*d[at + 8 : at + 11])


def _symbol(d, at):
    """``(x, y, library, name, n, end, angle)`` of a ``<MOD-DIAM>`` symbol:
    base point, the angle at +28, the library at +44, the name, then
    ``u32 n``, the number of glyph items that follow."""
    v = _doubles(d, at, 3)
    lib = _cstring(d, at + 44)
    if v is None or lib is None or not lib[0]:
        return None
    name = _cstring(d, lib[1])
    if name is None or not name[0] or name[1] + 4 > len(d):
        return None
    angle = unpack_from("<d", d, at + 28)[0]
    if not (math.isfinite(angle) and abs(angle) <= 2 * math.pi + 1e-9):
        angle = 0.0
    n = unpack_from("<I", d, name[1])[0]
    if n > 64:
        # Older versions do not write this number: the next item, a text, a
        # symbol or a pen, comes at once.
        if (n > 0x400 or name[1] + 8 > len(d)
                or unpack_from("<I", d, name[1] + 4)[0] not in (TEXT, SYMBOL, PEN)):
            return None
        return _mm(v[0]), _mm(v[1]), lib[0], name[0], 0, name[1], angle
    return _mm(v[0]), _mm(v[1]), lib[0], name[0], n, name[1] + 4, angle


def _explicit_colours(defn: bytes) -> set[tuple[int, int, int]]:
    """The colours set by hand on sketch entities, read in ``Definition``."""
    out = set()
    for m in re.finditer(rb"\xff\xff\x1f\x00\x03(.)(.)(.)\x00", defn, re.S):
        out.add((m[1][0], m[2][0], m[3][0]))
    return out


def _text(d, at, height, name):
    """Base point, then the string 12 or 16 bytes further, then ``u16``,
    ``u32 n`` (as many as characters) and ``n`` floats."""
    v = _doubles(d, at, 3)
    if v is None:
        return None
    for gap in (36, 40):
        read_ = _cstring(d, at + gap)
        if read_ is None:
            continue
        text, end = read_
        if end + 6 <= len(d) and unpack_from("<I", d, end + 2)[0] in (len(text), 0):
            # At 40 bytes, a double sits between the point and the string:
            # the text angle, in radians.
            angle = unpack_from("<d", d, at + 28)[0] if gap == 40 else 0.0
            if not (math.isfinite(angle) and abs(angle) <= 2 * math.pi + 1e-9):
                angle = 0.0
            return Text(_mm(v[0]), _mm(v[1]), _mm(height or 0.0035),
                         text.strip(), name, angle=angle)
    return None


def _sheets(d: bytes) -> list[tuple[int, str, float, float]]:
    """Sheet headers: a name preceded by (height, width) in m.

    Returns ``(offset, name, width_mm, height_mm)`` in stream order.
    """
    out = []
    for m in re.finditer(re.escape(UTF16), d):
        at = m.start()
        read_ = _cstring(d, at)
        if read_ is None or not read_[0] or at < 16:
            continue
        h, w = unpack_from("<2d", d, at - 16)
        # A sheet's shorter side exceeds 5 cm: "MOD" headers 10 mm wide, which
        # are not sheets, hid the views before them (bolt-assembly in the
        # SolidWorks samples).
        if 0.05 <= min(h, w) and max(h, w) < 10 and read_[0][0].isprintable():
            if read_[0].startswith("<"):  # "<Default>_Display State"
                continue
            out.append((at, read_[0], _mm(w), _mm(h)))
    return out


def _modes(d: bytes, i: int, view: View) -> View:
    """A view's display mode, read in its header."""
    if i + EDGES_BYTE < len(d):
        view.mode = d[i + MODE_BYTE]
        view.with_edges = view.mode != SHADED or d[i + EDGES_BYTE] == 1
    return view


def _views(d: bytes) -> list[tuple[int, View]]:
    """Model views: nine orthonormal doubles, t, scale, position."""
    out = []
    for i in range(len(d) - 122):
        r = unpack_from("<9d", d, i)
        if not all(math.isfinite(x) and abs(x) <= 1.000001 for x in r):
            continue
        rows = (r[0:3], r[3:6], r[6:9])
        if any(abs(sum(a * a for a in row) - 1) > 1e-5 for row in rows):
            continue
        if any(abs(sum(a * b for a, b in zip(rows[p], rows[q], strict=True))) > 1e-5
               for p, q in ((0, 1), (0, 2), (1, 2))):
            continue
        t = unpack_from("<3d", d, i + 72)
        s = unpack_from("<d", d, i + 96)[0]
        pos = unpack_from("<2d", d, i + 106)
        if not (0 < s < 1e4 and all(0 <= p < 10 for p in pos)
                and all(math.isfinite(x) and abs(x) < 10 for x in t)):
            continue
        out.append((i, _modes(d, i, View("", s, pos, rows, t))))
    # A view whose rotation is the identity does not write it: the space
    # serves something else. Its scale, translation and position are there,
    # the position repeated by the record that follows.
    # The companion usually follows the view by 410 bytes; for a detail
    # view, from further (3 098 on mobile gantry): we then look back for the
    # view whose position is, to the byte, the one it repeats.
    seen = {i for i, _ in out}
    j = d.find(IDENTITY)
    while j >= 0:
        if j + 96 <= len(d):
            repeated = unpack_from("<2d", d, j + 80)
            for i in (j - COMPANION, *range(j - COMPANION - 1, max(j - LOOK_BACK, -1), -1)):
                if i < 0 or i in seen or i + 122 > len(d):
                    continue
                pos = unpack_from("<2d", d, i + 106)
                if not all(abs(a - b) < 1e-9 for a, b in zip(repeated, pos, strict=True)):
                    continue
                t = unpack_from("<3d", d, i + 72)
                s = unpack_from("<d", d, i + 96)[0]
                # Far from the companion, its scale must match too, and the
                # position must be one no view already read carries.
                if i != j - COMPANION and (
                        j + 112 > len(d) or abs(unpack_from("<d", d, j + 104)[0] - s) > 1e-12
                        or any(abs(v.position[0] - pos[0]) < 1e-9
                               and abs(v.position[1] - pos[1]) < 1e-9 for _, v in out)):
                    continue
                # A detail view may have its position off the sheet (mobile
                # gantry: y = −182.7 mm, for the API too); near the companion,
                # a negative position is that of a view not placed (2012-sm:
                # x < 0, y = 0).
                bounds = (0, 10) if i == j - COMPANION else (-10, 10)
                if (0 < s < 1e4 and all(bounds[0] < p < bounds[1] for p in pos)
                        and all(math.isfinite(x) and abs(x) < 10 for x in t)):
                    out.append((i, _modes(d, i, View("", s, pos, IDENTITY_ROTATION, t))))
                    seen.add(i)
                    break
        j = d.find(IDENTITY, j + 1)
    return sorted(out, key=lambda x: x[0])


def _hex(r: int, g: int, b: int) -> str | None:
    return None if (r, g, b) == (0, 0, 0) else f"#{r:02x}{g:02x}{b:02x}"


def _primitives(d: bytes, start: int, unread: dict,
                explicit: frozenset = frozenset()) -> list[tuple[int, object]]:
    out = []
    height = font = colour = line_type = None
    style = 0
    textpen = None  # the raw pen colour: a text takes it as is
    tint = None  # a table cell's colour, for the next text
    glyph = 0  # glyph items of a symbol rendered as a character, to skip
    i = start
    n = len(d) - 8
    while i < n:
        code, kind = unpack_from("<II", d, i)
        body = i + 8
        name = f"E{i}"
        el = None
        if kind == LINE and code == CODES[LINE]:
            el = _line(d, body, name)
        elif kind in (ARC, GLYPH_ARC) and code == CODES[ARC]:
            el = _arc(d, body, name)
        elif kind == POLYGON and code == CODES[POLYGON]:
            el = _polygon(d, body, name)
        elif kind == FONT and 0x40 <= code <= 0x400:
            read_ = _font(d, body)
            if read_ is not None:
                height, font, style = read_
                i = body + 8
                continue
        elif kind == PEN and 0x40 <= code <= 0x400:
            # The code follows the length of the line type name:
            # 0x3A + 2 × len; 0x4E is CONTINUOUS.
            read_ = _pen(d, body)
            line_type_name = _cstring(d, body + 18) if read_ is not None else None
            if line_type_name is not None and code == 0x3A + 2 * len(line_type_name[0]):
                r, g, b, layer = read_
                line_type = None if line_type_name[0] == "CONTINUOUS" else line_type_name[0]
                # A pen's RGB is the colour **on screen**: an under-defined
                # sketch shows blue though nobody chose it. Only a colour set
                # by hand (``Definition``) or a layer's colour counts.
                visible = layer or (r, g, b) in explicit
                colour = _hex(r, g, b) if visible else None
                # Texts have no status colour: a note's ``<FONT color=…>``
                # arrives as a pen.
                textpen = _hex(r, g, b)
                i = body + 18
                continue
        elif kind == TINT and code == TINT_CODE:
            read_ = _text_tint(d, body)
            if read_ is not None:
                tint = read_
                i = body + 16
                continue
        elif kind == SYMBOL and 0x40 <= code <= 0x400:
            read_ = _symbol(d, body)
            if read_ is not None:
                x, y, lib, sym, k, end, angle = read_
                sign = SYMBOLS.get(sym) if lib == "MOD" else None
                if sign is None and not k:
                    sign = SYMBOLS_WITHOUT_GLYPH.get((lib, sym))
                if sign:
                    out.append((i, Text(x, y, _mm(height or 0.0035),
                                         sign, name,
                                         tint or textpen, font,
                                         bool(style & BOLD),
                                         bool(style & ITALIC), angle)))
                    tint = None
                    glyph = k
                else:
                    reason = f"symbol <{lib}-{sym}> (drawn by its glyph)"
                    unread[reason] = unread.get(reason, 0) + 1
                i = end
                continue
        elif kind == TEXT and 0x40 <= code <= 0x400:
            el = _text(d, body, height, name)
            if el is not None:
                el.font = font
                el.bold, el.italic = bool(style & BOLD), bool(style & ITALIC)
        if el is not None:
            if isinstance(el, Text):
                el.colour, tint = tint or textpen, None
            else:
                el.colour = colour
                if not isinstance(el, Polygon):
                    el.line_type = line_type
            if glyph and not isinstance(el, Text):
                glyph -= 1
            else:
                out.append((i, el))
            i = body + 8
            continue
        i += 1
    return out


# --- VBLists: the views' edges -----------------------------------------------

VIEW_NAME = re.compile(r"@(Drawing View\d+)$")


#: The body of an edge record that names none.
NO_BODY = 0xFFFFFFFF


def _named_view(name: str, views) -> str | None:
    """The view a ``VBLists`` name belongs to (``cube-1@Drawing View1``): one
    of the names read in ``Definition``, whatever its language, or an
    English one."""
    end = name.rpartition("@")[2]
    if end in views:
        return end
    m = VIEW_NAME.search(name)
    return m.group(1) if m else None


def _edges(vb: bytes, views=()) -> list[tuple[str | None, str, list]]:
    """``[(view name or None, raw name, [(offset, body, kind, 3D points)…])…]``.

    Edges precede the name they belong to (``cube-1@Drawing View1``) in
    the stream; a name that is not a view's (a section's, a component's)
    gives ``None``. ``views``: the view names of ``Definition``
    (:func:`_named_view`).
    """
    names = []
    copies: dict[int, int] = {}  # where a copy starts, how many edges
    for m in re.finditer(re.escape(UTF16), vb):
        read_ = _cstring(vb, m.start())
        if read_ and "@" in read_[0] and read_[0].isprintable():
            names.append((m.start(), _named_view(read_[0], views), read_[0]))
            copy = _section_copy(vb, read_[1])
            if copy:
                copies[copy[0]] = copy[1]
    # Kind 0 only in a file that has no edge of the current kinds: in one
    # that has, it also matches bytes that are not an edge. It is read in
    # single precision first, which the end of the record proves: read as
    # double, those points give edges shorter than a micron.
    for kinds, first_body, read, size in (
            ((EDGE, SILHOUETTE, EDGE_301, EDGE_311, EDGE_323), 0, _doubles, 24),
            ((OLD_EDGE, OLD_EDGE_1), 1, _floats, 12),
            ((OLD_EDGE,), 1, _doubles, 24)):
        packets = [(name, raw, []) for _, name, raw in names]
        found = False
        i, n, to_skip = 0, len(vb) - 12, 0
        while i < n:
            body, kind, k = unpack_from("<III", vb, i)
            # A body of −1 (0xFFFFFFFF) carries the two longest edges of the
            # cropped view of `chair`.
            if (kind in kinds and (first_body <= body < 4096 or body == NO_BODY)
                    and 1 <= k < 500_000):
                pts = read(vb, i + 12, 3 * k)
                if pts is not None:
                    found = True
                    if read is _floats:
                        to_skip = copies.get(i, to_skip)
                        if to_skip:
                            to_skip -= 1
                            i += 12 + size * k
                            continue
                    j = next((x for x, (at, _, _) in enumerate(names) if at > i), None)
                    if j is not None:
                        packets[j][2].append(
                            (i, body, kind,
                             [pts[3 * a : 3 * a + 3] for a in range(k)]))
                    i += 12 + size * k
                    continue
            i += 1
        if found:
            break
    # A record of body 0 closes its view's edges: those after it, before the
    # name, belong to the next view.
    cut = []
    for name, raw, packet in packets:
        k = next((x for x, r in enumerate(packet) if r[1] == 0 and r[2]), None)
        if k is None:
            cut.append((name, raw, packet))
        else:
            cut += [(name, raw, packet[:k]), (None, "", packet[k + 1:])]
    return cut


def _attach(groups: list, view_order: list[str], unread: dict,
               raw_names: dict[str, str] | None = None) -> dict[str, list]:
    """Each view's edges, by its name, from the groups of ``_edges``.

    A group named after its view belongs to it. A group under another name
    (a section, an assembly component) goes to the view that follows the
    previous group's — to the first view if there is none.
    """
    edges: dict[str, list] = {}
    previous, section = None, None
    for name, raw, packet in groups:
        # An assembly view names its groups after its components
        # (``leg-2@mobile gantry``), once per body: only the first carries
        # edges, the others are empty and do not count.
        if name is None and not packet:
            continue
        # An assembly section writes one group per cut component, all under
        # the same prefix (``faucet-1@cabinet_bath-SectionAssembly-1/``).
        m = ASSEMBLY_SECTION.match(raw)
        if name is None and m and m.group() == section:
            name = previous
        section = m.group() if m else None
        if name is None and (previous is None or previous in view_order):
            k = 0 if previous is None else view_order.index(previous) + 1
            name = view_order[k] if k < len(view_order) else None
        if name is None:
            unread["edges of no known view"] = unread.get(
                "edges of no known view", 0) + len(packet)
            continue
        edges.setdefault(name, []).extend(packet)
        if raw_names is not None:
            raw_names.setdefault(name, raw)
        previous = name
    return edges


#: The name of a detail circle in ``Definition`` (UTF-16), and the distance
#: from that name to the point (m) of its letter on the sheet.
DETAIL_CIRCLE = re.compile(re.escape("Detail Circle".encode("utf-16-le"))
                           + rb"(?:[0-9]\x00)+")
DETAIL_CIRCLE_LETTER = 177
#: How far beyond its radius a circle's letter may be (mm).
DETAIL_CIRCLE_MARGIN = 15.0


def _detail_circles(definition: bytes) -> list[tuple[float, float]]:
    """The point (mm) of each detail circle's letter, in ``Definition``
    order."""
    out = []
    for m in DETAIL_CIRCLE.finditer(definition):
        at = m.start() + DETAIL_CIRCLE_LETTER
        if at + 16 <= len(definition):
            x, y = unpack_from("<2d", definition, at)
            if all(math.isfinite(v) and 1e-6 < v < 10 for v in (x, y)):
                out.append((_mm(x), _mm(y)))
    return out


def _same_rotation(a: View, b: View) -> bool:
    return all(abs(x - y) < 1e-9 for ra, rb in zip(a.rotation, b.rotation, strict=True)
               for x, y in zip(ra, rb, strict=True))


def _details(places: list, definition: bytes, unread: dict) -> dict[str, str]:
    """Pairs each detail circle with its parent view and its detail view;
    returns ``{detail view: parent view}``.

    The k-th circle of ``Definition`` goes to the k-th detail view; it is
    the full circle of the sheet nearest its letter. Its parent is the view
    of its sheet nearest to it; the detail view, the first view still free
    that has the parent's rotation and another scale. Its stored transform
    already places what it shows (SolidWorks PDF); its circle is the
    parent's, carried from one projection to the other:
    ``(c − o_parent)·k + o_detail``, ``o`` the part's origin.
    """
    circles = [(el, f) for f in {id(f): f for _, f in places}.values()
               for el in f.elements if isinstance(el, Arc) and el.circle]
    rotated = [(v, f) for v, f in places if v.rotation is not None]
    parents: dict[str, str] = {}
    for letter in _detail_circles(definition):
        el = min((el for el, _ in circles), default=None,
                 key=lambda el: math.dist((el.cx, el.cy), letter))
        if el is not None and math.dist((el.cx, el.cy), letter) > el.r + DETAIL_CIRCLE_MARGIN:
            el = None
        if el is None:
            unread["detail circle not found"] = unread.get(
                "detail circle not found", 0) + 1
            continue
        sheet = next(f for e, f in circles if e is el)
        on_sheet = [v for v, f in rotated if f is sheet and v.name not in parents]
        if not on_sheet:
            continue
        parent = min(on_sheet, key=lambda v: math.dist(_mm_pt(v.position), (el.cx, el.cy)))
        detail = next((v for v, _ in rotated if v is not parent and v.name not in parents
                       and v.name not in parents.values() and _same_rotation(v, parent)
                       and abs(v.scale - parent.scale) > 1e-12), None)
        if detail is None:
            unread["detail circle without a view"] = unread.get(
                "detail circle without a view", 0) + 1
            continue
        k = detail.scale / parent.scale
        om, od = parent.project((0, 0, 0)), detail.project((0, 0, 0))
        detail.circle = ((el.cx - om[0]) * k + od[0], (el.cy - om[1]) * k + od[1],
                         k * el.r)
        parents[detail.name] = parent.name
    return parents


def _mm_pt(p) -> tuple[float, float]:
    return (_mm(p[0]), _mm(p[1]))


def _clip(q: list, circle: tuple[float, float, float]) -> list[list]:
    """The pieces of a polyline that fall inside a circle."""
    cx, cy, r = circle
    inside = lambda p: math.dist(p, (cx, cy)) <= r  # noqa: E731
    clipped, current = [], []
    for a, b in pairwise(q):
        dx, dy = b[0] - a[0], b[1] - a[1]
        fx, fy = a[0] - cx, a[1] - cy
        A, B, C = dx * dx + dy * dy, 2 * (fx * dx + fy * dy), fx * fx + fy * fy - r * r
        ts = [0.0, 1.0]
        if A > 0 and B * B - 4 * A * C > 0:
            square_root = math.sqrt(B * B - 4 * A * C)
            ts += [t for t in ((-B - square_root) / (2 * A), (-B + square_root) / (2 * A)) if 0 < t < 1]
        ts.sort()
        for t0, t1 in pairwise(ts):
            p0 = (a[0] + t0 * dx, a[1] + t0 * dy)
            p1 = (a[0] + t1 * dx, a[1] + t1 * dy)
            if inside(((p0[0] + p1[0]) / 2, (p0[1] + p1[1]) / 2)):
                if not current:
                    current = [p0]
                current.append(p1)
            elif current:
                clipped.append(current)
                current = []
    if current:
        clipped.append(current)
    return [m for m in clipped if len(m) > 1]


#: The name of an assembly view's group: ``leg-2@mobile gantry``,
#: ``hinge_assy-1@vanity_assembly/pin-1@hinge_assy``.
ASSEMBLY_GROUP = re.compile(r"^.+?-\d+@([^/@]+)(?:/|$)")


def _assembly_of(raw: str, views=()) -> str | None:
    """The assembly a view shows, from the name of its first group."""
    m = ASSEMBLY_GROUP.match(raw)
    if not m or _named_view(raw, views) or "-SectionAssembly-" in m.group(1):
        return None
    return m.group(1).lower()


def _place(asm, meshes: dict[str, list[ShadedFace]],
            by_configuration: dict | None = None) -> list[ShadedFace]:
    """The mesh of each visible component of an assembly, placed by the
    matrix the assembly writes; its colours are those the drawing keeps for
    its part, grey if it keeps none."""
    out = []
    for c in asm.components:
        if c.hidden or c.suppressed:
            continue
        r = c.matrix
        rotate = lambda n, r=r: tuple(  # noqa: E731
            n[0] * r[j] + n[1] * r[3 + j] + n[2] * r[6 + j] for j in range(3))
        part = PureWindowsPath(c.file).stem.lower()
        base = ((by_configuration or {}).get((part, c.configuration))
                or meshes.get(part))
        if base:
            for f in base:
                out.append(ShadedFace(
                    [tuple(c.place(p) for p in t) for t in f.triangles],
                    None if f.normals is None
                    else [tuple(rotate(n) for n in t) for t in f.normals],
                    f.colour))
        else:
            out.extend(ShadedFace([tuple(c.place(p) for p in t) for t in tris],
                                  None, (200, 200, 200)) for tris in c.faces)
    return out


# --- the display mesh (shaded views) --------------------------------------------

#: The headers of a mesh face: its triangle strips, then its vertices and
#: normals — the format of an assembly's ``FaceTessellations``, which
#: ``VBLists`` takes up.
STRIPS = (4, 8, 2)
POINTS = (12, 100, 2)
#: What precedes a face's "appearance" field: an MFC back-reference (2
#: bytes) to the appearance it takes, 0 if none, or a new object.
APPEARANCE_FIELD = bytes.fromhex("01000000ffffffff")
#: The class of a break line: the drawing has a broken view.
BREAK_LINE = b"moBreakLine_c"
#: The class a drawing with a cropped view declares (`chair`); such a view
#: also writes its edges flat.
CROPPING = b"moDetailCircle_c"
#: The prefix of a component's name cut by an assembly section.
ASSEMBLY_SECTION = re.compile(r"^.*?-SectionAssembly-\d+/")
#: The path of a part, which opens its mesh in ``VBLists``.
PART_PATH = re.compile(r"\.sldprt$", re.I)
#: A view's name preceded by its part's: ``cube-1@Drawing View1``.
PART_VIEW = re.compile(r"^(.*)-\d+@[^@]+$")


def _mesh_faces(vb: bytes, start: int, end: int) -> list[tuple]:
    """``[(offset, end, triangles, normals)]`` of the faces between two
    offsets; strips alternate their winding, as in an assembly."""
    out = []
    i = start
    while i < end - 16:
        if unpack_from("<3I", vb, i) != STRIPS:
            i += 1
            continue
        k = unpack_from("<I", vb, i + 12)[0]
        if not 1 <= k <= 100_000 or i + 16 + 4 * k + 16 > len(vb):
            i += 1
            continue
        lengths = unpack_from(f"<{k}I", vb, i + 16)
        n = sum(lengths)
        j = i + 16 + 4 * k
        if min(lengths) < 3 or unpack_from("<4I", vb, j) != (*POINTS, n):
            i += 1
            continue
        if j + 16 + 12 * n > len(vb):
            break
        v = unpack_from(f"<{3 * n}f", vb, j + 16)
        pts = [v[3 * a : 3 * a + 3] for a in range(n)]
        j += 16 + 12 * n
        nv = None
        if j + 16 + 12 * n <= len(vb) and unpack_from("<4I", vb, j) == (*POINTS, n):
            w = unpack_from(f"<{3 * n}f", vb, j + 16)
            nv = [w[3 * a : 3 * a + 3] for a in range(n)]
            j += 16 + 12 * n
        tris, norms = [], []
        o = 0
        for L in lengths:
            for a in range(L - 2):
                t = ((o + a, o + a + 1, o + a + 2) if a % 2 == 0
                     else (o + a + 1, o + a, o + a + 2))
                tris.append(tuple(pts[x] for x in t))
                if nv is not None:
                    norms.append(tuple(nv[x] for x in t))
            o += L
        out.append((i, j, tris, norms if nv is not None else None))
        i = j
    return out


def _appearance_colour(vb: bytes, a: int, b: int):
    """The colour of the first appearance written between two offsets: its
    name (``defaultplastic``…) is followed by a byte 2 or 3, then the three
    bytes of the colour."""
    for m in re.finditer(re.escape(UTF16), vb[a:b]):
        read_ = _cstring(vb, a + m.start())
        if read_ and read_[0] and read_[1] + 4 <= b and vb[read_[1]] in (2, 3):
            return tuple(vb[read_[1] + 1 : read_[1] + 4])
    return None


def _meshes(vb: bytes, unread: dict,
               by_configuration: dict | None = None) -> dict[str, list[ShadedFace]]:
    """``{part (file name without extension, lower case): faces}``.

    ``by_configuration`` also receives ``{(part, configuration): faces}``:
    in an assembly view, each instance writes its mesh followed by its
    configuration (cabinet_bath: two mouldings ``long``, two ``short``).

    Each part opens its mesh with its path; its faces follow, up to the next
    path. A face's colour is its own appearance, or the part's. An
    appearance already written comes back through an MFC back-reference: its
    number is the one taken up by the face that follows its creation; a
    reference that cannot be resolved is counted.
    """
    paths = []
    for m in re.finditer(re.escape(UTF16), vb):
        read_ = _cstring(vb, m.start())
        if read_ and PART_PATH.search(read_[0]):
            paths.append((m.start(), PureWindowsPath(read_[0]).stem.lower()))
    if not paths:
        return {}
    out: dict[str, list[ShadedFace]] = {}
    defaults: dict[str, tuple[int, int, int]] = {}
    bounds = [a for a, _ in paths] + [len(vb)]
    for x, (start, part) in enumerate(paths):
        faces = _mesh_faces(vb, start, bounds[x + 1])
        if not faces:
            continue
        strings = []
        for m in re.finditer(re.escape(UTF16), vb[start:faces[0][0]]):
            read_ = _cstring(vb, start + m.start())
            strings.append(read_[0] if read_ else None)
        # Path, two empty strings, description, configuration: the header of
        # an instance mesh. A part view's writes the lighting.
        config = (strings[4] if len(strings) > 4 and strings[1:3] == ["", ""]
                  else None)
        key = (part, config)
        if part in out and (by_configuration is None or config is None
                             or key in by_configuration):
            continue
        # An instance that does not write its part's appearance takes the
        # one the same part wrote earlier (cabinet_bath, view 21).
        default = (_appearance_colour(vb, start, faces[0][0])
                  or defaults.get(part) or (200, 200, 200))
        defaults.setdefault(part, default)
        known: dict[int, tuple[int, int, int]] = {}
        expected = None
        read_faces = []
        limits = [f[0] for f in faces[1:]] + [bounds[x + 1]]
        for (_start, end, tris, norms), following in zip(faces, limits, strict=True):
            colour = default
            j = vb.find(APPEARANCE_FIELD, end, following)
            if j >= 0:
                tag = unpack_from("<H", vb, j + 8)[0]
                # 0xFFFF, the MFC marker of a new class, is not a reference
                # to an appearance: what follows is a double, not a colour
                # (box, lid).
                if tag == 0xFFFF:
                    pass
                elif tag & 0x8000:
                    colour = tuple(vb[j + 10 : j + 13])
                    expected = colour
                elif tag:
                    if tag not in known and expected is not None:
                        known[tag] = expected
                    expected = None
                    if tag in known:
                        colour = known[tag]
                    else:
                        unread["unresolved face appearance"] = unread.get(
                            "unresolved face appearance", 0) + 1
            read_faces.append(ShadedFace(tris, norms, colour))
        out.setdefault(part, read_faces)
        if by_configuration is not None and config is not None:
            by_configuration.setdefault(key, read_faces)
    return out


def _hide(view: View, raw_edges: list) -> None:
    """Removes from a view the pieces of edges its mesh hides.

    A shaded view of the old format, and a hidden-lines-removed view that
    also writes its hidden edges.

    An edge of the old kind does not say whether it is visible: a shaded
    view of the old format writes **all** of them, those underneath and
    inside included (1 893 on a LEGO brick's isometric view). SolidWorks
    hides them on display, behind its mesh; so do we, with the mesh written
    in the file — the depth test of a 3D view, not a computation of the
    part. A segment is hidden when a triangle covering its midpoint lies in
    front of it.
    """
    r = view.rotation
    axes = [tuple(r[a][j] for a in range(3)) for j in range(3)]

    def screen(p):
        return tuple(sum(p[a] * ax[a] for a in range(3)) for ax in axes)

    tris = [tuple(screen(p) for p in t) for f in view.shading for t in f.triangles]
    if not tris:
        return
    us = [p[0] for t in tris for p in t]
    vs = [p[1] for t in tris for p in t]
    ws = [p[2] for t in tris for p in t]
    u0, v0 = min(us), min(vs)
    size = max(max(us) - u0, max(vs) - v0, 1e-9)
    # What separates "on the face" from "behind": the mesh's chordal error.
    eps = 2e-3 * max(size, max(ws) - min(ws))
    n = 96
    step = size / n
    grid: dict[tuple[int, int], list[int]] = {}
    for k, t in enumerate(tris):
        i0, i1 = (int((min(p[0] for p in t) - u0) / step), int((max(p[0] for p in t) - u0) / step))
        j0, j1 = (int((min(p[1] for p in t) - v0) / step), int((max(p[1] for p in t) - v0) / step))
        for i in range(i0, i1 + 1):
            for j in range(j0, j1 + 1):
                grid.setdefault((i, j), []).append(k)

    def hidden(p) -> bool:
        u, v, w = p
        for k in grid.get((int((u - u0) / step), int((v - v0) / step)), ()):
            (ax, ay, az), (bx, by, bz), (cx, cy, cz) = tris[k]
            d = (by - cy) * (ax - cx) + (cx - bx) * (ay - cy)
            if abs(d) < 1e-18:
                continue
            l1 = ((by - cy) * (u - cx) + (cx - bx) * (v - cy)) / d
            l2 = ((cy - ay) * (u - cx) + (ax - cx) * (v - cy)) / d
            l3 = 1 - l1 - l2
            if min(l1, l2, l3) < -1e-9:
                continue
            if l1 * az + l2 * bz + l3 * cz > w + eps:
                return True
        return False

    kept = []
    removed = {id(poly) for poly, _ in raw_edges}
    for poly, pts in raw_edges:
        e = [screen(p) for p in pts]
        seen = [not hidden(tuple((a[c] + b[c]) / 2 for c in range(3)))
               for a, b in pairwise(e)]
        piece: list = []
        for k, is_seen in enumerate(seen):
            if is_seen:
                piece = piece or [poly.points[k]]
                piece.append(poly.points[k + 1])
            elif piece:
                kept.append(Polyline(piece, poly.body, poly.silhouette, poly.name))
                piece = []
        if piece:
            kept.append(Polyline(piece, poly.body, poly.silhouette, poly.name))
    view.edges = [a for a in view.edges if id(a) not in removed] + kept


#: What precedes a view's name in ``Definition``: the MFC tag of its class
#: (declared, ``moAbsoluteView``, ``moUnfoldedView``…, or a reference), two
#: null bytes, and the reference to the class of the name. Other named
#: objects do not have the two null bytes.
VIEW_HEAD = re.compile(rb"(?:\xff\xff..[\x06-\x40]\x00mo\w*View|.[\x80-\xbf])"
                      rb"\x00\x00.[\x80-\xbf](?=\xff\xfe\xff)", re.DOTALL)


#: What precedes the name of an object, view or not: the reference to its class.
NAME_HEAD = re.compile(rb".[\x80-\xbf](?=\xff\xfe\xff)", re.DOTALL)


def _names_an_object(defn: bytes, end: int) -> bool:
    """Is the name ending at ``end`` that of an object (seven null bytes
    follow it), or a mere mention?"""
    return defn[end:end + 7] == bytes(7)


def _views_by_class(defn: bytes, vb: bytes = b"") -> set[str]:
    """The view names, whatever the language of the SolidWorks that wrote
    them: recognised by their class or, for a section view, whose class is
    written far from its name, quoted by a group of ``VBLists``. A name in
    ``*`` (``*Front``) is an orientation, not a view."""
    quoted = set()
    for m in re.finditer(re.escape(UTF16), vb):
        read_ = _cstring(vb, m.start())
        if read_ and "@" in read_[0]:
            quoted.add(read_[0].partition("/")[0].rpartition("@")[2])
    names = set()
    for head, allowed in ((VIEW_HEAD, None), (NAME_HEAD, quoted)):
        for m in head.finditer(defn):
            read_ = _cstring(defn, m.end())
            if (read_ and read_[0] and read_[0].isprintable() and not read_[0].startswith("*")
                    and (allowed is None or read_[0] in allowed)
                    and _names_an_object(defn, read_[1])):
                names.add(read_[0])
    return names


def _definition_order(defn: bytes, sheets: list[str],
                      n_views: int = 0, vb: bytes = b"") -> list[tuple[str, str]]:
    """``[(sheet, view)…]``: the order of names in ``Definition``.

    A view belongs to the last sheet named before it. Names are taken from
    the body of the stream, after the first part or assembly path; the head
    is read only as a fallback. It may keep the names of views that are
    gone: 28 on ``foodprocessor``, which has 12, all on the last sheet; two
    names shifted on ``universal beam``.

    A view is recognised by its English name, ``Drawing ViewN``. When there
    are fewer than ``n_views``, the number of view records, the file names
    them otherwise: they are then recognised by their class.
    """
    order = _name_order(defn, sheets, frozenset())
    if len(order) < n_views:
        other = _name_order(defn, sheets, _views_by_class(defn, vb))
        if len(other) > len(order):
            return other
    return order


def _name_order(defn: bytes, sheets: list[str],
                    views: set[str] | frozenset[str]) -> list[tuple[str, str]]:
    """The order of :func:`_definition_order`, where any English name and any
    name in ``views`` is a view. A sheet whose name is somewhere that of an
    object starts only there: it is also mentioned elsewhere."""
    objects = {f for f in sheets if 0 < len(f) < 255 and any(
        _names_an_object(defn, m.end()) for m in re.finditer(
            re.escape(UTF16 + bytes([len(f)]) + f.encode("utf-16-le")), defn))}
    head: list[tuple[str, str]] = []
    body: list[tuple[str, str]] = []
    out, current_sheet, seen = head, None, set()
    for m in re.finditer(re.escape(UTF16), defn):
        read_ = _cstring(defn, m.start())
        if not read_:
            continue
        name = read_[0]
        if name.lower().endswith((".sldprt", ".sldasm")):
            if out is head:
                out, current_sheet, seen = body, None, set()
            continue
        if name in sheets:
            if name not in objects or _names_an_object(defn, read_[1]):
                current_sheet = name
        elif ((name in views or re.fullmatch(r"Drawing View\d+", name))
              and name not in seen):
            seen.add(name)
            out.append((current_sheet, name))
    return body or head


# --- assembly -------------------------------------------------------------------


def read_drawing(source: str | Path | Container,
                 assemblies: dict | None = None) -> Drawing:
    """A drawing, ready to display: sheets, primitives, views.

    ``assemblies``: the assemblies it shows, read by
    :func:`sldprt.assembly.read_assembly`, keyed by file name without
    extension. The drawing does not store where their components are;
    without them, an assembly view has no mesh.
    """
    container = source if isinstance(source, Container) else open_container(source)
    streams = {b.name: b.data for b in container.blobs}
    dl = streams.get("Contents/DisplayLists")
    if dl is None:
        raise DrawingError("no Contents/DisplayLists stream: not a drawing")
    start = dl.find(b"uiLayerMgr_c")
    start = 0 if start < 0 else start
    unread: dict[str, int] = {}

    headers = [e for e in _sheets(dl) if e[0] > start]
    if not headers:
        raise DrawingError("no sheet found in DisplayLists")
    sheets = [
        Sheet(name.removesuffix("-Active"), w, h, name.endswith("-Active"))
        for _, name, w, h in headers
    ]
    sheets_end = headers[-1][0]

    definition = streams.get("Contents/Definition", b"")
    explicit = frozenset(_explicit_colours(definition))
    in_views = []
    for at, el in _primitives(dl, start, unread, explicit):
        k = next((x for x, e in enumerate(headers) if e[0] > at), None)
        if k is None:
            # After the last sheet: a dimension or a sketch placed inside a
            # view, already in sheet coordinates; which sheet is found below.
            in_views.append((at, el))
            continue
        sheets[k].elements.append(el)

    read_faces = [(at, v) for at, v in _views(dl) if at > sheets_end]
    views = [v for _, v in read_faces]
    order = _definition_order(definition, [f.name for f in sheets], len(views),
                              streams.get("Contents/VBLists", b""))
    view_names = frozenset(name for _, name in order)
    places = []
    for k, view in enumerate(views):
        if k < len(order):
            name_of_sheet, view.name = order[k]
        else:
            name_of_sheet, view.name = None, f"Drawing View{k + 1}"
            unread["view on no known sheet"] = unread.get(
                "view on no known sheet", 0) + 1
        places.append((view, next((f for f in sheets if f.name == name_of_sheet),
                                 sheets[0])))
    # What is placed inside a view precedes the view's record, as its edges
    # precede its name: a primitive goes to the sheet of the next view.
    without_record = _sheet_without_record(order, len(views), sheets)
    for at, el in in_views:
        k = next((x for x, (av, _) in enumerate(read_faces) if av > at), None)
        if k is None:
            # A view that ``Definition`` names but whose record
            # ``DisplayLists`` does not keep (the viewport of an imported
            # DWG): what it carries goes to its sheet.
            if without_record is not None:
                without_record.elements.append(el)
                continue
            unread["primitive of no known view"] = unread.get(
                "primitive of no known view", 0) + 1
            continue
        places[k][1].elements.append(el)
    # A view's name comes back once per body it shows; edges are merged. A
    # group under another name (a section view's) belongs to the view that
    # follows the previous group's.
    view_order = [v.name for v, _ in places]
    # Edges for which the file does not say whether they are visible, with
    # their points in the part: the old kind in a shaded view, all of them
    # in a hidden-lines-removed view.
    old_edges: dict[str, list] = {}
    raw_names: dict[str, str] = {}
    edges = _attach(_edges(streams.get("Contents/VBLists", b""), view_names),
                        view_order, unread, raw_names)
    # A detail view shows its parent, enlarged and clipped to its circle;
    # one that writes no edges takes its parent's.
    parents = _details(places, definition, unread)
    for detail, parent in parents.items():
        if not edges.get(detail):
            edges[detail] = edges.get(parent, [])
    broken = BREAK_LINE in definition or CROPPING in definition
    for view, target in places:
        packet = edges.get(view.name, [])
        flat = broken and _is_flat(packet)
        if view.rotation is None and not flat:
            if packet:
                unread["projected view (no rotation stored)"] = unread.get(
                    "projected view (no rotation stored)", 0) + 1
            packet = []
        outline = _outline_311(packet) if view.shaded else set()
        for at, body, kind, pts in packet:
            # A shaded view also writes edges the shading hides: neither the
            # DXF nor the screen shows them — except the 0x311 edges mixed
            # with its silhouettes.
            if (view.shaded and kind not in (EDGE, SILHOUETTE, OLD_EDGE,
                                              OLD_EDGE_1)
                    and at not in outline):
                continue
            if flat:
                q = [(1000 * (view.position[0] + p[0]), 1000 * (view.position[1] + p[1]))
                     for p in pts]
            else:
                q = [view.project(p) for p in pts]
            if view.circle:
                for piece in _clip(q, view.circle):
                    view.edges.append(Polyline(piece, body, kind == SILHOUETTE,
                                                f"A{at}"))
                continue
            if not all(-1 <= x <= target.width + 1 and -1 <= y <= target.height + 1
                       for x, y in q):
                unread["edge off the sheet"] = unread.get("edge off the sheet", 0) + 1
                continue
            view.edges.append(Polyline(q, body, kind == SILHOUETTE, f"A{at}"))
            if not flat and ((view.shaded and kind in (OLD_EDGE, OLD_EDGE_1))
                              or view.mode == HIDDEN_REMOVED):
                old_edges.setdefault(view.name, []).append((view.edges[-1], pts))
        target.views.append(view)
    # A shaded view is painted with its part's display mesh, which VBLists
    # keeps for every view.
    asm_by_view = {name: a for name, b in raw_names.items() if (a := _assembly_of(b, view_names))}
    placed: dict[str, list[ShadedFace]] = {}
    if any(v.shaded or v.mode == HIDDEN_REMOVED for v, _ in places):
        vb = streams.get("Contents/VBLists", b"")
        by_config: dict = {}
        meshes = _meshes(vb, unread, by_config)
        parts = {}
        for m in re.finditer(re.escape(UTF16), vb):
            read_ = _cstring(vb, m.start())
            view_name = _named_view(read_[0], view_names) if read_ else None
            part = PART_VIEW.match(read_[0]) if view_name else None
            if part:
                parts.setdefault(view_name, part.group(1).lower())

        def faces_of(name: str, place: bool = True) -> list[ShadedFace]:
            if name in parts:
                return meshes.get(parts[name], [])
            asm = asm_by_view.get(name)
            if place and asm and assemblies and asm in assemblies:
                if asm not in placed:
                    placed[asm] = _place(assemblies[asm], meshes, by_config)
                return placed[asm]
            if name in parents:
                return faces_of(parents[name], place)
            return []

        for view, _ in places:
            # A hidden-lines-removed view may also write the edges it hides
            # (foodprocessor): the same test. Not with the placed assembly:
            # a section view keeps its edges in the cutting plane, which the
            # whole mesh would hide entirely (bolt-assembly, View5: 57 edges
            # → 6).
            if view.mode == HIDDEN_REMOVED and view.name in old_edges:
                faces = faces_of(view.name, place=False)
                if faces:
                    view.shading = faces
                    _hide(view, old_edges[view.name])
                    view.shading = []
            if view.shaded:
                view.shading = faces_of(view.name)
                if not view.shading:
                    unread["shaded view with no mesh read"] = unread.get(
                        "shaded view with no mesh read", 0) + 1
                elif view.name in old_edges:
                    _hide(view, old_edges[view.name])
    # Centre marks are not in the display list: they live only in
    # ``Definition`` (class ``moCenterMarkSym_c``), which is not decoded.
    if b"moCenterMarkSym_c" in definition:
        unread[CENTRE_MARK] = 1
    for sheet_name, image in _images(streams, unread):
        target = next((f for f in sheets if f.name == sheet_name), None)
        if target is None:
            unread["image on no known sheet"] = unread.get(
                "image on no known sheet", 0) + 1
            continue
        target.elements.append(image)
    return Drawing(sheets, unread)


def _outline_311(packet: list) -> set[int]:
    """The offsets of the 0x311 edges of a shaded view that are visible.

    A run of 0x311 followed by a silhouette (0x331) is a piece of the
    outline; a run followed by anything else, or nothing, is hidden by the
    shading.
    """
    views: set[int] = set()
    after: list[int] = []
    for at, _, kind, _ in packet:
        if kind == EDGE_311:
            after.append(at)
            continue
        if kind == SILHOUETTE:
            views.update(after)
        after = []
    return views


def _sheet_without_record(order: list, n_views: int, sheets: list):
    """The sheet of the first view that ``Definition`` names but whose record
    ``DisplayLists`` does not keep, or ``None``."""
    if len(order) <= n_views:
        return None
    return next((f for f in sheets if f.name == order[n_views][0]), None)


def _is_flat(packet: list) -> bool:
    """A broken view writes its edges already flattened, in sheet metres
    around its position: z is zero everywhere. An ordinary view writes them
    in the part's frame."""
    return bool(packet) and all(p[2] == 0.0 for _, _, _, pts in packet for p in pts)


def _images(streams: dict, unread: dict) -> list[tuple[str, Image]]:
    """The drawing's OLE images.

    ``OleItemInformation/OLE_Item_Data``: a u32, the number of objects; for
    each, the sheet (CString), its holder (``DrSheet``) and two points
    (x, y, z) in metres, top-left and bottom-right corners. The image
    SolidWorks displays is ``OLE_Item_Image_<n>``, a PNG.
    """
    d = streams.get("OleItemInformation/OLE_Item_Data", b"")
    if len(d) < 4:
        return []
    out = []
    at = 4
    for n in range(unpack_from("<I", d, 0)[0]):
        sheet = _cstring(d, at)
        holder = _cstring(d, sheet[1]) if sheet else None
        if holder is None or holder[1] + 48 > len(d):
            unread["OLE image not read"] = unread.get("OLE image not read", 0) + 1
            break
        xa, ya, _, xb, yb, _ = unpack_from("<6d", d, holder[1])
        next_at = d.find(UTF16, holder[1] + 48)
        at = next_at if next_at >= 0 else len(d)
        png = streams.get(f"OleItemInformation/OLE_Item_Image_{n}", b"")
        end = png.find(b"IEND")
        if not png.startswith(PNG_SIGNATURE) or end < 0:
            unread["OLE image not read"] = unread.get("OLE image not read", 0) + 1
            continue
        out.append((sheet[0], Image(_mm(min(xa, xb)), _mm(min(ya, yb)),
                                      _mm(max(xa, xb)), _mm(max(ya, yb)),
                                      png[: end + 8], f"O{n}")))
    return out
