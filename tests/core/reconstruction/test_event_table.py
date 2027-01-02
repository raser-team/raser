import copy
import itertools
import os
import subprocess
import sys
from typing import Any

import h5py
import numpy as np
import pytest

from raser.core.analysis.eta_position import strip_electrode_centers
from raser.core.device import build_device as bdv
from raser.core.device.build_device import device_json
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


def test_empty_table_preserves_large_electrode_and_edge_arrays(tmp_path) -> None:
    path = tmp_path / "reconstruction.h5"
    names = [f"top{i}" for i in range(5120)]
    edges = ["rising", "falling"] * (len(names) // 2)
    table = core_et.empty_signal_event_table(
        electrodes=names, edges=edges, fractions=FRACTIONS
    )
    core_et.write_event_table(path, table)
    result = core_et.read_event_table(path)
    assert result.electrodes == names and result.edges == edges
    assert result.columns["CFD"].shape == (0, len(names), len(FRACTIONS))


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
    elif layout == "resistive":
        assert "clusters" not in hits.columns
        np.testing.assert_allclose(hits.columns["cluster_x"], [250.0])
        np.testing.assert_allclose(hits.columns["cluster_y"], [250.0])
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


def _resistive_waveforms(names: list[str], rows_mV: list[list[float]]) -> Waveforms:
    """Build synthetic falling waveforms whose net peak equals rows_mV[i][k] [mV]."""
    unit = TRIANGLE / 0.010  # peak amplitude = 1 V when multiplied by V
    events = [
        EventWaveforms(
            idx,
            0.0,
            np.array(
                [
                    np.concatenate([np.zeros(BEFORE), (amp_mV * 1e-3) * unit])
                    for amp_mV in row
                ]
            ),
            list(names),
        )
        for idx, row in enumerate(rows_mV)
    ]
    return Waveforms(list(names), DT, events, ["falling"] * len(names), BEFORE * DT)


def _expected_index_summary(
    row_mV: list[float], phys_member_indices: list[int]
) -> tuple[float, int]:
    """Expected (cluster_center, cluster_seed) in the current column order for a
    resolved cluster member index list (ties in amplitude break to smallest index)."""
    if not phys_member_indices:
        return np.nan, -1
    ordered = sorted(phys_member_indices)
    weights = np.array([row_mV[i] for i in ordered], dtype="float64")
    center = float(np.dot(ordered, weights) / weights.sum())
    seed = ordered[int(np.argmax(weights))]
    return center, seed


def test_resistive_1d_strip_column_permutation_invariance_5_10mV(tmp_path) -> None:
    """Under threshold < amplitude_threshold (5/10 mV), physical-order clustering
    keeps cluster_x and cluster_size strictly invariant across all 6 column
    permutations while preserving cluster_center as amplitude-weighted index
    and cluster_seed tie-breaking to the smallest current column index."""
    det = bdv.Detector("Virtual-HEPHY-SiC-AC-LGAD")
    orig_names = ["pad1", "pad2", "pad3"]  # centres: 50, 150, 250 um
    # Event 0: pad1=12 mV (seed), pad2=7 mV (physical neighbor >=5 mV), pad3=2 mV
    # Event 1: pad1=7 mV, pad2=14 mV (seed), pad3=6 mV
    # Event 2: pad1=15 mV (seed), pad2=2 mV (<5 mV), pad3=7 mV (not physical neighbor of pad1!)
    # Event 3: tie pad1=15 mV, pad2=15 mV -> cluster_seed must be min column index of {pad1, pad2}
    # Event 4: all below seed threshold (unselected)
    base_rows = [
        [12.0, 7.0, 2.0],
        [7.0, 14.0, 6.0],
        [15.0, 2.0, 7.0],
        [15.0, 15.0, 2.0],
        [4.0, 8.0, 3.0],
    ]
    base_member_names = [
        ["pad1", "pad2"],
        ["pad1", "pad2", "pad3"],
        ["pad1"],
        ["pad1", "pad2"],
        [],
    ]
    expected_x = [
        (12.0 * 50.0 + 7.0 * 150.0) / 19.0,
        (7.0 * 50.0 + 14.0 * 150.0 + 6.0 * 250.0) / 27.0,
        50.0,
        100.0,
        np.nan,
    ]
    expected_sizes = [2, 3, 1, 2, 0]

    for perm_i, perm in enumerate(itertools.permutations(range(3))):
        p_names = [orig_names[k] for k in perm]
        p_rows = [[row[k] for k in perm] for row in base_rows]
        name_to_col = {name: col for col, name in enumerate(p_names)}
        wf = _resistive_waveforms(p_names, p_rows)
        tab = core_et.tabulate(
            wf,
            tmp_path / f"src_{perm_i}.h5",
            tmp_path / f"rec_{perm_i}.h5",
            5.0,
            10.0,
            FRACTIONS,
            None,
            device=det,
        )
        np.testing.assert_allclose(tab.columns["cluster_x"], expected_x, rtol=0, atol=1e-12, equal_nan=True)
        assert np.isnan(tab.columns["cluster_y"]).all()
        assert tab.columns["cluster_size"].tolist() == expected_sizes
        assert tab.columns["selected"].tolist() == [True, True, True, True, False]
        exp_centers, exp_seeds = [], []
        for row_vals, m_names in zip(p_rows, base_member_names, strict=True):
            c_val, s_val = _expected_index_summary(row_vals, [name_to_col[n] for n in m_names])
            exp_centers.append(c_val)
            exp_seeds.append(s_val)
        np.testing.assert_allclose(tab.columns["cluster_center"], exp_centers, rtol=0, atol=1e-12, equal_nan=True)
        assert tab.columns["cluster_seed"].tolist() == exp_seeds
        if perm == (0, 1, 2):
            lin_x = 50.0 + 100.0 * tab.columns["cluster_center"]
            np.testing.assert_allclose(tab.columns["cluster_x"], lin_x, rtol=0, atol=1e-12, equal_nan=True)


def test_resistive_1d_single_strip_and_non_uniform_strips_centroid(tmp_path) -> None:
    """Mechanism (a): single-strip and non-uniform 1D resistive strips get exact
    name-bound centroids and physical-order clustering, while eta_position (c)
    retains its >=2-strip and uniform-pitch prerequisites."""
    cfg_one = copy.deepcopy(device_json("Virtual-HEPHY-SiC-AC-LGAD"))
    cfg_one["resistive_layer"]["strips"] = {"only1": [6, 8]}
    det_one = bdv.Detector("Virtual-HEPHY-SiC-AC-LGAD", cfg_one)
    wf_one = _resistive_waveforms(["only1"], [[20.0], [3.0]])
    tab_one = core_et.tabulate(
        wf_one, tmp_path / "one.h5", tmp_path / "one_rec.h5", 5.0, 10.0, FRACTIONS, None, device=det_one
    )
    np.testing.assert_allclose(tab_one.columns["cluster_x"], [150.0, np.nan], equal_nan=True)
    assert np.isnan(tab_one.columns["cluster_y"]).all()
    assert tab_one.columns["cluster_size"].tolist() == [1, 0]
    assert tab_one.columns["cluster_seed"].tolist() == [0, -1]
    with pytest.raises(ValueError, match="at least 2"):
        strip_electrode_centers(det_one, ["only1"])

    cfg_nu = copy.deepcopy(device_json("Virtual-HEPHY-SiC-AC-LGAD"))
    cfg_nu["resistive_layer"]["strips"] = {
        "s1": [1, 2],
        "s2": [4, 5],
        "s3": [9, 10],
    }
    det_nu = bdv.Detector("Virtual-HEPHY-SiC-AC-LGAD", cfg_nu)
    wf_nu = _resistive_waveforms(["s3", "s1", "s2"], [[20.0, 20.0, 20.0], [7.0, 20.0, 7.0]])
    tab_nu = core_et.tabulate(
        wf_nu, tmp_path / "nu.h5", tmp_path / "nu_rec.h5", 5.0, 10.0, FRACTIONS, None, device=det_nu
    )
    np.testing.assert_allclose(
        tab_nu.columns["cluster_x"],
        [340.0 / 3.0, (20.0 * 40.0 + 7.0 * 100.0) / 27.0],
        rtol=0,
        atol=1e-12,
    )
    assert tab_nu.columns["cluster_size"].tolist() == [3, 2]
    assert tab_nu.columns["cluster_seed"].tolist() == [0, 1]
    assert np.isnan(tab_nu.columns["cluster_y"]).all()
    with pytest.raises(ValueError, match="not evenly spaced"):
        strip_electrode_centers(det_nu, ["s1", "s2", "s3"])


@pytest.mark.parametrize("det_name", ["LBNL-SiC-AC-LGAD", "Virtual-LBNL-SiC-DC-RSD"])
def test_resistive_2d_four_pads_centroid_and_5_10mV_physical_adjacency(
    tmp_path, det_name: str
) -> None:
    """Mechanism (a)+(b) on 2D resistive-layer 4-pad devices:
    - {pad1, pad4} vs {pad2, pad3} yield distinct (250, 500) vs (750, 500) um
      while preserving cluster_center and tie-broken cluster_seed across all 24 permutations;
    - Under 5/10 mV, pad1=40 mV (seed) merges 2D physical neighbor pad4=7 mV
      giving (250, 324.468085...) um invariant under all 24 permutations,
      without merging diagonal pad3=7 mV."""
    det = bdv.Detector(det_name)
    base_names = ["pad1", "pad2", "pad3", "pad4"]
    base_rows = [
        [40.0, 2.0, 2.0, 40.0],
        [2.0, 40.0, 40.0, 2.0],
        [40.0, 2.0, 2.0, 7.0],
        [40.0, 2.0, 7.0, 2.0],
        [2.0, 2.0, 2.0, 2.0],
    ]
    base_member_names = [
        ["pad1", "pad4"],
        ["pad2", "pad3"],
        ["pad1", "pad4"],
        ["pad1"],
        [],
    ]
    exp_x = [250.0, 750.0, 250.0, 250.0, np.nan]
    exp_y = [500.0, 500.0, (40.0 * 250.0 + 7.0 * 750.0) / 47.0, 250.0, np.nan]
    exp_sizes = [2, 2, 2, 1, 0]

    for perm_i, perm in enumerate(itertools.permutations(range(4))):
        p_names = [base_names[k] for k in perm]
        p_rows = [[row[k] for k in perm] for row in base_rows]
        name_to_col = {name: col for col, name in enumerate(p_names)}
        wf = _resistive_waveforms(p_names, p_rows)
        tab = core_et.tabulate(
            wf,
            tmp_path / f"{det_name}_{perm_i}.h5",
            tmp_path / f"{det_name}_rec_{perm_i}.h5",
            5.0,
            10.0,
            FRACTIONS,
            None,
            device=det,
        )
        np.testing.assert_allclose(tab.columns["cluster_x"], exp_x, rtol=0, atol=1e-12, equal_nan=True)
        np.testing.assert_allclose(tab.columns["cluster_y"], exp_y, rtol=0, atol=1e-12, equal_nan=True)
        assert tab.columns["cluster_size"].tolist() == exp_sizes
        exp_centers, exp_seeds = [], []
        for row_vals, m_names in zip(p_rows, base_member_names, strict=True):
            c_val, s_val = _expected_index_summary(row_vals, [name_to_col[n] for n in m_names])
            exp_centers.append(c_val)
            exp_seeds.append(s_val)
        np.testing.assert_allclose(tab.columns["cluster_center"], exp_centers, rtol=0, atol=1e-12, equal_nan=True)
        assert tab.columns["cluster_seed"].tolist() == exp_seeds
        if perm == (0, 1, 2, 3):
            np.testing.assert_allclose(tab.columns["cluster_center"][:2], [1.5, 1.5], rtol=0, atol=1e-12)
            assert tab.columns["cluster_seed"].tolist() == [0, 1, 0, 0, -1]


def test_resistive_layer_reached_false_and_invalid_geometry_errors(tmp_path) -> None:
    det = bdv.Detector("Virtual-HEPHY-SiC-AC-LGAD")
    wf = _resistive_waveforms(["pad1", "pad2", "pad3"], [[15.0, 8.0, 2.0]])
    tab = core_et.tabulate(
        wf,
        tmp_path / "unreached.h5",
        tmp_path / "unreached_rec.h5",
        5.0,
        10.0,
        FRACTIONS,
        None,
        device=det,
        reached=False,
    )
    assert tab.columns["selected"].tolist() == [False]
    assert tab.columns["cluster_size"].tolist() == [0]
    assert tab.columns["cluster_seed"].tolist() == [-1]
    assert np.isnan(tab.columns["cluster_center"]).all()
    assert np.isnan(tab.columns["cluster_x"]).all()
    assert np.isnan(tab.columns["cluster_y"]).all()

    # Unknown, duplicate, or incomplete header electrodes must be rejected
    with pytest.raises(ValueError, match="unknown"):
        core_et.resistive_layer_centers(det, ["pad1", "pad2", "unknown_strip"])
    with pytest.raises(ValueError, match="missing"):
        core_et.resistive_layer_centers(det, ["pad1", "pad3"])
    with pytest.raises(ValueError, match="repeat a name"):
        core_et.resistive_layer_centers(det, ["pad1", "pad1", "pad2"])

    # Invalid RC-node spans (out of bounds, non-integer, overlapping, both pads & strips)
    for bad_span in ([-2, -1], [15, 16], [1.5, 3], [4, 6], [6, 8]):
        cfg_bad = copy.deepcopy(device_json("Virtual-HEPHY-SiC-AC-LGAD"))
        cfg_bad["resistive_layer"]["strips"]["pad1"] = bad_span
        det_bad = bdv.Detector("Virtual-HEPHY-SiC-AC-LGAD", cfg_bad)
        with pytest.raises(ValueError):
            core_et.resistive_layer_centers(det_bad, ["pad1", "pad2", "pad3"])

    for bad_pad in ([4, 5, 20, 21], [4, 5.25, 4, 5], [14, 15, 4, 5]):
        cfg_bad2d = copy.deepcopy(device_json("LBNL-SiC-AC-LGAD"))
        cfg_bad2d["resistive_layer"]["pads"]["pad1"] = bad_pad
        det_bad2d = bdv.Detector("LBNL-SiC-AC-LGAD", cfg_bad2d)
        with pytest.raises(ValueError):
            core_et.resistive_layer_centers(det_bad2d, ["pad1", "pad2", "pad3", "pad4"])

    cfg_both = copy.deepcopy(device_json("Virtual-HEPHY-SiC-AC-LGAD"))
    cfg_both["resistive_layer"]["pads"] = {"pad1": [1, 3, 0, 0]}
    det_both = bdv.Detector("Virtual-HEPHY-SiC-AC-LGAD", cfg_both)
    with pytest.raises(ValueError, match="exactly one"):
        core_et.resistive_layer_centers(det_both, ["pad1"])

    # Chained tolerance grouping ambiguity must be refused across all permutations and x/y swap
    xs_amb = np.array([0.0, 1.0, 2.0])
    ys_amb = np.array([0.0, 1.5e-9, 0.75e-9])
    for perm in itertools.permutations(range(3)):
        p_idx = list(perm)
        p_names = [f"p{k}" for k in p_idx]
        with pytest.raises(ValueError, match="ambiguous coordinate grouping"):
            core_et.resistive_layer_neighbors(xs_amb[p_idx], ys_amb[p_idx], p_names)
        with pytest.raises(ValueError, match="ambiguous coordinate grouping"):
            core_et.resistive_layer_neighbors(ys_amb[p_idx], xs_amb[p_idx], p_names)

    # Direct resistive_layer_neighbors validation: NaN, inf, complex, 2D shape, blank/None/duplicate names, coinciding centres, empty
    with pytest.raises(ValueError, match="at least one"):
        core_et.resistive_layer_neighbors(np.array([]), None, [])
    with pytest.raises(ValueError, match="repeat a name"):
        core_et.resistive_layer_neighbors(np.array([0.0, 1.0]), None, ["a", "a"])
    for bad_name in ("", "   ", None):
        bad_names_list: Any = [bad_name]
        with pytest.raises(ValueError, match="non-empty non-blank string"):
            core_et.resistive_layer_neighbors(np.array([1.0]), None, bad_names_list)
    # Blank electrode name must also be refused before writing HDF5 via tabulate
    cfg_blank = copy.deepcopy(device_json("Virtual-HEPHY-SiC-AC-LGAD"))
    cfg_blank["resistive_layer"]["strips"] = {"": [6, 8]}
    det_blank = bdv.Detector("Virtual-HEPHY-SiC-AC-LGAD", cfg_blank)
    blank_out = tmp_path / "blank_name.h5"
    with pytest.raises(ValueError, match="non-empty non-blank string"):
        core_et.tabulate(
            _resistive_waveforms([""], [[20.0]]),
            tmp_path / "blank_src.h5",
            blank_out,
            5.0,
            10.0,
            FRACTIONS,
            None,
            device=det_blank,
        )
    assert not blank_out.exists()
    with pytest.raises(ValueError, match="real numbers"):
        core_et.resistive_layer_neighbors(np.array([complex(0.0, np.nan), 1.0]), None, ["a", "b"])
    with pytest.raises(ValueError, match="real numbers"):
        core_et.resistive_layer_neighbors(
            np.array([0.0, 1.0]), np.array([0.0, complex(0.0, np.inf)]), ["a", "b"]
        )
    with pytest.raises(ValueError, match="1D array"):
        core_et.resistive_layer_neighbors(np.array([[0.0], [1.0]]), None, ["a", "b"])
    with pytest.raises(ValueError, match="finite"):
        core_et.resistive_layer_neighbors(np.array([0.0, np.nan, 2.0]), None, ["a", "b", "c"])
    with pytest.raises(ValueError, match="finite"):
        core_et.resistive_layer_neighbors(np.array([0.0, 1.0]), np.array([0.0, np.inf]), ["a", "b"])
    with pytest.raises(ValueError, match="coincide"):
        core_et.resistive_layer_neighbors(np.array([50.0, 50.0]), None, ["a", "b"])
    with pytest.raises(ValueError, match="coincide"):
        core_et.resistive_layer_neighbors(np.array([50.0, 50.0]), np.array([50.0, 50.0]), ["a", "b"])

    # Direct cluster_members neighbor validation: length, range, bool/float/timedelta64, self-loop, duplicate, asymmetry
    with pytest.raises(ValueError, match="does not match"):
        core_et.cluster_members([0.02, 0.01], 0.005, 0.01, neighbors=[[1]])
    with pytest.raises(ValueError, match="out of range"):
        core_et.cluster_members([0.02, 0.01], 0.005, 0.01, neighbors=[[1, 5], [0]])
    with pytest.raises(ValueError, match="must be an integer"):
        core_et.cluster_members([0.02, 0.01], 0.005, 0.01, neighbors=[[True], [0]])
    bad_float_neighbors: Any = [[1.0], [0]]
    with pytest.raises(ValueError, match="must be an integer"):
        core_et.cluster_members([0.02, 0.01], 0.005, 0.01, neighbors=bad_float_neighbors)
    bad_td_neighbors: Any = ((np.timedelta64(1, "ns"),), (0,))
    with pytest.raises(ValueError, match="must be an integer"):
        core_et.cluster_members([0.04, 0.007], 0.005, 0.01, neighbors=bad_td_neighbors)
    # Ordinary NumPy integer indices (signed/unsigned) remain valid
    assert core_et.cluster_members(
        [0.04, 0.007], 0.005, 0.01, neighbors=((np.int64(1),), (np.uint8(0),))
    ) == [0, 1]
    with pytest.raises(ValueError, match="itself"):
        core_et.cluster_members([0.02, 0.01], 0.005, 0.01, neighbors=[[0], []])
    with pytest.raises(ValueError, match="repeats neighbor"):
        core_et.cluster_members([0.02, 0.01], 0.005, 0.01, neighbors=[[1, 1], [0]])
    with pytest.raises(ValueError, match="symmetric"):
        core_et.cluster_members([0.02, 0.01], 0.005, 0.01, neighbors=[[1], []])

    # Mismatch between device.resistive_layer and device.device_dict['resistive_layer'] must be refused (strips & pads)
    for det_mismatch_name, kind, ele_list in (
        ("Virtual-HEPHY-SiC-AC-LGAD", "strips", ["pad1", "pad2", "pad3"]),
        ("LBNL-SiC-AC-LGAD", "pads", ["pad1", "pad2", "pad3", "pad4"]),
    ):
        cfg_ok = copy.deepcopy(device_json(det_mismatch_name))
        det_mm = bdv.Detector(det_mismatch_name, cfg_ok)
        mutated = copy.deepcopy(det_mm.device_dict)
        mutated["resistive_layer"][kind]["pad1"][0] += 1
        det_mm.device_dict = mutated
        with pytest.raises(ValueError, match="does not match"):
            core_et.resistive_layer_centers(det_mm, ele_list)

    # Extreme large finite weights pre-scale without intermediate float overflow or RuntimeWarning
    with np.errstate(over="raise", invalid="raise"):
        size_a, center_a, seed_a = core_et.cluster([1e308, 1e308, 1e308], 5e-3, 10e-3)
        assert size_a == 3 and seed_a == 0 and center_a == pytest.approx(1.0)
        cx_a = core_et._weighted_average(
            np.array([50.0, 250.0]), np.array([1e306, 1e306])
        )
        assert cx_a == pytest.approx(150.0)
        pulse_a = np.zeros(BEFORE + 5, dtype="float64")
        pulse_a[BEFORE + 2] = -1.0e306
        pulse_b = np.zeros(BEFORE + 5, dtype="float64")
        pulse_b[BEFORE + 2] = -1.0e308
        pulse_low = np.zeros(BEFORE + 5, dtype="float64")
        pulse_low[BEFORE + 2] = -1.0e-3
        wf_ext = Waveforms(
            ["pad1", "pad2", "pad3"],
            DT,
            [
                EventWaveforms(
                    0, 0.0, np.stack([pulse_a, pulse_low, pulse_a]), ["pad1", "pad2", "pad3"]
                ),
                EventWaveforms(
                    1, 0.0, np.stack([pulse_b, pulse_b, pulse_b]), ["pad1", "pad2", "pad3"]
                ),
            ],
            ["falling", "falling", "falling"],
            BEFORE * DT,
        )
        tab_ext = core_et.tabulate(
            wf_ext,
            tmp_path / "ext_src.h5",
            tmp_path / "ext_rec.h5",
            5.0,
            10.0,
            FRACTIONS,
            None,
            device=det,
        )
        assert tab_ext.columns["cluster_size"].tolist() == [2, 3]
        assert tab_ext.columns["cluster_seed"].tolist() == [0, 0]
        np.testing.assert_allclose(tab_ext.columns["cluster_center"], [1.0, 1.0], rtol=0, atol=1e-12)
        np.testing.assert_allclose(tab_ext.columns["cluster_x"], [150.0, 150.0], rtol=0, atol=1e-12)
