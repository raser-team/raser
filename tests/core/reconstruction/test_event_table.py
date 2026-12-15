import os
import subprocess
import sys

import h5py
import numpy as np
import pytest

from raser.core.device import build_device as bdv
from raser.core.digitizer.digital_waveforms import (
    DigitizerFileSettings,
    EventDigitized,
    append_digitized,
    create_digitized,
)
from raser.core.digitizer.job import write_digitized
from raser.core.digitizer.quantize import to_volts
from raser.core.digitizer.settings import DigitizerSettings
from raser.core.readout.waveforms import EventWaveforms, Waveforms, append_waveforms
from raser.core.reconstruction import event_table as core_et
from raser.core.trigger.conditions import TriggerConditions
from raser.core.trigger.job import write_triggered

# A negative triangle [V]: 2 mV per bin up to -10 mV at bin 6, then back to 0.
TRIANGLE = 1.0e-3 * np.array([0.0, 0, -2, -4, -6, -8, -10, -8, -6, -4, -2, 0, 0])
STEP = 1.0e-3 * np.array([0.0, 0, -2, -4, -6, -8, -10, -10, -10, -10, -10, -10, -10])
DT = 1.0e-9
BEFORE = 200
FRACTIONS = (0.2, 0.5)
BITS = 12
LSB = 1.0e-4  # V
PERIOD = 0.5e-9  # s


def _digitized(path, events, names=("left", "right"), *, offset=0.0):
    settings = DigitizerFileSettings(
        PERIOD, LSB, offset, BITS, 4, "toy", BEFORE * PERIOD, "config"
    )
    volts = np.concatenate([np.zeros(BEFORE), TRIANGLE])
    for number, traces in events.items():
        codes = [
            np.floor((scale * volts - offset) / LSB).astype(int) + 2 ** (BITS - 1)
            for _, scale in traces.values()
        ]
        record = EventDigitized(
            number,
            np.array(codes).reshape(len(traces), volts.size),
            np.zeros(len(traces), dtype=int),
            np.array([start for start, _ in traces.values()]),
            list(traces),
            np.zeros(len(traces), dtype=bool),
        )
        append_digitized(path, names, settings, record, ["falling"] * len(names))


def _triggered(path, events, seen):
    with h5py.File(path, "w") as file:
        file["event"] = np.array(events, dtype="int64")
        file["trigger_time"] = np.zeros(len(events), dtype="float64")
        file.attrs["events_seen"] = seen


def _device_for(layout: str, tmp_path):
    if layout == "none":
        return None
    if layout == "strip":
        return bdv.Detector(
            str(tmp_path / "strip.json"),
            {
                "l_x": 120.0,
                "l_y": 80.0,
                "l_z": 10.0,
                "default_dimension": 1,
                "bias": {"voltage": 0.0},
                "electrodes": "strip",
                "read_ele_num": 2,
                "p_x": 40.0,
            },
        )
    if layout == "pad":
        return bdv.Detector(
            str(tmp_path / "pad.json"),
            {
                "l_x": 120.0,
                "l_y": 80.0,
                "l_z": 10.0,
                "default_dimension": 1,
                "bias": {"voltage": 0.0},
            },
        )
    if layout in ("pixel_signal", "pixel_plain"):
        return bdv.Detector(
            str(tmp_path / "pixel.json"),
            {
                "det_name": "Pixel",
                "det_model": "pixel",
                "electrodes": "pixel",
                "x_ele_num": 2,
                "y_ele_num": 2,
                "p_x": 25.0,
                "p_y": 50.0,
                "l_x": 50.0,
                "l_y": 100.0,
                "l_z": 50.0,
                "default_dimension": 2,
                "bias": {"voltage": 100.0},
            },
        )
    if layout == "resistive":
        return bdv.Detector("LBNL-SiC-AC-LGAD", bdv.device_json("LBNL-SiC-AC-LGAD"))
    raise AssertionError(f"unexpected layout {layout!r}")


def test_recorded_waveforms_decodes_real_digitizer(tmp_path) -> None:
    digitizer = tmp_path / "digitizer.h5"
    trigger = tmp_path / "trigger.h5"
    _digitized(
        digitizer,
        {
            3: {"left": (1.0e-9, 1.0), "right": (1.2e-9, 0.5)},
            5: {"left": (0.0, 1.0)},
            8: {"left": (2.0e-9, 1.0), "right": (2.2e-9, 0.5)},
        },
    )
    _triggered(trigger, [3, 8], 3)

    waveforms, reached = core_et.recorded_waveforms(digitizer, trigger)

    assert reached
    assert waveforms.electrodes == ["left", "right"]
    assert waveforms.dt == PERIOD
    assert waveforms.pulse_edge == ["falling", "falling"]
    assert waveforms.pre_window == BEFORE * PERIOD
    assert [ev.event for ev in waveforms.events] == [3, 8]
    np.testing.assert_allclose(
        waveforms.events[0].t0, [1.0e-9 - 0.5 * PERIOD, 1.2e-9 - 0.5 * PERIOD]
    )
    expected_peak = to_volts(
        np.floor(-10.0e-3 / LSB).astype(int) + 2 ** (BITS - 1), BITS, LSB, 0.0
    )
    assert waveforms.events[0].voltage[0, BEFORE + 6] == pytest.approx(expected_peak)


def test_recorded_waveforms_reads_ideal_digitizer(tmp_path) -> None:
    samples = np.concatenate([np.zeros(BEFORE), TRIANGLE])
    start = 2.0e-9
    append_waveforms(
        tmp_path / "readout.h5",
        ["top"],
        DT,
        BEFORE * DT,
        EventWaveforms(7, start, np.array([samples])),
        pulse_edge=["falling"],
    )
    settings = DigitizerSettings.from_component(
        "ideal", {"ideal": True}, None, None, None
    )
    write_digitized(
        tmp_path / "readout.h5",
        tmp_path / "digitizer.h5",
        settings,
        "ideal",
        0,
        0,
        tmp_path / "plots",
    )
    write_triggered(
        tmp_path / "digitizer.h5",
        tmp_path / "trigger.h5",
        TriggerConditions.from_settings(
            {
                "mode": "all",
                "source": None,
                "slope": None,
                "level_V": None,
                "channels": None,
            }
        ),
        tmp_path / "plots",
    )

    waveforms, reached = core_et.recorded_waveforms(
        tmp_path / "digitizer.h5", tmp_path / "trigger.h5"
    )

    assert reached
    assert [ev.event for ev in waveforms.events] == [7]
    np.testing.assert_allclose(waveforms.events[0].voltage[0], samples, atol=1e-15)


@pytest.mark.parametrize(
    ("failure", "expected_type", "pattern"),
    [
        ("absent file with events", ValueError, r"triggered events \[1, 7\]"),
        ("absent file empty trigger", FileNotFoundError, r"digitizer\.h5"),
        ("empty digitizer", ValueError, r"holds no event"),
        ("absent event", ValueError, r"triggered events \[7\]"),
        ("no traces", ValueError, r"triggered events \[7\]"),
        ("no samples", ValueError, r"triggered events \[7\]"),
    ],
)
def test_recorded_waveforms_rejects_missing_or_empty_inputs(
    tmp_path, failure: str, expected_type: type[Exception], pattern: str
) -> None:
    digitizer = tmp_path / "digitizer.h5"
    trigger = tmp_path / "trigger.h5"
    if failure == "absent file with events":
        _triggered(trigger, [1, 7], 2)
    elif failure == "absent file empty trigger":
        _triggered(trigger, [], 0)
    elif failure == "empty digitizer":
        create_digitized(
            digitizer,
            ["left", "right"],
            DigitizerFileSettings(
                PERIOD, LSB, 0.0, BITS, 4, "toy", BEFORE * PERIOD, "config"
            ),
            ["falling", "falling"],
        )
        _triggered(trigger, [], 0)
    else:
        events: dict[int, dict[str, tuple[float, float]]] = {1: {"left": (0.0, 1.0)}}
        if failure == "no traces":
            events[7] = {}
        elif failure == "no samples":
            events[7] = events[1]
        _digitized(digitizer, events)
        if failure == "no samples":
            with h5py.File(digitizer, "r+") as file:
                file["count"][1] = 0
                file["code"].resize((BEFORE + TRIANGLE.size,))
        _triggered(trigger, [1, 7], 2)

    with pytest.raises(expected_type, match=pattern):
        core_et.recorded_waveforms(digitizer, trigger)


@pytest.mark.parametrize(
    "layout",
    ["none", "strip", "pad", "pixel_signal", "pixel_plain", "resistive"],
)
def test_tabulate_geometry_and_empty_schema_consistency(tmp_path, layout: str) -> None:
    device = _device_for(layout, tmp_path)
    pixels = layout in ("pixel_signal", "resistive")
    if layout == "strip":
        names = ["left", "right"]
        scales = [[1.0, 0.5], [0.0, 0.0]]
    elif layout in ("pixel_signal", "pixel_plain"):
        names = ["p0", "p1", "p2", "p3"]
        scales = [[1.0, 0.5, 0.0, 0.0], [0.0, 0.0, 0.0, 0.0]]
    elif layout == "resistive":
        assert device is not None
        names = list(device.device_dict["resistive_layer"]["pads"])
        scales = [[1.0 if i == 0 else 0.0 for i in range(len(names))]]
    else:
        names = ["top"]
        scales = [[1.0], [0.0]]

    events = [
        EventWaveforms(
            idx,
            0.0,
            np.array(
                [np.concatenate([np.zeros(BEFORE), scale * TRIANGLE]) for scale in row]
            ),
            list(names),
        )
        for idx, row in enumerate(scales)
    ]
    source = tmp_path / "digitizer.h5"
    hits_path = tmp_path / "hits.h5"
    empty_path = tmp_path / "empty.h5"

    hits = core_et.tabulate(
        Waveforms(names, DT, events, ["falling"] * len(names), BEFORE * DT),
        source,
        hits_path,
        3.0,
        5.0,
        FRACTIONS,
        None,
        device=device,
        pixels=pixels,
    )
    empty = core_et.tabulate(
        Waveforms(names, DT, [], ["falling"] * len(names), BEFORE * DT),
        source,
        empty_path,
        3.0,
        5.0,
        FRACTIONS,
        None,
        device=device,
        pixels=pixels,
    )

    loaded_hits = core_et.read_event_table(hits_path)
    loaded_empty = core_et.read_event_table(empty_path)
    assert len(empty) == 0
    assert loaded_hits.threshold == pytest.approx(3.0e-3)
    assert loaded_hits.amplitude_threshold == pytest.approx(5.0e-3)
    assert set(loaded_hits.columns) == set(loaded_empty.columns)
    for col, values in loaded_hits.columns.items():
        assert loaded_empty.columns[col].shape == (0, *values.shape[1:])
        assert loaded_empty.columns[col].dtype == values.dtype

    if layout == "strip":
        np.testing.assert_allclose(
            hits.columns["cluster_x"], [40.0 + 40.0 / 3.0, np.nan]
        )
        assert np.isnan(hits.columns["cluster_y"]).all()
    elif layout == "pad":
        np.testing.assert_allclose(hits.columns["cluster_x"], [60.0, np.nan])
        np.testing.assert_allclose(hits.columns["cluster_y"], [40.0, np.nan])
    elif layout == "pixel_signal":
        assert hits.columns["clusters"].tolist() == [1, 0]
        assert hits.columns["selected"].tolist() == [True, False]
        assert hits.columns["cluster_pixels"].tolist() == [2, 0]
        assert hits.columns["cluster_seed"].tolist() == [0, -1]
    else:
        assert "clusters" not in hits.columns
        assert "cluster_x" not in hits.columns


def test_tabulate_prints_reversed_edge_and_missing_tot_notices(
    tmp_path, capsys
) -> None:
    names = ["strip_0", "strip_1"]
    events = [
        EventWaveforms(
            0,
            -BEFORE * DT,
            np.array(
                [
                    np.concatenate([np.zeros(BEFORE), STEP]),
                    np.concatenate([np.zeros(BEFORE), -TRIANGLE]),
                ]
            ),
            names,
        ),
        EventWaveforms(
            1,
            -BEFORE * DT,
            np.array(
                [
                    np.concatenate([np.zeros(BEFORE), TRIANGLE]),
                    np.concatenate([np.zeros(BEFORE), -TRIANGLE]),
                ]
            ),
            names,
        ),
    ]
    waveforms = Waveforms(names, DT, events, ["falling", "rising"], BEFORE * DT)
    source = tmp_path / "digitizer.h5"

    table = core_et.tabulate(
        waveforms, source, tmp_path / "reco.h5", 3.0, 5.0, FRACTIONS, "falling"
    )
    out = capsys.readouterr().out

    assert table.columns["above"][:, 0].tolist() == [True, True]
    assert not table.columns["above"][:, 1].any()
    assert np.isnan(table.columns["ToT"][0, 0])
    assert table.columns["ToT"][1, 0] == pytest.approx(7.0e-9, rel=1e-9, abs=0)
    assert f"{source}: edge falling given for strip_1, whose pulse is rising" in out
    assert (
        f"{source}: electrode strip_0: 1 of 2 events above threshold have no ToT" in out
    )


def test_reconstruct_handles_nonempty_and_empty_trigger(tmp_path, capsys) -> None:
    digitizer = tmp_path / "digitizer.h5"
    trigger = tmp_path / "trigger.h5"
    result = tmp_path / "reconstruction.h5"
    _digitized(
        digitizer,
        {
            3: {"left": (1.0e-9, 1.0), "right": (1.2e-9, 0.5)},
            5: {"left": (0.0, 1.0)},
            8: {"left": (2.0e-9, 1.0), "right": (2.2e-9, 0.5)},
        },
    )
    _triggered(trigger, [3, 8], 3)

    table = core_et.reconstruct(digitizer, trigger, result, 3.0, 5.0, FRACTIONS, None)
    assert table.columns["event"].tolist() == [3, 8]
    assert capsys.readouterr().out == ""

    _triggered(trigger, [], 3)
    empty = core_et.reconstruct(digitizer, trigger, result, 3.0, 5.0, FRACTIONS, None)
    assert len(empty) == 0
    assert (
        f"{trigger}: the trigger recorded 0 of 3 events: the event table is empty"
        in capsys.readouterr().out
    )


@pytest.mark.parametrize(
    "snippet",
    [
        "import raser.core.reconstruction.pixel_clusters, raser.core.reconstruction.event_table",
        "import raser.core.reconstruction.event_table, raser.core.reconstruction.pixel_clusters",
    ],
)
def test_pixel_clusters_and_event_table_import_in_either_order(snippet: str) -> None:
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(sys.path)
    result = subprocess.run(
        [sys.executable, "-c", snippet],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def test_recorded_waveforms_skips_capacities_when_unused_and_keeps_validation(
    tmp_path, monkeypatch
) -> None:
    volts = np.concatenate([np.zeros(BEFORE), TRIANGLE])

    ideal_path = tmp_path / "ideal.h5"
    ideal_settings = DigitizerFileSettings(
        PERIOD, float("nan"), float("nan"), 0, 0, "toy", BEFORE * PERIOD, "ideal", ideal=True
    )
    append_digitized(
        ideal_path,
        ["left"],
        ideal_settings,
        EventDigitized(
            1,
            None,
            np.zeros(1, dtype=int),
            np.zeros(1),
            ["left"],
            np.zeros(1, dtype=bool),
            voltage=volts.reshape(1, -1),
        ),
        ["falling"],
    )
    ideal_trig = tmp_path / "ideal_trig.h5"
    _triggered(ideal_trig, [1], 1)

    none_path = tmp_path / "none.h5"
    none_settings = DigitizerFileSettings(
        PERIOD, float("nan"), float("nan"), BITS, 4, "toy", BEFORE * PERIOD, "none"
    )
    create_digitized(none_path, ["left"], none_settings, ["falling"])
    append_digitized(
        none_path,
        ["left"],
        none_settings,
        EventDigitized(
            1,
            np.zeros((0, 0), dtype=np.int16),
            np.zeros(0, dtype=int),
            np.zeros(0),
            [],
            np.zeros(0, dtype=bool),
        ),
        ["falling"],
    )
    none_trig = tmp_path / "none_trig.h5"
    _triggered(none_trig, [], 1)

    real_path = tmp_path / "real.h5"
    _digitized(real_path, {1: {"left": (0.0, 1.0)}}, names=("left",))
    real_trig = tmp_path / "real_trig.h5"
    _triggered(real_trig, [1], 1)

    calls = 0
    real_net_pulse = core_et.net_pulse

    def counting_net_pulse(*args, **kwargs):
        nonlocal calls
        calls += 1
        return real_net_pulse(*args, **kwargs)

    monkeypatch.setattr(core_et, "net_pulse", counting_net_pulse)

    wf_ideal, reachable_ideal = core_et.recorded_waveforms(
        ideal_path, ideal_trig, amplitudes=[("threshold", 0.005)]
    )
    assert calls == 0 and reachable_ideal is True and len(wf_ideal.events) == 1

    wf_none, reachable_none = core_et.recorded_waveforms(
        none_path, none_trig, amplitudes=[("threshold", 0.005)]
    )
    assert calls == 0 and reachable_none is True and len(wf_none.events) == 0

    wf_real_no_amp, reachable_real_no_amp = core_et.recorded_waveforms(
        real_path, real_trig, amplitudes=()
    )
    assert calls == 0 and reachable_real_no_amp is True and len(wf_real_no_amp.events) == 1

    for path, trig in ((ideal_path, ideal_trig), (none_path, none_trig)):
        with pytest.raises(ValueError, match="must be finite"):
            core_et.recorded_waveforms(path, trig, amplitudes=[("threshold", float("nan"))])
    assert calls == 0

    with pytest.raises(ValueError, match="outside the"):
        core_et.recorded_waveforms(real_path, real_trig, amplitudes=[("threshold", 1.0)])
    assert calls == 1
