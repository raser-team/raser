import hashlib
import json
import sys
from types import SimpleNamespace

import h5py
import numpy as np
import pytest

from raser.core.analysis.waveform_stats import LANDAU_PEAK
from raser.core.analysis.waveform_stats import WaveformStatistics
from raser.core.current.currents import EventCurrents
from raser.core.current.currents import append_currents
from raser.core.deposit.deposits import Deposits
from raser.core.deposit.deposits import EventDeposits
from raser.core.deposit.deposits import write_deposits
from raser.core.readout.waveforms import EventWaveforms
from raser.core.readout.waveforms import append_waveforms
from raser.core.readout.waveforms import create_waveforms
from raser.core.reconstruction.event_table import EventTable
from raser.core.reconstruction.event_table import cluster
from raser.core.reconstruction.event_table import write_event_table
from raser.core.analysis import waveform_distributions
from raser.stages import analysis as stage_analysis
from raser.stages.analysis import write_point

E = 1.602176634e-19


def _nodes(folder, index, positions=()):
    names: tuple[str, ...] = ("deposit", "current", "readout", "reconstruction")
    if positions:
        names = (
            "deposit",
            *(
                f"{stage}.{position}"
                for position in positions
                for stage in ("current", "readout", "digitizer", "reconstruction")
            ),
        )
    return {
        name: hashlib.sha1(f"{folder}/{index}/{name}".encode()).hexdigest()[:12]
        for name in names
    }


def _slice(folder, nodes, name):
    path = folder / "nodes" / name.split(".")[0] / nodes[name] / f"{name}.h5"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _strip_device(n_strips: int = 16) -> dict:
    return {
        "det_name": "TestStrip",
        "det_model": "strip",
        "material": "Silicon",
        "electrodes": "strip",
        "read_ele_num": n_strips,
        "p_x": 80.0,
        "l_x": n_strips * 80.0 + 200.0,
        "l_y": 1000.0,
        "l_z": 50.0,
        "bias": {"voltage": -100.0},
        "default_dimension": 2,
        "read_out_contact": [{"name": "strip"}],
    }


def _pad_device() -> dict:
    return {
        "det_name": "TestPad",
        "det_model": "ilgad_planar",
        "material": "Silicon",
        "electrodes": "pad",
        "l_x": 1000.0,
        "l_y": 1000.0,
        "l_z": 50.0,
        "bias": {"voltage": -100.0},
        "default_dimension": 1,
        "read_out_contact": [{"name": "top"}],
    }


def _pixel_device(n_x: int = 4, n_y: int = 4) -> dict:
    return {
        "det_name": "TestPixel",
        "det_model": "pixel",
        "material": "Silicon",
        "electrodes": "pixel",
        "x_ele_num": n_x,
        "y_ele_num": n_y,
        "p_x": 50.0,
        "p_y": 50.0,
        "l_x": n_x * 50.0,
        "l_y": n_y * 50.0,
        "l_z": 50.0,
        "bias": {"voltage": -100.0},
        "default_dimension": 2,
        "read_out_contact": [{"name": "pixel"}],
    }


def _write_deposit_node(folder, nodes, device_dict, deposits: Deposits, slot_devices: dict | None = None) -> None:
    dep_path = _slice(folder, nodes, "deposit")
    write_deposits(str(dep_path), deposits)
    components: dict = (
        {**{slot: {"device": dev} for slot, dev in slot_devices.items()}, "source": {"name": "beam"}}
        if slot_devices
        else {"device": device_dict}
    )
    (dep_path.parent / "node.json").write_text(
        json.dumps({"inputs": {"components": components}}), encoding="utf-8"
    )


def _write_current_node(folder, nodes, name, fields):
    """The node.json of the current slice `name`, reading `fields` upstream."""
    path = _slice(folder, nodes, name)
    (path.parent / "node.json").write_text(
        json.dumps({"inputs": {"upstream": fields}}), encoding="utf-8"
    )


# Deliberate change: replace shared `cluster_members` in `waveform_distributions.py`
# with a contiguous-above scan (event 3 `[4, 4, 10, 4, 4]` would sum 5 strips
# instead of 3, or event 4 `[10, 0, 10]` would sum 1 strip instead of 2), or
# omit `np.where(..., 0.0)` NaN-only-in-cluster handling.
def test_cluster_quantities_matches_event_table_cluster_members_and_propagates_tot_nan(tmp_path) -> None:
    n_ele = 14
    threshold = 3.0e-3
    amplitude_threshold = 5.0e-3
    # Event 0: seeds={2,3}, members={2,3,4}, disconnected hit at 0 (with NaN ToT!)
    # Event 1: seeds={6,7}, members={5,6,7} with member 7 ToT=NaN -> cluster ToT is NaN
    # Event 2: 12 contiguous seed electrodes [1..12], seed=6 -> cluster_size=12 (>10)
    # Event 3: [4, 4, 10, 4, 4] mV around index 6 -> only {5,6,7} (size=3), outer 4 mV excluded
    # Event 4: [10, 0, 10] mV at [1, 2, 3] -> both seeds {1,3} included (size=2)
    above = np.zeros((5, n_ele), dtype=bool)
    amp = np.zeros((5, n_ele), dtype="float64")
    area = np.zeros((5, n_ele), dtype="float64")
    tot = np.full((5, n_ele), np.nan, dtype="float64")

    # Event 0
    above[0, [0, 2, 3, 4]] = True
    amp[0, [0, 2, 3, 4]] = [4.0e-3, 5.0e-3, 12.0e-3, 3.0e-3]
    area[0, [0, 2, 3, 4]] = [4.0e-12, 5.0e-12, 12.0e-12, 3.0e-12]
    tot[0, [2, 3, 4]] = [1.0e-9, 2.0e-9, 1.5e-9]  # disconnected electrode 0 stays NaN

    # Event 1
    above[1, [5, 6, 7]] = True
    amp[1, [5, 6, 7]] = [4.0e-3, 10.0e-3, 6.0e-3]
    area[1, [5, 6, 7]] = [4.0e-12, 10.0e-12, 6.0e-12]
    tot[1, [5, 6]] = [1.0e-9, 2.0e-9]  # member 7 ToT is NaN

    # Event 2
    above[2, 1:13] = True
    amp[2, 1:13] = 6.0e-3
    amp[2, 6] = 15.0e-3
    area[2, 1:13] = 2.0e-12
    tot[2, 1:13] = 0.5e-9

    # Event 3: [4, 4, 10, 4, 4] mV on strips 4..8
    above[3, 4:9] = True
    amp[3, 4:9] = [4.0e-3, 4.0e-3, 10.0e-3, 4.0e-3, 4.0e-3]
    area[3, 4:9] = [4.0e-12, 4.0e-12, 10.0e-12, 4.0e-12, 4.0e-12]
    tot[3, 4:9] = [1.0e-9, 1.0e-9, 2.0e-9, 1.0e-9, 1.0e-9]

    # Event 4: [10, 0, 10] mV on strips 1..3
    above[4, [1, 3]] = True
    amp[4, [1, 2, 3]] = [10.0e-3, 0.0, 10.0e-3]
    area[4, [1, 2, 3]] = [10.0e-12, 0.0, 10.0e-12]
    tot[4, [1, 3]] = [2.0e-9, 2.5e-9]

    sizes_expected, centers_expected, seeds_expected = zip(
        *(cluster(amp[i], threshold, amplitude_threshold) for i in range(5))
    )
    table = EventTable(
        electrodes=[f"s{k}" for k in range(n_ele)],
        threshold=threshold,
        amplitude_threshold=amplitude_threshold,
        fractions=(0.5,),
        edges=["falling"] * n_ele,
        columns={
            "event": np.arange(5, dtype="int64"),
            "selected": np.ones(5, dtype=bool),
            "cluster_size": np.array(sizes_expected, dtype="int64"),
            "cluster_center": np.array(centers_expected, dtype="float64"),
            "cluster_seed": np.array(seeds_expected, dtype="int64"),
            "above": above,
            "amplitude": amp,
            "area": area,
            "ToT": tot,
        },
    )
    seed_dir = tmp_path / "strip_cluster_seed"
    nodes = _nodes(seed_dir, 0)
    _write_deposit_node(seed_dir, nodes, _strip_device(n_ele), Deposits(50, {}, "any", None, []))
    _write_current_node(seed_dir, nodes, "current", {"deposit": nodes["deposit"], "field": "0" * 12})
    device = stage_analysis._resolve_device([(0, seed_dir, nodes, table)], None)
    amps, areas, tots, sizes = waveform_distributions._cluster_quantities([table], device)

    assert list(sizes_expected) == [3, 3, 12, 3, 2]
    assert amps == pytest.approx([20.0e-3, 20.0e-3, 11 * 6.0e-3 + 15.0e-3, 18.0e-3, 20.0e-3])
    assert areas == pytest.approx([20.0e-12, 20.0e-12, 12 * 2.0e-12, 18.0e-12, 20.0e-12])
    assert tots[0] == pytest.approx(4.5e-9)
    assert np.isnan(tots[1])
    assert tots[2] == pytest.approx(6.0e-9)
    assert tots[3] == pytest.approx(4.0e-9)
    assert tots[4] == pytest.approx(4.5e-9)
    assert list(sizes) == [3, 3, 12, 3, 2]


# Deliberate change: use `_strip_cluster_mask` for 2D pixel tables instead of
# 8-neighbour BFS `_pixel_cluster_mask` (vertically adjacent row+1 pixel is missed).
def test_cluster_quantities_uses_2d_eight_neighbour_cluster_for_pixels(tmp_path) -> None:
    # 4x4 pixel grid: event 0 has cluster at {(0,0), (1,1)} (diagonal 8-neighbour)
    # and an isolated fired pixel at (3,3) that must be excluded.
    above = np.zeros((1, 16), dtype=bool)
    amp = np.zeros((1, 16), dtype="float64")
    area = np.zeros((1, 16), dtype="float64")
    tot = np.full((1, 16), np.nan, dtype="float64")
    # index k = i_x * 4 + i_y -> (0,0)=0, (1,1)=5, (3,3)=15
    above[0, [0, 5, 15]] = True
    amp[0, [0, 5, 15]] = [12.0e-3, 6.0e-3, 4.0e-3]
    area[0, [0, 5, 15]] = [12.0e-12, 6.0e-12, 4.0e-12]
    tot[0, [0, 5]] = [2.0e-9, 1.5e-9]  # (3,3) is outside the 8-neighbour cluster and has NaN ToT

    table = EventTable(
        electrodes=[f"p{k}" for k in range(16)],
        threshold=3.0e-3,
        amplitude_threshold=5.0e-3,
        fractions=(0.5,),
        edges=["falling"] * 16,
        columns={
            "event": np.array([0], dtype="int64"),
            "selected": np.array([True], dtype=bool),
            "clusters": np.array([1], dtype="int64"),
            "cluster_pixels": np.array([2], dtype="int64"),
            "cluster_seed": np.array([0], dtype="int64"),
            "above": above,
            "amplitude": amp,
            "area": area,
            "ToT": tot,
        },
    )
    nodes = _nodes(tmp_path / "pix_seed", 0)
    _write_deposit_node(
        tmp_path / "pix_seed",
        nodes,
        _pixel_device(4, 4),
        Deposits(50, {}, "any", None, []),
    )
    _write_current_node(tmp_path / "pix_seed", nodes, "current", {"deposit": nodes["deposit"], "field": "0" * 12})
    device = stage_analysis._resolve_device([(0, tmp_path / "pix_seed", nodes, table)], None)
    amps, areas, tots, sizes = waveform_distributions._cluster_quantities([table], device)

    assert amps == pytest.approx([18.0e-3])
    assert areas == pytest.approx([18.0e-12])
    assert tots == pytest.approx([3.5e-9])
    assert list(sizes) == [2]


# Deliberate change: remove `write_waveform_distributions` call in `point.py`,
# replace `WaveformStatistics` in `waveform_distributions.py` with a local fitter,
# or stop passing `cluster_size` skip for pad devices.
@pytest.mark.root
def test_write_point_runs_waveform_statistics_for_strip_and_skips_cluster_size_for_pad(
    tmp_path, monkeypatch, check_root_figure
) -> None:
    import ROOT

    called_methods: list[str] = []
    orig_amp = WaveformStatistics.amplitude_fit
    orig_time = WaveformStatistics.time_resolution_fit
    orig_cluster = WaveformStatistics.cluster_size_fill

    def spy_amp(self, *args, **kwargs):
        called_methods.append("amplitude_fit")
        return orig_amp(self, *args, **kwargs)

    def spy_time(self, *args, **kwargs):
        called_methods.append("time_resolution_fit")
        return orig_time(self, *args, **kwargs)

    def spy_cluster(self, *args, **kwargs):
        called_methods.append("cluster_size_fill")
        return orig_cluster(self, *args, **kwargs)

    monkeypatch.setattr(WaveformStatistics, "amplitude_fit", spy_amp)
    monkeypatch.setattr(WaveformStatistics, "time_resolution_fit", spy_time)
    monkeypatch.setattr(WaveformStatistics, "cluster_size_fill", spy_cluster)

    n_events = 1200
    n_strips = 16
    rand = ROOT.TRandom3(2026)
    rng = np.random.default_rng(11)
    true_mpv_mv = 25.0
    true_xi_mv = 3.5
    true_loc_mv = true_mpv_mv - LANDAU_PEAK * true_xi_mv
    true_sigma_s = 40.0e-12

    # Build a synthetic strip point with Landau-distributed cluster amplitudes/charges and Gaussian timing
    truths = rng.normal(0.0, 1.0e-9, n_events)
    dt_gauss = rng.normal(3.0e-9, true_sigma_s, n_events)

    total_amps_v = np.array(
        [min(rand.Landau(true_loc_mv, true_xi_mv), 120.0) * 1e-3 for _ in range(n_events)],
        dtype="float64",
    )
    charges_c = total_amps_v * 1.0e-12  # 25 mV -> 25 fC
    areas_vs = total_amps_v * 2.0e-9  # 25 mV -> 50 mV*ns
    tots_s = total_amps_v * 200.0e-9  # 25 mV -> 5 ns

    seed = tmp_path / "strip_seed"
    nodes = _nodes(seed, 0)
    dep_events = []
    cur_path = _slice(seed, nodes, "current")
    for k in range(n_events):
        dep_events.append(
            EventDeposits(k, ["Device"], [0.0], [0.0], [1.0], [truths[k]], [0.1], [1000.0])
        )
        append_currents(
            cur_path,
            [f"s{j}" for j in range(n_strips)],
            1.0e-11,
            EventCurrents(
                k,
                0.0,
                np.zeros((n_strips, 2)),
                np.array([-charges_c[k]] + [0.0] * (n_strips - 1)),
                1000.0,
                sensitive_pairs=1000.0,
            ),
        )
    (cur_path.parent / "node.json").write_text(
        json.dumps({"inputs": {"upstream": {"deposit": nodes["deposit"], "field": "0" * 12}}}),
        encoding="utf-8",
    )
    _write_deposit_node(seed, nodes, _strip_device(n_strips), Deposits(50, {}, "any", None, dep_events))

    above = np.zeros((n_events, n_strips), dtype=bool)
    amp_2d = np.zeros((n_events, n_strips), dtype="float64")
    area_2d = np.zeros((n_events, n_strips), dtype="float64")
    tot_2d = np.full((n_events, n_strips), np.nan, dtype="float64")
    toa_2d = np.full((n_events, n_strips), np.nan, dtype="float64")
    cog_2d = np.full((n_events, n_strips), np.nan, dtype="float64")
    cfd_3d = np.full((n_events, n_strips, 2), np.nan, dtype="float64")
    cluster_sizes = np.where(np.arange(n_events) % 10 == 0, 12, 2)
    cluster_seeds = np.full(n_events, 6, dtype="int64")

    for k in range(n_events):
        size = int(cluster_sizes[k])
        members = list(range(1, 1 + size)) if size == 12 else [6, 7]
        above[k, members] = True
        amp_2d[k, members] = total_amps_v[k] / size
        amp_2d[k, 6] += 1.0e-4  # ensure seed=6 is strictly largest
        area_2d[k, members] = areas_vs[k] / size
        tot_2d[k, members] = tots_s[k] / size
        toa_2d[k, 6] = truths[k] + dt_gauss[k]
        cog_2d[k, 6] = truths[k] + dt_gauss[k] + 0.5e-9
        cfd_3d[k, 6, 0] = truths[k] + dt_gauss[k]
        cfd_3d[k, 6, 1] = truths[k] + dt_gauss[k]

    strip_table = EventTable(
        electrodes=[f"s{j}" for j in range(n_strips)],
        threshold=0.2e-3,
        amplitude_threshold=0.5e-3,
        fractions=(0.2, 0.5),
        edges=["falling"] * n_strips,
        columns={
            "event": np.arange(n_events, dtype="int64"),
            "selected": np.ones(n_events, dtype=bool),
            "cluster_size": cluster_sizes,
            "cluster_center": np.full(n_events, 6.0),
            "cluster_seed": cluster_seeds,
            "traced": np.ones((n_events, n_strips), dtype=bool),
            "baseline": np.zeros((n_events, n_strips)),
            "noise": np.full((n_events, n_strips), 1.0e-4),
            "amplitude": amp_2d,
            "above": above,
            "ToA": toa_2d,
            "ToT": tot_2d,
            "CoG": cog_2d,
            "area": area_2d,
            "CFD": cfd_3d,
        },
    )
    write_event_table(_slice(seed, nodes, "reconstruction"), strip_table)
    create_waveforms(_slice(seed, nodes, "readout"), strip_table.electrodes, 1.0e-11, 0.0)

    out_strip = tmp_path / "out_strip"
    error = write_point([(seed, nodes)], out_strip)
    assert error is None
    assert {"amplitude_fit", "time_resolution_fit", "cluster_size_fill"} <= set(called_methods)

    result = json.loads((out_strip / "result.json").read_text())
    assert result["landau"]["amplitude"]["mpv"] == pytest.approx(true_mpv_mv * 1e-3, rel=0.08)
    assert result["landau"]["amplitude"]["xi"] == pytest.approx(true_xi_mv * 1e-3, rel=0.15)
    assert result["landau"]["charge"]["mpv"] == pytest.approx(true_mpv_mv * 1e-15, rel=0.08)
    assert result["timing"]["binned_times"]["CFD50"]["sigma"] == pytest.approx(true_sigma_s, rel=0.15)
    assert result["clusters"]["events"] == n_events
    assert result["clusters"]["mean"] == pytest.approx(float(np.mean(cluster_sizes)))

    plots_dir = out_strip / "plots"
    for stem in (
        "landau_charge",
        "landau_area",
        "landau_amplitude",
        "landau_tot",
        "cluster_size",
    ):
        check_root_figure(plots_dir, stem)
    # one pad per time: ToA, CoG, CFD20 and CFD50 side by side
    assert len(result["timing"]["binned_times"]) == 4
    check_root_figure(plots_dir, "binned_time_difference", columns=4)

    # Now verify single-electrode pad skips cluster_size plot and result["clusters"]
    called_methods.clear()
    pad_seed = tmp_path / "pad_seed"
    pad_nodes = _nodes(pad_seed, 0)
    pad_cur = _slice(pad_seed, pad_nodes, "current")
    for k in range(30):
        append_currents(
            pad_cur,
            ["top"],
            1.0e-11,
            EventCurrents(
                k, 0.0, np.zeros((1, 2)), np.array([-charges_c[k]]), 1000.0, sensitive_pairs=1000.0
            ),
        )
    (pad_cur.parent / "node.json").write_text(
        json.dumps({"inputs": {"upstream": {"deposit": pad_nodes["deposit"], "field": "0" * 12}}}),
        encoding="utf-8",
    )
    _write_deposit_node(pad_seed, pad_nodes, _pad_device(), Deposits(50, {}, "any", None, dep_events[:30]))
    pad_table = EventTable(
        electrodes=["top"],
        threshold=1.0e-3,
        amplitude_threshold=3.0e-3,
        fractions=(0.5,),
        edges=["falling"],
        columns={
            "event": np.arange(30, dtype="int64"),
            "selected": np.ones(30, dtype=bool),
            "cluster_size": np.ones(30, dtype="int64"),
            "cluster_center": np.zeros(30),
            "cluster_seed": np.zeros(30, dtype="int64"),
            "traced": np.ones((30, 1), dtype=bool),
            "baseline": np.zeros((30, 1)),
            "noise": np.full((30, 1), 1.0e-4),
            "amplitude": total_amps_v[:30, None],
            "above": np.ones((30, 1), dtype=bool),
            "ToA": (truths[:30] + dt_gauss[:30])[:, None],
            "ToT": tots_s[:30, None],
            "CoG": (truths[:30] + dt_gauss[:30])[:, None],
            "area": areas_vs[:30, None],
            "CFD": (truths[:30] + dt_gauss[:30])[:, None, None],
        },
    )
    write_event_table(_slice(pad_seed, pad_nodes, "reconstruction"), pad_table)
    create_waveforms(_slice(pad_seed, pad_nodes, "readout"), pad_table.electrodes, 1.0e-11, 0.0)

    out_pad = tmp_path / "out_pad"
    write_point([(pad_seed, pad_nodes)], out_pad)
    pad_result = json.loads((out_pad / "result.json").read_text())
    assert "clusters" not in pad_result
    assert "cluster_size_fill" not in called_methods
    assert not (out_pad / "plots" / "cluster_size.png").exists()
    check_root_figure(out_pad / "plots", "binned_time_difference", columns=3)
    check_root_figure(out_pad / "plots", "landau_charge")


# Deliberate change: drop per-position device resolution in `write_waveform_distributions`
# (ref pad would then misread dut strip or vice versa).
@pytest.mark.root
def test_write_point_writes_per_position_distributions_for_multi_position_chain(tmp_path) -> None:
    seed = tmp_path / "multi_seed"
    nodes = _nodes(seed, 0, ("ref", "dut"))
    rng = np.random.default_rng(31)
    n_events = 40
    truths = rng.normal(0.0, 1.0e-9, n_events)

    dep_events = [
        EventDeposits(k, ["ref", "dut"], [0.0, 0.0], [0.0, 0.0], [1.0, 1.0], [truths[k], truths[k]], [0.1, 0.1], [1000.0, 1000.0])
        for k in range(n_events)
    ]
    _write_deposit_node(
        seed,
        nodes,
        _pad_device(),
        Deposits(50, {"ref": (None, None), "dut": (None, None)}, "any", None, dep_events),
        slot_devices={"ref": _pad_device(), "dut": _strip_device(4)},
    )

    dt = 1.0e-9
    before = 100
    base_wave = np.concatenate([np.zeros(before), 1.0e-3 * np.array([0.0, -3.0, -8.0, -12.0, -7.0, -2.0, 0.0])])

    ref_cur = _slice(seed, nodes, "current.ref")
    ref_ro = _slice(seed, nodes, "readout.ref")
    for k in range(n_events):
        q = -1.0e-14 * (1.0 + 0.02 * k)
        append_currents(
            ref_cur,
            ["top"],
            1.0e-11,
            EventCurrents(k, 0.0, np.zeros((1, 2)), np.array([q]), 1000.0, sensitive_pairs=1000.0),
        )
        w = (1.0 + 0.02 * k) * base_wave
        start = truths[k] + rng.normal(0.0, 3.0e-11) - before * dt
        append_waveforms(ref_ro, ["top"], dt, before * dt, EventWaveforms(k, start, np.array([w])), pulse_edge=["falling"])
    (ref_cur.parent / "node.json").write_text(
        json.dumps({"inputs": {"upstream": {"deposit": nodes["deposit"], "field.ref": "0" * 12}}}),
        encoding="utf-8",
    )

    dut_cur = _slice(seed, nodes, "current.dut")
    dut_ro = _slice(seed, nodes, "readout.dut")
    for k in range(n_events):
        q = -1.0e-14 * (1.0 + 0.03 * k)
        append_currents(
            dut_cur,
            ["s0", "s1", "s2", "s3"],
            1.0e-11,
            EventCurrents(k, 0.0, np.zeros((4, 2)), np.array([q, 0.0, 0.0, 0.0]), 1000.0, sensitive_pairs=1000.0),
        )
        w0 = (1.0 + 0.03 * k) * base_wave
        w1 = 0.5 * (1.0 + 0.03 * k) * base_wave
        start = truths[k] + rng.normal(0.0, 4.0e-11) - before * dt
        waves = np.array([w0, w1, np.zeros_like(w0), np.zeros_like(w0)])
        append_waveforms(dut_ro, ["s0", "s1", "s2", "s3"], dt, before * dt, EventWaveforms(k, start, waves), pulse_edge=["falling"] * 4)
    (dut_cur.parent / "node.json").write_text(
        json.dumps({"inputs": {"upstream": {"deposit": nodes["deposit"], "field.dut": "0" * 12}}}),
        encoding="utf-8",
    )

    from raser.core.readout.waveforms import read_waveforms
    from raser.core.reconstruction.event_table import tabulate

    tabulate(read_waveforms(ref_ro), ref_ro, _slice(seed, nodes, "reconstruction.ref"), 2.0, 5.0, (0.5,), "falling")
    tabulate(read_waveforms(dut_ro), dut_ro, _slice(seed, nodes, "reconstruction.dut"), 2.0, 5.0, (0.5,), "falling")
    for pos, electrodes in (("ref", ["top"]), ("dut", ["s0", "s1", "s2", "s3"])):
        n_ele = len(electrodes)
        with h5py.File(_slice(seed, nodes, f"digitizer.{pos}"), "w") as file:
            file["event"] = np.arange(n_events, dtype=np.int64)
            file["count"] = np.full(n_events, len(base_wave), dtype=np.int64)
            file["stored"] = np.full(n_events, n_ele, dtype=np.int64)
            file["noise_only"] = np.zeros(n_events * n_ele, dtype=bool)
            file.attrs["sampling_period"] = dt
            file.attrs["pre_window"] = before * dt
            file.attrs["ideal"] = True
            file.attrs["electrodes"] = electrodes
            file.attrs["pulse_edge"] = ["falling"] * n_ele
            file.attrs.update({"bits": 0, "lsb_V": np.nan, "offset_V": np.nan})

    out = tmp_path / "out_multi"
    write_point([(seed, nodes)], out)
    result = json.loads((out / "result.json").read_text())
    dut = result["positions"]["dut"]
    ref = result["positions"]["ref"]
    assert dut["landau"]["charge"]["events"] == n_events
    assert dut["landau"]["amplitude"]["events"] == n_events
    assert dut["timing"]["binned_times"]["CFD50"]["events"] == n_events
    assert dut["clusters"]["events"] == n_events
    assert "clusters" not in ref
    assert (out / "plots" / "dut" / "landau_amplitude.png").is_file()
    assert (out / "plots" / "dut" / "binned_time_difference.png").is_file()
    assert (out / "plots" / "dut" / "cluster_size.png").is_file()
    assert (out / "plots" / "ref" / "binned_time_difference.png").is_file()
    assert not (out / "plots" / "ref" / "cluster_size.png").exists()


# Deliberate change: restore silent `_fallback_device` or missing-node ignore in `_resolve_device`.
def test_resolve_device_refuses_missing_deposit_node_json_and_missing_slot_with_path(tmp_path) -> None:
    seed = tmp_path / "missing_seed"
    nodes = _nodes(seed, 0)
    table = EventTable(["top"], 1e-3, 3e-3, (0.5,), ["falling"], {"event": np.array([0])})

    with pytest.raises(FileNotFoundError, match=r"node\.json"):
        stage_analysis._resolve_device([(0, seed, nodes, table)], None)

    _write_deposit_node(seed, nodes, _pad_device(), Deposits(50, {}, "any", None, []))
    with pytest.raises(ValueError, match=r"missing_pos"):
        stage_analysis._resolve_device([(0, seed, nodes, table)], "missing_pos")


# Deliberate change: the two-level lookup back as body["inputs"]["components"],
# so a node record without inputs or components raises KeyError without the
# path the stage page requires.
@pytest.mark.parametrize("body", [{}, {"inputs": {}}, {"inputs": []}])
def test_device_of_names_the_node_path_when_inputs_or_components_are_missing(tmp_path, body) -> None:
    seed = tmp_path / "missing_fields"
    nodes = _nodes(seed, 0)
    node = _slice(seed, nodes, "deposit").parent / "node.json"
    node.write_text(json.dumps(body), encoding="utf-8")

    with pytest.raises(ValueError) as failed:
        stage_analysis.device_of(seed, nodes, None)

    assert str(node) in str(failed.value)
    assert "missing inputs.components" in str(failed.value)


# Deliberate change: the position taken as the slot name, or the workflow
# config mapping it, instead of the field its current node reads.
def test_resolve_device_reads_the_field_slot_of_the_current_node(tmp_path) -> None:
    seed = tmp_path / "multi_slot_seed"
    nodes = _nodes(seed, 0, ("front",))
    _write_deposit_node(
        seed,
        nodes,
        _pad_device(),
        Deposits(50, {}, "any", None, []),
        slot_devices={"tracker": _pixel_device(4, 4), "front": _strip_device(8)},
    )
    # no config.json registers a workflow; the slot name is the field's,
    # not the position's, and a same-named slot would be the wrong device
    _write_current_node(seed, nodes, "current.front", {"deposit": nodes["deposit"], "field.tracker": "0" * 12})
    table = EventTable([f"e{k}" for k in range(16)], 1e-3, 3e-3, (0.5,), ["falling"] * 16, {"event": np.array([0])})

    tracker_dev = stage_analysis._resolve_device([(0, seed, nodes, table)], "front")
    assert tracker_dev.is_pixel and (tracker_dev.x_ele_num, tracker_dev.y_ele_num) == (4, 4)


# Deliberate change: the single reference device of a chain looked up under
# the top-level "device" only, so a setup that records it under "plane" is
# refused as having no device definition.
def test_resolve_device_reads_the_single_reference_device_without_a_slot_suffix(tmp_path) -> None:
    seed = tmp_path / "single_ref_seed"
    nodes = _nodes(seed, 0)
    _write_deposit_node(seed, nodes, None, Deposits(50, {}, "any", None, []), slot_devices={"plane": _strip_device(8)})
    _write_current_node(seed, nodes, "current", {"deposit": nodes["deposit"], "field": "0" * 12})
    table = EventTable([f"e{k}" for k in range(16)], 1e-3, 3e-3, (0.5,), ["falling"] * 16, {"event": np.array([0])})

    device = stage_analysis._resolve_device([(0, seed, nodes, table)], None)

    assert device.is_strip and device.read_ele_num == 8


def test_pixel_table_without_clusters_column_skips_cluster_summation(tmp_path) -> None:
    seed = tmp_path / "pix_no_clusters"
    nodes = _nodes(seed, 0)
    _write_deposit_node(seed, nodes, _pixel_device(2, 2), Deposits(50, {}, "any", None, []))
    _write_current_node(seed, nodes, "current", {"deposit": nodes["deposit"], "field": "0" * 12})
    table = EventTable(
        electrodes=["p0", "p1", "p2", "p3"],
        threshold=1e-3,
        amplitude_threshold=3e-3,
        fractions=(0.5,),
        edges=["falling"] * 4,
        columns={
            "event": np.array([0], dtype="int64"),
            "selected": np.array([True], dtype=bool),
            "above": np.array([[True, True, False, False]], dtype=bool),
            "amplitude": np.array([[10e-3, 6e-3, 0.0, 0.0]]),
            "area": np.array([[10e-12, 6e-12, 0.0, 0.0]]),
            "ToT": np.array([[2e-9, 1e-9, np.nan, np.nan]]),
        },
    )
    device = stage_analysis._resolve_device([(0, seed, nodes, table)], None)
    amps, areas, tots, sizes = waveform_distributions._cluster_quantities([table], device)
    assert len(amps) == len(areas) == len(tots) == len(sizes) == 0


# Deliberate change: the missing-"clusters" check left in the pixel branch
# after the single-electrode branch, so a 1 x 1 pixel device sums its one
# electrode into amplitude 12 mV, area 12 pV s and ToT 1 ns.
def test_a_single_pixel_without_clusters_skips_its_cluster_sums(tmp_path) -> None:
    seed = tmp_path / "single_pixel"
    nodes = _nodes(seed, 0)
    _write_deposit_node(seed, nodes, _pixel_device(1, 1), Deposits(50, {}, "any", None, []))
    _write_current_node(seed, nodes, "current", {"deposit": nodes["deposit"], "field": "0" * 12})
    table = EventTable(
        electrodes=["p0"],
        threshold=1e-3,
        amplitude_threshold=3e-3,
        fractions=(0.5,),
        edges=["falling"],
        columns={
            "event": np.array([0], dtype="int64"),
            "selected": np.array([True], dtype=bool),
            "above": np.array([[True]], dtype=bool),
            "amplitude": np.array([[12e-3]]),
            "area": np.array([[12e-12]]),
            "ToT": np.array([[1e-9]]),
        },
    )
    device = stage_analysis._resolve_device([(0, seed, nodes, table)], None)
    assert device.is_pixel

    quantities = waveform_distributions._cluster_quantities([table], device)

    assert [len(values) for values in quantities] == [0, 0, 0, 0]


# Deliberate change: the binned times kept only when some channel's fit
# succeeded, so the CoG channel with 25 finite samples of zero spread loses
# its events and error although ToA has already set timing.error.
def test_binned_times_stay_when_a_channel_has_enough_samples_but_no_fit(tmp_path, monkeypatch) -> None:
    seed = tmp_path / "binned_seed"
    nodes = _nodes(seed, 0)
    _write_deposit_node(seed, nodes, _strip_device(2), Deposits(50, {}, "any", None, []))
    _write_current_node(seed, nodes, "current", {"deposit": nodes["deposit"], "field": "0" * 12})
    table = EventTable(
        electrodes=["s0", "s1"],
        threshold=1e-3,
        amplitude_threshold=3e-3,
        fractions=(0.5,),
        edges=["falling", "falling"],
        columns={
            "event": np.arange(25, dtype="int64"),
            "selected": np.ones(25, dtype=bool),
            "above": np.ones((25, 2), dtype=bool),
            "amplitude": np.full((25, 2), 10.0e-3),
            "area": np.full((25, 2), 1.0e-12),
            "ToT": np.full((25, 2), 1.0e-9),
        },
    )
    monkeypatch.setattr(WaveformStatistics, "amplitude_fit", lambda self, *a, **k: {"events": 25})
    monkeypatch.setattr(WaveformStatistics, "cluster_size_fill", lambda self, *a, **k: {"events": 25})
    truth = np.zeros(25)
    timed = {
        "truth": truth,
        "ToA": np.full(25, np.nan),
        "CoG": truth + 1.0e-9,
        "CFD50": np.full(25, np.nan),
    }
    result: dict[str, dict] = {"timing": {"events": 25, "selected": 25, "error": "0 values, fewer than 20"}}

    device = stage_analysis._resolve_device([(0, seed, nodes, table)], None)
    waveform_distributions.write_waveform_distributions(
        result, [table], device, np.full(25, 1e-14), timed, tmp_path / "plots"
    )

    kept = result["timing"]["binned_times"]
    assert kept["CoG"]["events"] == 25 and "error" in kept["CoG"]
    assert kept["ToA"]["events"] == 0 and "error" in kept["ToA"]
    # a channel that fits nothing draws no empty canvas
    assert not (tmp_path / "plots" / "binned_time_difference.png").exists()


# Deliberate change: the first twelve channels given pads and the save decided
# by any channel's success, so with twelve failures before CFD11 the figure is
# an empty canvas and CFD11 is fitted without a pad.
@pytest.mark.root
def test_binned_time_canvas_pads_the_successful_channels_of_thirteen(tmp_path, monkeypatch) -> None:
    seed = tmp_path / "thirteen_seed"
    nodes = _nodes(seed, 0)
    _write_deposit_node(seed, nodes, _strip_device(2), Deposits(50, {}, "any", None, []))
    _write_current_node(seed, nodes, "current", {"deposit": nodes["deposit"], "field": "0" * 12})
    table = EventTable(
        electrodes=["s0", "s1"],
        threshold=1e-3,
        amplitude_threshold=3e-3,
        fractions=(0.5,),
        edges=["falling", "falling"],
        columns={
            "event": np.arange(120, dtype="int64"),
            "selected": np.ones(120, dtype=bool),
            "above": np.ones((120, 2), dtype=bool),
            "amplitude": np.full((120, 2), 10.0e-3),
            "area": np.full((120, 2), 1.0e-12),
            "ToT": np.full((120, 2), 1.0e-9),
        },
    )
    generator = np.random.default_rng(5)
    truth = np.zeros(120)
    timed: dict[str, np.ndarray] = {"truth": truth}
    for channel in ("ToA", "CoG", *(f"CFD{k}" for k in range(10))):
        timed[channel] = np.full(120, np.nan)
    timed["CFD11"] = truth + generator.normal(0.0, 20.0e-12, 120)
    assert len(timed) - 1 == 13

    mono = WaveformStatistics.draw_time_resolution_fit
    padded: list[str] = []

    def spy(self, drawing, pad, **keywords):
        padded.append(drawing[4])
        return mono(self, drawing, pad, **keywords)

    monkeypatch.setattr(WaveformStatistics, "draw_time_resolution_fit", spy)
    monkeypatch.setattr(WaveformStatistics, "amplitude_fit", lambda self, *a, **k: {"events": 25})
    monkeypatch.setattr(WaveformStatistics, "cluster_size_fill", lambda self, *a, **k: {"events": 25})
    result: dict = {"timing": {"events": 120, "selected": 120}}

    device = stage_analysis._resolve_device([(0, seed, nodes, table)], None)
    waveform_distributions.write_waveform_distributions(
        result, [table], device, np.full(120, 1e-14), timed, tmp_path / "plots"
    )

    assert padded == ["CFD11 - truth [ps]"]
    assert "error" not in result["timing"]["binned_times"]["CFD11"]
    assert sum("error" in entry for entry in result["timing"]["binned_times"].values()) == 12
    assert (tmp_path / "plots" / "binned_time_difference.png").is_file()


# Deliberate change: each successful channel fitted once to learn that it
# succeeded and again to draw it (ten calls for five channels) instead of
# drawing the kept first fit.
@pytest.mark.root
def test_a_binned_time_channel_is_fitted_once_and_drawn_from_that_fit(tmp_path, monkeypatch) -> None:
    timed = {name: np.arange(21.0) for name in ("ToA", "CoG", "CFD20", "CFD50", "CFD80")}
    timed["truth"] = np.zeros(21)
    fitted: list[str] = []
    drawn: list[str] = []

    def fit(self, input_data, model, tag, **keywords):
        fitted.append(model)
        if keywords.get("keep") is not None:
            keywords["keep"].append((object(), object(), 1.0, 0.1, f"{model} - truth [ps]"))
        return {"events": 21, "sigma": 1.0}

    def draw(self, drawing, pad, **keywords):
        drawn.append(drawing[4])

    monkeypatch.setattr(WaveformStatistics, "time_resolution_fit", fit)
    monkeypatch.setattr(WaveformStatistics, "draw_time_resolution_fit", draw, raising=False)
    device = SimpleNamespace(det_model="strip", read_ele_num=3, p_x=50.0, l_y=1000.0)
    stats = WaveformStatistics(device, 3.0, 5.0)

    waveform_distributions._fit_binned_times(stats, timed, tmp_path)

    assert fitted == ["ToA", "CoG", "CFD20", "CFD50", "CFD80"]
    assert drawn == [f"{name} - truth [ps]" for name in fitted]
    assert (tmp_path / "binned_time_difference.png").is_file()





def test_write_waveform_distributions_with_zero_selected_and_few_charges_skips_root(
    tmp_path, monkeypatch
) -> None:
    # a read of `ROOT.<name>` now raises ModuleNotFoundError
    monkeypatch.setitem(sys.modules, "ROOT", None)
    seed = tmp_path / "no_sel_seed"
    nodes = _nodes(seed, 0)
    _write_deposit_node(seed, nodes, _pad_device(), Deposits(50, {}, "any", None, []))
    _write_current_node(seed, nodes, "current", {"deposit": nodes["deposit"], "field": "0" * 12})
    table = EventTable(
        electrodes=["top"],
        threshold=1e-3,
        amplitude_threshold=3e-3,
        fractions=(0.5,),
        edges=["falling"],
        columns={
            "event": np.arange(5, dtype="int64"),
            "selected": np.zeros(5, dtype=bool),
            "above": np.zeros((5, 1), dtype=bool),
            "amplitude": np.zeros((5, 1)),
            "ToT": np.full((5, 1), np.nan),
        },
    )
    result: dict = {"timing": {"events": 5, "selected": 0, "error": "0 values, fewer than 20"}}
    timed = {
        "truth": np.empty(0),
        "ToA": np.empty(0),
        "CoG": np.empty(0),
        "CFD50": np.empty(0),
    }
    device = stage_analysis._resolve_device([(0, seed, nodes, table)], None)
    waveform_distributions.write_waveform_distributions(
        result, [table], device, np.full(5, 1e-14), timed, tmp_path / "plots"
    )
    assert "error" in result["landau"]["charge"]
    assert "binned_times" not in result["timing"]
    assert "clusters" not in result
