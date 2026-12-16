from __future__ import annotations

import json
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import h5py
import numpy as np
import pytest

from raser.core.current import draw as current_draw
from raser.core.current.currents import read_currents
from raser.core.deposit.deposits import read_deposits
from raser.core.deposit.laser import LaserInjection
from raser.core.device.geometry import Placement
from raser.core.readout.waveforms import EventWaveforms, append_waveforms
from raser.core.reconstruction.event_table import read_event_table
from raser.core.trigger.job import read_triggered
from raser.lifecycle import workflow
from raser.lifecycle.slices import Ended
from raser.lifecycle.slices import Shared
from raser.lifecycle.workflow import execute, read_config, written_config
from raser.stages.files import output
from raser.supports.paths import component_path
from raser_bench.tct import WORKFLOW as TCT
from raser_bench.tct import laser as tct_laser

EXAMPLES = Path(__file__).resolve().parents[2] / "src" / "raser" / "templates"
ELECTRON = 1.602176634e-19  # C


class _UniformField:
    """A planar 1D field: E along z, the weighting potential falling linearly from z = 0."""

    cells_either_side = 0
    placement = Placement(("z",))
    axes = ("z",)

    def __init__(self, thickness: float) -> None:
        self.thickness = thickness

    def get_conductive(self, x: float, y: float, z: float) -> bool:
        return False

    def get_doping(self, x: float, y: float, z: float) -> float:
        return 0.0

    def get_e_field(self, x: float, y: float, z: float) -> tuple[float, float, float]:
        return (0.0, 0.0, 4.0e4)

    def get_w_p(self, x: float, y: float, z: float, electrode: int = 0) -> float:
        return float(np.clip(1.0 - z / self.thickness, 0.0, 1.0))


def _device(folder: Path) -> None:
    folder.mkdir(parents=True)
    device: dict[str, Any] = {
        "det_name": "ToyPiN",
        "det_model": "planar3D",
        "material": "Si",
        "electrodes": "pad",
        "l_x": 100.0,
        "l_y": 100.0,
        "l_z": 50.0,
        "temperature": 300.0,
        "default_dimension": 1,
        "bias": {"voltage": -200.0},
        "read_out_contact": [{"name": "top"}],
    }
    (folder / "device.json").write_text(json.dumps(device))


def _readout(kwargs):
    """A linear front end of 25 V/A in place of ngspice: a falling pulse."""
    currents = read_currents(output(kwargs, "current"))
    before = int(round(float(kwargs["pre_window_ns"]) * 1e-9 / currents.dt))
    after = int(round(5.0e-9 / currents.dt))
    for event in currents.events:
        voltage = np.concatenate(
            [np.zeros((1, before)), -25.0 * np.abs(event.current), np.zeros((1, after))], axis=1
        )
        append_waveforms(
            output(kwargs, "readout"),
            currents.electrodes,
            currents.dt,
            before * currents.dt,
            EventWaveforms(event.event, event.t0 - before * currents.dt, voltage),
            pulse_edge=["falling"],
        )


def test_the_example_reads_as_the_eight_sections_of_the_chain() -> None:
    config = read_config(TCT, EXAMPLES / "NJU-PiN" / "tct")
    assert [piece.name for piece in TCT.slices] == [
        "deposit", "field", "current", "readout", "digitizer", "trigger", "reconstruction"
    ]
    assert config["set"]["deposit.laser"] == "PIL037_top_SiC"
    assert config["set"]["deposit.laser.fz_rel"] == 0.5
    assert config["set"]["digitizer.device"] == "MXR608A"
    assert config["set"]["readout.max_post_window_ns"] == 25.0
    assert config["set"]["trigger.mode"] == "all"
    assert config["set"]["trigger.device"] is None
    assert config["set"]["trigger.source"] is None
    assert config["set"]["trigger.slope"] is None
    assert config["set"]["trigger.level_V"] is None
    assert config["set"]["trigger.channels"] is None
    assert config["scan"] == {}


# tct runs the current stage, and no setting of its config.json is one of
# current or of analysis. Deliberate mistake that turns this red: telling
# those sections by the stages run, or reading a section as its settings.
@pytest.mark.parametrize("section", ["current", "analysis"])
@pytest.mark.parametrize("held", [{"plots": 1}, None, [], 123, ""])
def test_a_section_without_settings_holds_an_empty_object(
    tmp_path: Path, section: str, held: object
) -> None:
    example = json.loads((EXAMPLES / "NJU-PiN" / "tct" / "config.json").read_text())
    (tmp_path / "config.json").write_text(json.dumps({**example, section: held}))

    with pytest.raises(ValueError) as told:
        read_config(TCT, tmp_path)

    assert str(told.value) == (
        f"{tmp_path / 'config.json'}: tct has no settings for {section}; "
        f"{section} in config.json must be an empty object {{}}"
    )


def test_sections_without_settings_left_out_read_and_are_written_as_in_the_example(tmp_path: Path) -> None:
    example = json.loads((EXAMPLES / "NJU-PiN" / "tct" / "config.json").read_text())
    shorter = {key: value for key, value in example.items() if key not in ("current", "analysis")}
    (tmp_path / "config.json").write_text(json.dumps(shorter))

    read = read_config(TCT, tmp_path)

    assert read == read_config(TCT, EXAMPLES / "NJU-PiN" / "tct")
    assert written_config(TCT, read) == example


# Deliberate mistake that turns this red: the current drifting groups that are not
# those of deposit.h5, or the external trigger not recording every waveform event
# (and drawing a threshold plot).
def test_a_pulse_runs_the_chain_and_a_faint_pulse_is_recorded_but_not_selected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    work = tmp_path / "work"
    project = work / "ToyPiN"
    experiment = project / "tct"
    field = project / "field" / "nodes" / "aaaaaaaaaaaa"
    _device(project)
    experiment.mkdir()
    field.mkdir(parents=True)
    work.mkdir(parents=True, exist_ok=True)
    monkeypatch.chdir(work)
    monkeypatch.setenv("RASER_PROJECT_PATH", str(project))
    monkeypatch.setattr(workflow, "_commit", lambda: "abc123")
    monkeypatch.setitem(sys.modules, "raser.supports.seeding", SimpleNamespace(seed_generators=lambda seed: None))
    monkeypatch.setattr(
        workflow,
        "_own_process",
        lambda flow, kw, words: workflow._run_job(
            flow, {**kw, "job_dir": words[-1], "generation": words[words.index("--generation") + 1]}
        ),
    )
    monkeypatch.setattr(LaserInjection, "draw_nocarrier3D", lambda self, path: None)
    monkeypatch.setattr(LaserInjection, "draw_nocarrier2D", lambda self, path: None)
    monkeypatch.setattr(current_draw, "draw_currents", lambda *args, **kwargs: [])
    monkeypatch.setattr(tct_laser, "solved", lambda my_d, kwargs: _UniformField(my_d.l_z))

    shared = Shared(
        ready=lambda options, files: field,
        start=lambda kwargs, options, files: None,
        stamp=lambda options, files: "toyfield",
    )
    pieces = tuple(
        replace(piece, shared=shared, run=lambda kw: {"field": str(field)})
        if piece.name == "field"
        else replace(piece, run=_readout) if piece.name == "readout" else piece
        for piece in TCT.slices
    )
    # the toy keeps its own slices: the run's settings choose no others
    toy = replace(TCT, slices=pieces, reslice=None)
    monkeypatch.setitem(workflow.WORKFLOWS, toy.name, toy)

    base = read_config(TCT, EXAMPLES / "NJU-PiN" / "tct")
    config = written_config(
        TCT,
        {
            **base,
            "device": "ToyPiN",
            "set": {
                **base["set"],
                "deposit.laser": "LA01IR_top_Si",
                "deposit.laser.groups": 32,
                "deposit.laser.pairs_per_group": 1e9,
                "digitizer.plots": 1,
                # the falling pulse of the toy front end, on a range of its own
                "digitizer.full_scale_V": 0.04,
                "digitizer.offset_V": -0.01,
            },
            "scan": {"deposit.laser.pulse_energy": [1.0e-18, 1.0e-11]},
            "names": {"deposit.laser.pulse_energy": "E"},
        },
    )
    (experiment / "config.json").write_text(json.dumps(config, indent=2))
    monkeypatch.chdir(experiment)

    execute(
        toy,
        {
            "det_name": "ToyPiN", "jobs": None, "seed": 1, "batch": False, "dry_run": False,
            "until": None, "mem": 1, "test": False, "_entry_command_prefix": ("tct",),
        },
    )

    def node(point: str, name: str) -> Path:
        return experiment / "points" / "latest" / point / name / "0" / f"{name}.h5"

    # the bright pulse: its groups drifted from deposit.h5 collect its pairs at the pad
    deposits = read_deposits(str(node("E_1e-11", "deposit")))
    currents = read_currents(str(node("E_1e-11", "current")))
    (pulse,), (current,) = deposits.events, currents.events
    assert pulse.event == current.event == 0
    assert pulse.pairs is not None
    assert current.pairs == pytest.approx(sum(pulse.pairs), rel=1e-12, abs=0)
    assert abs(current.charge[0]) == pytest.approx(current.pairs * ELECTRON, rel=0.02, abs=0)
    bright = read_event_table(str(node("E_1e-11", "reconstruction")))
    assert bright.columns["event"].tolist() == [0]
    assert bool(bright.columns["selected"][0])

    # the faint pulse makes pairs and is recorded by the external trigger, but
    # its waveform stays below the amplitude threshold and is not selected
    faint = read_event_table(str(node("E_1e-18", "reconstruction")))
    assert len(faint) == 1
    assert faint.columns["event"].tolist() == [0]
    assert faint.columns["selected"].tolist() == [False]
    summary = json.loads((experiment / "analysis" / "points.json").read_text())
    assert {row["point"]: row["selected"] for row in summary} == {"E_1e-11": 1, "E_1e-18": 0}

    for point in ("E_1e-11", "E_1e-18"):
        trigger_path = node(point, "trigger")
        with h5py.File(trigger_path, "r") as file:
            assert file.attrs["mode"] == "all"
        assert read_triggered(str(trigger_path)).event.tolist() == [0]
        assert not (trigger_path.parent / "plots" / "trigger_amplitude.png").exists()
        digitizer_plots = node(point, "digitizer").parent / "plots"
        assert (digitizer_plots / "samples_0.png").is_file()
        assert (digitizer_plots / "adc_code.png").is_file()
        analysis_view = experiment / "points" / "latest" / point / "analysis"
        assert not (analysis_view / "plots" / "amplitude.png").exists()


def test_a_pulse_of_no_energy_records_no_event_and_ends_the_job(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    node = tmp_path / "deposit"
    node.mkdir()
    device = SimpleNamespace(material="Si", l_x=100.0, l_y=100.0, l_z=50.0)
    monkeypatch.setattr(tct_laser, "signal_device", lambda files, name: device)
    with open(component_path("laser", "LA01IR_top_Si.json")) as file:
        laser = {**json.load(file), "pulse_energy": 0.0, "groups": 32}
    kwargs = {
        "_files": {"device": {}, "laser": laser},
        "_node_paths": {"deposit": str(node)},
        "laser": "LA01IR_top_Si",
    }

    with pytest.raises(Ended):
        tct_laser.deposits(kwargs)

    assert read_deposits(output(kwargs, "deposit")).events == []


def test_tct_deposits_uses_laser_deposits_and_prints_focus_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    node = tmp_path / "deposit"
    node.mkdir()
    device = SimpleNamespace(material="Si", l_x=100.0, l_y=100.0, l_z=50.0)
    monkeypatch.setattr(tct_laser, "signal_device", lambda files, name: device)
    drawn: list[tuple[str, str]] = []
    monkeypatch.setattr(LaserInjection, "draw_nocarrier3D", lambda self, path: drawn.append(("3d", str(path))))
    monkeypatch.setattr(LaserInjection, "draw_nocarrier2D", lambda self, path: drawn.append(("2d", str(path))))

    with open(component_path("laser", "LA01IR_top_Si.json")) as file:
        laser = {**json.load(file), "pulse_energy": 1e-12, "groups": 32, "pairs_per_group": 1e9}
    kwargs = {
        "_files": {"device": {}, "laser": laser},
        "_node_paths": {"deposit": str(node)},
        "laser": "LA01IR_top_Si",
    }

    tct_laser.deposits(kwargs)

    out = capsys.readouterr().out
    assert "laser LA01IR_top_Si: top, 1064 nm, focus at x, y, z = " in out
    assert "(fx_rel, fy_rel, fz_rel = " in out
    assert drawn == [("3d", str(node / "plots")), ("2d", str(node / "plots"))]
    assert len(read_deposits(output(kwargs, "deposit")).events) == 1
