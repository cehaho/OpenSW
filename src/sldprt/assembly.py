"""Read a SolidWorks assembly (``.SLDASM``) to **look at** it.

An assembly is the same container as a part (:func:`sldprt.open_container`
opens it as is). It does not carry its parts' exact geometry, which stays in
their ``.SLDPRT``, but two streams are enough to show it, both written
**already computed** by SolidWorks; nothing here is recomputed:

``swXmlContents/COMPINSTANCETREE``
    Plain XML: each component, its file, its states (suppressed, hidden)
    and its ``swTransform`` matrix, a 4×4 by rows
    ``(R₀, 0) (R₁, 0) (R₂, 0) (t, 1)``. A part point ``p`` lands in the
    assembly at ``p·R + t``.

``FaceTessellations/*``
    The display mesh of each **distinct part** (two instances of a part
    share it), face by face, as triangle strips. The ``Directory`` stream
    says which component reads which mesh. Older files have no such
    streams and keep the same strips in ``Contents/DisplayLists``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path, PureWindowsPath
from struct import unpack_from
from xml.etree import ElementTree

from .container import Container, open_container
from .xml import parse

NS = "{http://www.solidworks.com/sw2003/schema}"
UTF16 = b"\xff\xfe\xff"

#: Header of a strip array: ``[4][8][2][k]`` then ``k`` lengths.
STRIPS = (4, 8, 2)
#: Header of a vertex or normal array: ``[12][0x64][2][n]`` then ``n``
#: ``f32`` triplets (12 is a triplet's size in bytes).
POINTS = (12, 0x64, 2)


#: Limits on what a small file can unfold into: a subassembly is written once
#: and used many times, so a few nested ones can stand for billions of parts.
MAX_COMPONENTS = 100_000
MAX_DEPTH = 100
MAX_NAME = 4096


@dataclass
class Component:
    """A placed part instance."""

    #: ``cube-1``: the part name and the instance number.
    name: str
    file: str
    #: Sixteen numbers as ``MathTransform.ArrayData``: R (rows), t (m),
    #: scale, three zeros.
    matrix: tuple[float, ...]
    hidden: bool = False
    suppressed: bool = False
    #: Display mesh faces, each a list of triangles ``((x, y, z) ×3)`` in
    #: metres, **in the part's frame**.
    faces: list[list[tuple]] = field(default_factory=list)
    #: ``swExcludeFromBOM``: excluded from the bill of materials.
    excluded_from_bom: bool = False
    #: The part configuration the instance shows (``swConfigurationName``).
    configuration: str = ""

    def place(self, p) -> tuple[float, float, float]:
        """A part point (m) in the assembly (m): ``p·R + t``."""
        m = self.matrix
        return tuple(
            p[0] * m[j] + p[1] * m[3 + j] + p[2] * m[6 + j] + m[9 + j]
            for j in range(3))


@dataclass
class Mate:
    """An assembly mate, as the file names it."""

    name: str
    #: ``swMateType_e``: 0 coincident, 5 distance (the two measured).
    type: int
    #: The mate class, ``moMateCoincident``, ``moMateDistanceDim_c``…
    class_name: str
    #: The tree text: ``Coincident1 (cube<1>,cube<2>)``.
    label: str
    configuration: str
    #: A distance's value, in metres; ``None`` otherwise.
    value_m: float | None = None


@dataclass
class Assembly:
    components: list[Component]
    mates: list[Mate] = field(default_factory=list)
    #: What was seen but not read, by reason.
    unread: dict[str, int] = field(default_factory=dict)


class AssemblyError(ValueError):
    """The file is not an assembly this module can read."""


# --- component tree ----------------------------------------------------------


def _matrix(text: str) -> tuple[float, ...]:
    """``swTransform`` (a 4×4 by rows) in the API layout
    (``MathTransform.ArrayData``): R by rows, t, scale, three zeros."""
    v = tuple(float(x) for x in text.split())
    if len(v) != 16:
        raise AssemblyError(f"swTransform with {len(v)} numbers")
    return (*v[0:3], *v[4:7], *v[8:11], *v[12:15], v[15], 0.0, 0.0, 0.0)


def _compose(child, parent) -> tuple[float, ...]:
    """A subassembly component's matrix, in the assembly."""
    r = [[sum(child[3 * i + k] * parent[3 * k + j] for k in range(3))
          for j in range(3)] for i in range(3)]
    t = [sum(child[9 + k] * parent[3 * k + j] for k in range(3)) + parent[9 + j]
         for j in range(3)]
    return (*r[0], *r[1], *r[2], *t, 1.0, 0.0, 0.0, 0.0)


IDENTITY = (1.0, 0, 0, 0, 1.0, 0, 0, 0, 1.0, 0, 0, 0, 1.0, 0, 0, 0)


def _tree(xml: bytes) -> list[Component]:
    root = parse(xml)
    files = {f.get("id"): f for f in root.iter(f"{NS}swFile")}
    models = {m.get("id"): m for m in root.iter(f"{NS}swModel")}
    head = next((f for f in files.values()
                 if f.get("swDocType") == "ASSEMBLY"), None)
    if head is None:
        raise AssemblyError("no ASSEMBLY file in the tree")
    # The assembly's model points to its file and holds references; a
    # subassembly has its own.
    with_references: dict[str | None, ElementTree.Element] = {}
    for m in models.values():
        if m.find(f"{NS}swReference") is not None:
            with_references.setdefault(m.get("swFileRef"), m)
    model_of = with_references.get

    out: list[Component] = []
    used = 0

    def descend(model, parent, prefix, hidden, suppressed, depth=1):
        nonlocal used
        if depth > MAX_DEPTH:
            raise AssemblyError(f"subassemblies nested more than {MAX_DEPTH} deep, not read")
        for ref in model.findall(f"{NS}swReference"):
            used += 1
            if used > MAX_COMPONENTS:
                raise AssemblyError(f"more than {MAX_COMPONENTS} components, not read")
            name = f"{ref.get('swName')}-{ref.get('swReferenceNumber')}"
            if len(prefix) + len(name) > MAX_NAME:
                raise AssemblyError("a component name is too long, not read")
            matrix = _compose(_matrix(ref.get("swTransform")), parent)
            child = models.get(ref.get("swModelRef"))
            file = files.get(child.get("swFileRef")) if child is not None else None
            c = hidden or ref.get("swHidden") == "YES"
            s = suppressed or ref.get("swSuppressed") == "YES"
            if file is not None and file.get("swDocType") == "ASSEMBLY":
                sub = model_of(file.get("id"))
                if sub is not None:
                    descend(sub, matrix, f"{prefix}{name}/", c, s, depth + 1)
                    continue
            path = file.get("swPath", "") if file is not None else ""
            out.append(Component(
                f"{prefix}{name}", PureWindowsPath(path).name, matrix, c, s,
                excluded_from_bom=ref.get("swExcludeFromBOM") == "YES",
                configuration=ref.get("swConfigurationName") or ""))

    model = model_of(head.get("id"))
    if model is None:
        raise AssemblyError("the assembly model has no reference")
    descend(model, IDENTITY, "", False, False)
    return out


# --- display mesh ------------------------------------------------------------


def _cstring(d: bytes, at: int):
    if d[at : at + 3] != UTF16 or at + 4 > len(d):
        return None
    end = at + 4 + 2 * d[at + 3]
    if end > len(d):
        return None
    try:
        return d[at + 4 : end].decode("utf-16-le"), end
    except UnicodeDecodeError:
        return None


def _directory(d: bytes) -> list[tuple[str, bytes]]:
    """``[(component, bytes of its entry)…]`` of the ``Directory`` stream.

    An entry starts with ``name@Assem…``; what follows it, up to the next
    one, holds the 8-byte key of the mesh it reads.
    """
    names = []
    for m in re.finditer(re.escape(UTF16), d):
        read_ = _cstring(d, m.start())
        if read_ and "@" in read_[0]:
            names.append((m.start(), read_[0].split("@")[0], read_[1]))
    out = []
    for k, (_, name, end) in enumerate(names):
        next_at = names[k + 1][0] if k + 1 < len(names) else len(d)
        out.append((name, d[end:next_at]))
    return out


def _faces(d: bytes, start: int, end: int) -> list[list[tuple]]:
    """The faces of a block: strips, vertices, normals, checked together."""
    faces = []
    i = start
    while i < end - 16:
        if unpack_from("<3I", d, i) != STRIPS:
            i += 1
            continue
        k = unpack_from("<I", d, i + 12)[0]
        if not 1 <= k <= 100_000 or i + 16 + 4 * k + 16 > len(d):
            i += 1
            continue
        lengths = unpack_from(f"<{k}I", d, i + 16)
        n = sum(lengths)
        j = i + 16 + 4 * k
        if min(lengths) < 3 or unpack_from("<4I", d, j) != (*POINTS, n):
            i += 1
            continue
        if j + 16 + 12 * n > len(d):
            break
        v = unpack_from(f"<{3 * n}f", d, j + 16)
        pts = [v[3 * a : 3 * a + 3] for a in range(n)]
        tris = []
        o = 0
        for L in lengths:
            for a in range(L - 2):
                p, q, r = o + a, o + a + 1, o + a + 2
                tris.append((pts[p], pts[q], pts[r]) if a % 2 == 0
                            else (pts[q], pts[p], pts[r]))
            o += L
        faces.append(tris)
        i = j + 16 + 12 * n
    return faces


def _meshes(streams: dict[str, bytes]) -> tuple[dict[str, list], dict[str, int]]:
    """``({component: faces}, unread)`` from ``FaceTessellations``."""
    unread: dict[str, int] = {}
    directory = streams.get("FaceTessellations/Directory")
    data = {k: v for k, v in streams.items()
               if k.startswith("FaceTessellations/") and k != "FaceTessellations/Directory"}
    if directory is None or not data:
        if "Contents/DisplayLists" in streams:
            return _old_meshes(streams["Contents/DisplayLists"])
        unread["no display mesh"] = 1
        return {}, unread
    # Entry keys, found again in the data: an eight-byte window with at most
    # two zero bytes, present in a mesh stream.
    entries = []
    starts: dict[str, list[tuple[int, bytes]]] = {k: [] for k in data}
    for name, content in _directory(directory):
        keys = []
        for a in range(len(content) - 7):
            key = content[a : a + 8]
            if key.count(0) > 2 or key in keys:
                continue
            for k, d in data.items():
                at = d.find(key)
                if at >= 0:
                    keys.append(key)
                    if (at, key) not in starts[k]:
                        starts[k].append((at, key))
        entries.append((name, keys))
    blocks: dict[bytes, list] = {}
    for k, d in data.items():
        ordered = sorted(starts[k])
        for x, (at, key) in enumerate(ordered):
            end = ordered[x + 1][0] if x + 1 < len(ordered) else len(d)
            blocks[key] = _faces(d, at + 8, end)
    out = {}
    for name, keys in entries:
        faces = next((blocks[c] for c in keys if blocks.get(c)), None)
        if faces is None:
            unread["component with no mesh read"] = unread.get(
                "component with no mesh read", 0) + 1
            continue
        out[name] = faces
    return out, unread


def _old_meshes(d: bytes) -> tuple[dict[str, list], dict[str, int]]:
    """``({component: faces}, unread)`` from ``Contents/DisplayLists``.

    Files without ``FaceTessellations`` (older SolidWorks versions) keep the
    display mesh there, in the same strip arrays. Each component starts with
    a ``name-N@assembly`` string followed by its part file's path; the mesh
    of a part follows its first instance only, in the part's frame, and the
    other instances share it.
    """
    strings = []
    for m in re.finditer(re.escape(UTF16), d):
        read_ = _cstring(d, m.start())
        if read_:
            strings.append((m.start(), read_[0]))
    # A component header is followed, a few strings later, by a part path;
    # annotation references (``name@assembly`` too) are not.
    heads = []
    for x, (at, text) in enumerate(strings):
        if "@" not in text:
            continue
        path = next((s for _, s in strings[x + 1 : x + 5]
                       if s.lower().endswith(".sldprt")), None)
        if path is not None:
            heads.append((at, text.split("@")[0], PureWindowsPath(path).name.lower()))
    unread: dict[str, int] = {}
    if not heads:
        unread["no display mesh"] = 1
        return {}, unread
    by_file: dict[str, list] = {}
    names = []
    for k, (at, name, file) in enumerate(heads):
        end = heads[k + 1][0] if k + 1 < len(heads) else len(d)
        faces = _faces(d, at, end)
        if faces and file not in by_file:
            by_file[file] = faces
        names.append((name, file))
    out = {}
    for name, file in names:
        if file in by_file:
            out[name] = by_file[file]
        else:
            unread["component with no mesh read"] = unread.get(
                "component with no mesh read", 0) + 1
    return out, unread


# --- mates -------------------------------------------------------------------

#: An MFC UTF-16 ``CString``: ``FF FE FF``, its length in characters on one
#: byte, then the text.
_CSTRING = re.compile(rb"\xff\xfe\xff(.)", re.S)


def _strings(data: bytes) -> list[tuple[int, int, str]]:
    """``(start, end, text)`` of each UTF-16 ``CString`` in the stream."""
    out = []
    for m in _CSTRING.finditer(data):
        n = m.group(1)[0]
        end = m.end() + 2 * n
        if end <= len(data):
            out.append((m.start(), end, data[m.end():end].decode("utf-16-le", "replace")))
    return out


def _mates(data: bytes | None) -> list[Mate]:
    """The ``moBCMate_c`` objects of ``SwDocContentMgr/SwDocContentMgrInfo``.

    Each writes, in a row: the configuration, four bytes, the name, two
    four-byte integers (the second is the type, ``swMateType_e``), the class
    (``moMate…``) and the tree text. They are found by their class, and only
    those whose sequence fits are kept.
    """
    if not data or b"moBCMate_c" not in data:
        return []
    base = data.index(b"moBCMate_c")
    strings = _strings(data[base:])
    out = []
    for k in range(2, len(strings) - 1):
        start, _, cls = strings[k]
        if not cls.startswith("moMate"):
            continue
        _, end_name, name = strings[k - 1]
        _, end_conf, conf = strings[k - 2]
        if end_name + 8 != start or end_conf + 4 != strings[k - 1][0]:
            continue
        a = base + end_name
        kind = int.from_bytes(data[a + 4:a + 8], "little")
        label = strings[k + 1][2] if strings[k + 1][0] == strings[k][1] else ""
        out.append(Mate(name, kind, cls, label, conf))
    return out


# --- assembly ----------------------------------------------------------------


def _values(mates: list[Mate], data, unread: dict) -> None:
    """Distance values: ``Config-0-MatesList`` writes one length parameter
    per distance mate, in mate order. When the counts differ, nothing is
    assigned."""
    from .properties import dimensions_in

    distances = [m for m in mates if m.type == 5]
    if not distances or data is None:
        return
    values = [d["value_m"] for d in dimensions_in(bytes(data))["dimensions"]
              if d["kind"] == "length"]
    if len(values) != len(distances):
        unread["mate value"] = len(distances)
        return
    for m, v in zip(distances, values, strict=True):
        m.value_m = v


def read_assembly(source: str | Path | Container) -> Assembly:
    """An assembly ready to show: placed components and their meshes."""
    container = source if isinstance(source, Container) else open_container(source)
    streams = {b.name: b.data for b in container.blobs}
    xml = streams.get("swXmlContents/COMPINSTANCETREE")
    if xml is None:
        raise AssemblyError("no swXmlContents/COMPINSTANCETREE stream: not an "
                            "assembly")
    components = _tree(xml)
    meshes, unread = _meshes(streams)
    for c in components:
        # The directory names a component by its last level.
        c.faces = meshes.get(c.name.rsplit("/", 1)[-1], [])
        if not c.faces and not c.suppressed:
            unread["component with no mesh"] = unread.get(
                "component with no mesh", 0) + 1
    # A suppressed component keeps its directory entry, with no mesh: that
    # is not a mesh left unread.
    n = unread.get("component with no mesh read", 0) - sum(
        1 for c in components if c.suppressed and not c.faces)
    if "component with no mesh read" in unread:
        if n > 0:
            unread["component with no mesh read"] = n
        else:
            del unread["component with no mesh read"]
    mates = _mates(streams.get("SwDocContentMgr/SwDocContentMgrInfo"))
    _values(mates, streams.get("Contents/Config-0-MatesList"), unread)
    return Assembly(components, mates, unread)
