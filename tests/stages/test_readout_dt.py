from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import h5py
import pytest

from raser.core.current import currents as currents_mod
from raser.stages import readout


@pytest.mark.parametrize("value", [None, 0, 1, 0.0, "true", "false"])
def test_small_signal_requires_a_boolean(value):
    with pytest.raises(ValueError, match=r"readout\.small_signal"):
        readout.waveforms({"small_signal": value})


@pytest.mark.parametrize(
    "options", [{}, {"small_signal": False}, {"small_signal": True}]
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
        device_dict={},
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
    monkeypatch.setattr(readout, "named_chain", lambda name: SimpleNamespace(name=name))
    monkeypatch.setattr(readout, "pulse_edges", lambda my_d, chain, outputs: ["falling"])

    seen_dt: list[float] = []

    def record_post_window(chain, farad, step_dt, max_post_s):
        seen_dt.append(step_dt)
        return 1e-8

    written: list[tuple[str, str, bool]] = []
    monkeypatch.setattr(readout, "post_window", record_post_window)
    monkeypatch.setattr(
        readout,
        "write_waveforms",
        lambda currents_path, out_path, *args, **kwargs: written.append(
            (currents_path, out_path, kwargs["small_signal"])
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
    assert readout.waveforms({**kwargs, **options}) is None
    assert seen_dt == [dt]
    assert written == [
        (
            str(tmp_path / "current.h5"),
            str(tmp_path / "readout.h5"),
            options.get("small_signal", False),
        )
    ]
