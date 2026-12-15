from __future__ import annotations

import ctypes
import hashlib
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


@pytest.fixture(scope="session", autouse=True)
def preserve_collection_callbacks():
    """CLI calls close their own resources, not Geant4 loaded during collection.

    Restore the collection callbacks for pytest_sessionfinish after releasing
    any remaining resources registered while running tests.
    """
    from raser.supports import process

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(process, "_callbacks", [])
        try:
            yield
        finally:
            process.close()


TEMPLATES_ROOT = SOURCE_ROOT / "raser" / "templates"


def _digests(root: Path) -> dict[str, str]:
    return {
        str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


@pytest.fixture(autouse=True)
def a_folder_of_its_own(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory):
    """Each test runs in a new empty folder, the folder a command is given
    in, with the built-in templates as they are installed; whatever a bare
    name makes goes there. No test writes into the templates."""
    monkeypatch.delenv("RASER_CALL_PATH", raising=False)
    monkeypatch.chdir(tmp_path_factory.mktemp("here"))
    before = _digests(TEMPLATES_ROOT)
    yield
    assert _digests(TEMPLATES_ROOT) == before, f"the test wrote into {TEMPLATES_ROOT}"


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
    built-in template HPK-Si-PiN/signal, on `device`, with `settings`
    (address -> value) in place of its own and `scan` (address -> values)."""
    from raser.lifecycle.workflow import read_config
    from raser.lifecycle.workflow import written_config
    from raser_bench.signal import WORKFLOW

    def write(folder: Path, device: str, scan: dict | None = None, **settings) -> Path:
        example = read_config(WORKFLOW, TEMPLATES_ROOT / "HPK-Si-PiN" / "signal")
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
    monkeypatch.setattr(field.SHARED, "snapshot_of", None)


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
        "defect": {"irradiation_model": "Perugia", "irradiation_flux": 0.0},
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


@pytest.fixture
def check_root_figure():
    """A check that a figure drawn with ROOT is as docs/cn/supports/figures.md
    says: `check(folder, stem, columns=1, rows=1)` reads `<stem>.png`, `.pdf`
    and `.root` in `folder` and fails when one is missing, when the png or
    the saved canvas is not 1200 x 800 pixels per pad, when a pad with a
    histogram or a graph has no ticks on its top or right side, or when an
    axis title or label is not in font 43. A histogram whose y axis is titled
    `Events` is a count axis: its pad is log exactly when `figures.log_counts`
    of its bins says so, a linear one has integer major ticks only, and the
    tallest bin and the top of every fitted curve lie inside the frame."""

    def check(folder, stem: str, columns: int = 1, rows: int = 1) -> None:
        import ROOT
        from PIL import Image

        from raser.supports import figures

        folder = Path(folder)
        missing = [suffix for suffix in ("png", "pdf", "root") if not (folder / f"{stem}.{suffix}").is_file()]
        assert not missing, f"{stem}: no {missing} in {folder}"
        size = (figures.CANVAS_WIDTH * columns, figures.CANVAS_HEIGHT * rows)
        with Image.open(folder / f"{stem}.png") as image:
            assert image.size == size, f"{stem}.png is {image.size}, not {size}"

        saved = ROOT.TFile.Open(str(folder / f"{stem}.root"))
        try:
            canvases = [key.ReadObj() for key in saved.GetListOfKeys() if key.GetClassName() == "TCanvas"]
            assert len(canvases) == 1, f"{stem}.root holds {len(canvases)} canvases"
            canvas = canvases[0]
            assert (canvas.GetWw(), canvas.GetWh()) == size, f"{stem}: canvas of {canvas.GetWw()} x {canvas.GetWh()}"
            drawn = 0
            pads = [canvas]
            while pads:
                pad = pads.pop()
                frames = []
                counted = []
                curves = []
                for item in pad.GetListOfPrimitives():
                    if item.InheritsFrom("TPad"):
                        pads.append(item)
                    elif item.InheritsFrom("TF1"):
                        curves.append(item)
                    elif item.InheritsFrom("TH1"):
                        frames.append(item)
                        if item.GetYaxis().GetTitle() == "Events":
                            counted.append(item)
                            curves.extend(
                                fit for fit in item.GetListOfFunctions() if fit.InheritsFrom("TF1")
                            )
                    elif item.InheritsFrom("TGraph") or item.InheritsFrom("TMultiGraph") or item.InheritsFrom("THStack"):
                        frames.append(item.GetHistogram())
                if not frames:
                    continue
                drawn += 1
                assert (pad.GetTickx(), pad.GetTicky()) == (1, 1), f"{stem}: ticks {pad.GetTickx()}, {pad.GetTicky()}"
                for frame in frames:
                    for axis in (frame.GetXaxis(), frame.GetYaxis()):
                        fonts = (axis.GetTitleFont(), axis.GetLabelFont())
                        assert fonts == (43, 43), f"{stem}: axis fonts {fonts} of {frame.ClassName()}"
                if not counted:
                    continue
                counts = [
                    histogram.GetBinContent(index)
                    for histogram in counted
                    for index in range(1, histogram.GetNbinsX() + 1)
                ]
                log = figures.log_counts(counts)
                assert bool(pad.GetLogy()) == log, (
                    f"{stem}: GetLogy {pad.GetLogy()} where log_counts is {log} "
                    f"(bins from {min(count for count in counts if count > 0)} to {max(counts)})"
                )
                low = 10 ** pad.GetUymin() if log else pad.GetUymin()
                high = 10 ** pad.GetUymax() if log else pad.GetUymax()
                assert max(counts) < high, f"{stem}: tallest bin {max(counts)} above the frame top {high}"
                for curve in curves:
                    left = max(curve.GetXmin(), pad.GetUxmin())
                    right = min(curve.GetXmax(), pad.GetUxmax())
                    top = curve.GetMaximum(left, right)
                    assert top < high, f"{stem}: fitted curve reaches {top}, the frame ends at {high}"
                if not log:
                    divisions = counted[0].GetYaxis().GetNdivisions()
                    primary = abs(divisions) % 100
                    if divisions > 0:
                        first, last, steps, step = (
                            ctypes.c_double(),
                            ctypes.c_double(),
                            ctypes.c_int(),
                            ctypes.c_double(),
                        )
                        ROOT.THLimitsFinder.Optimize(low, high, primary, first, last, steps, step, "")
                        start, width = first.value, step.value
                    else:
                        start, width = low, (high - low) / primary
                    assert width == round(width) and start == round(start), (
                        f"{stem}: count ticks every {width} from {start}, not integers"
                    )
            assert drawn >= 1, f"{stem}.root has no pad with a histogram or a graph"
        finally:
            saved.Close()

    return check
