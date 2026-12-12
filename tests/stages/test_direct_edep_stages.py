from __future__ import annotations

import json
from pathlib import Path

import pytest

from raser.core.device.build_device import device_json
from raser.stages import current
from raser.stages import field
from raser.stages import readout


@pytest.fixture
def calorimeter_args(tmp_path: Path) -> dict:
    path = tmp_path / "calorimeter.json"
    content = {
        "det_name": str(path),
        "material": "Si",
        "l_x": 1000.0,
        "l_y": 1000.0,
        "l_z": 20000.0,
        "direct_edep": True,
    }
    path.write_text(json.dumps(content))
    return {"det_name": str(path), "_files": {"device": content}}


def test_signal_device_accepts_an_ordinary_device() -> None:
    content = device_json("HPK-Si-PiN")
    device = field.signal_device(content)

    assert device.voltage == float(content["bias"]["voltage"])


def test_field_command_rejects_direct_edep_before_workflow(
    calorimeter_args: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(field, "execute", lambda *args: pytest.fail("started workflow"))

    with pytest.raises(ValueError, match="calorimeter.*direct_edep"):
        field.run(calorimeter_args)


def test_field_rejects_direct_edep_before_opening_tcad_input(
    calorimeter_args: dict,
) -> None:
    options = {**calorimeter_args, "mode": "full", "input": "missing.tdr"}
    with pytest.raises(ValueError, match="calorimeter.*direct_edep"):
        field.solve(options)


def test_shared_field_rejects_direct_edep_before_finding_nodes(
    calorimeter_args: dict,
) -> None:
    with pytest.raises(ValueError, match="calorimeter.*direct_edep"):
        field.ready({"mode": "full"}, calorimeter_args["_files"])


@pytest.mark.parametrize("position", [None, "calorimeter"])
def test_current_rejects_direct_edep_before_reading_deposits(
    calorimeter_args: dict, position: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        current, "output", lambda *args: pytest.fail("used an output path")
    )
    monkeypatch.setattr(
        current, "read_deposits", lambda *args: pytest.fail("read deposits")
    )
    monkeypatch.setattr(
        current, "write_induced_currents", lambda *args: pytest.fail("wrote currents")
    )

    with pytest.raises(ValueError, match="calorimeter.*direct_edep"):
        current.currents(calorimeter_args, position)


@pytest.mark.parametrize("position", [None, "calorimeter"])
def test_readout_rejects_direct_edep_before_checking_currents(
    calorimeter_args: dict, position: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        readout, "output", lambda *args: pytest.fail("used an output path")
    )
    monkeypatch.setattr(
        readout, "read_currents_dt", lambda *args: pytest.fail("read currents")
    )
    monkeypatch.setattr(
        readout, "write_waveforms", lambda *args: pytest.fail("wrote waveforms")
    )

    with pytest.raises(ValueError, match="calorimeter.*direct_edep"):
        readout.waveforms(calorimeter_args, position)
