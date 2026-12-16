"""The hits, the time of flight and the flux of one point of hbf."""

from __future__ import annotations

import json
from pathlib import Path
import sys
import warnings

from matplotlib.figure import Figure
from matplotlib.patches import Polygon
import numpy as np
import pytest

from raser.core.reconstruction.event_table import EventTable
from raser_app.hbf.analysis import analyse
from raser_app.hbf.analysis import flight_distance
from raser_app.hbf.analysis import flux
from raser_app.hbf.analysis import hit_rows
from raser_app.hbf.analysis import write_hbf_point


def test_the_flux_is_the_hits_over_the_pad_area_and_the_time_bin() -> None:
    areas = {"pad1": 1.0e-4, "pad2": 2.0e-4}
    times = np.array([10.2e-9, 10.5e-9, 10.9e-9, 12.1e-9])
    pads = np.array([0, 0, 0, 1])

    edges, per_pad = flux(times, pads, ["pad1", "pad2"], areas, 1.0e-9)

    counts, rate = per_pad["pad1"]
    assert counts[0] == 3
    assert rate[0] == pytest.approx(3.0e13, rel=1.0e-12)
    assert np.sum(per_pad["pad2"][0]) == 1
    assert per_pad["pad2"][1][2] == pytest.approx(5.0e12, rel=1.0e-12, abs=0)
    assert edges[0] == pytest.approx(10.0e-9, rel=1.0e-12)

    # a hit on an inner edge belongs to the bin that starts there
    _, per_pad = flux(np.append(times, edges[1]), np.append(pads, 0), ["pad1", "pad2"], areas, 1.0e-9)
    assert list(per_pad["pad1"][0][:2]) == [3, 1]


def _table() -> EventTable:
    """Two events on four pads; event 0 is selected, with the largest
    amplitude on pad2 (index 1)."""
    events = 2
    electrodes = 4
    toa = np.array([
        [1.0e-9, 2.0e-9, np.nan, 3.0e-9],
        [1.5e-9, np.nan, 2.5e-9, np.nan],
    ])
    cfd = np.full((events, electrodes, 1), np.nan)
    cfd[0, :, 0] = toa[0] + 0.1e-9
    columns = {
        "event": np.array([0, 1], dtype="int64"),
        "selected": np.array([True, False]),
        "cluster_size": np.array([1, 0], dtype="int64"),
        "cluster_center": np.array([1.0, np.nan]),
        "traced": np.array([[True, True, False, True], [True, False, True, False]]),
        "baseline": np.zeros((events, electrodes)),
        "noise": np.zeros((events, electrodes)),
        "amplitude": np.array([
            [0.02, 0.05, np.nan, 0.03],
            [0.01, np.nan, 0.02, np.nan],
        ]),
        "above": np.array([[True, True, False, True], [False, False, False, False]]),
        "ToA": toa,
        "ToT": np.zeros((events, electrodes)),
        "CoG": np.zeros((events, electrodes)),
        "area": np.zeros((events, electrodes)),
        "CFD": cfd,
    }
    return EventTable(
        ["pad1", "pad2", "pad3", "pad4"], 0.0, 0.01, (0.5,), ["rising"] * electrodes, columns
    )


def test_the_hit_pad_is_the_one_with_the_largest_amplitude() -> None:
    rows = hit_rows(_table())

    assert len(rows["event"]) == 1
    assert rows["pad"][0] == 1
    assert rows["ToA"][0] == pytest.approx(2.0e-9, rel=1.0e-12)
    assert rows["CFD50"][0] == pytest.approx(2.1e-9, rel=1.0e-12)
    assert rows["amplitude"][0] == 0.05


# Deliberate change: the pad indices cast to integers before they are checked,
# so 0.9 counts as a hit on the first pad.
def test_a_pad_index_that_is_not_an_integer_is_refused() -> None:
    with pytest.raises(ValueError, match="pad indices are integers"):
        flux(np.array([1e-9]), np.array([0.9]), ["pad1", "pad2"], {"pad1": 1e-4, "pad2": 1e-4}, 1e-9)


@pytest.mark.parametrize(
    "bad",
    [
        True,
        False,
        np.bool_(True),
        0,
        0.0,
        -1.0,
        -1.0e-9,
        float("nan"),
        float("inf"),
        float("-inf"),
        "1.0",
        None,
        2**1024,
        np.complex128(1 + 2j),
        np.timedelta64(1, "ns"),
    ],
)
def test_invalid_time_bin_is_refused_before_writing_any_files(
    tmp_path, monkeypatch, bad
) -> None:
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        with pytest.raises(ValueError, match=r"analysis\.time_bin_ns"):
            flux(np.array([70.1e-9]), np.array([0]), ["pad1"], {"pad1": 1.0e-4}, bad)
    assert not caught

    out = tmp_path / "point-out"
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        with pytest.raises(ValueError, match=r"analysis\.time_bin_ns"):
            write_hbf_point([], out, bad)
    assert not caught
    assert not out.exists()
    assert not (out / "result.json").exists()
    assert not (out / "hits.h5").exists()

    root = tmp_path / "exp"
    root.mkdir(exist_ok=True)
    config_file = root / "config.json"
    if isinstance(bad, (np.bool_, np.complex128, np.timedelta64)) or (
        isinstance(bad, float) and not np.isfinite(bad)
    ):
        config_file.write_text("{}\n")
        monkeypatch.setattr(
            json, "loads", lambda _text: {"analysis": {"time_bin_ns": bad}}
        )
    else:
        config_file.write_text(json.dumps({"analysis": {"time_bin_ns": bad}}))
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        with pytest.raises(ValueError, match=r"analysis\.time_bin_ns"):
            analyse(root, ".seed_1.20261210_000000_000000")
    assert not caught
    assert list(root.iterdir()) == [config_file]


def test_subnormal_ns_time_bin_underflowing_seconds_is_refused_cleanly(tmp_path) -> None:
    tiny_ns = float(np.nextafter(0.0, np.inf))
    tiny_s = tiny_ns * 1.0e-9
    assert tiny_ns > 0.0 and tiny_s == 0.0

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        with pytest.raises(ValueError, match=r"analysis\.time_bin_ns"):
            flux(np.array([70.1e-9]), np.array([0]), ["pad1"], {"pad1": 1.0e-4}, tiny_s)
    assert not caught

    out = tmp_path / "point-tiny"
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        with pytest.raises(ValueError, match=r"analysis\.time_bin_ns"):
            write_hbf_point([], out, tiny_s)
    assert not caught
    assert not out.exists()

    root = tmp_path / "exp-tiny"
    root.mkdir()
    config_file = root / "config.json"
    config_file.write_text(json.dumps({"analysis": {"time_bin_ns": tiny_ns}}))
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        with pytest.raises(ValueError, match=r"analysis\.time_bin_ns"):
            analyse(root, ".seed_1.20261210_000000_000000")
    assert not caught
    assert list(root.iterdir()) == [config_file]


def test_flux_uses_strict_half_open_bins_on_last_and_internal_edges() -> None:
    dt = 1.0e-9
    areas = {"pad1": 1.0e-4}

    # Latest hit exactly on an integer bin edge extends the upper edge by one bin.
    latest_on_edge = np.array([60.2 * dt, 61 * dt])
    edges, per_pad = flux(latest_on_edge, [0, 0], ["pad1"], areas, dt)
    counts, rate = per_pad["pad1"]
    assert edges.tolist() == pytest.approx([60.0 * dt, 61.0 * dt, 62.0 * dt], rel=0, abs=1e-24)
    assert edges[-1] > latest_on_edge[-1]
    assert counts.tolist() == [1, 1]
    assert rate.tolist() == pytest.approx([1.0e13, 1.0e13], rel=1e-12)

    # Internal grid boundary 17*dt and adjacent floats land on opposite sides of edge 17.
    boundary = 17 * dt
    below = float(np.nextafter(boundary, -np.inf))
    above = float(np.nextafter(boundary, np.inf))
    times = np.array([15.2 * dt, below, boundary, above, 19.2 * dt])
    edges, per_pad = flux(times, [0] * len(times), ["pad1"], areas, dt)
    counts, _ = per_pad["pad1"]
    # Bins: [15,16), [16,17), [17,18), [18,19), [19,20)
    assert edges.tolist() == pytest.approx(
        [k * dt for k in range(15, 21)], rel=0, abs=1e-24
    )
    assert counts.tolist() == [1, 1, 2, 0, 1]
    assert edges[0] <= times.min() and times.max() < edges[-1]


@pytest.mark.parametrize(
    ("times", "dt", "area"),
    [
        # Adjacent float64 edges collapse to zero width despite |floor(t/dt)| < 2**53.
        (np.array([9.007199254740845e-08, 9.007199254740846e-08]), 1.0e-23, 1.0e-4),
        (np.array([9.007199254740845e6, 9.007199254740846e6]), 1.0e-9, 1.0e-4),
        (np.array([9007199254740893 * 1.0e-9, 9007199254740894 * 1.0e-9]), 1.0e-9, 1.0e-4),
        # Upper edge overflows float64 to inf.
        (np.array([1.0e308]), 1.0e308, 1.0e-4),
        # Normalization denominator area * dt underflows to 0.0.
        (np.array([0.0]), float(np.nextafter(0.0, np.inf)), 1.0e-4),
        # Normalization denominator is subnormal > 0 but counts / denom overflows to inf.
        (np.array([0.0]), float(np.nextafter(0.0, np.inf)), 1.0),
    ],
)
def test_flux_refuses_non_representable_edges_and_normalization_without_warnings(
    times: np.ndarray, dt: float, area: float
) -> None:
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        with pytest.raises(ValueError):
            flux(times, np.zeros(len(times), dtype="int64"), ["pad1"], {"pad1": area}, dt)
    assert not caught


def test_the_largest_finite_edge_is_a_valid_time_bin_without_warnings() -> None:
    dt = sys.float_info.max
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        edges, per_pad = flux(np.array([0.0]), np.array([0]), ["pad1"], {"pad1": 1.0e-4}, dt)
    assert not caught

    counts, rate = per_pad["pad1"]
    assert edges.tolist() == [0.0, dt]
    assert counts.tolist() == [1]
    assert rate.tolist() == [1.0 / (1.0e-4 * dt)]


def test_flight_distance_refuses_custom_source_placement_and_intervening_objects(
    tmp_path: Path,
) -> None:
    for label, g4setup in (
        (
            "custom_at",
            {
                "source": {"name": "fusion/pB11_alpha", "at": [0, 0, 500000]},
                "along_beam": ["source", {"gap": 1000000}, {"slot": "Device"}],
            },
        ),
        (
            "custom_towards",
            {
                "source": {"name": "fusion/pB11_alpha", "towards": [0, 0, 1000000]},
                "along_beam": ["source", {"gap": 1000000}, {"slot": "Device"}],
            },
        ),
        (
            "intervening_object",
            {
                "source": {"name": "fusion/pB11_alpha"},
                "along_beam": [
                    "source",
                    {"gap": 500000},
                    {"object": "foil"},
                    {"gap": 500000},
                    {"slot": "Device"},
                ],
            },
        ),
        (
            "tilted_inline",
            {
                "source": {"name": "fusion/pB11_alpha"},
                "along_beam": [
                    "source",
                    {"gap": 1000000},
                    {"slot": "Device", "rotation_y": 30},
                ],
            },
        ),
        (
            "tilted_override",
            {
                "source": {"name": "fusion/pB11_alpha"},
                "along_beam": ["source", {"gap": 1000000}, {"slot": "Device"}],
                "slots": {"Device": {"rotation_y": 30}},
            },
        ),
    ):
        exp = tmp_path / label
        node = exp / "nodes" / "deposit" / "d1"
        node.mkdir(parents=True)
        (node / "node.json").write_text(
            json.dumps({"inputs": {"components": {"g4setup": g4setup}}})
        )
        with pytest.raises(ValueError, match="flight_distance"):
            flight_distance(exp, {"deposit": "d1"})


def test_flux_refuses_excessive_bin_allocation() -> None:
    with pytest.raises(ValueError, match=r"analysis\.time_bin_ns"):
        flux(
            np.array([50.0e-9, 60.0e-9]),
            np.array([0, 0]),
            ["pad1"],
            {"pad1": 1.0e-4},
            1.0e-21,
        )


def test_the_pictures_of_a_point_count_hits_in_whole_numbers(
    tmp_path, monkeypatch
) -> None:
    """Three alphas, one on pad1 and two on pad2: the time panels are titled
    with the hits of their pad, and the energy histogram, like them, counts
    events on an axis of whole numbers."""
    from types import SimpleNamespace

    from raser.supports import figures
    from raser_app.hbf import analysis

    class Table:
        electrodes = ["pad1", "pad2"]

        def __len__(self) -> int:
            return 3

    toa = np.array([64.4e-9, 66.9e-9, 68.2e-9])
    rows = {
        "event": np.array([0, 1, 2], dtype="int64"),
        "pad": np.array([0, 1, 1], dtype="int64"),
        "ToA": toa,
        "CFD50": toa + 0.1e-9,
        "amplitude": np.array([0.5, 1.8, 0.9]),
    }
    deposits = SimpleNamespace(
        events=[
            SimpleNamespace(event=number, t=[time]) for number, time in enumerate(toa)
        ]
    )
    monkeypatch.setattr(
        analysis, "point_tables", lambda jobs: [(0, "exp", {}, Table())]
    )
    monkeypatch.setattr(analysis, "hit_rows", lambda table: rows)
    monkeypatch.setattr(analysis, "slice_file", lambda *job: tmp_path / "deposit.h5")
    monkeypatch.setattr(analysis, "read_deposits", lambda path: deposits)
    monkeypatch.setattr(analysis, "flight_distance", lambda *job: 1.0)
    monkeypatch.setattr(
        analysis, "pad_areas", lambda *job: {"pad1": 1.0e-4, "pad2": 1.0e-4}
    )
    monkeypatch.setattr(analysis, "job_currents", lambda jobs, tables: ([], []))
    monkeypatch.setattr(
        analysis, "event_collection", lambda currents, no_drift: ([], [])
    )
    monkeypatch.setattr(analysis, "efficiency_spread", lambda values: {"events": 3})
    monkeypatch.setattr(analysis, "energy_resolution", lambda values: {"events": 3})
    monkeypatch.setattr(analysis, "event_energies", lambda paths: [])
    monkeypatch.setattr(analysis, "energy_spread", lambda energies: {"events": 3})
    drawn: dict[str, Figure] = {}
    monkeypatch.setattr(
        figures, "save", lambda figure, folder, name: drawn.setdefault(name, figure)
    )

    assert write_hbf_point([("exp", {})], tmp_path / "out", 1.0e-9) is None

    assert [axis.get_title() for axis in drawn["hit_time"].axes] == [
        "pad1 (1 hit)",
        "pad2 (2 hits)",
    ]
    for name in ("hit_time", "energy_tof"):
        for axis in drawn[name].axes:
            drawn[name].canvas.draw()
            ticks = axis.get_yticks()
            assert np.array_equal(ticks, np.round(ticks)), (name, ticks)
    # the three energies are apart, so no bin of the histogram holds two
    (histogram,) = drawn["energy_tof"].axes[0].patches
    assert isinstance(histogram, Polygon)
    assert histogram.get_xy()[:, 1].max() == 1
    for figure in drawn.values():
        figures.plt.close(figure)
