"""An assembly (``.SLDASM``).

An assembly file does not hold the exact geometry of its parts — that stays
in their ``.SLDPRT`` files. So:

* each part found **next to the assembly** (same folder, or one below) is
  read exactly, and the assembly arrives as SolidWorks would export it to
  STEP: one product per part, one placed instance per component;
* a component whose part is not found, or shows another configuration of it
  than the one read, arrives as the **display mesh** the
  assembly keeps of it — what SolidWorks itself shows before the parts are
  resolved. It is a mesh, not a solid, and the report view says which.

Suppressed and hidden components are left out, as in SolidWorks' own export.
Mates are not converted.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import FreeCAD

from . import sketches
from .importer import group, insert_step, listed, paint, say, warn
from .part import incomplete, losses
from .sldprt.assembly import read_assembly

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
    m = component.matrice
    return FreeCAD.Placement(FreeCAD.Matrix(
        m[0], m[3], m[6], m[9] * MM,
        m[1], m[4], m[7], m[10] * MM,
        m[2], m[5], m[8], m[11] * MM,
        0, 0, 0, 1))


def load(path, doc) -> None:
    asm = read_assembly(path)
    visible = [c for c in asm.composants if not (c.cache or c.supprime)]
    say(f"{len(asm.composants)} components, {len(visible)} shown")
    for motif, n in asm.non_lus.items():
        warn(f"not shown: {motif} — {n}")

    files = neighbours(path)
    exact = _exact(path, doc, asm, visible, files)
    placed = {id(c) for c in exact}
    meshed = [c for c in visible if id(c) not in placed]
    if meshed:
        _meshes(doc, asm, meshed)
        warn(f"{len(meshed)} component(s) shown by their display mesh, not exact")
        absent = sorted({c.fichier for c in meshed if c.fichier.lower() not in files})
        if absent:
            warn(f"parts not found, put them next to the assembly: {', '.join(absent)}")
    _sketches(doc, exact, files)


def _exact(path, doc, asm, visible, files) -> list:
    """Import the assembly as STEP from the parts found. Returns the
    components that went in."""
    from .sldprt.load import load_model
    from .sldprt.step import StepError
    from .sldprt.step_assembly import write_step_assembly

    models = {}
    for key, name in {c.fichier.lower(): c.fichier for c in visible}.items():
        if key not in files:
            continue
        try:
            models[name] = load_model(files[key])
        except Exception as failure:
            warn(f"{name}: unreadable — {type(failure).__name__}: {failure}")
    kept, unchecked = _in_the_configuration_read(visible, models)
    if not kept:
        return []
    written: set[str] = set()

    def tell(report) -> None:
        for name, why in report.refused.items():
            warn(f"{name}: no body written — {why}")
        for name, part in report.parts.items():
            losses(name, part)

    def write(target) -> str:
        try:
            report = write_step_assembly(replace(asm, composants=kept), models, target,
                                         name=path.stem)
        except StepError as failure:
            if getattr(failure, "report", None) is not None:
                tell(failure.report)
            raise
        tell(report)
        written.update(name.lower() for name in report.parts)
        told = (f"{report.instances} instance(s) of {len(report.parts)} part(s) "
                "from the part files")
        if unchecked & written:
            return told
        return f"exact geometry: {told}" + (
            ", some bodies missing" if any(map(incomplete, report.parts.values())) else "")

    try:
        insert_step(write, path.stem, doc)
    except Exception as failure:
        warn(f"no exact assembly — {type(failure).__name__}: {failure}")
        return []
    return [c for c in kept if c.fichier.lower() in written]


def _in_the_configuration_read(components, models) -> tuple[list, set[str]]:
    """The components whose part file gives the configuration they show, and
    the parts, by lower-cased file name, for which that cannot be checked.

    One geometry is read per part file, and an assembly may use the part in
    another configuration: that instance has another shape. It is left out
    here, named, and arrives as its display mesh.
    """
    by_file = {name.lower(): model for name, model in models.items()}
    kept, unchecked = [], {}
    others: dict[tuple[str, str], list] = {}
    for c in components:
        model = by_file.get(c.fichier.lower())
        if model is None:
            continue
        if not c.configuration or model.configuration is None:
            unchecked[c.fichier.lower()] = c.fichier
        elif c.configuration != model.configuration:
            others.setdefault((c.fichier, c.configuration), []).append(c)
            continue
        kept.append(c)
    for (name, wanted), found in others.items():
        warn(f'{name}: {len(found)} instance(s) use the configuration "{wanted}", not read — '
             f'the geometry read is "{by_file[name.lower()].configuration}"')
    if unchecked:
        warn("cannot check that the configuration read is the one the assembly uses, "
             f"its geometry may differ: {', '.join(sorted(unchecked.values()))}")
    return kept, set(unchecked)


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
            warn(f"{c.nom}: no display mesh in the assembly")
            continue
        obj = doc.addObject("Mesh::Feature", "Component")
        obj.Mesh = Mesh.Mesh(triangles)
        obj.Placement = placement(c)
        obj.Label = c.nom
        folder.addObject(obj)
    # Older files keep one mesh per part file, whatever the configuration.
    shown_by: dict[int, set] = {}
    for c in asm.composants:
        shown_by.setdefault(id(c.faces), set()).add((c.fichier.lower(), c.configuration))
    shared = sorted(c.nom for c in components if c.faces and len(shown_by[id(c.faces)]) > 1)
    if shared:
        warn("one display mesh for several configurations, the shape may be another "
             f"configuration's: {listed(shared)}")


def _sketches(doc, components, files) -> None:
    """The sketches of each part read exactly, placed once per instance."""
    shapes = {}
    for key in sorted({c.fichier.lower() for c in components}):
        try:
            reading = sketches.read(files[key])
            sketches.report_unread(files[key].name, reading)
            shapes[key] = sketches.compound(reading)
        except Exception as failure:
            warn(f"{files[key].name}: sketches not read — "
                 f"{type(failure).__name__}: {failure}")
    placed = [(c, shapes[c.fichier.lower()]) for c in components
              if shapes.get(c.fichier.lower()) is not None]
    if not placed:
        return
    folder = group(doc, "Sketches")
    for c, shape in placed:
        obj = doc.addObject("Part::Feature", "Sketches")
        obj.Shape = shape
        obj.Placement = placement(c)
        obj.Label = f"{c.nom} · sketches"
        paint(obj, sketches.COLOURS[sketches.GEOMETRY], 2.0)
        folder.addObject(obj)
    say(f"sketches of {len(shapes)} part(s) placed on {len(placed)} instance(s)")
