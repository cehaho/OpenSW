# <img src="icon.svg" alt="" width="40" align="top"> OpenSW for FreeCAD

Open SolidWorks and Parasolid files in FreeCAD — **without SolidWorks**.

| File | What arrives in FreeCAD |
|---|---|
| `.SLDPRT` | The exact bodies (B-rep, from the file's own Parasolid data), one object per body, their colours, and its sketches |
| `.SLDASM` | The assembly with each instance placed. Exact when the part files sit next to it, each instance in its own configuration; otherwise the display mesh the assembly keeps of each part |
| `.SLDDRW` | Each sheet as flat geometry: lines, arcs, dimensions as drawn, texts, the projected edges of every view |
| `.x_t`, `.x_b` | A Parasolid file saved by SolidWorks: its exact bodies, one object per body, and their colours |

After installing, SolidWorks and Parasolid files simply show up in
**File > Open** and **File > Import**.

## What to expect

- **Configurations.** A part opens in the configuration it was saved in, as
  in SolidWorks; the report view names it, and those left out. In an
  assembly, each instance gets the geometry of the configuration it uses.
  SolidWorks does not always save the geometry of every configuration: an
  instance whose shape is not in the part file arrives as its display mesh,
  not exact, and is named.
- **Solids first.** Surface bodies are imported when the part has nothing
  else. Next to a solid they are left out, and counted in the report view; an
  assembly takes solids only.
- **Geometry is exact, features are not replayed.** A part arrives as solids,
  like a STEP import — not as a FreeCAD Pad/Pocket history, and the
  FeatureManager tree is not rebuilt.
- **Sketches come without constraints.** A planar sketch becomes a real
  Sketcher sketch, placed on its plane, with its lines, arcs, circles,
  ellipses and splines — but the file is read for where the points *are*, not
  for the constraints that put them there. A 3D sketch becomes plain edges
  (FreeCAD has no 3D sketch). Sketches of parts saved by older SolidWorks
  versions (internal version below 11000) are not read. All sketches are in one `Sketches` folder; one
  that a feature absorbs carries that feature's name: `Sketch1 (Boss-Extrude1)`.
- **An assembly needs its parts for exact geometry.** An `.SLDASM` does not
  contain the geometry of its parts. Put the `.SLDPRT` files in the same
  folder (or one folder below): the parts found are read exactly, the others
  arrive as meshes, and the report view names them. Suppressed and hidden
  components are left out. Mates are not converted.
- **A drawing is a picture you can measure, not a TechDraw page.** It is what
  SolidWorks drew, in millimetres on the XY plane, sheets side by side.
  Shaded views arrive by their edges only, pictures are not drawn.

- **Parasolid is read, not written.** A `.x_t` or `.x_b` opens like a part
  without sketches. One saved by another program than SolidWorks may use a
  Parasolid version the reader does not know, and is then refused with a
  message. FreeCAD models are not exported to Parasolid.

The report view says what was read, and warns of what the reader knows it
left out: bodies, configurations, sketches, curves.

## Install

Addon Manager, or by hand: copy this folder into FreeCAD's `Mod` directory
and restart FreeCAD. FreeCAD 1.0 or later.

Version 0.2.2 was tested on Linux with FreeCAD **26.3**, 1.1.3 and 1.0.0
(conda-forge builds), with and without the window: the bodies, volumes and
bounding boxes of the test files are those SolidWorks exports. On Windows,
version 0.2.0 was tried with 26.3. It has not been tested on macOS.

It needs two small Python modules, `olefile` and `defusedxml`, which the
Addon Manager installs when FreeCAD does not have them. No second
OpenCASCADE is loaded.

## How it works

`freecad/OpenSW/sldprt/` is the reader of the
[OpenSW](https://github.com/cehaho/OpenSW) project, in pure Python. It
decodes the file, writes the geometry as STEP into a temporary folder, and
FreeCAD's own STEP importer reads it back; sketches, meshes and drawing
geometry are built directly as FreeCAD objects. Nothing is sent anywhere:
everything runs in your FreeCAD.

A file is read with limits: one that unpacks to more than 256 MB in one
stream, or 1 GB in all, is refused with a message, and so is an assembly of more
than 100,000 components.

## Report a problem

For anything that happens in FreeCAD, open an issue
[here, in OpenSW-FreeCAD](https://github.com/cehaho/OpenSW-FreeCAD/issues).
For the web page or the command line, open it in
[OpenSW](https://github.com/cehaho/OpenSW/issues).

Code changes go to OpenSW: this repository is built from it
(`python tools/freecad_addon.py` there), and its tests are there too.

## Security

To report a problem privately: `SECURITY.md`.

## Licence

AGPL-3.0-only — see `LICENSE` and `NOTICE`. SolidWorks is a trademark of
Dassault Systèmes; this project is not affiliated with it and contains no
SolidWorks code.
