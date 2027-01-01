from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import h5py
import numpy as np
import pytest

from raser.core.current import currents as currents_mod
from raser.core.device.build_device import device_file
from raser.core.readout.circuit import chain_at
from raser.core.readout.circuit import named_chain
from raser.core.readout.waveforms import read_enc, read_noise_spectra, read_waveforms
from raser.stages import readout


@pytest.mark.parametrize("value", [None, 0, 1, 0.0, "true", "false"])
def test_small_signal_requires_a_boolean(value):
    with pytest.raises(ValueError, match=r"readout\.small_signal"):
        readout.waveforms({"small_signal": value})


@pytest.mark.parametrize(
    "value", [None, True, "243.15", 0, -30, float("inf"), float("nan")]
)
def test_amplifier_temperature_must_be_a_finite_positive_number(value):
    # before anything is read, so that a job without events refuses it too
    with pytest.raises(ValueError, match=r"^readout\.amplifier_temperature_K must be"):
        readout.waveforms({"amplifier_temperature_K": value}, "ref")
    with pytest.raises(ValueError, match=r"^readout\.amplifier_temperature_K must be"):
        chain_at(named_chain("Termination50"), value)


def test_missing_current_checks_an_explicit_temperature_before_returning(tmp_path):
    kwargs: dict[str, object] = {
        "_node_paths": {"current.ref": str(tmp_path)},
        "amplifier": "SantaCruz+Termination50",
    }
    assert readout.waveforms(kwargs, "ref") == {"events": 0}
    kwargs["amplifier_temperature_K"] = 300.15
    with pytest.raises(ValueError, match="the stage SantaCruz has device models"):
        readout.waveforms(kwargs, "ref")
    kwargs["amplifier"] = "Termination50"
    assert readout.waveforms(kwargs, "ref") == {"events": 0}


def test_missing_current_checks_resistor_offset_at_sensor_temperature(tmp_path):
    device = json.loads(device_file("HPK-Si-PiN").read_text())
    device["temperature"] = 243.15
    afe = named_chain("Termination50")
    afe["load"]["elements"]["R1"]["dtemp"] = -250.0
    kwargs: dict[str, object] = {
        "_node_paths": {"current.ref": str(tmp_path)},
        "_files": {"device": device, "afe": afe},
        "amplifier": "Termination50",
    }
    with pytest.raises(ValueError, match=r"temperature in K of load\.R1"):
        readout.waveforms(kwargs, "ref")
    kwargs["amplifier_temperature_K"] = 300.15
    assert readout.waveforms(kwargs, "ref") == {"events": 0}


def test_abcstar_uses_the_sensor_temperature_unless_overridden(tmp_path, monkeypatch):
    device = json.loads(device_file("HPK-Si-PiN").read_text())
    device["capacitance_pF"] = 3.5
    dt = 50e-12
    current = np.zeros((1, 2000))
    current[0, 1] = 1e-15 / dt
    currents_mod.append_currents(
        tmp_path / "current.h5",
        ["top"],
        dt,
        currents_mod.EventCurrents(0, 0.0, current, np.array([1e-15]), 0.0),
    )
    monkeypatch.setattr(readout, "folder_of", lambda _: tmp_path)
    monkeypatch.setattr(readout, "field_circuit", lambda *_: (None, None, None))
    monkeypatch.setattr(readout, "_draw_runtime_circuit_plots", lambda *_: None)

    def simulate(name, sensor_k, **options):
        folder = tmp_path / name
        folder.mkdir()
        readout.waveforms(
            {
                "det_name": device["det_name"],
                "_files": {"device": {**device, "temperature": sensor_k}},
                "_node_paths": {"current": tmp_path, "readout": folder},
                "amplifier": "ABCStar+Termination50",
                "seed": 7,
                "pre_window_ns": 0.0,
                "max_post_window_ns": 500.0,
                **options,
            }
        )
        path = folder / "readout.h5"
        return (
            read_enc(path)[2],
            read_noise_spectra(path)[1],
            read_waveforms(path).events[0].voltage,
        )

    cold = simulate("cold", 243.15)
    explicit = simulate("explicit", 243.15, amplifier_temperature_K=243.15)
    warm = simulate("warm", 300.15)
    override = simulate("override", 243.15, amplifier_temperature_K=300.15)
    for i in range(3):
        np.testing.assert_array_equal(cold[i], explicit[i])
        np.testing.assert_array_equal(warm[i], override[i])
    # With a purely capacitive detector, all noise comes from the front end.
    for i in (0, 1):
        np.testing.assert_allclose(cold[i], warm[i] * np.sqrt(243.15 / 300.15))


@pytest.mark.parametrize(
    "options",
    [
        {},
        {"small_signal": False},
        {"small_signal": True},
        {"amplifier_temperature_K": 243.15},
        {"amplifier_temperature_K": 300.15, "amplifier": "SantaCruz+Termination50"},
    ],
)
def test_readout_waveforms_reads_only_dt_without_calling_read_currents(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, options
) -> None:
    dt = 2e-11
    with h5py.File(tmp_path / "current.h5", "w") as file:
        file.attrs["dt"] = dt

    monkeypatch.setattr(
        currents_mod,
        "read_currents",
        lambda *args, **kwargs: pytest.fail("read_currents must not be called"),
    )
    device = SimpleNamespace(
        det_name="D",
        read_out_contact=[],
        read_ele_num=1,
        device_dict={"temperature": 293.15},
    )
    monkeypatch.setattr(readout, "signal_device", lambda files, name: device)
    monkeypatch.setattr(readout, "electrode_names", lambda contacts, count: ["top"])
    monkeypatch.setattr(readout, "folder_of", lambda kwargs: None)
    monkeypatch.setattr(readout, "field_circuit", lambda folder, my_d: (None, None, None))
    monkeypatch.setattr(
        readout,
        "device_circuit_of",
        lambda *args, **kwargs: (
            SimpleNamespace(outputs=["top"]),
            {"junction_capacitance": {"farad": {"top": 1e-12}}},
        ),
    )
    monkeypatch.setattr(readout, "pulse_edges", lambda my_d, chain, outputs: ["falling"])

    seen_dt: list[float] = []

    def record_post_window(chain, farad, step_dt, max_post_s):
        seen_dt.append(step_dt)
        return 1e-8

    written: list[tuple[str, str, dict, bool]] = []
    monkeypatch.setattr(readout, "post_window", record_post_window)
    monkeypatch.setattr(
        readout,
        "write_waveforms",
        lambda currents_path, out_path, chain, *args, **kwargs: written.append(
            (currents_path, out_path, chain, kwargs["small_signal"])
        ),
    )
    monkeypatch.setattr(
        readout, "_draw_runtime_circuit_plots", lambda *args, **kwargs: None
    )

    kwargs = {
        "det_name": "D",
        "_files": {"device": {}},
        "_node_paths": {"current": str(tmp_path), "readout": str(tmp_path)},
        "amplifier": "Termination50",
        "pre_window_ns": 0.0,
        "max_post_window_ns": 100.0,
    }
    if "amplifier" in options:
        with pytest.raises(ValueError, match="the stage SantaCruz has device models"):
            readout.waveforms({**kwargs, **options}, pre_screened_window=True)
        assert not seen_dt and not written
        return
    assert readout.waveforms({**kwargs, **options}) is None
    assert seen_dt == [dt]
    chain = chain_at(
        named_chain("Termination50"), options.get("amplifier_temperature_K", 293.15)
    )
    assert written == [
        (
            str(tmp_path / "current.h5"),
            str(tmp_path / "readout.h5"),
            chain,
            options.get("small_signal", False),
        )
    ]
