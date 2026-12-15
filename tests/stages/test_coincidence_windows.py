"""Windows opened by ref, from the two readouts to the counts of the point."""

import json

import h5py
import numpy as np
import pytest

from raser.core.current.currents import EventCurrents, append_currents, read_currents
from raser.core.deposit.deposits import Deposits, EventDeposits, write_deposits
from raser.core.device.build_device import device_json
from raser.core.model.constants import ELEMENTARY_CHARGE_C
from raser.core.readout.waveforms import (
    EventWaveforms,
    append_waveforms,
    read_waveforms,
    write_noise_spectra,
)
from raser.core.reconstruction.event_table import read_event_table
from raser.core.trigger.job import read_triggered
from raser.lifecycle.nodes import node_dir, node_of
from raser.stages import current, digitizer, readout, reconstruction, trigger
from raser.stages.analysis import write_point
from raser.stages.files import output, trigger_output
from raser.supports.paths import component_path

SLOTS = ("ref", "dut")
DT = 50e-12


def _job(folder, hits, seed=7):
    """Two positions with the given lists of detectors hit in each event."""
    names = ["deposit", "trigger"]
    for stage in ("current", "readout", "digitizer", "reconstruction"):
        names.extend(f"{stage}.{slot}" for slot in SLOTS)
    nodes = {name: node_of({"slice": name}) for name in names}
    paths = {
        name: node_dir(folder, name.split(".")[0], node) for name, node in nodes.items()
    }
    for path in paths.values():
        path.mkdir(parents=True)
    deposits = []
    for number, slots in enumerate(hits, 1):
        n = len(slots)
        deposits.append(
            EventDeposits(
                number,
                slots,
                [650.0] * n,
                [650.0] * n,
                [25.0] * n,
                [0.0] * n,
                [0.036] * n,
                [10000.0] * n,
            )
        )
    write_deposits(
        str(paths["deposit"] / "deposit.h5"), Deposits(10, {}, "any", None, deposits)
    )
    device = device_json("HPK-Si-PiN")
    source = {
        "name": "Sr90",
        "kind": "decay_source",
        "nuclides": [[38, 90], [39, 90]],
        "par_radius": 0,
        "activity": 3.7e7,
    }
    (paths["deposit"] / "node.json").write_text(
        json.dumps(
            {
                "inputs": {
                    "components": {
                        "ref": {"device": device},
                        "dut": {"device": device},
                        "source": source,
                    }
                }
            }
        )
    )
    for slot in SLOTS:
        (paths[f"current.{slot}"] / "node.json").write_text(
            json.dumps(
                {
                    "inputs": {
                        "upstream": {
                            "deposit": nodes["deposit"],
                            f"field.{slot}": "0" * 12,
                        }
                    }
                }
            )
        )
    files = {
        "device": device,
        "digitizer": json.loads(component_path("digitizer", "toy.json").read_text()),
        "trigger": {
            **json.loads(component_path("trigger", "coincidence.json").read_text()),
            "require": "ref",
        },
    }
    return (folder, nodes), {
        "_node_paths": paths,
        "_files": files,
        "det_name": "HPK-Si-PiN",
        "seed": seed,
        "plots": 0,
        "device": "toy",
        "sampling_rate_GSps": 20,
        "full_scale_V": 0.08,
        "offset_V": 0.0,
        "threshold": 10.0,
        "amplitude_threshold": 10.0,
        "fractions": [0.5],
    }


def _pulses(job, slot, amplitudes, density=1e-9):
    """Inject triangular pulses [V] on top, and white noise [V/sqrt(Hz)] for missed windows."""
    path = output(job, f"readout.{slot}")
    triangle = np.maximum(0, 1 - np.abs(np.arange(200) - 60) / 20)
    charge = -9000 * ELEMENTARY_CHARGE_C
    amps = charge * triangle / (triangle.sum() * DT)
    for event, peak in amplitudes.items():
        append_currents(
            output(job, f"current.{slot}"),
            ["top"],
            DT,
            EventCurrents(
                event,
                -2e-9,
                amps[None, :],
                np.array([charge]),
                10000,
                sensitive_pairs=10000,
            ),
        )
        append_waveforms(
            path,
            ["top"],
            DT,
            2e-9,
            EventWaveforms(event, -2e-9, -peak * triangle[None, :]),
            pulse_edge=["falling"],
        )
    write_noise_spectra(path, [0, 0.5 / DT], [[density, density]])


def _record(job):
    for slot in SLOTS:
        digitizer.digitized(job, slot)
    trigger.coincident(job, SLOTS)
    for slot in SLOTS:
        reconstruction.run(job, slot)


@pytest.mark.ngspice
def test_ref_opens_noise_windows_when_dut_missed_the_whole_job(tmp_path, monkeypatch):
    point, job = _job(tmp_path, [["ref"], ["ref"]])
    _pulses(job, "ref", {1: 0.020, 2: 0.020})
    # Use the device capacitance and a 50 ohm termination without a field solve.
    monkeypatch.setattr(readout, "folder_of", lambda kwargs: tmp_path)
    monkeypatch.setattr(
        readout, "field_circuit", lambda folder, device: (None, None, None)
    )
    assert current.currents(job, "dut") == {"events": 0}
    readout.waveforms(
        {
            **job,
            "amplifier": "Termination50",
            "pre_window_ns": 2,
            "max_post_window_ns": 20,
        },
        "dut",
    )
    _record(job)

    assert read_currents(output(job, "current.dut")).events == []
    assert read_waveforms(output(job, "readout.dut")).events == []
    with h5py.File(output(job, "digitizer.dut")) as digital:
        assert digital["event"][:].tolist() == [1, 2]
        assert digital["noise_only"][:].tolist() == [True, True]
        assert digital["count"][:].tolist() == [200, 200]
    for slot in SLOTS:
        assert read_triggered(trigger_output(job, slot)).event.tolist() == [1, 2]
        table = read_event_table(output(job, f"reconstruction.{slot}"))
        assert table.columns["event"].tolist() == [1, 2]
        if slot == "dut":
            assert np.all(table.columns["noise"] > 0)
    write_point([point], tmp_path / "out")
    result = json.loads((tmp_path / "out" / "result.json").read_text())
    stages = result["trigger_stages"]
    assert stages["single_trigger"]["dut"]["events"] == 0
    assert stages["triggered"]["events"] == 2
    assert result["positions"]["dut"]["timing"]["windows"] == {
        "S": {"windows": 0, "triggered": 0, "selected": 0, "unselected": 0},
        "B": {"windows": 2, "triggered": 2, "selected": 0, "unselected": 2},
    }


def test_ref_windows_conserve_signal_and_background_across_jobs(tmp_path):
    # Each job has a DUT deposit in 1 and 3. Only 1 reaches 10 mV.
    # In 2 the digitizer draws noise alone, 1 and 5 mV rms respectively.
    jobs = []
    reconstructed: dict[str, list[tuple[int, int]]] = {slot: [] for slot in SLOTS}
    for index, (ref, density) in enumerate(
        [
            ({1: 0.020, 2: 0.020, 3: 0.001}, 1e-8),
            ({1: 0.001, 2: 0.020, 3: 0.020}, 5e-8),
        ]
    ):
        point, job = _job(
            tmp_path / str(index),
            [["ref", "dut"], ["ref"], ["ref", "dut"]],
            seed=7 + index,
        )
        _pulses(job, "ref", ref)
        _pulses(job, "dut", {1: 0.020, 3: 0.001}, density)
        _record(job)
        jobs.append(point)
        for slot in SLOTS:
            table = read_event_table(output(job, f"reconstruction.{slot}"))
            reconstructed[slot].extend((index, int(e)) for e in table.columns["event"])

    out = tmp_path / "out"
    write_point(jobs, out)
    result = json.loads((out / "result.json").read_text())
    count = result["trigger_stages"]["triggered"]["events"]
    seen = result["trigger_stages"]["before_trigger"]["events"]
    with h5py.File(out / "trigger_stages.h5") as stages:
        recorded = [tuple(row) for row in stages["triggered"][:]]
        # Four DUT crossings too, but (1, 1) did not open a window and (1, 3) did.
        single = [tuple(row) for row in stages["single_trigger/dut"][:]]
        assert single == [(0, 1), (0, 2), (1, 1), (1, 2)]
    assert reconstructed["ref"] == reconstructed["dut"] == recorded
    assert recorded == [(0, 1), (0, 2), (1, 2), (1, 3)]
    for slot in SLOTS:
        timing = result["positions"][slot]["timing"]
        cells = timing["windows"]
        assert sum(row["windows"] for row in cells.values()) == seen
        assert sum(row["triggered"] for row in cells.values()) == count
        assert sum(row["selected"] + row["unselected"] for row in cells.values()) == seen
        assert timing["events"] == count == len(recorded)
        assert cells["S"]["selected"] + cells["B"]["selected"] == timing["selected"]
    assert result["positions"]["ref"]["timing"]["windows"] == {
        "S": {"windows": 6, "triggered": 4, "selected": 4, "unselected": 2},
        "B": {"windows": 0, "triggered": 0, "selected": 0, "unselected": 0},
    }
    assert result["positions"]["dut"]["timing"]["windows"] == {
        "S": {"windows": 4, "triggered": 2, "selected": 1, "unselected": 3},
        "B": {"windows": 2, "triggered": 2, "selected": 1, "unselected": 1},
    }
    assert "landau" in result["positions"]["ref"] and "landau" in result["positions"]["dut"]
    with h5py.File(out / "events.dut.h5") as selected:
        assert list(zip(selected["job"][:], selected["event"][:])) == [(0, 1), (1, 2)]
        assert selected["noise_only"][:].tolist() == [False, True]
