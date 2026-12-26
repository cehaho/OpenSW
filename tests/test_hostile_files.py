"""Damaged files, and files made to use up the memory, are refused."""

from __future__ import annotations

import struct
import sys
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest import mock

import samples
from samples import FILES, block, streams, write

from sldprt import carve, container, xml
from sldprt.container import ContainerError, open_container
from sldprt.load import load_model
from sldprt.properties import read_properties


class Hostile(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "part.SLDPRT"

    def test_a_block_that_expands_too_much(self):
        self.path.write_bytes(bytes(8) + block("Contents/X", bytes(3 << 20)))
        self.assertEqual(open_container(self.path).blobs[0].size, 3 << 20)
        for declared in (None, 0xFFFFFFFF):
            self.path.write_bytes(bytes(8) + block("Contents/X", bytes(3 << 20),
                                                   declared=declared))
            with mock.patch.object(container, "MAX_BLOCK", 1 << 20), \
                    self.assertRaisesRegex(ContainerError, "a compressed block expands to more"):
                open_container(self.path)

    def test_many_blocks_that_expand_too_much_together(self):
        write(self.path, {f"Contents/{i}": bytes(1 << 20) for i in range(5)})
        with mock.patch.object(container, "MAX_FILE", 4 << 20), \
                self.assertRaisesRegex(ContainerError, "the file expands to more"):
            open_container(self.path)

    def test_sections_that_expand_too_much(self):
        packed = zlib.compress(bytes(1 << 20))
        member = struct.pack("<II", 1 << 20, len(packed)) + packed
        blob = container.SECTION_MAGIC + 5 * member + bytes(8)
        self.assertEqual(carve.carve_sections(blob)[0].size, 5 << 20)
        with self.assertRaisesRegex(ContainerError, "the file expands to more"):
            carve.carve_sections(blob, limit=4 << 20)
        with mock.patch.object(container, "MAX_BLOCK", 1 << 19), \
                self.assertRaisesRegex(ContainerError, "a compressed block expands"):
            carve.carve_sections(blob)

    def test_a_block_that_lies_about_its_size_is_not_read(self):
        for declared in (0, 99, 101):
            self.path.write_bytes(bytes(8) + block("Contents/X", b"a" * 100, declared=declared))
            self.assertEqual(open_container(self.path).blobs, [])

    def test_xml_entities_are_refused(self):
        bomb = (b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">'
                b'<!ENTITY b "&a;&a;&a;">]><x>&b;</x>')
        for text in (bomb, bomb.decode().encode("utf-16")):
            with self.assertRaisesRegex(ContainerError, "document type or entities"):
                xml.parse(text)
        write(self.path, streams("cube.SLDPRT") | {"swXmlContents/Features": bomb})
        with self.assertRaisesRegex(ContainerError, "document type or entities"):
            load_model(self.path)

    def test_a_missing_module_is_named(self):
        with mock.patch.dict(sys.modules, {"defusedxml": None}), \
                self.assertRaisesRegex(ContainerError, "defusedxml.*Addon Manager"):
            read_properties(open_container(FILES / "cube.SLDPRT"))

    def test_truncated_files_raise_an_error_of_the_reader_or_read_less(self):
        data = (FILES / "cube.SLDPRT").read_bytes()
        for part in range(1, 8):
            with self.subTest(part):
                self.path.write_bytes(data[: len(data) * part // 8])
                try:
                    load_model(self.path)
                except Exception as failure:
                    self.assertIn(type(failure).__module__.split(".")[0], ("sldprt",))


assert samples  # sets the path to the reader

if __name__ == "__main__":
    unittest.main()
