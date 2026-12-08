"""The hits, the time of flight and the flux of one point of hbf."""

from __future__ import annotations

import json

import numpy as np
import pytest

from raser.core.reconstruction.event_table import EventTable
from raser_app.hbf.analysis import analyse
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
    [True, False, 0, 0.0, -1.0, -1.0e-9, float("nan"), float("inf"), float("-inf"), "1.0", None],
)
def test_invalid_time_bin_is_refused_before_writing_any_files(tmp_path, bad) -> None:
    with pytest.raises(ValueError, match=r"analysis\.time_bin_ns"):
        flux(np.array([70.1e-9]), np.array([0]), ["pad1"], {"pad1": 1.0e-4}, bad)

    out = tmp_path / "point-out"
    with pytest.raises(ValueError, match=r"analysis\.time_bin_ns"):
        write_hbf_point([], out, bad)
    assert not out.exists()
    assert not (out / "result.json").exists()
    assert not (out / "hits.h5").exists()

    if not (isinstance(bad, float) and not np.isfinite(bad)):
        root = tmp_path / "exp"
        root.mkdir(exist_ok=True)
        (root / "config.json").write_text(json.dumps({"analysis": {"time_bin_ns": bad}}))
        with pytest.raises(ValueError, match=r"analysis\.time_bin_ns"):
            analyse(root)
