import json
import subprocess
import sys

import pytest

pytestmark = pytest.mark.geant4

# Geant4 permits one run per process in this binding.
RUN = """
import json

from raser.core.deposit.geant4.detector_construction import GeneralDetectorConstruction
from raser.core.deposit.geant4.g4ppyy_runtime import g4b
from raser.core.deposit.simulate_deposits import layout_of
from raser.core.device.build_device import Detector, device_json
from raser.supports import process
from raser.supports.components import read_g4setup

raw = device_json("ATLAS18SS")
for key in ("layout", "mesh", "doping"):
    del raw[key]
raw |= {
    "l_x": 1000.0, "l_y": 500.0, "l_z": 305.0, "read_ele_num": 12,
    "cross_section": {
        "bulk": {"type": "p", "concentration_cm3": 3e12},
        "implants": [
            {"name": "strip", "type": "n", "concentration_cm3": 1e19, "width_um": 16, "depth_um": 1, "electrode": "top"},
            {"name": "back", "side": "back", "type": "p", "concentration_cm3": 1e15, "depth_um": 1, "electrode": "bot"},
        ],
        "front_layers": [
            {"name": "oxide", "material": "SiO2", "thickness_um": 1},
            {"name": "metal", "material": "Al", "thickness_um": 2, "width_um": 22, "electrode": "top"},
            {"name": "passivation", "material": "SiO2", "thickness_um": 1},
        ],
    },
}
setup = read_g4setup("device_alone")
setup["along_beam"] = ["source", {"gap": 10000}, {"slot": "Device", "facing": "downstream"}]
devices = {"Device": Detector("ATLAS18SS", raw)}
layout = layout_of(devices, setup)
geometry = GeneralDetectorConstruction(devices, layout, setup)
navigator = g4b.G4Navigator()
navigator.SetWorldVolume(geometry.Construct())
# the navigator finds its way inside replicas only in a closed geometry
g4b.include("G4GeometryManager.hh")
g4b.G4GeometryManager.GetInstance().CloseGeometry(True)
slot = layout.slot("Device")

def material(x, z):
    # facing downstream turns x over: ask at the place the slot gives
    place = g4b.G4ThreeVector(*(c * g4b.um for c in slot.to_world(x, 250.0, z)))
    volume = navigator.LocateGlobalPointAndSetup(place, g4b.cppyy.nullptr, False)
    return str(volume.GetLogicalVolume().GetMaterial().GetName())

first = (1000 - 12 * 75.5) / 2
result = {
    "stack": [material(first + 5.5 * 75.5, z) for z in (150, -0.5, -2, -3.5, -4.5)],
    "beside": [material(first + 5 * 75.5, z) for z in (150, -0.5, -2, -3.5, -4.5)],
    "across": [material(first + 7.5 * 75.5 + dx, -2) for dx in (-11.1, -10.9, 10.9, 11.1)],
    "strips": sum(
        material(first + (k + 0.5) * 75.5, -2) == "G4_Al" for k in range(-1, 14) if 0 < first + (k + 0.5) * 75.5 < 1000
    ),
    "overlaps": [n for n, p in geometry.physical.items() if n != "world" and p.CheckOverlaps()],
    "thickness": slot.thickness,
}
print("RESULT " + json.dumps(result))
process.close()
"""


def test_geant4_has_the_layers_and_strips_of_the_cross_section():
    done = subprocess.run(
        [sys.executable, "-c", RUN], capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, done.stdout[-3000:] + done.stderr[-3000:]
    result = json.loads(
        next(
            line[7:] for line in done.stdout.splitlines() if line.startswith("RESULT ")
        )
    )
    glass = "G4_SILICON_DIOXIDE"
    assert result["stack"] == ["G4_Si", glass, "G4_Al", glass, "G4_Galactic"]
    assert result["beside"] == ["G4_Si", glass, glass, glass, "G4_Galactic"]
    # a strip 22 um wide in the middle of its pitch, in each of the 12
    assert result["across"] == [glass, "G4_Al", "G4_Al", glass]
    assert result["strips"] == 12
    assert result["overlaps"] == []
    assert result["thickness"] == pytest.approx(309)
