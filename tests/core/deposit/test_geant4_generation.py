from __future__ import annotations

import json
import math
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from raser.core.device.build_device import Detector
from raser.supports.paths import component_path

pytestmark = pytest.mark.geant4

SOURCE_ROOT = Path(__file__).resolve().parents[3] / "src"

# One Geant4 kernel per process so neither a prior test's run manager nor an
# unseeded ROOT random stream affects the trajectory sequence.
RUN = """
import json
import sys

from raser.core.deposit.simulate_deposits import simulate_deposits
from raser.core.device.build_device import Detector
from raser.supports.seeding import seed_generators
from raser.supports import process

case = json.loads(sys.argv[1])
seed_generators(case["seed"])
try:
    deposits = simulate_deposits(
        {"Device": Detector(case["device"])},
        case["source"],
        None,
        case["events"],
        case["seed"],
        {"Device": (None, None)},
        "all",
        None,
        generated_limit=case["generated_limit"],
    )
    fields = ("event", "x", "y", "z", "x_start", "y_start", "z_start", "t", "e")
    payload = {
        "generated_events": deposits.generated_events,
        "events": [{field: getattr(ev, field) for field in fields} for ev in deposits.events],
    }
    print("RESULT " + json.dumps(payload))
finally:
    process.close()
"""


def _simulate(case: dict[str, Any]) -> dict[str, Any]:
    environment = dict(os.environ)
    environment["PYTHONPATH"] = os.pathsep.join(
        [str(SOURCE_ROOT), *filter(None, [environment.get("PYTHONPATH")])]
    )
    done = subprocess.run(
        [sys.executable, "-c", RUN, json.dumps(case)],
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )
    lines = [line for line in done.stdout.splitlines() if line.startswith("RESULT ")]
    assert done.returncode == 0 and lines, done.stdout[-2000:] + done.stderr[-2000:]
    return json.loads(lines[-1][len("RESULT ") :])


def _on_side_face(x: float, y: float, l_x: float, l_y: float) -> bool:
    return (
        abs(x) <= 1e-6
        or abs(x - l_x) <= 1e-6
        or abs(y) <= 1e-6
        or abs(y - l_y) <= 1e-6
    )


def test_geant4_generates_until_enough_events_are_recorded() -> None:
    device = Detector("HPK-Si-PiN")
    source = {
        "name": "Sr90",
        "kind": "decay_source",
        "nuclides": [[38, 90], [39, 90]],
        "par_radius": 2500,
        "par_cone": 15,
        "activity": 3.7e7,
    }
    # about one Sr-90 decay in thirty leaves energy in the device alone
    result = _simulate(
        {
            "device": "HPK-Si-PiN",
            "source": source,
            "events": 5,
            "seed": 3,
            "generated_limit": 5000,
        }
    )

    events = result["events"]
    generated_events = result["generated_events"]
    assert len(events) == 5
    assert 5 < generated_events < 5000
    # the run stopped at the event that made the fifth: nothing generated after it
    assert events[-1]["event"] == generated_events - 1

    # DEVICE_ALONE places the 5 mm Sr-90 disk 17 mm above z = 0 with a 15 deg
    # cone: most recorded betas enter through the top face z = 0, while oblique
    # tracks can enter a side face and a soft beta can have a zero-energy
    # initial step (dropped by deposits_of_steps) before its first recorded
    # deposit within one maxstep of z = 0. G4StepLimiterPhysics limits charged
    # particles only, so strict <= 2 um step length is asserted on the on-axis
    # charged pion test below rather than every Sr-90 secondary deposit.
    top_face_entries = 0
    for event in events:
        for k in range(len(event["t"])):
            xs, ys, zs = event["x_start"][k], event["y_start"][k], event["z_start"][k]
            xm, ym, zm = event["x"][k], event["y"][k], event["z"][k]
            assert -1e-6 <= xs <= device.l_x + 1e-6
            assert -1e-6 <= ys <= device.l_y + 1e-6
            assert -1e-6 <= zs <= device.l_z + 1e-6
            assert -1e-6 <= xm <= device.l_x + 1e-6
            assert -1e-6 <= ym <= device.l_y + 1e-6
            assert -1e-6 <= zm <= device.l_z + 1e-6
            assert event["e"][k] > 0.0
            assert math.dist((xs, ys, zs), (xm, ym, zm)) > 0.0

        first = min(range(len(event["t"])), key=lambda k: event["t"][k])
        xs = event["x_start"][first]
        ys = event["y_start"][first]
        zs = event["z_start"][first]
        dz = 2.0 * (event["z"][first] - zs)
        assert zs < device.l_z - 1e-6
        if abs(zs) <= 1e-6:
            top_face_entries += 1
            assert dz > 0.0
        else:
            assert _on_side_face(xs, ys, device.l_x, device.l_y) or (
                0.0 < zs <= 2.0 + 1e-6
            )

    assert top_face_entries >= 3


def test_geant4_on_axis_beam_first_step_starts_on_top_face() -> None:
    device = Detector("HPK-Si-PiN")
    source = json.loads(component_path("source", "beam", "pion.json").read_text())
    result = _simulate(
        {
            "device": "HPK-Si-PiN",
            "source": source,
            "events": 5,
            "seed": 3,
            "generated_limit": 50,
        }
    )

    events = result["events"]
    assert len(events) == 5
    assert result["generated_events"] == 5
    # an on-axis 1 GeV pion hits the centre of the top face z = 0 and deposits
    # energy in its first step, bounded by DEVICE_ALONE maxstep = 2 um
    for event in events:
        first = min(range(len(event["t"])), key=lambda k: event["t"][k])
        assert event["x_start"][first] == pytest.approx(device.l_x / 2.0, abs=1e-6)
        assert event["y_start"][first] == pytest.approx(device.l_y / 2.0, abs=1e-6)
        assert event["z_start"][first] == pytest.approx(0.0, abs=1e-6)
        assert 0.0 < 2.0 * (event["z"][first] - event["z_start"][first]) <= 2.0 + 1e-6


@pytest.mark.parametrize(
    "kwargs",
    [
        {"particles": [], "par_num": 1},
        {"particles": None, "par_num": 1},
        {"particles": [{"par_num": 2}]},
    ],
)
def test_primary_action_rejects_conflicting_keys(kwargs):
    from raser.core.deposit.geant4.primary_generator_action import (
        GeneralPrimaryGeneratorAction,
    )

    with pytest.raises(ValueError, match="par_num"):
        GeneralPrimaryGeneratorAction(None, None, 0, 0, None, None, None, **kwargs)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"particles": [], "par_num": 1},
        {"particles": None, "par_num": 1},
        {"nuclides": {}, "par_num": 1},
        {"particles": [{"par_num": 2}]},
    ],
)
def test_action_initialization_rejects_conflicting_keys(kwargs):
    from raser.core.deposit.geant4.action_initialization import (
        GeneralActionInitialization,
    )

    with pytest.raises(ValueError, match="par_num"):
        GeneralActionInitialization(*([None] * 11), **kwargs)


@pytest.mark.parametrize(
    "configuration",
    [
        {"particles": None, "par_num": 1},
        {"nuclides": {}, "par_num": 1},
        {"particles": [{"par_num": 2}]},
    ],
)
def test_interaction_rejects_conflicting_keys(configuration):
    from raser.core.deposit.geant4.interaction import GeneralG4Interaction

    with pytest.raises(ValueError, match="par_num"):
        GeneralG4Interaction(None, None, configuration, 0)
