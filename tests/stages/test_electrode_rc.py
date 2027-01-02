"""End-to-end position handling with controlled fields and a real circuit solve."""

import json

import h5py
import numpy as np
import pytest

from raser.core.current.currents import read_currents
from raser.core.deposit.deposits import Deposits, EventDeposits, write_deposits
from raser.core.device.build_device import Detector
from raser.core.device.geometry import Placement
from raser.core.field.simple import AnalyticPlanarField
from raser.core.readout.network import NETWORK_BINS
from raser.core.readout.waveforms import read_waveforms
from raser.lifecycle import slices, workflow
from raser.stages import chain, current, readout


def test_edits_to_the_circuit_reuse_only_compatible_currents():
    pieces = chain.expand()[:4]
    flow = workflow.Workflow(name="signal", slices=pieces)
    base = Detector("NJU-PiN").device_dict
    rc = {"grid": [5, 7], "opening_radius_um": 2200, "sheet_resistance": 1000}

    def run_record(field="fixed", **over):
        data = dict(base, electrode_rc={**rc, **over})
        kw = {"det_name": "NJU-PiN", "overlay": {"files": {"device": data}}}
        reads = {
            piece.name: {**workflow._read_by(flow, kw, {}, i), "axes": {}}
            for i, piece in enumerate(pieces)
        }
        assert reads["readout"]["files"]["device"] == data
        record = {"seed": 17, "slices": reads}
        workflow._stamp(flow, record, {}, {}, snapshot={"field": (None, field)})
        return record

    def nodes(record):
        return [v[1] for v in workflow.job_nodes(flow, record, 0).values()]

    before = run_record()
    original = nodes(before)

    def rerun(record):
        return {pieces[i].name for i in slices.to_run_again(pieces, before, record)}

    for changed in (
        run_record(sheet_resistance=900),
        run_record(opening_radius_um=1800),
    ):
        assert rerun(changed) == {"readout"}
        new = nodes(changed)
        assert new[:2] == original[:2]
        assert new[2] != original[2]
    assert rerun(run_record(field="different")) == {"field", "current", "readout"}
    changed = run_record(grid=[7, 5])
    assert rerun(changed) == {"current", "readout"}
    rotated = nodes(changed)
    assert rotated[0] == original[0]
    assert rotated[1] != original[1]
    assert rotated[2] != original[2]


@pytest.mark.parametrize("direct", [False, True])
def test_scan_along_a_strip_through_the_network_command(tmp_path, monkeypatch, direct):
    # The field values are fixed. The stage must actually solve the circuit.
    device = Detector("ITk-Si-strip").device_dict
    device.update(
        read_ele_num=1,
        l_y=10000,
        metal_resistance_ohm_per_cm=100,
        electrode_rc={"segments": 4, "y_um": [[500, 9500]], "readout_end": "high"},
    )
    if not direct:
        device.update(bias_resistance_ohm=1e6, coupling_capacitance_pF=10)
        device["electrode_rc"].update(
            implant_resistance_ohm_per_cm=4000, bias_end="low"
        )
    (tmp_path / "device.json").write_text(json.dumps(device))
    monkeypatch.setattr(readout, "folder_of", lambda _: tmp_path / "field")
    monkeypatch.setattr(readout, "field_circuit", lambda *_: (None, 2e-12, None))
    options = {"target": str(tmp_path), "set": ["readout.amplifier=Termination50"]}
    node = readout.draw_network(options)
    with h5py.File(node / "network.h5") as file:
        np.testing.assert_array_equal(file["point"][:, 1], np.linspace(500, 9500, 5))
        v = file["voltage"][:]
        assert v.shape == (5, 1, NETWORK_BINS)
        assert v[0].argmax() > v[-1].argmax()
    assert (node / "plots" / "network_schematic.png").is_file()
    assert (node / "plots" / "network_sharing.pdf").is_file()
    with pytest.raises(ValueError, match="No strip"):
        readout.draw_network({**options, "at": f"{device['l_x'] / 2},10"})


class _Plane(AnalyticPlanarField):
    cells_either_side = 0
    placement = Placement(("z",))
    axes = ("z",)

    def get_conductive(self, x, y, z):
        return False


def test_pad_drift_to_metal_and_one_output(tmp_path, monkeypatch):
    device = Detector("NJU-PiN")
    data = dict(device.device_dict, capacitance_pF=1)
    field = _Plane(device.l_z, device.voltage, 100)
    monkeypatch.setattr(current, "solved", lambda *_: field)
    monkeypatch.setattr(readout, "folder_of", lambda _: tmp_path / "field")
    monkeypatch.setattr(readout, "field_circuit", lambda *_: (None, None, None))
    events = [
        EventDeposits(i, ["Device"], [x], [2500.0], [50.0], [0.0], [0.0], pairs=[100.0])
        for i, x in enumerate([2500.0, 4400.0])
    ]
    write_deposits(tmp_path / "deposit.h5", Deposits(2, {}, "any", None, events))
    paths = dict.fromkeys(("deposit", "current", "readout"), tmp_path)
    kwargs = {
        "det_name": "NJU-PiN",
        "_files": {"device": data},
        "_node_paths": paths,
        "plots": 0,
    }
    current.currents({**kwargs, "seed": 17})
    old = read_currents(tmp_path / "current.h5")
    data["electrode_rc"] = {
        "grid": [7, 7],
        "opening_radius_um": 2200,
        "sheet_resistance": 1000,
    }
    current.currents({**kwargs, "seed": 17})
    new = read_currents(tmp_path / "current.h5")
    assert len(old.electrodes) == 1 and len(new.electrodes) == 49
    for a, b in zip(old.events, new.events, strict=True):
        assert a.event_seed == b.event_seed
        np.testing.assert_allclose(
            b.current.sum(axis=0), a.current[0], rtol=1e-12, atol=0.0
        )
    readout.waveforms(
        {
            **kwargs,
            "amplifier": "Termination50",
            "pre_window_ns": 0.0,
            "max_post_window_ns": 10.0,
        }
    )
    result = read_waveforms(tmp_path / "readout.h5")
    assert result.electrodes == old.electrodes
    assert len(result.events) == 2
    assert not np.array_equal(result.events[0].voltage, result.events[1].voltage)
