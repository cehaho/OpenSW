"""The sample files, and variants of them written on the fly.

A variant is a real file with some streams replaced: it stands for cases no
redistributable sample covers (two configurations of different shapes, a
save older than the sketches the reader knows).
"""

from __future__ import annotations

import struct
import sys
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FILES = Path(__file__).resolve().parent / "files"
sys.path.insert(0, str(ROOT / "src"))

from sldprt.container import BLOCK_MARKER, nibble_swap, open_container  # noqa: E402


def block(name: str, data: bytes, *, declared: int | None = None) -> bytes:
    """One block of the container, as SolidWorks lays it out."""
    deflate = zlib.compressobj(9, zlib.DEFLATED, -15)
    packed = deflate.compress(data) + deflate.flush()
    return raw_block(name, packed, len(data) if declared is None else declared,
                     zlib.crc32(data))


def raw_block(name: str, packed: bytes, declared: int, crc: int) -> bytes:
    label = nibble_swap(name.encode("latin-1"))
    return (BLOCK_MARKER + struct.pack("<5I", 0, crc, len(packed), declared, len(label))
            + label + packed)


def write(path: Path, streams: dict[str, bytes]) -> Path:
    path.write_bytes(bytes(8) + b"".join(block(n, d) for n, d in streams.items()))
    return path


def streams(name: str) -> dict[str, bytes]:
    return {b.name: bytes(b.data) for b in open_container(FILES / name).blobs}


def two_shapes(path: Path, *, saved: bool = True) -> Path:
    """A part whose configuration "Défaut" is a 10 mm cube and whose active
    one, "Variante", a 20 × 30 × 10 mm block. ``saved=False``: "Variante" is
    listed, but its geometry was not saved."""
    out = streams("two_configurations.SLDPRT")
    block_part = streams("solidworks-2026_P01a.sldprt")
    for kind in ("Partition", "ResolvedFeatures"):
        if saved:
            out[f"Contents/Config-1-{kind}"] = block_part[f"Contents/Config-0-{kind}"]
        else:
            del out[f"Contents/Config-1-{kind}"]
    return write(path, out)


def assembly(path: Path, second: str) -> Path:
    """The two cubes, the second instance in the configuration *second*."""
    out = streams("two_cubes.SLDASM")
    tree = out["swXmlContents/COMPINSTANCETREE"].decode("utf-8")
    head, tail = tree.split('swReferenceNumber="2"')
    out["swXmlContents/COMPINSTANCETREE"] = (
        head + 'swReferenceNumber="2"' + tail.replace(
            'swConfigurationName="Défaut"', f'swConfigurationName="{second}"', 1)
    ).encode("utf-8")
    return write(path, out)


def nested(path: Path, levels: int, *, loop: bool = False) -> Path:
    """An assembly of *levels* subassemblies, each using the next one twice:
    2 ** levels parts. ``loop``: the last one uses the first."""
    place = 'swTransform="1 0 0 0 0 1 0 0 0 0 1 0 0 0 0 1"'
    files, models = [], []
    for i in range(levels):
        files.append(f'<swFile id="f{i}" swDocType="ASSEMBLY" swPath="{i}.SLDASM"/>')
        after = "m0" if loop and i == levels - 1 else f"m{i + 1}"
        models.append(f'<swModel id="m{i}" swFileRef="f{i}">' + "".join(
            f'<swReference swName="s" swReferenceNumber="{n}" swModelRef="{after}" {place}/>'
            for n in (1, 2)) + "</swModel>")
    files.append(f'<swFile id="f{levels}" swDocType="PART" swPath="cube.SLDPRT"/>')
    models.append(f'<swModel id="m{levels}" swFileRef="f{levels}"/>')
    return write(path, {"swXmlContents/COMPINSTANCETREE": (
        '<swSolidWorks xmlns="http://www.solidworks.com/sw2003/schema">'
        + "".join(files + models) + "</swSolidWorks>").encode()})


def older(path: Path, name: str = "cube.SLDPRT") -> Path:
    """The sample *name*, stamped as saved before the sketches read."""
    return write(path, {n.replace("_MO_VERSION_19000", "_MO_VERSION_10000"): d
                        for n, d in streams(name).items()})
