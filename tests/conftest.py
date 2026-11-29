from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest


os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
os.environ.setdefault("OMP_NUM_THREADS", "1")
os.environ.setdefault("MPLCONFIGDIR", "/tmp/fucx/matplotlib")

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
SOURCE_ROOT = REPOSITORY_ROOT / "src"
if str(SOURCE_ROOT) not in sys.path:
    sys.path.insert(0, str(SOURCE_ROOT))


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    """Release what the runtimes of the tests registered, as raser does at
    the end of its process: Geant4's managers left to the interpreter's exit
    crash it (segmentation fault in ~G4VisManager)."""
    from raser.supports import process

    process.close()


@pytest.fixture(autouse=True)
def examples_of_the_test(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory) -> None:
    """The examples a project name is looked up in: an empty folder of the
    test, not examples/ of the source tree, which a test does not write."""
    from raser.lifecycle import new
    from raser.lifecycle import workflow
    from raser.supports import paths

    examples = tmp_path_factory.mktemp("examples")
    monkeypatch.setattr(paths, "examples_root", lambda: examples)
    monkeypatch.setattr(new, "examples_root", lambda: examples)
    monkeypatch.setattr(workflow, "examples_root", lambda: examples)


@pytest.fixture
def write_config():
    """Writes config.json of an experiment in a folder: the settings a test
    runs it with, all of them, as a project made with raser new --from holds them."""

    def write(folder: Path, config: dict) -> Path:
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "config.json").write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
        return folder

    return write


@pytest.fixture
def signal_config(write_config):
    """Writes config.json of a signal experiment in a folder: that of the
    example examples/HPK-Si-PiN/signal, on `device`, with `settings`
    (address -> value) in place of its own and `scan` (address -> values)."""
    from raser.lifecycle.workflow import read_config
    from raser.lifecycle.workflow import written_config
    from raser_bench.signal import WORKFLOW

    def write(folder: Path, device: str, scan: dict | None = None, **settings) -> Path:
        example = read_config(WORKFLOW, REPOSITORY_ROOT / "examples" / "HPK-Si-PiN" / "signal")
        held = {
            "workflow": "signal",
            "device": device,
            "set": {**example["set"], **settings},
            "scan": {**example["scan"], **(scan or {})},
        }
        return write_config(folder, written_config(WORKFLOW, held))

    return write


@pytest.fixture
def fields_ready(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory) -> None:
    """The field every point of the chain reads is there, a node folder:
    commands of the chain do not solve one."""
    from raser.stages import field

    node = tmp_path_factory.mktemp("field") / "field" / "nodes" / "aaaaaaaaaaaa"
    node.mkdir(parents=True)
    monkeypatch.setattr(field.SHARED, "ready", lambda options, files: node)


@pytest.fixture
def device_project(tmp_path: Path) -> Path:
    project = tmp_path / "TestPad"
    project.mkdir()
    definition = {
        "det_name": "TestPad",
        "det_model": "planar",
        "material": "Si",
        "l_x": 100.0,
        "l_y": 80.0,
        "l_z": 50.0,
        "bias": {"electrode": "readout", "voltage": -200.0},
        "temperature": 293.0,
        "irradiation": {"fluence": 0.0, "unit": "cm^-2"},
        "field": {
            "source": "devsim",
            "dimension": 2,
            "mesh": {"maximum_spacing_um": 2.0},
        },
        "runtime_bounds": {
            "x": [0.0, 100.0],
            "y": [0.0, 80.0],
            "z": [0.0, 50.0],
        },
        "read_out_contact": [{"name": "readout"}],
        "capacitance_pF": 2.5,
        "geant4": {
            "envelope_um": [140.0, 120.0, 70.0],
            "sensitive_volumes": ["sensor_bulk"],
            "detector_mapping": {"translation_um": [20.0, 20.0, 10.0]},
        },
    }
    (project / "device.json").write_text(
        json.dumps(definition, indent=2) + "\n",
        encoding="utf-8",
    )
    return project
