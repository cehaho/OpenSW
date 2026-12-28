"""A part's DimXpert annotations: dimensions, tolerances, datums.

DimXpert is the SolidWorks tool that places PMI (*Product and Manufacturing
Information*) on the 3D model: toleranced dimensions, geometric tolerances
(flatness, position, profile…), A/B/C datums. It writes its state in one
stream per configuration, ``SWIFT/Config<n>-Schema<m>``.

That stream has two layers:

1. an MFC object graph (``moSwiftSchema_c``, ``moDisplayGtol_c``…) — the
   display wrapping;
2. from the string ``Entity`` + ``PrizMetrik.GdtAnalysisSupport.GdtPart``
   on, the **semantics**: a tree of entities written by the .NET library
   ``PrizMetrik.GdtAnalysis`` (``gdtanalysis.net``), the DimXpert engine.

This module reads the second layer, which is self-describing. Strings are
those of .NET's ``BinaryWriter`` (length as a 7-bit encoded integer, then
UTF-8), integers are ``int32`` and reals ``double``, little-endian ::

    entity   := "Entity" type assembly version:i32 section* "EndEntity"
    section  := "Strings"  n (key value:string)ⁿ          "EndStrings"
              | "Integers" n (key value:i32)ⁿ             "EndIntegers"
              | "Doubles"  n (key value:f64)ⁿ             "EndDoubles"
              | list       n (key type)ⁿ entity*          "End"list
    list     := "Features" | "RelatedObjects" | "Annotations"

In a list, the entities that follow the ``n`` pairs are those of the pairs,
in order — or none, when the list only **refers** to entities written
elsewhere (an annotation's ``Features``, which names the feature it targets
by its ``F…`` identifier). Measured on the NIST DimXpert test parts: no list
has a number of entities other than 0 or n, and reading ends **exactly** on
the last byte of each stream.

Values are in **millimetres** (and radians for an angle), whatever the
part's unit: 0.254 on an inch part for 0.01 in, as the API reports.

A dimension's nominal value is **not** written (``Nominal`` is 0):
SolidWorks measures it on the geometry. This module does not compute it.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path
from struct import unpack_from

#: What opens the semantic part of the stream: the string ``Entity`` (6 bytes
#: announced) followed by the root's type, ``PrizMetrik.GdtAnalysisSupport.GdtPart``
#: (37 bytes announced, ``%``).
ROOT = b"\x06Entity%PrizMetrik.GdtAnalysisSupport.GdtPart"

#: Prefix of the DimXpert streams in the container.
STREAM_PREFIX = "SWIFT/"

#: The sections that carry references and, possibly, their entities.
LISTS = ("Features", "RelatedObjects", "Annotations")


class DimXpertError(ValueError):
    """The stream does not follow the grammar at the point being read."""


@dataclass
class Entity:
    """A node of the ``PrizMetrik`` tree, as written."""

    type: str
    assembly: str
    version: int
    strings: dict[str, str] = field(default_factory=dict)
    integers: dict[str, int] = field(default_factory=dict)
    reals: dict[str, float] = field(default_factory=dict)
    #: Per list: the ``(key, type)`` pairs in stream order.
    references_to: dict[str, list[tuple[str, str]]] = field(default_factory=dict)
    #: Per list: the entities written in place (empty for a pure reference).
    children: dict[str, list[Entity]] = field(default_factory=dict)

    @property
    def kind(self) -> str:
        """The class's short name: ``GdtPosition`` → ``Position``."""
        name = self.type.rsplit(".", 1)[-1]
        return name[3:] if name.startswith(("Gdt", "Geo")) else name

    def related(self, key: str) -> Entity | None:
        """The related object named ``key`` in ``RelatedObjects``."""
        for (name, _), entity in zip(
            self.references_to.get("RelatedObjects", ()),
            self.children.get("RelatedObjects", ()),
            strict=False,
        ):
            if name == key:
                return entity
        return None


class _Reader:
    def __init__(self, data: bytes, at: int) -> None:
        self.data, self.at = data, at

    def _need(self, n: int) -> None:
        if self.at + n > len(self.data):
            raise DimXpertError(f"reading {n} bytes at {self.at} past {len(self.data)}")

    def string(self) -> str:
        n = shift = 0
        while True:
            self._need(1)
            byte = self.data[self.at]
            self.at += 1
            n |= (byte & 0x7F) << shift
            shift += 7
            if byte < 0x80:
                break
            if shift > 28:
                raise DimXpertError(f"invalid string length at {self.at}")
        self._need(n)
        try:
            value = self.data[self.at : self.at + n].decode("utf-8")
        except UnicodeDecodeError as err:
            raise DimXpertError(f"non-UTF-8 string at {self.at}") from err
        self.at += n
        return value

    def peek(self) -> str:
        at = self.at
        try:
            return self.string()
        finally:
            self.at = at

    def i32(self) -> int:
        self._need(4)
        v = unpack_from("<i", self.data, self.at)[0]
        self.at += 4
        return v

    def f64(self) -> float:
        self._need(8)
        v = unpack_from("<d", self.data, self.at)[0]
        self.at += 8
        return v

    def entity(self) -> Entity:
        start = self.at
        if (word := self.string()) != "Entity":
            raise DimXpertError(f"« Entity » expected at {start}, read {word!r}")
        e = Entity(self.string(), self.string(), self.i32())
        while (section := self.string()) != "EndEntity":
            n = self.i32()
            if n < 0:
                raise DimXpertError(f"negative count for {section} at {self.at}")
            if section == "Strings":
                e.strings = {self.string(): self.string() for _ in range(n)}
            elif section == "Integers":
                e.integers = {self.string(): self.i32() for _ in range(n)}
            elif section == "Doubles":
                e.reals = {self.string(): self.f64() for _ in range(n)}
            elif section in LISTS:
                e.references_to[section] = [(self.string(), self.string()) for _ in range(n)]
                children = []
                while self.peek() == "Entity":
                    children.append(self.entity())
                if len(children) not in (0, n):
                    raise DimXpertError(
                        f"{section} of {e.type}: {n} references but {len(children)} entities"
                    )
                e.children[section] = children
            else:
                raise DimXpertError(f"unknown section {section!r} at {self.at}")
            if (end := self.string()) != "End" + section:
                raise DimXpertError(f"« End{section} » expected at {self.at}, read {end!r}")
        return e


def read_tree(stream: bytes) -> Entity | None:
    """The stream's ``GdtPart`` root, or ``None`` if it has none.

    A ``SWIFT/…-MachiningWrapper0`` stream has none: it is something other
    than DimXpert. A stream that has one but cannot be read to the end
    raises :class:`DimXpertError`.
    """
    start = stream.find(ROOT)
    if start < 0:
        return None
    reader = _Reader(stream, start)
    root = reader.entity()
    if reader.at != len(stream):
        raise DimXpertError(
            f"the tree ends at {reader.at}, the stream at {len(stream)}: {len(stream) - reader.at} bytes unread"
        )
    return root


@dataclass(frozen=True)
class Feature:
    """A manufacturing feature recognised by DimXpert (plane, hole…)."""

    ident: str
    kind: str
    name: str


@dataclass(frozen=True)
class Annotation:
    """A DimXpert dimension, geometric tolerance or datum."""

    ident: str
    kind: str
    name: str
    #: The names of the targeted features, in stream order.
    features: tuple[str, ...]
    #: Tolerance zone of a geometric tolerance (mm).
    tolerance: float | None = None
    #: Deviations of a dimension (mm, or rad for an angle); ``minus`` is negative.
    plus: float | None = None
    minus: float | None = None
    #: Outer part of a surface profile (mm).
    outer_tolerance: float | None = None
    #: A datum's letter.
    datum_letter: str | None = None
    #: Letters of the primary, secondary, tertiary datums.
    datums: tuple[tuple[str, ...], ...] = ()
    entity: Entity | None = field(default=None, compare=False, repr=False)

    @property
    def api_name(self) -> str:
        """The ``Name`` the API returns, without the ``(value)`` suffix.

        The API writes ``<name>@<feature>``; a datum's name there is
        generated (``Datum205``) and is not in the stream.
        """
        return f"{self.name}@{self.features[0]}" if self.features else self.name


@dataclass(frozen=True)
class DimXpert:
    """The DimXpert content of one ``SWIFT/`` stream — one configuration."""

    stream: str
    features: tuple[Feature, ...]
    annotations: tuple[Annotation, ...]
    root: Entity = field(compare=False, repr=False)


def _datums(entity: Entity, letters: dict[str, str]) -> tuple[tuple[str, ...], ...]:
    out = []
    for key in ("PrimaryDatums", "SecondaryDatums", "TertiaryDatums"):
        collection = entity.related(key)
        if collection is None:
            break
        rank = []
        for applied in collection.children.get("RelatedObjects", ()):
            for ident, _ in applied.references_to.get("Annotations", ()):
                rank.append(letters.get(ident, ident))
        out.append(tuple(rank))
    while out and not out[-1]:
        out.pop()
    return tuple(out)


def interpret(stream_name: str, root: Entity) -> DimXpert:
    """The named features and annotations, references resolved."""
    features = {
        ident: Feature(ident, entity.kind, entity.strings.get("ObjectName", ""))
        for (ident, _), entity in zip(
            root.references_to.get("Features", ()), root.children.get("Features", ()), strict=True
        )
    }
    pairs = list(
        zip(root.references_to.get("Annotations", ()), root.children.get("Annotations", ()), strict=True)
    )
    letters = {
        ident: entity.strings.get("DatumIdentifier", "")
        for (ident, _), entity in pairs
        if "DatumIdentifier" in entity.strings
    }
    annotations = []
    for (ident, _), entity in pairs:
        targets = tuple(
            features[f].name if f in features else f for f, _ in entity.references_to.get("Features", ())
        )
        r = entity.reals
        geometric = "Tolerance" in r
        annotations.append(
            Annotation(
                ident=ident,
                kind=entity.kind,
                name=entity.strings.get("ObjectName", ""),
                features=targets,
                tolerance=r.get("Tolerance") if geometric else None,
                plus=None if geometric else r.get("PlusTolerance"),
                minus=None if geometric else r.get("MinusTolerance"),
                outer_tolerance=r.get("OuterToleranceValue"),
                datum_letter=entity.strings.get("DatumIdentifier"),
                datums=_datums(entity, letters),
                entity=entity,
            )
        )
    return DimXpert(stream_name, tuple(features.values()), tuple(annotations), root)


def read_dimxpert(source) -> list[DimXpert]:
    """The DimXpert of each ``SWIFT/`` stream of a part that has one.

    ``source`` is a path or an already opened container. A part without
    DimXpert gives an empty list.
    """
    from .container import open_container

    container = open_container(source) if isinstance(source, (str, Path)) else source
    out = []
    for blob in container.blobs:
        if not blob.name.startswith(STREAM_PREFIX):
            continue
        root = read_tree(blob.data)
        if root is not None:
            out.append(interpret(blob.name, root))
    return out


# -------------------------------------------------------------- for the view
#
# Each feature carries its nominal geometry in its ``RelatedObjects``, in mm
# in the model frame: ``NomPlane`` (a point of the plane and its normal),
# ``NomCylinder``/``NomCone`` (a point of the axis, the axis) bounded by
# ``NomTop``/``NomBottom``, ``NomSphere``, ``NomCompoundWidth``… A compound
# feature (pattern, compound hole) carries none: it refers to its members
# through ``SubFeatures``. A fillet carries none at all.

#: The ASME Y14.5 symbol of each geometric tolerance.
SYMBOLS = {
    "Position": "⌖", "Concentricity": "◎", "Symmetry": "⌯",
    "SurfaceProfile": "⌓", "CompositeSurfaceProfile": "⌓", "LineProfile": "⌒",
    "Angularity": "∠", "Parallelism": "∥", "Perpendicularity": "⊥",
    "CircularRunout": "↗", "TotalRunout": "⌰", "Flatness": "⏥",
    "Circularity": "○", "Cylindricity": "⌭", "Straightness": "⏤",
    "Tangency": "T",
}

#: A dimension's prefix, before its deviations.
PREFIXES = {
    "Diameter": "⌀", "CounterBore": "⌴⌀", "CounterSinkDiameter": "⌵⌀",
    "Radius": "R", "AngleBetween": "∠", "CounterSinkAngle": "⌵∠", "Depth": "↧",
}

#: The dimensions whose deviations are angles (rad in the stream).
ANGULAR = {"AngleBetween", "CounterSinkAngle"}


def _xyz(e: Entity) -> tuple[float, float, float] | None:
    r = e.reals
    return (r["X"], r["Y"], r["Z"]) if {"X", "Y", "Z"} <= r.keys() else None


def _own_anchor(f: Entity) -> tuple[float, float, float] | None:
    """The point where a feature's annotation goes, if it is written."""
    top, bottom = f.related("NomTop"), f.related("NomBottom")
    if top is not None and bottom is not None and _xyz(top) and _xyz(bottom):
        a, b = _xyz(top), _xyz(bottom)
        return tuple((u + v) / 2 for u, v in zip(a, b, strict=True))
    for (key, _), g in zip(
        f.references_to.get("RelatedObjects", ()), f.children.get("RelatedObjects", ()), strict=False
    ):
        if key.startswith("Nom") and key not in ("NomOrigin",) and _xyz(g):
            return _xyz(g)
    return None


def anchors(dx: DimXpert) -> dict[str, tuple[float, float, float]]:
    """The point of each feature that has one, by identifier.

    A compound feature takes that of its first member that has one.
    """
    by_ident = dict(
        zip(
            (i for i, _ in dx.root.references_to.get("Features", ())),
            dx.root.children.get("Features", ()),
            strict=True,
        )
    )
    out: dict[str, tuple[float, float, float]] = {}

    def anchor(ident: str, seen: frozenset = frozenset()) -> tuple[float, float, float] | None:
        if ident in out:
            return out[ident]
        f = by_ident.get(ident)
        if f is None or ident in seen:
            return None
        point = _own_anchor(f)
        if point is None and (members := f.related("SubFeatures")) is not None:
            for applied in members.children.get("RelatedObjects", ()):
                for target, _ in applied.references_to.get("Features", ()):
                    if (point := anchor(target, seen | {ident})) is not None:
                        break
                if point is not None:
                    break
        if point is not None:
            out[ident] = point
        return point

    for ident in by_ident:
        anchor(ident)
    return out


def _number(v: float) -> str:
    text = f"{v:.4f}".rstrip("0").rstrip(".")
    return "0" if text in ("-0", "") else text.replace("-", "−")


def cells(a: Annotation) -> list[str]:
    """What the view writes of an annotation, cell by cell.

    A datum: its letter. A geometric tolerance: its symbol, its zone, its
    datums. A dimension: its prefix and its deviations — **without** the
    nominal value, which is not written in the file.
    Values are in mm, angles in degrees.
    """
    if a.kind == "Datum":
        return [a.datum_letter or "?"]
    if a.tolerance is not None or a.kind in SYMBOLS:
        row = [SYMBOLS.get(a.kind, a.kind)]
        if a.tolerance is not None:
            row.append(_number(a.tolerance))
        row += ["".join(rank) for rank in a.datums]
        return row
    plus, minus = a.plus or 0.0, a.minus or 0.0
    unit = ""
    if a.kind in ANGULAR:
        plus, minus, unit = math.degrees(plus), math.degrees(minus), "°"
    if abs(plus + minus) < 1e-9:
        deviations = f"±{_number(plus)}{unit}"
    else:
        top = f"+{_number(plus)}" if plus else "0"
        deviations = f"{top}{unit}/{_number(minus)}{unit}"
    prefix = PREFIXES.get(a.kind, "")
    return [f"{prefix} {deviations}".strip()]


def pmi_for_view(source) -> list[dict]:
    """The annotations to place in the 3D view, in stream order.

    Each one: ``name``, ``kind``, ``feature`` (the name of the first
    targeted feature), ``row`` (:func:`cells`), ``framed`` (true for a
    geometric tolerance and a datum) and ``anchor`` (mm, model frame). An
    annotation none of whose features has a point (a fillet) is left out.
    """
    out = []
    for dx in read_dimxpert(source)[:1]:  # the active configuration
        points = anchors(dx)
        for a in dx.annotations:
            idents = [i for i, _ in a.entity.references_to.get("Features", ())] if a.entity else []
            point = next((points[i] for i in idents if i in points), None)
            if point is None:
                continue
            out.append({
                "name": a.name,
                "kind": a.kind,
                "feature": a.features[0] if a.features else "",
                "cells": cells(a),
                "framed": a.kind == "Datum" or a.tolerance is not None or a.kind in SYMBOLS,
                "anchor": [round(v, 6) for v in point],
            })
    return out
