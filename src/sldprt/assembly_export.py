"""What the web page and scripts make of an assembly read by
:mod:`sldprt.assembly`: a 3D view, or an STL of its display mesh. The
FreeCAD addon does without this module."""

from __future__ import annotations

import base64
import math
import sys
from array import array
from struct import pack

from .assembly import Assembly, AssemblyError


def bounding_box(asm: Assembly) -> tuple[tuple[float, ...], tuple[float, ...]] | None:
    """Bounding box (m) of the placed mesh of visible components."""
    lo, hi = [math.inf] * 3, [-math.inf] * 3
    for c in asm.components:
        if c.hidden or c.suppressed:
            continue
        for face in c.faces:
            for tri in face:
                for p in tri:
                    q = c.place(p)
                    for j in range(3):
                        lo[j], hi[j] = min(lo[j], q[j]), max(hi[j], q[j])
    return None if lo[0] == math.inf else (tuple(lo), tuple(hi))


def to_view(asm: Assembly) -> dict:
    """The assembly in the page's 3D view format (``vue3d``).

    Millimetres, centred (``centre`` says by how much); a face is named
    ``<component>:<index>``.
    """
    b = bounding_box(asm)
    if b is None:
        raise AssemblyError("no visible component has a mesh")
    centre = [(b[0][j] + b[1][j]) / 2 for j in range(3)]
    diagonal = 1000 * math.dist(b[0], b[1])
    vertices = array("f")
    faces = []
    visible = [c for c in asm.components if not (c.hidden or c.suppressed) and c.faces]
    for rank, c in enumerate(visible, start=1):
        for k, face in enumerate(c.faces, start=1):
            for tri in face:
                for p in tri:
                    q = c.place(p)
                    vertices.extend(1000 * (q[j] - centre[j]) for j in range(3))
            faces.append({"name": f"{c.name}:{k}", "body": rank, "triangles": len(face)})
    if sys.byteorder != "little":
        vertices.byteswap()
    return {
        "faces": faces,
        "bodies": len(visible),
        # The centre taken off the vertices, in mm: sketches and PMI placed
        # on the view refer to it too.
        "centre": [1000 * v for v in centre],
        "radius": diagonal / 2,
        "vertices": base64.b64encode(vertices.tobytes()).decode("ascii"),
    }


def to_stl(asm: Assembly) -> bytes:
    """The visible components' display mesh as binary STL, placed, in mm.

    SolidWorks' display mesh, not the exact geometry: the parts are not in
    the assembly file.
    """
    triangles = []
    for c in asm.components:
        if c.hidden or c.suppressed:
            continue
        for face in c.faces:
            for tri in face:
                triangles.append([tuple(1000 * v for v in c.place(p)) for p in tri])
    if not triangles:
        raise AssemblyError("no visible component has a mesh")
    out = bytearray(b"openSW: SolidWorks display mesh, mm".ljust(80, b" "))
    out += pack("<I", len(triangles))
    for a, b, c in triangles:
        u = [b[j] - a[j] for j in range(3)]
        v = [c[j] - a[j] for j in range(3)]
        n = (u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2],
             u[0] * v[1] - u[1] * v[0])
        lg = math.sqrt(sum(x * x for x in n)) or 1.0
        out += pack("<12fH", *(x / lg for x in n), *a, *b, *c, 0)
    return bytes(out)
