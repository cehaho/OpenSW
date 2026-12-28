"""An assembly (``.SLDASM``).

An assembly file does not hold the exact geometry of its parts — that stays
in their ``.SLDPRT`` files. So:

* each part found **next to the assembly** (same folder, or one below) is
  read exactly, in the configuration each instance shows, and the assembly
  arrives as SolidWorks would export it to STEP: one product per part and
  configuration, one placed instance per component;
* a component whose part is not found, or was saved without the geometry of
  the configuration shown, arrives as the **display mesh** the assembly keeps
  of it — what SolidWorks itself shows before the parts are resolved. It is a mesh, not a solid, and the report view says which.

Suppressed and hidden components are left out, as in SolidWorks' own export.
Mates are not converted.
"""

from __future__ import annotations

from pathlib import Path

import FreeCAD

from . import sketches
from .importer import group, insert_step, listed, paint, say, warn
from .part import incomplete, losses
from .sldprt.assembly import read_assembly
from .sldprt.load import ConfigurationError

MM = 1000.0


def neighbours(path: Path) -> dict[str, Path]:
    """The part files around the assembly, by lower-cased file name: its own
    folder first, then the folders directly below it."""
    found: dict[str, Path] = {}
    folders = [path.parent, *sorted(p for p in path.parent.iterdir() if p.is_dir())]
    for folder in folders:
        try:
            entries = sorted(folder.iterdir())
        except OSError:
            continue
        for entry in entries:
            name = entry.name
            if (entry.is_file() and name.lower().endswith(".sldprt")
                    and not name.startswith("~$")):
                found.setdefault(name.lower(), entry)
    return found


def placement(component) -> FreeCAD.Placement:
    """Where the assembly puts a component: ``p·R + t``, metres to mm."""
    m = component.matrix
    return FreeCAD.Placement(FreeCAD.Matrix(
        m[0], m[3], m[6], m[9] * MM,
        m[1], m[4], m[7], m[10] * MM,
        m[2], m[5], m[8], m[11] * MM,
        0, 0, 0, 1))


def load(path, doc) -> None:
    asm = read_assembly(path)
    visible = [c for c in asm.components if not (c.hidden or c.suppressed)]
    say(f"{len(asm.components)} components, {len(visible)} shown")
    for reason, n in asm.unread.items():
        warn(f"not shown: {reason} — {n}")

    files = neighbours(path)
    exact = _exact(path, doc, asm, visible, files)
    placed = {id(c) for c in exact}
    meshed = [c for c in visible if id(c) not in placed]
    if meshed:
        _meshes(doc, asm, meshed)
        warn(f"{len(meshed)} component(s) shown by their display mesh, not exact")
        absent = sorted({c.file for c in meshed if c.file.lower() not in files})
        if absent:
            warn(f"parts not found, put them next to the assembly: {', '.join(absent)}")
    _sketches(doc, exact, files)


def _exact(path, doc, asm, visible, files) -> list:
    """Import the assembly as STEP from the parts found. Returns the
    components that went in."""
    from .sldprt.step import StepError
    from .sldprt.step_assembly import write_step_assembly

    models, unchecked = _models(visible, files)
    if not models:
        return []
    placed = []

    def tell(report) -> None:
        for name, why in report.refused.items():
            warn(f"{name}: no body written — {why}")
        for name, part in report.parts.items():
            losses(name, part)

    def write(target) -> str:
        try:
            report = write_step_assembly(asm, models, target, name=path.stem)
        except StepError as failure:
            if getattr(failure, "report", None) is not None:
                tell(failure.report)
            raise
        tell(report)
        placed.extend(report.placed)
        told = (f"{report.instances} instance(s) of {len(report.parts)} part(s) "
                "from the part files")
        if any(c.file.lower() in unchecked for c in placed):
            return told
        return f"exact geometry: {told}" + (
            ", some bodies missing" if any(map(incomplete, report.parts.values())) else "")

    try:
        insert_step(write, path.stem, doc)
    except Exception as failure:
        warn(f"no exact assembly — {type(failure).__name__}: {failure}")
        return []
    return placed


def _models(components, files) -> tuple[dict, set[str]]:
    """The geometry each component shows, by part file and configuration, and
    the parts, by lower-cased file name, for which the configuration cannot
    be checked.

    An instance whose configuration the part was saved without has a shape
    this cannot give: it is named, and arrives as its display mesh.
    """
    from .sldprt.load import load_model

    models, unchecked = {}, {}
    uses: dict[tuple[str, str], int] = {}
    for c in components:
        uses[c.file, c.configuration] = uses.get((c.file, c.configuration), 0) + 1
    unreadable = set()
    for (name, wanted), n in uses.items():
        key = name.lower()
        if key not in files or key in unreadable:
            continue
        try:
            if wanted and key not in unchecked:
                try:
                    models[name, wanted] = load_model(files[key], configuration=wanted)
                    continue
                except ConfigurationError as why:
                    model = load_model(files[key])
                    if model.configurations:
                        warn(f"{name}: {n} instance(s) not exact — {why}")
                        continue
            else:
                model = load_model(files[key])
        except Exception as failure:
            warn(f"{name}: unreadable — {type(failure).__name__}: {failure}")
            unreadable.add(key)
            continue
        models[name, wanted] = model
        if len(model.configurations) != 1:
            unchecked[key] = name
    if unchecked:
        warn("cannot check that the configuration read is the one the assembly uses, "
             f"its geometry may differ: {', '.join(sorted(unchecked.values()))}")
    return models, set(unchecked)


def _meshes(doc, asm, components) -> None:
    """Components as the display mesh the assembly keeps, placed."""
    import Mesh

    folder = group(doc, "Display meshes (not exact)")
    for c in components:
        triangles = [
            tuple(tuple(MM * v for v in p) for p in tri)
            for face in c.faces for tri in face
        ]
        if not triangles:
            warn(f"{c.name}: no display mesh in the assembly")
            continue
        obj = doc.addObject("Mesh::Feature", "Component")
        obj.Mesh = Mesh.Mesh(triangles)
        obj.Placement = placement(c)
        obj.Label = c.name
        folder.addObject(obj)
    # Older files keep one mesh per part file, whatever the configuration.
    shown_by: dict[int, set] = {}
    for c in asm.components:
        shown_by.setdefault(id(c.faces), set()).add((c.file.lower(), c.configuration))
    shared = sorted(c.name for c in components if c.faces and len(shown_by[id(c.faces)]) > 1)
    if shared:
        warn("one display mesh for several configurations, the shape may be another "
             f"configuration's: {listed(shared)}")


def _sketches(doc, components, files) -> None:
    """The sketches of each part read exactly, as they are in the
    configuration shown, placed once per instance."""
    shapes = {}
    for name, wanted in sorted({(c.file, c.configuration) for c in components}):
        file = files[name.lower()]
        try:
            try:
                reading = sketches.read(file, wanted or None)
            except ConfigurationError:  # its configurations are not named
                reading = sketches.read(file)
            sketches.report_unread(file.name, reading)
            shapes[name, wanted] = sketches.compound(reading)
        except Exception as failure:
            warn(f"{file.name}: sketches not read — {type(failure).__name__}: {failure}")
    placed = [(c, shapes[c.file, c.configuration]) for c in components
              if shapes.get((c.file, c.configuration)) is not None]
    if not placed:
        return
    folder = group(doc, "Sketches")
    for c, shape in placed:
        obj = doc.addObject("Part::Feature", "Sketches")
        obj.Shape = shape
        obj.Placement = placement(c)
        obj.Label = f"{c.name} · sketches"
        paint(obj, sketches.COLOURS[sketches.GEOMETRY], 2.0)
        folder.addObject(obj)
    say(f"sketches of {len(shapes)} part(s) placed on {len(placed)} instance(s)")
