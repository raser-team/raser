import os
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = [pytest.mark.geant4, pytest.mark.slow]

SOURCE_ROOT = Path(__file__).resolve().parents[3] / "src"

# The entries that run Geant4, each called as its callers call it.
ENTRIES = """
import json, sys
from raser.core.device.build_device import Detector
from raser.core.deposit.geant4.g4ppyy_runtime import g4b
from raser.core.deposit.simulate_deposits import simulate_deposits
from raser.core.deposit.view_geometry import view_geometry
from raser.supports import process
from raser.supports.paths import app_file_path
from raser_app.cflm import cflm_p1

BEAM = {"kind": "beam", "par_type": "pi-", "par_energy": 10000.0}

def device(name, material=None):
    found = Detector(name)
    if material:
        found.material = material
    return found

def deposits(source=BEAM, material=None):
    simulate_deposits(
        {"Device": device("HPK-Si-PiN", material)}, source, None, None, 1,
        {"Device": (None, None)}, "all", None, generated=2,
    )

def view(driver="TSG_OFFSCREEN", output="picture"):
    view_geometry({"Device": device("HPK-Si-PiN")}, BEAM, None, 1, 1, driver, output)

def cflm(material=None):
    with open(app_file_path("raser_app/cflm", "cflm_p1.json")) as file:
        bunches = json.load(file)
    cflm_p1.simulate_bunches(bunches, 1, device("NJU-PiN", material))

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

# A run fails at one of its stages: in its geometry, in the actions that
# Geant4 builds, at a driver that is not registered, in the geometry of cflm
# after its physics list.
FAILED_RUN = (
    ENTRIES
    + """
failing = {
    "geometry": lambda: deposits(material="Ge"),
    "actions": lambda: deposits({**BEAM, "par_type": ["pi-", "e-"], "par_energy": [10000.0]}),
    "view": lambda: view("DAWNFILE", None),
    "cflm": lambda: cflm("Ge"),
}
try:
    failing[sys.argv[1]]()
except Exception as error:
    print("FAILED", type(error).__name__)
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


@pytest.mark.parametrize("first", ["deposits", "view", "cflm"])
def test_the_run_of_an_entry_is_the_only_one_of_its_process(
    first: str, tmp_path: Path
) -> None:
    # a second run aborts the process in Geant4 (Tracking0011); refused, the
    # process goes on and ends well, and a refused view opens no session
    lines = _lines_of(SECOND_RUNS, first, tmp_path)

    assert _refused(lines) == ["deposits", "view", "cflm"]
    assert "SESSION" not in lines


@pytest.mark.parametrize(
    "stage, error",
    [
        ("geometry", "ValueError"),
        ("actions", "ValueError"),
        ("view", "RuntimeError"),
        ("cflm", "ValueError"),
    ],
)
def test_a_run_that_fails_leaves_a_process_that_ends_well(
    stage: str, error: str, tmp_path: Path
) -> None:
    # the error reaches the caller as it was raised; Python deleting what the
    # failed run had given to Geant4 ends the process with a segmentation
    # fault; the failed run was still the one of its process
    lines = _lines_of(FAILED_RUN, stage, tmp_path)

    assert f"FAILED {error}" in lines
    assert _refused(lines) == ["deposits"]
