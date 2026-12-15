import os
import subprocess
import sys
from pathlib import Path

import pytest

SOURCE = Path(__file__).resolve().parents[2] / "src"


def _run(script: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-c", script],
        env={**os.environ, "PYTHONPATH": str(SOURCE)},
        capture_output=True,
        text=True,
    )


# Deliberate change: `import ROOT` at the top of core/field/devsim_field.py:
# that module and those that import it are listed.
def test_no_module_needs_pyroot_to_be_imported() -> None:
    """Without PyROOT every module is imported; only those that drive Geant4
    stop, at the cppyy they call it through."""
    completed = _run(
        """
import importlib, pkgutil, sys
sys.modules["ROOT"] = None
sys.modules["cppyy"] = None
import raser, raser_app, raser_bench
stopped = []
for package in (raser, raser_app, raser_bench):
    for module in pkgutil.walk_packages(package.__path__, package.__name__ + "."):
        if module.name.endswith("__main__"):
            continue
        try:
            importlib.import_module(module.name)
        except ImportError as error:
            if error.name == "ROOT":
                stopped.append(module.name)
print("stopped at PyROOT:", *stopped)
"""
    )
    assert completed.returncode == 0, completed.stderr
    # some modules print as they are imported; the last line is this script's
    assert completed.stdout.splitlines()[-1] == "stopped at PyROOT:"


# Deliberate change: `import ROOT` at the top of supports/root.py: PyROOT is
# loaded before anything reads an attribute.
@pytest.mark.root
def test_pyroot_starts_in_batch_mode_at_the_first_attribute_read() -> None:
    completed = _run(
        """
import sys
from raser.supports.root import ROOT
from raser.supports import figures
import raser.core.current.draw
assert "ROOT" not in sys.modules, "PyROOT was loaded by an import"
histogram = ROOT.TH1F("h", "", 2, 0.0, 1.0)
assert sys.modules["ROOT"].gROOT.IsBatch()
assert isinstance(histogram, sys.modules["ROOT"].TH1F)
"""
    )
    assert completed.returncode == 0, completed.stderr


# Deliberate change: SetBatch(True) at every first read, whoever imported
# ROOT: the caller's interactive session turns into a batch one.
@pytest.mark.root
def test_a_root_the_caller_imported_keeps_its_mode_until_a_canvas_is_drawn() -> None:
    completed = _run(
        """
import ROOT as real
real.gROOT.SetBatch(False)
from raser.supports.root import ROOT
from raser.supports import figures
ROOT.TH1F("h", "", 2, 0.0, 1.0)
assert not real.gROOT.IsBatch(), "a histogram changed the caller's mode"
figures.canvas()
assert real.gROOT.IsBatch(), "a canvas was made outside batch mode"
"""
    )
    assert completed.returncode == 0, completed.stderr


# Deliberate change: drop `__setattr__` from the stand-in: the assignment
# stays on the stand-in and ROOT keeps printing below the warning level.
@pytest.mark.root
def test_an_assignment_reaches_the_root_module() -> None:
    completed = _run(
        """
import ROOT as real
from raser.supports.root import ROOT
ROOT.gErrorIgnoreLevel = ROOT.kWarning
assert real.gErrorIgnoreLevel == real.kWarning
"""
    )
    assert completed.returncode == 0, completed.stderr
