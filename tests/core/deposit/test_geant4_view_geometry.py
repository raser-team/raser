import json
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


def test_view_geometry_gdml_import_uses_vis_mac_and_writes_picture(tmp_path) -> None:
    gdml = tmp_path / "synthetic_rotated_replica.gdml"
    gdml.write_text(
        textwrap.dedent(
            """\
            <?xml version="1.0" encoding="UTF-8"?>
            <gdml>
              <define>
                <rotation name="rot_z_35" x="0" y="0" z="35" unit="deg"/>
              </define>
              <materials/>
              <solids>
                <box name="world_solid" x="80" y="80" z="80" lunit="mm"/>
                <box name="plate_solid" x="18" y="10" z="2" lunit="mm"/>
                <box name="array_box" x="16" y="4" z="2" lunit="mm"/>
                <box name="cell_solid" x="4" y="4" z="2" lunit="mm"/>
              </solids>
              <structure>
                <volume name="Plate">
                  <materialref ref="G4_Si"/>
                  <solidref ref="plate_solid"/>
                </volume>
                <volume name="Cell">
                  <materialref ref="G4_Cu"/>
                  <solidref ref="cell_solid"/>
                </volume>
                <volume name="Array">
                  <materialref ref="G4_Galactic"/>
                  <solidref ref="array_box"/>
                  <replicavol number="4">
                    <volumeref ref="Cell"/>
                    <replicate_along_axis>
                      <direction x="1"/>
                      <width value="4" unit="mm"/>
                      <offset value="0" unit="mm"/>
                    </replicate_along_axis>
                  </replicavol>
                </volume>
                <volume name="World">
                  <materialref ref="G4_Galactic"/>
                  <solidref ref="world_solid"/>
                  <physvol>
                    <volumeref ref="Plate"/>
                    <position name="p_plate" x="0" y="0" z="10" unit="mm"/>
                    <rotationref ref="rot_z_35"/>
                  </physvol>
                  <physvol>
                    <volumeref ref="Array"/>
                    <position name="p_array" x="-8" y="12" z="14" unit="mm"/>
                  </physvol>
                </volume>
              </structure>
              <setup name="Default" version="1.0">
                <world ref="World"/>
              </setup>
            </gdml>
            """
        ),
        encoding="utf-8",
    )
    script = textwrap.dedent(
        f"""
        import json
        from pathlib import Path

        from raser.core.device.build_device import Detector
        from raser.core.deposit import view_geometry as vg
        from raser.supports import process

        recorded_focus: list[str] = []
        real_focus = vg.offscreen_focus_commands

        def spy_focus(*args, **kwargs):
            commands = list(real_focus(*args, **kwargs))
            recorded_focus.extend(commands)
            return commands

        vg.offscreen_focus_commands = spy_focus

        source = {{
            "kind": "beam",
            "par_type": "e-",
            "par_energy": 10.0,
        }}
        g4setup = {{
            "geant4_model": "gdml_import",
            "world": "G4_Galactic",
            "maxstep": 1.0,
            "world_half_size_um": 60000.0,
            "gdml": {{"file": {str(gdml)!r}}},
            "source": {{
                "at": [0.0, 0.0, -30000.0],
                "towards": [0.0, 0.0, 10000.0],
            }},
        }}
        try:
            vg.view_geometry(
                {{"Device": Detector("HPK-Si-PiN")}},
                source,
                g4setup,
                1,
                3,
                "TSG_OFFSCREEN",
                "g4_gdml",
            )
        finally:
            process.close()
        Path("focus_commands.json").write_text(json.dumps(recorded_focus), encoding="utf-8")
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

    written = tmp_path / "g4_gdml.png"
    assert written.is_file()
    assert written.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
    assert written.stat().st_size > 1000

    focus_commands = json.loads((tmp_path / "focus_commands.json").read_text(encoding="utf-8"))
    assert focus_commands == [
        "/vis/viewer/set/background 1 1 1",
        "/vis/viewer/set/lineSegmentsPerCircle 36",
    ]
