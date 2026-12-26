#!/usr/bin/env python3
"""Build the FreeCAD addon: ``freecad/`` and a copy of the reader.

    python tools/freecad_addon.py            # writes _freecad/OpenSW/
    python tools/freecad_addon.py -o folder

The folder is what FreeCAD loads: copy it into FreeCAD's ``Mod`` directory,
or publish it as the addon's repository.

- ``package.xml``, ``README.md``, the icon and ``freecad/OpenSW/`` come from
  ``freecad/``, unchanged;
- ``freecad/OpenSW/sldprt/`` is ``src/sldprt``, less the modules the addon
  does not use (:data:`LEFT_OUT`): it only imports itself relatively, so it
  runs under another package name;
- ``LICENSE``, ``NOTICE`` and ``SECURITY.md`` are the repository's;
- ``version.txt``: the commit it all comes from.
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "freecad"
READER = ROOT / "src" / "sldprt"
PACKAGE = Path("freecad") / "OpenSW"
#: The reader's modules that serve the command line and the web page only:
#: writing Parasolid, SVG, DXF and STL, and reading DimXpert annotations.
LEFT_OUT = ("dimxpert.py", "assembly_export.py", "drawing_export.py",
            "xt/write.py", "xt/edit.py")
#: What an earlier build wrote, and this one replaces (or, for the names of
#: versions up to 0.2.0, removes).
WRITTEN = ("freecad", "package.xml", "README.md", "icon.svg", "LICENSE", "NOTICE",
           "SECURITY.md", "version.txt", "opensw_fc", "Init.py", "importOpenSW.py")
SKIPPED = shutil.ignore_patterns("__pycache__", "*.pyc")


def commit() -> str:
    try:
        return subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, check=True,
                              capture_output=True, text=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def build(out: Path) -> list[Path]:
    """Write the addon into *out*, replacing what the build wrote there
    before; anything else in *out* (a ``.git``) is left alone."""
    out.mkdir(parents=True, exist_ok=True)
    for old in WRITTEN:
        target = out / old
        if target.is_dir():
            shutil.rmtree(target)
        elif target.exists():
            target.unlink()
    shutil.copytree(SOURCE, out, ignore=SKIPPED, dirs_exist_ok=True)
    reader = out / PACKAGE / "sldprt"
    shutil.copytree(READER, reader, ignore=SKIPPED)
    for name in LEFT_OUT:
        (reader / name).unlink()
    for name in ("LICENSE", "NOTICE", "SECURITY.md"):
        shutil.copyfile(ROOT / name, out / name)
    (out / "version.txt").write_text(commit() + "\n", encoding="utf-8", newline="\n")
    return sorted(p for p in out.rglob("*") if p.is_file() and ".git" not in p.parts)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("-o", "--out", type=Path, default=ROOT / "_freecad" / "OpenSW")
    args = parser.parse_args(argv)
    files = build(args.out)
    print(f"{len(files)} files, {sum(f.stat().st_size for f in files) / 1e3:.0f} kB "
          f"in {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
