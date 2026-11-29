import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

pytestmark = [pytest.mark.geant4, pytest.mark.slow]

SOURCE_ROOT = Path(__file__).resolve().parents[3] / "src"


def test_view_geometry_writes_an_offscreen_picture(tmp_path) -> None:
    # view_geometry sets up the Geant4 kernel of its process, as the deposit
    # stage does before it exits: a kernel another test has run refuses the
    # commands of its macros
    script = textwrap.dedent(
        """
        import json

        from raser.core.device.build_device import Detector
        from raser.core.deposit.view_geometry import view_geometry
        from raser.supports import process
        from raser.supports.paths import component_path

        source = json.loads(component_path("source", "decay", "Sr90.json").read_text())
        try:
            # TSG_OFFSCREEN is one of Geant4's own drivers, which g4ppyy does
            # not register: the picture exists only when RASER registers them
            view_geometry(
                {"Device": Detector("HPK-Si-PiN")},
                source,
                None,
                1,
                3,
                "TSG_OFFSCREEN",
                "g4_geometry",
            )
        finally:
            process.close()
        """
    )
    environment = dict(os.environ)
    environment["PYTHONPATH"] = os.pathsep.join(
        [str(SOURCE_ROOT), *filter(None, [environment.get("PYTHONPATH")])]
    )
    run = subprocess.run(
        [sys.executable, "-c", script],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
    )
    assert run.returncode == 0, run.stdout[-3000:] + run.stderr[-3000:]

    written = tmp_path / "g4_geometry.png"
    assert written.is_file()
    assert written.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
    assert written.stat().st_size > 1000
    # the one picture asked for, and no other file of the driver in the
    # working directory
    assert sorted(p.name for p in tmp_path.iterdir()) == ["g4_geometry.png"]
