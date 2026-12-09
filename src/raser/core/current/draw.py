"""Plots of induced currents and collected charges."""

from array import array
import logging
from numbers import Integral

import numpy as np
import ROOT

from raser.core.model.constants import ELEMENTARY_CHARGE_C
from raser.supports import figures

ROOT.gROOT.SetBatch(True)

logger = logging.getLogger(__name__)

ELECTRON_CHARGE = ELEMENTARY_CHARGE_C  # C


def _histogram(name, values, t0, dt):
    histogram = ROOT.TH1F(name, "", len(values), t0, t0 + len(values) * dt)
    for index, value in enumerate(values, start=1):
        histogram.SetBinContent(index, float(value))
    return histogram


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
                  electrode_indices=None, n_electrodes=None):
    """Draw the currents of every electrode that has any, as `current_<event>`
    (`current_<event>_electrode_<number>` with several electrodes, counted
    from 1).

    The currents are arrays (rows, bins) in A on the time axis that
    starts at `t0` with bins of `dt` [s]; the two of the gain are drawn
    where given. An electrode without current, as most strips of a row are
    for one particle, is not drawn. Sparse rows use zero-based
    `electrode_indices` and require the device's total `n_electrodes`.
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
    for row, electrode in enumerate(indices):
        if not any(part[row].any() for part in parts if part is not None):
            continue
        canvas = figures.canvas()
        canvas.SetLeftMargin(0.12)
        canvas.SetBottomMargin(0.13)

        def scaled(part):
            return part[row] / figures.UNIT["uA"]

        sum_cu = _histogram("charge"+str(electrode+1), scaled(current), t0, dt)
        positive_cu = _histogram("charge+"+str(electrode+1), scaled(hole_current), t0, dt)
        negative_cu = _histogram("charge-"+str(electrode+1), scaled(electron_current), t0, dt)

        sum_cu.GetXaxis().SetTitle(figures.label("Time", "ns", root=True))
        sum_cu.GetYaxis().SetTitle(figures.label("Current", "uA", root=True))
        # the axis holds every curve, the ones of the parts included: on a
        # neighbouring electrode they can be larger than the total
        values = [scaled(part) for part in parts if part is not None]
        low = min(float(min(part)) for part in values)
        high = max(float(max(part)) for part in values)
        margin = 0.05 * (high - low)
        if margin > 0:
            sum_cu.SetMinimum(low - margin)
            sum_cu.SetMaximum(high + margin)
        time = t0 + (np.arange(len(current[row])) + 0.5) * dt
        start, stop = figures.signal_window(time, np.array(values))
        sum_cu.GetXaxis().SetRangeUser(start, stop)
        # the total first and wide, the parts over it: where a part is the
        # whole current, as the holes after the electrons are collected,
        # both stay in sight
        sum_cu.SetLineColor(figures.root_color(figures.TOTAL))
        sum_cu.SetLineWidth(3)
        sum_cu.Draw("HIST")
        positive_cu.SetLineColor(figures.root_color(figures.HOLE))
        negative_cu.SetLineColor(figures.root_color(figures.ELECTRON))
        positive_cu.SetLineWidth(2)
        negative_cu.SetLineWidth(2)
        positive_cu.Draw("SAME HIST")
        negative_cu.Draw("SAME HIST")

        gain_curves = []
        if electrode_indices is not None or gain_hole_current is not None:
            for part, sign, color, label in (
                (gain_hole_current, "+", figures.GAIN_HOLE, "gain holes"),
                (gain_electron_current, "-", figures.GAIN_ELECTRON, "gain electrons"),
            ):
                if part is not None:
                    curve = _histogram(f"gain_charge{sign}{electrode + 1}", scaled(part), t0, dt)
                    curve.SetLineColor(figures.root_color(color))
                    curve.SetLineWidth(2)
                    curve.Draw("SAME HIST")
                    gain_curves.append((curve, label))

        entries = 3 + len(gain_curves)
        drawn = [negative_cu, positive_cu, sum_cu] + [curve for curve, _ in gain_curves]
        legend = _place_legend(canvas, drawn, 0.22, 0.06 * entries)
        legend.AddEntry(negative_cu, "electrons", "l")
        legend.AddEntry(positive_cu, "holes", "l")
        for curve, label in reversed(gain_curves):
            legend.AddEntry(curve, label, "l")
        legend.AddEntry(sum_cu, "total", "l")
        legend.Draw("same")
        canvas.Update()

        if total_electrodes == 1:
            figures.save_canvas(canvas, path, "current", event)
        else:
            figures.save_canvas(canvas, path, "current", event, "electrode", electrode + 1)
        del canvas


def _curve_points(curve):
    """The (x, y_low, y_high) points of a drawn curve, in user coordinates.

    A histogram gives each bin centre with the span from the previous bin's
    content to its own, so a vertical jump counts; a graph gives its points.
    """
    if isinstance(curve, ROOT.TMultiGraph):
        for graph in curve.GetListOfGraphs():
            yield from _curve_points(graph)
    elif isinstance(curve, ROOT.TH1):
        previous = None
        for i in range(1, curve.GetNbinsX() + 1):
            content = curve.GetBinContent(i)
            yield (curve.GetBinCenter(i), min(content, content if previous is None else previous),
                   max(content, content if previous is None else previous))
            previous = content
    else:
        for x, y in zip(curve.GetX(), curve.GetY()):
            yield (x, y, y)


def _place_legend(pad, curves, width, height):
    """A legend of `width` x `height` (NDC) inside the plot frame of `pad`,
    at the corner or edge middle where the fewest points of `curves` lie."""
    pad.Update()
    frame_left = pad.GetLeftMargin() + 0.02
    frame_right = 1 - pad.GetRightMargin() - 0.02
    frame_bottom = pad.GetBottomMargin() + 0.02
    frame_top = 1 - pad.GetTopMargin() - 0.02
    middle_x = (frame_left + frame_right - width) / 2
    candidates = [
        (frame_right - width, frame_top - height),
        (frame_left, frame_top - height),
        (frame_right - width, frame_bottom),
        (frame_left, frame_bottom),
        (middle_x, frame_top - height),
        (middle_x, frame_bottom),
    ]
    x_min, x_max = pad.GetUxmin(), pad.GetUxmax()
    y_min, y_max = pad.GetUymin(), pad.GetUymax()
    points = [point for curve in curves for point in _curve_points(curve)]

    def user_x(ndc):
        return x_min + (ndc - pad.GetLeftMargin()) / (1 - pad.GetLeftMargin() - pad.GetRightMargin()) * (x_max - x_min)

    def user_y(ndc):
        return y_min + (ndc - pad.GetBottomMargin()) / (1 - pad.GetBottomMargin() - pad.GetTopMargin()) * (y_max - y_min)

    def inside(x1, y1):
        low_x, high_x = user_x(x1), user_x(x1 + width)
        low_y, high_y = user_y(y1), user_y(y1 + height)
        return sum(
            low_x <= x <= high_x and y_low <= high_y and y_high >= low_y
            for x, y_low, y_high in points
        )

    x1, y1 = min(candidates, key=lambda corner: inside(*corner))
    legend = ROOT.TLegend(x1, y1, x1 + width, y1 + height)
    legend.SetFillColor(0)
    legend.SetBorderSize(0)
    return legend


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


def _pixel_charge_items(charge, x_ele_num, y_ele_num, electrode_indices):
    if electrode_indices is not None:
        x_ele_num = _positive_count(x_ele_num, "x_ele_num")
        y_ele_num = _positive_count(y_ele_num, "y_ele_num")
    size = x_ele_num * y_ele_num
    if electrode_indices is None:
        if len(charge) < size:
            raise IndexError("charge has fewer entries than pixel cells")
        charge = charge[:size]
    return (
        (idx // y_ele_num, idx % y_ele_num, value)
        for idx, value in _nonzero_charge_items(charge, electrode_indices, size)
    )


def pixel_cells(charge, x_ele_num, y_ele_num, electrode_indices=None):
    """Pixel (ix, jy, charge) triplets, with only nonzero cells for sparse input."""
    if electrode_indices is not None:
        return list(_pixel_charge_items(charge, x_ele_num, y_ele_num, electrode_indices))
    return [(i // y_ele_num, i % y_ele_num, charge[i]) for i in range(x_ele_num * y_ele_num)]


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
        femtocoulombs = array('d', (value / figures.UNIT["fC"] for value in charge))
        x = array('d', electrode_centers(l_x, x_ele_num, p_x))
    else:
        femtocoulombs = array('d', (value / figures.UNIT["fC"] for value in items.values()))
        x = array('d', (first + (idx + 0.5) * p_x for idx in items))
    canvas = figures.canvas()
    canvas.SetLeftMargin(0.12)
    canvas.SetBottomMargin(0.13)
    if femtocoulombs or electrode_indices is None:
        graph = ROOT.TGraph(len(femtocoulombs), x, femtocoulombs)
        graph.SetMarkerStyle(20)
        graph.SetMarkerColor(figures.root_color(figures.TOTAL))
        graph.Draw("AP")
    else:
        graph = canvas.DrawFrame(first, -0.5, first + x_ele_num * p_x, 0.5)
    if electrode_indices is not None:
        graph.GetXaxis().SetLimits(first, first + x_ele_num * p_x)
    graph.GetXaxis().SetTitle(figures.label("x", "um", root=True))
    graph.GetYaxis().SetTitle(figures.label("Charge", "fC", root=True))
    figures.save_canvas(canvas, path, "charge_per_electrode", event)


def pixel_histogram(charge, l_x, l_y, x_ele_num, y_ele_num, p_x, p_y, electrode_indices=None):
    """The charge [C] of every pixel in fC, on the pixels' x, y [um] edges."""
    cells = _pixel_charge_items(charge, x_ele_num, y_ele_num, electrode_indices)
    histogram = ROOT.TH2D(
        "cce", "",
        x_ele_num, array('d', electrode_edges(l_x, x_ele_num, p_x)),
        y_ele_num, array('d', electrode_edges(l_y, y_ele_num, p_y)),
    )
    for ix, jy, value in cells:
        histogram.SetBinContent(ix + 1, jy + 1, float(value) / figures.UNIT["fC"])
    # Keep the ROOT entry count of the fully populated grid.
    histogram.SetEntries(x_ele_num * y_ele_num)
    return histogram


def charge_collection_pixel(path, event, charge, l_x, l_y, x_ele_num, y_ele_num, p_x, p_y, electrode_indices=None):
    """Draw the net charge [C] of every pixel, in fC, as a map over x, y [um]."""
    histogram = pixel_histogram(charge, l_x, l_y, x_ele_num, y_ele_num, p_x, p_y, electrode_indices)
    logger.info(
        "Collected charge of the pixels that have any (number from 1: e): %s",
        {idx + 1: value / ELECTRON_CHARGE for idx, value in _nonzero_charge_items(charge, electrode_indices)},
    )
    canvas = figures.canvas()
    canvas.SetLeftMargin(0.12)
    canvas.SetRightMargin(0.15)
    canvas.SetBottomMargin(0.13)
    histogram.Draw("COLZ")
    histogram.GetXaxis().SetTitle(figures.label("x", "um", root=True))
    histogram.GetYaxis().SetTitle(figures.label("y", "um", root=True))
    histogram.GetZaxis().SetTitle(figures.label("Charge", "fC", root=True))
    figures.save_canvas(canvas, path, "charge_per_electrode", event)
