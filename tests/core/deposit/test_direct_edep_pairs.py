from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from raser.core.deposit import ionization
from raser.core.deposit.deposits import EventDeposits
from raser.core.deposit.deposits import read_deposits
from raser.core.deposit.deposits import write_deposits
from raser.core.deposit.ionization import ionized_pairs
from raser.core.deposit.simulate_deposits import simulate_deposits
from raser.supports.seeding import seed_generators


def _event(slots: list[str], energy: list[float]) -> EventDeposits:
    coords = [0.0] * len(energy)
    return EventDeposits(3, slots, coords, coords, coords, coords, energy)


@pytest.mark.parametrize("fano", [False, True])
def test_mixed_slots_keep_the_same_silicon_pairs(fano: bool) -> None:
    mixed = _event(
        ["front", "calorimeter", "rear", "calorimeter"], [0.1, 50.0, 0.2, 2.0]
    )
    silicon = _event(["Si", "Si"], [0.1, 0.2])

    seed_generators(11)
    pairs, _ = ionized_pairs(
        mixed, {"front": "Si", "calorimeter": None, "rear": "Si"}, fano
    )
    seed_generators(11)
    silicon_pairs, _ = ionized_pairs(silicon, "Si", fano)

    assert pairs[::2] == silicon_pairs
    assert pairs[1::2] == [0.0, 0.0]


@pytest.mark.parametrize("material", [None, {"calorimeter": None}])
def test_all_direct_edep_skips_creating_the_fano_stream(
    material: dict[str, None] | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        ionization, "stream", lambda *args: pytest.fail("opened Fano stream")
    )
    event = _event(["calorimeter", "calorimeter"], [50.0, 2.0])

    pairs, positions = ionized_pairs(event, material, fano=True)

    assert pairs == [0.0, 0.0]
    assert positions == [[0.0, 0.0, 0.0, 0.0]] * 2


def test_direct_edep_round_trip_preserves_energy_and_zero_pairs(tmp_path: Path) -> None:
    device = SimpleNamespace(
        l_x=1000.0, l_y=1000.0, l_z=20000.0, material="Si", direct_edep=True
    )
    source = {"kind": "toy_mip", "landau_sampling": False, "packets": 2}
    deposits = simulate_deposits(
        {"Device": device}, source, None, 1, 5, {"Device": (None, None)}, "all", None,
        generated_limit=10_000_000,
    )
    path = str(tmp_path / "deposit.h5")
    write_deposits(path, deposits)

    [event] = read_deposits(path).events

    assert event.e == pytest.approx([2.88, 2.88])
    assert event.pairs == [0.0, 0.0]


# Geant4 supports one run per process.
RUN = """
import json
from types import SimpleNamespace

from raser.core.deposit.simulate_deposits import simulate_deposits
from raser.supports.seeding import seed_generators
from raser.supports import process

devices = {
    "si": SimpleNamespace(l_x=1000.0, l_y=1000.0, l_z=300.0, material="Si", direct_edep=False),
    "calorimeter": SimpleNamespace(
        l_x=1000.0, l_y=1000.0, l_z=20000.0, material="Si", direct_edep=True
    ),
}
setup = {
    "geant4_model": "device",
    "world": "G4_Galactic",
    "maxstep": 100,
    "objects": {},
    "source": {},
    "along_beam": ["source", {"gap": 1000}, {"slot": "si"}, {"slot": "calorimeter"}],
}
source = {"kind": "beam", "par_type": "proton", "par_energy": 200.0}
seed_generators(5)
try:
    deposits = simulate_deposits(
        devices, source, setup, 3, 5, dict.fromkeys(devices, (None, None)), "all", None,
        generated_limit=10_000_000,
    )
    print("RESULT " + json.dumps([
        {"detector": event.detector, "e": event.e, "pairs": event.pairs}
        for event in deposits.events
    ]), flush=True)
finally:
    process.close()
"""


@pytest.mark.geant4
def test_geant4_deposits_energy_with_zero_pairs_in_the_calorimeter() -> None:
    done = subprocess.run(
        [sys.executable, "-c", RUN], capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, done.stdout[-3000:] + done.stderr[-3000:]
    [result] = [
        line.removeprefix("RESULT ")
        for line in done.stdout.splitlines()
        if line.startswith("RESULT ")
    ]
    events = json.loads(result)

    assert len(events) == 3
    for event in events:
        calorimeter = [
            i for i, name in enumerate(event["detector"]) if name == "calorimeter"
        ]
        silicon = [i for i, name in enumerate(event["detector"]) if name == "si"]

        assert calorimeter and silicon
        assert all(event["pairs"][i] == 0.0 for i in calorimeter)
        assert sum(event["e"][i] for i in calorimeter) > 0.0
        assert sum(event["pairs"][i] for i in silicon) > 0.0
