"""The reader on the sample files: what it finds, and what it says it left."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from samples import FILES, assembly, older, two_shapes

from sldprt import sketch_view
from sldprt.assembly import read_assembly
from sldprt.drawing import read_drawing
from sldprt.load import ConfigurationError, load_model
from sldprt.step import write_step
from sldprt.step_assembly import write_step_assembly
from sldprt.xt.model import Model


class Case(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def step(self, model):
        return write_step(model, self.folder / "out.step")


class Parts(Case):
    def test_bodies_and_faces(self):
        for name, bodies, faces in (
            ("cube.SLDPRT", 1, 6),
            ("cube.x_t", 1, 6),
            ("two_configurations.SLDPRT", 1, 6),
            ("nist_ftc_11_asme1_rb_sw1802.SLDPRT", 1, 6),
            ("extrude_up_to_vertex_high.SLDPRT", 2, 14),
            ("revolve_90_default.SLDPRT", 1, 6),
            ("sketch_ellipse.SLDPRT", 1, 3),
            ("solidworks-2026_P01a.sldprt", 1, 6),
        ):
            with self.subTest(name):
                report = self.step(load_model(FILES / name))
                self.assertEqual((report.bodies, report.faces), (bodies, faces))
                self.assertEqual((report.skipped_bodies, report.partition_sheets), (0, 0))

    def test_a_sheet_next_to_a_solid_is_counted(self):
        # No sample has one: the second body is declared a sheet.
        model = load_model(FILES / "extrude_up_to_vertex_high.SLDPRT")
        sheet = model.bodies[1].index
        solid = Model.is_solid_body
        model.is_solid_body = lambda body: body.index != sheet and solid(model, body)
        report = self.step(model)
        self.assertEqual((report.bodies, report.partition_sheets), (1, 1))


class Configurations(Case):
    def test_the_active_one_is_read_by_default(self):
        model = load_model(FILES / "two_configurations.SLDPRT")
        self.assertEqual(model.configuration, "Variante")
        self.assertEqual(model.configurations, ("Défaut", "Variante"))

    def test_the_one_asked_for_is_read(self):
        part = two_shapes(self.folder / "part.SLDPRT")
        for name, size in (("Défaut", (10, 10, 10)), ("Variante", (20, 30, 10))):
            with self.subTest(name):
                model = load_model(part, configuration=name)
                self.assertEqual(model.configuration, name)
                points = [n.values["pvec"] for n in model.of_type("POINT")]
                box = tuple(round(1000 * (max(p[i] for p in points) - min(p[i] for p in points)))
                            for i in range(3))
                self.assertEqual(box, size)

    def test_the_sketches_follow_it(self):
        part = two_shapes(self.folder / "part.SLDPRT")

        def longest(name):
            strokes = sketch_view.strokes(sketch_view.read(part, name))
            axes = [[x for s in strokes for x in s["line"][i::3]] for i in range(3)]
            return round(max(max(a) - min(a) for a in axes))

        self.assertEqual((longest("Défaut"), longest("Variante"), longest(None)), (10, 30, 30))

    def test_one_without_geometry_or_unknown_is_refused(self):
        part = two_shapes(self.folder / "part.SLDPRT", saved=False)
        with self.assertRaisesRegex(ConfigurationError, "without the geometry"):
            load_model(part, configuration="Variante")
        with self.assertRaisesRegex(ConfigurationError, "does not list"):
            load_model(part, configuration="Other")
        self.assertEqual(load_model(part).configuration, "Défaut")


class Assemblies(Case):
    def test_each_instance_gets_its_configuration(self):
        part = two_shapes(self.folder / "cube.SLDPRT")
        asm = read_assembly(assembly(self.folder / "a.SLDASM", "Variante"))
        self.assertEqual([c.configuration for c in asm.components], ["Défaut", "Variante"])
        models = {("cube.SLDPRT", n): load_model(part, configuration=n)
                  for n in ("Défaut", "Variante")}
        report = write_step_assembly(asm, models, self.folder / "a.step")
        self.assertEqual(sorted(report.parts), ["cube.SLDPRT (Défaut)", "cube.SLDPRT (Variante)"])
        self.assertEqual(report.instances, 2)

        del models["cube.SLDPRT", "Variante"]
        report = write_step_assembly(asm, models, self.folder / "b.step")
        self.assertEqual((report.instances, report.missing), (1, {"cube.SLDPRT": 1}))
        self.assertEqual(report.placed, asm.components[:1])

    def test_a_model_by_file_name_serves_every_instance(self):
        asm = read_assembly(FILES / "two_cubes.SLDASM")
        report = write_step_assembly(
            asm, {"CUBE.sldprt": load_model(FILES / "cube.SLDPRT")}, self.folder / "a.step")
        self.assertEqual((report.instances, len(report.parts)), (2, 1))


class Sketches(Case):
    def test_they_are_read(self):
        reading = sketch_view.read(FILES / "cube.SLDPRT")
        self.assertEqual([s["name"] for s in reading.sketches], ["Sketch1"])
        self.assertEqual(reading.unread, {})

    def test_those_of_an_older_save_are_reported(self):
        reading = sketch_view.read(older(self.folder / "old.SLDPRT"))
        self.assertEqual(reading.sketches, [])
        self.assertEqual(reading.unread, {"Sketch1": sketch_view.OLD_SAVE})


class Drawings(Case):
    def test_a_table(self):
        drawing = read_drawing(FILES / "table.SLDDRW")
        self.assertEqual(len(drawing.sheets), 1)
        self.assertEqual(len(drawing.sheets[0].elements), 23)


if __name__ == "__main__":
    unittest.main()
