import os
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = [pytest.mark.geant4, pytest.mark.slow]

SOURCE_ROOT = Path(__file__).resolve().parents[3] / "src"

# The entries that run Geant4, each called as its callers call it.
ENTRIES = """
import gc, json, os, sys
from raser.core.device.build_device import Detector
from raser.core.deposit.geant4.g4ppyy_runtime import g4b
from raser.core.deposit.simulate_deposits import simulate_deposits
from raser.core.deposit.view_geometry import view_geometry
from raser.supports import process
from raser.supports.components import load_component
from raser.supports.paths import project_root_context
from raser_app.cflm import cflm_p1

BEAM = {"kind": "beam", "par_type": "pi-", "par_energy": 10000.0}
# the beam crosses the device of the slot "first", then that of "second"
SETUP = {
    "geant4_model": "device", "world": "G4_Galactic", "maxstep": 2, "objects": {},
    "along_beam": ["source", {"gap": 500}, {"slot": "first"}, {"gap": 500}, {"slot": "second"}],
}

def device(name, material=None):
    found = Detector(name)
    if material:
        found.material = material
    return found

def deposits(source=BEAM, second=None):
    devices = {"first": device("HPK-Si-PiN"), "second": device("HPK-Si-PiN", second)}
    found = simulate_deposits(
        devices, source, SETUP, None, 1,
        {"first": (None, None), "second": (None, None)}, "all", None, generated=2, generated_limit=10_000_000,
    )
    print("RESULT", found.generated_events, "generated", len(found.events), "recorded")

def view(driver="TSG_OFFSCREEN", output="picture"):
    view_geometry({"Device": device("HPK-Si-PiN")}, BEAM, None, 1, 1, driver, output)
    owned = g4b._managers.VisExecutive.__python_owns__
    print("RESULT picture", os.path.getsize("picture.png") > 0, "manager", owned)

def cflm(material=None):
    with project_root_context(None, ("raser_app/cflm",)):
        _, bunches = load_component("source", "cflm_p1")
    energies = cflm_p1.simulate_bunches(bunches, 1, device("NJU-PiN", material))[2]
    pads = [pad for side in energies.values() for pad in side.values()]
    print("RESULT", len(pads), "pads", sorted(set(map(len, pads))), "bunches")

def refused(name, run):
    try:
        run()
    except RuntimeError as error:
        print("REFUSED", name, error)
"""

# One entry runs; then each is asked for a second run.
SECOND_RUNS = (
    ENTRIES
    + """
{"deposits": deposits, "view": view, "cflm": cflm}[sys.argv[1]]()
g4b.G4UIExecutive = lambda *arguments: print("SESSION")
refused("deposits", deposits)
refused("view", lambda: view("OGL", None))
refused("cflm", cflm)
process.close()
"""
)

# A run fails at one of its stages: in its geometry after the first slot is
# placed, in the actions that Geant4 builds, at a driver that is not
# registered, in the geometry of cflm after its pipe is placed. Then it is
# said of each volume in the store of Geant4 whether Python is to delete it.
FAILED_RUN = (
    ENTRIES
    + """
failing = {
    "geometry": lambda: deposits(second="Ge"),
    "actions": lambda: deposits({**BEAM, "par_type": ["pi-", "e-"], "par_energy": [10000.0]}),
    "view": lambda: view("DAWNFILE", None),
    "cflm": lambda: cflm("Ge"),
}
try:
    failing[sys.argv[1]]()
except Exception as error:
    print("FAILED", f"{type(error).__name__}: {error}")
gc.collect()
g4b.include("G4PhysicalVolumeStore.hh")
store = g4b.cppyy.gbl.G4PhysicalVolumeStore.GetInstance()
print("VOLUMES", [store.at(i).__python_owns__ for i in range(store.size())])
refused("deposits", deposits)
process.close()
"""
)


def _lines_of(script: str, case: str, folder: Path) -> list[str]:
    """The lines a process printed that ran the script on the case and ended
    as a process should."""
    environment = dict(os.environ)
    environment["PYTHONPATH"] = os.pathsep.join(
        [str(SOURCE_ROOT), *filter(None, [environment.get("PYTHONPATH")])]
    )
    done = subprocess.run(
        [sys.executable, "-c", script, case],
        cwd=folder,
        env=environment,
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0, done.stdout[-3000:] + done.stderr[-3000:]
    return done.stdout.splitlines()


def _refused(lines: list[str]) -> list[str]:
    """The entries that were refused a run because the process had had one."""
    return [
        line.split()[1]
        for line in lines
        if line.startswith("REFUSED ")
        and "Geant4 has already run in this process" in line
    ]


@pytest.mark.parametrize(
    "first, result",
    [
        ("deposits", "RESULT 2 generated 2 recorded"),
        # the vis manager of the process is still Python's to release
        ("view", "RESULT picture True manager True"),
        ("cflm", "RESULT 24 pads [1] bunches"),
    ],
)
def test_the_run_of_an_entry_is_the_only_one_of_its_process(
    first: str, result: str, tmp_path: Path
) -> None:
    # a second run aborts the process in Geant4 (Tracking0011); refused, the
    # process goes on and ends well, and a refused view opens no session
    lines = _lines_of(SECOND_RUNS, first, tmp_path)

    assert result in lines
    assert _refused(lines) == ["deposits", "view", "cflm"]
    assert "SESSION" not in lines


def test_no_run_starts_once_the_managers_of_geant4_are_released(
    tmp_path: Path,
) -> None:
    # a run after process.close() would work on managers that are deleted
    script = ENTRIES + 'process.close()\nrefused("deposits", deposits)\n'

    assert _refused(_lines_of(script, "", tmp_path)) == ["deposits"]


@pytest.mark.parametrize(
    "stage, error, volumes",
    [
        # the world and the first slot; the second was not built
        (
            "geometry",
            "ValueError: no Geant4 material for the device of slot 'second'",
            2,
        ),
        ("actions", "ValueError: par_type has 2 particles and par_energy 1", 3),
        ("view", "RuntimeError: Geant4 refused the command '/vis/open DAWNFILE'", 2),
        # the world and the pipe; the pads were not built
        (
            "cflm",
            "ValueError: the Geant4 of cflm builds pads of Si or SiC, not of Ge",
            2,
        ),
    ],
)
def test_a_run_that_fails_leaves_a_process_that_ends_well(
    stage: str, error: str, volumes: int, tmp_path: Path
) -> None:
    # the error reaches the caller as it was raised; the volumes that the
    # failed run had built are Geant4's: Python deleting them ends the process
    # with a segmentation fault, and deletes a mother volume before those
    # placed in it; the failed run was still the one of its process
    lines = _lines_of(FAILED_RUN, stage, tmp_path)

    assert any(line.startswith(f"FAILED {error}") for line in lines)
    assert f"VOLUMES {[False] * volumes}" in lines
    assert _refused(lines) == ["deposits"]
