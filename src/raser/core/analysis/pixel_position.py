"""The pixel position of a point: the residual of its clusters in x and y,
and what the pixels the particles went into gave, written into result.json
and drawn.

A pixel is (i_x, i_y), its electrode index k = i_x * n_y + i_y, as
core/reconstruction/pixel_clusters.py numbers them; the array starts at
`pixel_origin(device)`. See docs/cn/core/analysis.md.

Only a device read out on an array of more than one pixel, each pixel its own
electrode, has a cluster on the 2D array: a strip or a pad device, a single
pixel, and a pixel device read out on the pads of a resistive layer are left
alone.

The cluster of an event is the one the reconstruction joined on the array,
the columns `clusters`, `cluster_x`, `cluster_y` and `cluster_seed` of its
table. A table of an experiment that declares no hits has no such columns:
they are made here from its `above` and `amplitude`, by the functions the
reconstruction makes them with, and the table on disk is left as it is.

The events that are measured are those the table has `selected`, the ones
the timing of the same point is of, that have exactly one cluster.

The truth is read as the strip position reads it, from the deposit file of
the same job by event number: the energy-weighted x and y of the steps in
the position.
"""

from __future__ import annotations

import numpy as np

from raser.core.deposit.deposits import read_deposits
from raser.core.reconstruction.pixel_clusters import fired_from_table
from raser.core.reconstruction.pixel_clusters import pixel_cluster_columns
from raser.core.reconstruction.pixel_clusters import pixel_origin

from . import plots
from .resolution import NoSpread
from .resolution import TooFewValues
from .resolution import core_width
from .strip_position import incident_place
from .waveform_distributions import _pixel_cluster_mask


def write_pixel_position(result, entries, device, pictures, position=None):
    """Add "spatial_resolution" to `result` and draw the pixel figures in
    `pictures`, for `device`.

    result   : the result of one position
    entries  : sequence of `(source, deposit_path, table)` tuples
    device   : Detector the jobs of the point share, or None

    Of the recorded `events`, `selected` are those the table selected,
    `no_cluster` and `several_clusters` those with no cluster and with more
    than one, and `one_cluster` the measured ones: selected, with exactly one
    cluster. The residuals, the sharing and the maps of the response and of
    the sharing are of the measured events; the map of the events is of all
    recorded ones.
    pictures : the folder of the plots of this position
    position : the position name in deposit steps, None for a chain of one

    Nothing is added, and no figure is drawn, for a table whose hits are not
    the signal waveforms, or for a device that is None or not an array of
    more than one pixel read out pixel by pixel.
    """
    if not entries:
        return
    if any(table.hits != "signal" for _, _, table in entries):
        return
    if device is None or not device.is_pixel or "resistive_layer" in device.device_dict:
        return
    n_x, n_y = int(device.x_ele_num), int(device.y_ele_num)
    if n_x * n_y < 2:
        return
    events = _events_of(entries, position, device)
    selected = events["selected"]
    measured = selected & (events["clusters"] == 1)
    entry = {
        "events": int(len(selected)),
        "selected": int(np.count_nonzero(selected)),
        "one_cluster": int(np.count_nonzero(measured)),
        "no_cluster": int(np.count_nonzero(events["clusters"] == 0)),
        "several_clusters": int(np.count_nonzero(events["clusters"] > 1)),
    }
    residuals = {}
    for axis in ("x", "y"):
        values = (events[f"cluster_{axis}"] - events[f"truth_{axis}"])[measured]
        residuals[axis] = values[np.isfinite(values)]
        entry[axis] = _width(residuals[axis])
    plots.draw_pixel_residuals(residuals, entry, pictures)

    i_x, i_y = incident_pixels(events["truth_x"], events["truth_y"], device)
    entry["outside_array"] = int(np.count_nonzero(i_x < 0))
    shared = events["shared"]
    entry["sharing"] = _spread(shared[measured])
    edges = _pixel_edges(device)
    recorded, _ = mean_by_pixel(i_x, i_y, np.zeros(len(i_x)), n_x, n_y)
    plots.draw_pixel_map(recorded.astype("float64"), edges, "Events", "pixel_events", pictures)
    _, amplitude = mean_by_pixel(i_x[measured], i_y[measured], events["amplitude"][measured], n_x, n_y)
    plots.draw_pixel_map(amplitude, edges, ("Mean cluster amplitude", "mV"), "pixel_response", pictures)
    _, sharing = mean_by_pixel(i_x[measured], i_y[measured], shared[measured], n_x, n_y)
    plots.draw_pixel_map(sharing, edges, "Mean shared fraction", "pixel_sharing", pictures)
    result["spatial_resolution"] = entry


def _pixel_edges(device):
    """The edges [um] of the pixels along x and along y."""
    first_x, first_y = pixel_origin(device)
    return (
        first_x + device.p_x * np.arange(int(device.x_ele_num) + 1),
        first_y + device.p_y * np.arange(int(device.y_ele_num) + 1),
    )


def _events_of(entries, position, device):
    """Of every event the jobs recorded: selected, clusters, cluster_x,
    cluster_y and truth_x, truth_y [um]; amplitude [V], the sum over the
    pixels of its cluster, and shared, what `shared_fraction` gives, both NaN
    unless the event has one cluster."""
    n_x, n_y = int(device.x_ele_num), int(device.y_ele_num)
    names = ("selected", "clusters", "cluster_x", "cluster_y", "truth_x", "truth_y", "amplitude", "shared")
    parts: dict[str, list[np.ndarray]] = {name: [] for name in names}
    for source, deposit_path, table in entries:
        if len(table.electrodes) != n_x * n_y:
            raise ValueError(
                f"{source}: the table has {len(table.electrodes)} electrodes, "
                f"a {n_x} x {n_y} array has {n_x * n_y}"
            )
        columns = table.columns
        if "clusters" not in columns:
            fired, weight, seed_threshold = fired_from_table(table, n_x, n_y)
            columns = {
                **columns,
                **pixel_cluster_columns(
                    fired, weight, seed_threshold, device.p_x, device.p_y, *pixel_origin(device)
                ),
            }
        deposits = read_deposits(str(deposit_path))
        numbers = np.asarray(columns["event"])
        for axis in ("x", "y"):
            incident = incident_place(deposits, position, axis)
            parts[f"truth_{axis}"].append(
                np.array([incident.get(int(number), np.nan) for number in numbers], dtype="float64")
            )
            parts[f"cluster_{axis}"].append(np.asarray(columns[f"cluster_{axis}"], dtype="float64"))
        clusters = np.asarray(columns["clusters"])
        parts["clusters"].append(clusters)
        parts["selected"].append(np.asarray(columns["selected"], dtype=bool))
        amplitude = np.full(len(numbers), np.nan)
        shared = np.full(len(numbers), np.nan)
        one = np.flatnonzero(clusters == 1)
        if one.size:
            amplitudes = columns["amplitude"][one]
            seed = np.asarray(columns["cluster_seed"])[one]
            members = _pixel_cluster_mask(columns["above"][one], amplitudes, seed, n_x, n_y)
            amplitude[one] = np.where(members, amplitudes, 0.0).sum(axis=1)
            shared[one] = shared_fraction(amplitudes, members, seed)
        parts["amplitude"].append(amplitude)
        parts["shared"].append(shared)
    return {name: np.concatenate(values) for name, values in parts.items()}


def _width(values):
    """What `core_width` gives [um] of the residuals along one axis, or the
    number of events and why they have no core width; of residuals that all
    lie at one value, also their `mean`, with `sigma` 0."""
    try:
        return core_width(values)
    except TooFewValues as too_few:
        return {"events": len(values), "error": str(too_few)}
    except NoSpread as no_spread:
        return {"events": len(values), "mean": float(np.mean(values)), "sigma": 0.0, "error": str(no_spread)}


def _spread(values):
    """events, mean and std (ddof=1) of the finite values; `events` and
    `error` for fewer than 2."""
    values = values[np.isfinite(values)]
    if len(values) < 2:
        return {"events": len(values), "error": f"{len(values)} events with one cluster, a mean and a spread need at least 2"}
    return {"events": len(values), "mean": float(np.mean(values)), "std": float(np.std(values, ddof=1))}


def incident_pixels(x, y, device) -> tuple[np.ndarray, np.ndarray]:
    """The pixel (i_x, i_y) each point lies in, -1 for both where the point
    is not finite or lies outside the array.

    x, y : (events,) [um], in the device
    """
    x = np.asarray(x, dtype="float64")
    y = np.asarray(y, dtype="float64")
    if x.ndim != 1 or x.shape != y.shape:
        raise ValueError(f"x has shape {x.shape}, y {y.shape}, expected (events,) for both")
    first_x, first_y = pixel_origin(device)
    n_x, n_y = int(device.x_ele_num), int(device.y_ele_num)
    finite = np.isfinite(x) & np.isfinite(y)
    i_x = np.full(x.shape, -1, dtype="int64")
    i_y = np.full(x.shape, -1, dtype="int64")
    i_x[finite] = np.floor((x[finite] - first_x) / device.p_x).astype("int64")
    i_y[finite] = np.floor((y[finite] - first_y) / device.p_y).astype("int64")
    outside = (i_x < 0) | (i_x >= n_x) | (i_y < 0) | (i_y >= n_y)
    i_x[outside] = -1
    i_y[outside] = -1
    return i_x, i_y


def mean_by_pixel(i_x, i_y, values, n_x: int, n_y: int) -> tuple[np.ndarray, np.ndarray]:
    """(events, mean), each (n_x, n_y): the events that went into each pixel
    with a finite value, and the mean of their values, NaN where none did.

    i_x, i_y : (events,), as `incident_pixels` gives them; -1 is left out
    values   : (events,)
    """
    i_x = np.asarray(i_x, dtype="int64")
    i_y = np.asarray(i_y, dtype="int64")
    values = np.asarray(values, dtype="float64")
    if not i_x.shape == i_y.shape == values.shape or values.ndim != 1:
        raise ValueError(
            f"i_x has shape {i_x.shape}, i_y {i_y.shape}, values {values.shape}, expected (events,) for all"
        )
    kept = (i_x >= 0) & (i_y >= 0) & np.isfinite(values)
    events = np.zeros((n_x, n_y), dtype="int64")
    total = np.zeros((n_x, n_y), dtype="float64")
    np.add.at(events, (i_x[kept], i_y[kept]), 1)
    np.add.at(total, (i_x[kept], i_y[kept]), values[kept])
    mean = np.full((n_x, n_y), np.nan)
    np.divide(total, events, out=mean, where=events > 0)
    return events, mean


def shared_fraction(amplitudes, in_cluster, seed) -> np.ndarray:
    """The part of the amplitude of a cluster that is not on its seed pixel,
    1 - A_seed / sum of A over the cluster; 0 for a cluster of one pixel.

    amplitudes : (events, pixels) [V]
    in_cluster : (events, pixels), bool
    seed       : (events,), the electrode index of the seed of each cluster
    """
    amplitudes = np.asarray(amplitudes, dtype="float64")
    in_cluster = np.asarray(in_cluster, dtype=bool)
    seed = np.asarray(seed, dtype="int64")
    if amplitudes.ndim != 2 or amplitudes.shape != in_cluster.shape or seed.shape != amplitudes.shape[:1]:
        raise ValueError(
            f"amplitudes have shape {amplitudes.shape}, in_cluster {in_cluster.shape}, seed {seed.shape}, "
            "expected (events, pixels) twice and (events,)"
        )
    rows = np.arange(len(seed))
    if not np.all(in_cluster[rows, seed]):
        raise ValueError("a seed pixel is not in its cluster")
    total = np.where(in_cluster, amplitudes, 0.0).sum(axis=1)
    if not np.all(total > 0):
        raise ValueError("a cluster has no positive amplitude")
    return 1.0 - amplitudes[rows, seed] / total
