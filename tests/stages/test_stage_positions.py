from __future__ import annotations

from pathlib import Path

import pytest

from raser.core.deposit.deposits import Deposits
from raser.core.deposit.deposits import EventDeposits
from raser.core.deposit.deposits import write_deposits
from raser.stages import current
from raser.stages import readout


def _job(tmp_path: Path) -> dict:
    node = tmp_path / "node"
    node.mkdir()
    names = ("deposit", "current.A", "current.B", "readout.A", "readout.B")
    return {"job_index": 0, "_node_paths": dict.fromkeys(names, str(node))}


def test_a_position_with_no_deposit_in_the_job_writes_currents_without_events_and_no_field(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    kwargs = {**_job(tmp_path), "det_name": "D", "_files": {"device": {}}, "plots": 0}
    in_a = EventDeposits(0, ["A"], [1.0], [1.0], [1.0], [0.0], [0.1], pairs=[10.0])
    write_deposits(str(tmp_path / "node" / "deposit.h5"), Deposits(1, {}, "any", None, [in_a]))
    written: list[tuple[str, object, list]] = []
    monkeypatch.setattr(current, "signal_device", lambda files, name: object())
    monkeypatch.setattr(current, "solved", lambda my_d, kwargs: pytest.fail("the field was loaded"))

    def write(deposits, out, my_d, field, *args, **options) -> None:
        written.append((out, field, options["events"]))

    monkeypatch.setattr(current, "write_induced_currents", write)

    assert current.currents(kwargs, "B") == {"events": 0}
    assert written == [(str(tmp_path / "node" / "current.B.h5"), None, [])]


def test_a_position_that_left_no_currents_leaves_no_readout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    kwargs = _job(tmp_path)
    monkeypatch.setattr(
        readout,
        "_draw_runtime_circuit_plots",
        lambda *args, **kwargs: pytest.fail("drew runtime circuit plots"),
    )

    assert readout.waveforms(kwargs, "B") == {"events": 0}
    assert not (tmp_path / "node" / "readout.B.h5").exists()


def test_a_position_with_a_deposit_drifts_its_own_and_its_readout_reads_its_currents(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    kwargs = {
        **_job(tmp_path),
        "det_name": "D",
        "_files": {"device": {}},
        "plots": 0,
        "amplifier": "Termination50",
        "pre_window_ns": 0.0,
        "max_post_window_ns": 100.0,
    }
    in_a = EventDeposits(0, ["A"], [1.0], [1.0], [1.0], [0.0], [0.1], pairs=[10.0])
    write_deposits(str(tmp_path / "node" / "deposit.h5"), Deposits(1, {}, "any", None, [in_a]))
    drifted: list[tuple[str, str, object]] = []
    read: list[tuple[str, str]] = []
    drawn: list[tuple[str, str, Path]] = []
    device = type(
        "Device",
        (),
        {
            "det_name": "D",
            "read_out_contact": [],
            "read_ele_num": 1,
            "device_dict": {"temperature": 243.15},
            "irradiation_flux": 0,
            "voltage": 1,
        },
    )()
    monkeypatch.setattr(current, "signal_device", lambda files, name: device)
    monkeypatch.setattr(current, "solved", lambda my_d, kwargs: None)

    def drift(deposits, out, *args, **options) -> None:
        drifted.append((deposits, out, options.get("detector")))
        Path(out).touch()

    monkeypatch.setattr(current, "write_induced_currents", drift)
    monkeypatch.setattr(readout, "signal_device", lambda files, name: device)
    monkeypatch.setattr(readout, "electrode_names", lambda contacts, count: [])
    monkeypatch.setattr(readout, "folder_of", lambda kwargs: None)
    monkeypatch.setattr(readout, "field_circuit", lambda folder, my_d: (None, None, None))
    monkeypatch.setattr(
        readout,
        "device_circuit_of",
        lambda my_d, names, *a, **k: (
            type("Circuit", (), {"outputs": []})(),
            {"junction_capacitance": {"farad": {"top": 1e-12}}},
        ),
    )
    monkeypatch.setattr(readout, "pulse_edges", lambda my_d, chain, outputs: [])
    monkeypatch.setattr(readout, "read_currents_dt", lambda path: 1e-11)
    monkeypatch.setattr(readout, "post_window", lambda *args: 0.0)
    monkeypatch.setattr(readout, "write_waveforms", lambda currents, out, *args, **options: read.append((currents, out)))
    monkeypatch.setattr(
        readout,
        "_draw_runtime_circuit_plots",
        lambda _kwargs, my_d, chain_name, *args: drawn.append(
            (my_d.det_name, chain_name, args[-1])
        ),
    )
    node = tmp_path / "node"

    assert current.currents(kwargs, "A") is None
    assert readout.waveforms(kwargs, "A") is None

    assert drifted == [(str(node / "deposit.h5"), str(node / "current.A.h5"), "A")]
    assert read == [(str(node / "current.A.h5"), str(node / "readout.A.h5"))]
    assert drawn == [("D", "Termination50", node / "plots")]
