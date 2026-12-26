#!/usr/bin/env python3
"""Build the addon, install it in a FreeCAD with an empty profile, test it.

    python tests/run_in_freecad.py freecadcmd
    python tests/run_in_freecad.py xvfb-run -a freecad     # with its window
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS.parent / "tools"))

import freecad_addon  # noqa: E402


def main(command: list[str]) -> int:
    if not command:
        print(__doc__)
        return 2
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as name:
        home = Path(name)
        report = home / "report.txt"
        env = {**os.environ, "OPENSW_TESTS": str(TESTS), "OPENSW_REPORT": str(report)}
        env.update({k: str(home) for k in ("HOME", "FREECAD_USER_HOME", "FREECAD_USER_DATA",
                                           "FREECAD_USER_TEMP")})
        freecad_addon.build(home / "Mod" / "OpenSW")
        # FreeCAD runs a script given to it; the addon is loaded by then.
        done = subprocess.run([*command, str(TESTS / "inside_freecad.py")], env=env,
                              timeout=600, check=False)
        print(report.read_text(encoding="utf-8") if report.exists() else "no report", flush=True)
    return done.returncode


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
