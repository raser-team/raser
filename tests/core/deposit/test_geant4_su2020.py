import json
import subprocess
import sys

import pytest

pytestmark = pytest.mark.geant4

# Geant4 permits one run per process in this binding.
RUN = """
import json
import sys

from raser.components.loader import read_g4setup
from raser.core.deposit.simulate_deposits import layout_of, simulate_deposits
from raser.core.device.build_device import Detector, device_json
from raser.core.seeding import seed_generators
from raser.supports import process

mode = sys.argv[1]
raw = device_json("Su2020-Diamond")
gap = 10000
setup = read_g4setup("device_alone")
setup["along_beam"] = ["source", {"gap": gap}, {"slot": "Device", "facing": "downstream"}]
setup["maxstep"] = 0.5
if mode == "geometry":
    from raser.core.deposit.geant4.detector_construction import GeneralDetectorConstruction
    from raser.core.deposit.geant4.g4ppyy_runtime import g4b

    setup["along_beam"] += [{"gap": 10}, {"slot": "second"}]
    devices = {slot: Detector("Su2020-Diamond", raw) for slot in ("Device", "second")}
    layout = layout_of(devices, setup)
    geometry = GeneralDetectorConstruction(devices, layout, setup)
    navigator = g4b.G4Navigator()
    navigator.SetWorldVolume(geometry.Construct())
    def volume(x, z):
        point = g4b.G4ThreeVector(x * g4b.um, 0, z * g4b.um)
        physical = navigator.LocateGlobalPointAndSetup(point, g4b.cppyy.nullptr, False)
        return str(physical.GetName()), str(physical.GetLogicalVolume().GetMaterial().GetName())

    depths = [gap + 0.075, gap + 150, gap + 300.225]
    result = {
        "centre": [volume(0, z) for z in depths],
        "edge": [volume(2150, z) for z in depths],
        "second": volume(0, gap + 300.30 + 10.075),
        "overlaps": [bool(p.CheckOverlaps()) for n, p in geometry.physical.items() if n != "world"],
        "thicknesses": [layout.slot("Device").thickness, layout.slot("Device").l_z],
    }
else:
    if mode == "bare":
        del raw["metal_layers"]
    if mode == "thick":
        raw["metal_layers"]["back"][0]["size"][2] = 0.30
    device = Detector("Su2020-Diamond", json.loads(json.dumps(raw)))
    beam = {
        "kind": "beam", "par_type": "alpha", "par_energy": 5.486,
        "particles": [{"offset": [2150, 0, 0]}] if mode == "edge" else [{}],
    }
    seed_generators(20200921)
    deposits = simulate_deposits(
        {"Device": device}, beam, setup, None, 20200921, {"Device": (None, None)},
        "any", None, fano=False, generated=12, generated_limit=10_000_000,
    )
    result = [[sum(e.e), sum(e.pairs), sorted(set(e.detector)), min(e.z), max(e.z)]
              for e in deposits.events]
print("RESULT " + json.dumps(result))
process.close()
"""


def _run(mode):
    done = subprocess.run(
        [sys.executable, "-c", RUN, mode], capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, done.stdout[-3000:] + done.stderr[-3000:]
    return json.loads(
        next(
            line[7:] for line in done.stdout.splitlines() if line.startswith("RESULT ")
        )
    )


def test_the_centre_crosses_both_gold_layers_but_the_edge_misses_them():
    result = _run("geometry")
    assert result["centre"] == [
        ["Device:top_au", "G4_Au"],
        ["Device", "Diamond"],
        ["Device:bot_au", "G4_Au"],
    ]
    assert result["edge"] == [
        ["world", "G4_Galactic"],
        ["Device", "Diamond"],
        ["world", "G4_Galactic"],
    ]
    assert result["second"] == ["second:bot_au", "G4_Au"]
    assert result["overlaps"] == [False] * 6
    assert result["thicknesses"] == pytest.approx([300.30, 300])


def test_alpha_loses_energy_in_gold_but_only_diamond_produces_recorded_pairs():
    spectra = {mode: _run(mode) for mode in ("coated", "bare", "edge", "thick")}
    for events in spectra.values():
        assert len(events) == 12
        for energy, pairs, slots, z_min, z_max in events:
            assert 5.2 < energy <= 5.486 + 1e-9
            assert slots == ["Device"]
            assert 0 <= z_min <= z_max <= 300
            assert pairs == pytest.approx(energy * 1e6 / 13.1)

    means = {
        mode: sum(e[0] for e in events) / len(events)
        for mode, events in spectra.items()
    }
    assert means["bare"] == pytest.approx(5.486, abs=1e-6)
    assert means["edge"] == pytest.approx(means["bare"], abs=1e-6)
    assert 0.045 < means["bare"] - means["coated"] < 0.09
    assert 0.045 < means["coated"] - means["thick"] < 0.09
