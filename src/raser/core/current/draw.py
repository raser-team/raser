"""Plots of induced currents and collected charges."""

import logging
from numbers import Integral

from matplotlib.collections import PolyCollection
import numpy as np

from raser.core.model.constants import ELEMENTARY_CHARGE_C
from raser.supports import figures


logger = logging.getLogger(__name__)

ELECTRON_CHARGE = ELEMENTARY_CHARGE_C  # C


def _positive_count(value, name):
    if isinstance(value, bool) or not isinstance(value, Integral) or value <= 0:
        raise ValueError(f"{name} must be a positive integer")
    return int(value)


def _checked_indices(electrode_indices, size, limit):
    try:
        if len(electrode_indices) != size:
            raise ValueError("electrode_indices length must match the number of input rows")
        indices = list(electrode_indices)
    except TypeError as exc:
        raise ValueError("electrode_indices must be a sequence of integers") from exc
    for row, index in enumerate(indices):
        if isinstance(index, bool) or not isinstance(index, Integral):
            raise ValueError(f"electrode_indices[{row}] must be an integer")
        index = int(index)
        if index < 0 or (limit is not None and index >= limit):
            raise ValueError(f"electrode_indices[{row}] is out of range: {index}")
        indices[row] = index
    if len(set(indices)) != size:
        raise ValueError("electrode_indices contains duplicate indices")
    return indices


def draw_currents(path, event, t0, dt, current, hole_current, electron_current,
                  gain_hole_current=None, gain_electron_current=None,
                  electrode_indices=None, n_electrodes=None, window=None):
    """Draw the currents of every electrode that has any, as `current_<event>`
    (`current_<event>_electrode_<number>` with several electrodes, counted
    from 1).

    The currents are arrays (rows, bins) in A on the time axis that
    starts at `t0` with bins of `dt` [s]; the two of the gain are drawn
    where given. An electrode without current, as most strips of a row are
    for one particle, is not drawn. Sparse rows use zero-based
    `electrode_indices` and require the device's total `n_electrodes`.
    Every electrode has the same time axis: `window`, the (start, stop) [s]
    the figures of a node share, or without it the time from zero to the end
    of the currents. Return the png of every electrode drawn, each saved with
    its pdf.
    """
    parts = [current, hole_current, electron_current, gain_hole_current, gain_electron_current]
    t0 = t0 / figures.UNIT["ns"]
    dt = dt / figures.UNIT["ns"]
    if electrode_indices is None:
        total_electrodes = len(current)
        if n_electrodes is not None and _positive_count(n_electrodes, "n_electrodes") != total_electrodes:
            raise ValueError("n_electrodes must match the waveform row count for dense input")
        indices = range(total_electrodes)
    else:
        total_electrodes = _positive_count(n_electrodes, "n_electrodes")
        parts = [np.asarray(part) for part in parts[:3]] + [
            np.asarray(part) if part is not None else None for part in parts[3:]
        ]
        current, hole_current, electron_current, gain_hole_current, gain_electron_current = parts
        shape = current.shape
        if len(shape) != 2 or not shape[1] or any(part.shape != shape for part in parts if part is not None):
            raise ValueError("waveform arrays must have matching (rows, bins) shapes and at least one bin")
        indices = _checked_indices(electrode_indices, shape[0], total_electrodes)
    if window is None:
        window = (min(t0, 0.0), t0 + len(current[0]) * dt) if len(current) else (0.0, 0.0)
    else:
        window = tuple(float(edge) / figures.UNIT["ns"] for edge in window)
        if len(window) != 2 or not window[0] < window[1]:
            raise ValueError("window must be (start, stop) with start before stop")
    pngs = []
    for row, electrode in enumerate(indices):
        if not any(part[row].any() for part in parts if part is not None):
            continue
        figure, axis = figures.new()
        bins = len(current[row])
        edges = t0 + np.arange(bins + 1) * dt
        scaled = [
            None
            if part is None
            else np.asarray(part[row], dtype=float) / figures.UNIT["uA"]
            for part in parts
        ]
        # no current outside the record: the curves rise from zero where it
        # opens and fall back to zero where it ends, so the whole pulse shows
        before, after = window[0] < edges[0], window[1] > edges[-1]
        if before or after:
            edges = np.concatenate(([window[0]] if before else [], edges, [window[1]] if after else []))
            scaled = [
                None
                if values is None
                else np.concatenate(([0.0] if before else [], values, [0.0] if after else []))
                for values in scaled
            ]
        # the parts wide underneath, the total narrow on top: the total runs
        # unbroken over the whole axis, and where a part is the whole current,
        # as the holes after the electrons are collected, both stay in sight
        lines = {}
        for values, color, width, name in zip(
            scaled,
            (
                figures.TOTAL,
                figures.HOLE,
                figures.ELECTRON,
                figures.GAIN_HOLE,
                figures.GAIN_ELECTRON,
            ),
            (1.5, 3, 3, 3, 3),
            ("total", "holes", "electrons", "gain holes", "gain electrons"),
        ):
            if values is not None:
                lines[name] = axis.stairs(
                    values, edges, color=color, linewidth=width, baseline=None,
                    zorder=3 if name == "total" else 2,
                )
        # the axis holds every curve, the ones of the parts included: on a
        # neighbouring electrode they can be larger than the total
        drawn = np.array([values for values in scaled if values is not None])
        low, high = float(drawn.min()), float(drawn.max())
        margin = 0.05 * (high - low)
        if margin > 0:
            axis.set_ylim(low - margin, high + margin)
        axis.set_xlim(*window)
        order = ("electrons", "holes", "gain electrons", "gain holes", "total")
        axis.legend(
            [lines[name] for name in order if name in lines],
            [name for name in order if name in lines],
        )
        axis.set_xlabel(figures.label("Time", "ns"))
        axis.set_ylabel(figures.label("Current", "uA"))
        if total_electrodes == 1:
            pngs.append(figures.save(figure, path, "current", event))
        else:
            pngs.append(figures.save(figure, path, "current", event, "electrode", electrode + 1))
    return pngs


def electrode_edges(length, number, pitch):
    """Edges [um] of `number` electrodes of `pitch`, centred in `length`."""
    first = (length - number * pitch) / 2
    return [first + k * pitch for k in range(number + 1)]


def electrode_centers(length, number, pitch):
    """Centres [um] of `number` electrodes of `pitch`, centred in `length`."""
    first = (length - number * pitch) / 2
    return [first + (k + 0.5) * pitch for k in range(number)]


def _nonzero_charge_items(charge, electrode_indices=None, limit=None):
    values = np.asarray(charge)
    if values.ndim != 1:
        raise ValueError("charge must be one-dimensional")
    indices = range(len(values)) if electrode_indices is None else _checked_indices(electrode_indices, len(values), limit)
    return ((indices[row], values[row]) for row in np.flatnonzero(values))


def pixel_cells(charge, x_ele_num, y_ele_num, electrode_indices=None):
    """Pixel (ix, jy, charge) triplets, with only nonzero cells for sparse input."""
    if electrode_indices is not None:
        x_ele_num = _positive_count(x_ele_num, "x_ele_num")
        y_ele_num = _positive_count(y_ele_num, "y_ele_num")
        return [
            (idx // y_ele_num, idx % y_ele_num, value)
            for idx, value in _nonzero_charge_items(
                charge, electrode_indices, x_ele_num * y_ele_num
            )
        ]
    values = np.asarray(charge)
    if values.ndim != 1:
        raise ValueError("charge must be one-dimensional")
    size = x_ele_num * y_ele_num
    if len(charge) < size:
        raise IndexError("charge has fewer entries than pixel cells")
    return [(i // y_ele_num, i % y_ele_num, charge[i]) for i in range(size)]


def charge_collection_strip(path, event, charge, l_x, x_ele_num, p_x, electrode_indices=None):
    """Draw the net charge [C] of every strip, in fC, against the x [um] of its centre."""
    limit = None if electrode_indices is None else _positive_count(x_ele_num, "x_ele_num")
    items = dict(_nonzero_charge_items(charge, electrode_indices, limit))
    logger.info(
        "Collected charge of the strips that have any (number from 1: e): %s",
        {idx + 1: value / ELECTRON_CHARGE for idx, value in items.items()},
    )
    first = (l_x - x_ele_num * p_x) / 2
    if electrode_indices is None:
        femtocoulombs = np.asarray(charge, dtype=float) / figures.UNIT["fC"]
        x = np.asarray(electrode_centers(l_x, x_ele_num, p_x))
    else:
        femtocoulombs = (
            np.fromiter(items.values(), dtype=float, count=len(items))
            / figures.UNIT["fC"]
        )
        x = first + (np.fromiter(items, dtype=float, count=len(items)) + 0.5) * p_x
    figure, axis = figures.new()
    axis.plot(x, femtocoulombs, "o", color=figures.TOTAL)
    if electrode_indices is not None:
        # the sparse strips are shown on the whole row of strips
        axis.set_xlim(first, first + x_ele_num * p_x)
        if not len(femtocoulombs):
            axis.set_ylim(-0.5, 0.5)
    axis.set_xlabel(figures.label("x", "um"))
    axis.set_ylabel(figures.label("Charge", "fC"))
    figures.save(figure, path, "charge_per_electrode", event)


def pixel_map(charge, l_x, l_y, x_ele_num, y_ele_num, p_x, p_y, electrode_indices=None):
    """The pixels that have charge: an array (pixels, 5) of the x low, x high,
    y low, y high [um] of each and its charge [fC]. A sparse map of a large
    array holds the pixels given, not the whole grid."""
    cells = [
        (ix, jy, value)
        for ix, jy, value in pixel_cells(
            charge, x_ele_num, y_ele_num, electrode_indices
        )
        if value
    ]
    x_first = (l_x - x_ele_num * p_x) / 2
    y_first = (l_y - y_ele_num * p_y) / 2
    return np.array(
        [
            (
                x_first + ix * p_x,
                x_first + (ix + 1) * p_x,
                y_first + jy * p_y,
                y_first + (jy + 1) * p_y,
                float(value) / figures.UNIT["fC"],
            )
            for ix, jy, value in cells
        ],
        dtype=float,
    ).reshape(-1, 5)


def charge_collection_pixel(
    path,
    event,
    charge,
    l_x,
    l_y,
    x_ele_num,
    y_ele_num,
    p_x,
    p_y,
    electrode_indices=None,
):
    """Draw the net charge [C] of every pixel, in fC, as a map over x, y [um];
    a pixel without charge stays blank."""
    cells = pixel_map(
        charge, l_x, l_y, x_ele_num, y_ele_num, p_x, p_y, electrode_indices
    )
    logger.info(
        "Collected charge of the pixels that have any (number from 1: e): %s",
        {
            ix * y_ele_num + jy + 1: value / ELECTRON_CHARGE
            for ix, jy, value in pixel_cells(charge, x_ele_num, y_ele_num, electrode_indices)
            if value
        },
    )
    figure, axis = figures.new()
    x_low, x_high, y_low, y_high, femtocoulombs = cells.T
    boxes = np.stack(
        [
            np.column_stack([x_low, y_low]),
            np.column_stack([x_high, y_low]),
            np.column_stack([x_high, y_high]),
            np.column_stack([x_low, y_high]),
        ],
        axis=1,
    )
    shown = PolyCollection(
        boxes, array=femtocoulombs, cmap="viridis", edgecolors="face"
    )
    axis.add_collection(shown)
    x_edges = electrode_edges(l_x, x_ele_num, p_x)
    y_edges = electrode_edges(l_y, y_ele_num, p_y)
    axis.set_xlim(x_edges[0], x_edges[-1])
    axis.set_ylim(y_edges[0], y_edges[-1])
    figure.colorbar(shown, ax=axis).set_label(figures.label("Charge", "fC"))
    axis.set_xlabel(figures.label("x", "um"))
    axis.set_ylabel(figures.label("y", "um"))
    figures.save(figure, path, "charge_per_electrode", event)
