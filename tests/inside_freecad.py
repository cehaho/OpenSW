"""The addon, installed in a FreeCAD: run by ``run_in_freecad.py``.

Volumes and boxes are those of the STEP files SolidWorks exports from the
same parts, measured in FreeCAD.
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import traceback
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(os.environ["OPENSW_TESTS"])))

import FreeCAD
import Part
from samples import FILES, assembly, two_shapes

#: File: bodies, volume (mm³), box (mm).
SOLIDWORKS = {
    "cube.SLDPRT": (1, 1000, (-5, -5, -5, 5, 5, 5)),
    "cube.x_t": (1, 1000, (-5, -5, -5, 5, 5, 5)),
    "nist_ftc_11_asme1_rb_sw1802.SLDPRT": (1, 5129.38585, (-31.5, -31.5, -1.5, 31.5, 31.5, 1.5)),
    "extrude_up_to_vertex_high.SLDPRT": (2, 4608, (0, 0, 0, 20, 20, 22)),
    "revolve_90_default.SLDPRT": (1, 2356.19449, (0, 0, -20, 20, 10, 0)),
    "sketch_ellipse.SLDPRT": (1, 196.3604, (15, 12.5, 0, 25, 17.5, 5)),
    "solidworks-2026_P01a.sldprt": (1, 6000, (-10, -15, 0, 10, 15, 10)),
    "two_cubes.SLDASM": (2, 2000, (-5, -5, -5, 55, 5, 5)),
}


class Case(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.folder, ignore_errors=True)
        self.addCleanup(lambda: [FreeCAD.closeDocument(n) for n in FreeCAD.listDocuments()])

    def open(self, path):
        """Open *path* as File > Open does: ``import module``, then
        ``module.open(path)``, for the module FreeCAD has for the type."""
        # Once per spelling: the filter names ``*.sldprt`` and ``*.SLDPRT``.
        (module,) = set(FreeCAD.getImportType(Path(path).suffix[1:]))
        before = set(FreeCAD.listDocuments())
        exec(f"import {module}\n{module}.open({str(path)!r})", {})
        (name,) = set(FreeCAD.listDocuments()) - before
        return FreeCAD.getDocument(name)

    def solids(self, doc):
        """The solids shown, placed: ``[(volume, box)…]``."""
        out = []
        for obj in doc.Objects:
            if obj.TypeId != "Part::Feature":
                continue
            shape = obj.Shape.copy()
            shape.Placement = obj.getGlobalPlacement()
            out += [(s.Volume, self.box(s)) for s in shape.Solids]
        return out

    @staticmethod
    def box(shape):
        b = shape.optimalBoundingBox(False)
        return (b.XMin, b.YMin, b.ZMin, b.XMax, b.YMax, b.ZMax)


class Geometry(Case):
    def test_as_solidworks_exports_it(self):
        for name, (bodies, volume, box) in SOLIDWORKS.items():
            with self.subTest(name):
                solids = self.solids(self.open(FILES / name))
                self.assertEqual(len(solids), bodies)
                self.assertAlmostEqual(sum(v for v, _ in solids), volume, delta=volume * 1e-4)
                found = [min(b[i] for _, b in solids) for i in range(3)]
                found += [max(b[i] for _, b in solids) for i in range(3, 6)]
                for a, b in zip(found, box, strict=True):
                    self.assertAlmostEqual(a, b, delta=1e-3)


class Configurations(Case):
    def test_each_instance_has_its_own_shape(self):
        two_shapes(self.folder / "cube.SLDPRT")
        doc = self.open(assembly(self.folder / "a.SLDASM", "Variante"))
        volumes = sorted(round(v, 3) for v, _ in self.solids(doc))
        self.assertEqual(volumes, [1000, 6000])
        self.assertEqual([o for o in doc.Objects if o.TypeId == "Mesh::Feature"], [])

    def test_one_saved_without_geometry_arrives_as_a_mesh(self):
        two_shapes(self.folder / "cube.SLDPRT", saved=False)
        doc = self.open(assembly(self.folder / "a.SLDASM", "Variante"))
        self.assertEqual([round(v, 3) for v, _ in self.solids(doc)], [1000])
        meshes = [o.Label for o in doc.Objects if o.TypeId == "Mesh::Feature"]
        self.assertEqual(meshes, ["cube-2"])


class Documents(Case):
    def test_sketches(self):
        doc = self.open(FILES / "cube.SLDPRT")
        sketches = [o for o in doc.Objects if o.TypeId == "Sketcher::SketchObject"]
        self.assertEqual(len(sketches), 1)
        # A 10 mm square, and its two diagonals as construction lines.
        self.assertEqual(sketches[0].GeometryCount, 6)
        self.assertEqual([round(e.Length, 6) for e in sketches[0].Shape.Edges], [10] * 4)

    def test_a_failed_open_leaves_no_document(self):
        for name in ("bad.SLDPRT", "bad.SLDASM", "bad.SLDDRW", "bad.x_t"):
            with self.subTest(name):
                (self.folder / name).write_bytes(b"not a SolidWorks file" * 50)
                before = set(FreeCAD.listDocuments())
                with self.assertRaises(Exception):  # noqa: B017 - whatever it is
                    self.open(self.folder / name)
                self.assertEqual(set(FreeCAD.listDocuments()), before)

    def test_texts_go_to_the_document_asked_for(self):
        from freecad.OpenSW import importOpenSW

        target, other = FreeCAD.newDocument("Target"), FreeCAD.newDocument("Other")
        FreeCAD.setActiveDocument(other.Name)
        importOpenSW.insert(str(FILES / "table.SLDDRW"), target.Name)
        self.assertEqual(len(other.Objects), 0)
        self.assertGreater(len([o for o in target.Objects if hasattr(o, "Text")]), 0)
        self.assertEqual(FreeCAD.ActiveDocument.Name, other.Name)


class Splitting(Case):
    def test_each_solid_of_a_compound_becomes_an_object(self):
        from freecad.OpenSW import part

        red, blue = (1.0, 0.0, 0.0), (0.0, 0.0, 1.0)
        doc = FreeCAD.newDocument("Split")
        whole = doc.addObject("Part::Feature", "Whole")
        whole.Shape = Part.makeCompound([Part.makeBox(1, 1, 1), Part.makeBox(2, 2, 2)])
        doc.recompute()
        if FreeCAD.GuiUp:
            whole.ViewObject.DiffuseColor = [red] * 6 + [red] + [blue] * 5
        bodies = part.split(doc, [whole])
        self.assertEqual([round(b.Shape.Volume, 6) for b in bodies], [1, 8])
        self.assertIsNone(doc.getObject("Whole"))
        if FreeCAD.GuiUp:
            self.assertEqual(set(colours(bodies[0])), {red})
            self.assertEqual(colours(bodies[1]), [red] + [blue] * 5)


@unittest.skipUnless(FreeCAD.GuiUp, "colours live in the window")
class Window(Case):
    def test_face_colours(self):
        # As painted in SolidWorks: one face red, the others blue.
        for name, count in (("cube.SLDPRT", 1), ("cube.x_t", 1), ("two_cubes.SLDASM", 2)):
            with self.subTest(name):
                doc = self.open(FILES / name)
                shown = [colours(o) for o in doc.Objects
                         if o.TypeId == "Part::Feature" and o.Shape.Solids]
                self.assertEqual(shown, [[(1, 0, 0)] + [(0, 0, 1)] * 5] * count)


def colours(obj) -> list[tuple]:
    return [tuple(round(v, 2) for v in c[:3]) for c in obj.ViewObject.DiffuseColor]


def main() -> None:
    result = "crashed"
    try:
        suite = unittest.TestSuite(
            unittest.defaultTestLoader.loadTestsFromTestCase(c)
            for c in (Geometry, Configurations, Documents, Splitting, Window))
        with Path(os.environ["OPENSW_REPORT"]).open("w", encoding="utf-8") as report:
            print("Window" if FreeCAD.GuiUp else "No window", "- FreeCAD", ".".join(FreeCAD.Version()[:3]), "- Python",
                  sys.version.split()[0], file=report)
            ran = unittest.TextTestRunner(stream=report, verbosity=2).run(suite)
        result = "passed" if ran.wasSuccessful() else "failed"
    except BaseException:
        traceback.print_exc()
    # FreeCAD has no exit code of its own for a script, and its window would
    # stay open.
    os._exit(0 if result == "passed" else 1)


main()
