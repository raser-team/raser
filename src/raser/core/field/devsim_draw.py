#!/usr/bin/env python3
# -*- encoding: utf-8 -*-

"""
Description:  This module is for drawing IV, CV and field plots.
@Date       : 2023
@Author     : Tao Yang, Xingchen Li, Zaiyi Li
@version    : 2.0
"""

import csv
import os

import matplotlib.tri
import numpy as np
from raser.supports import figures


OUTLIER_DECADES = 6  # a point this far below the median of its curve is not drawn
# the column of the capacitance for each power of cm it is per
CAPACITANCE_COLUMN = {0: "capacitance_pF", 1: "capacitance_pF_per_cm", 2: "capacitance_pF_per_cm2"}


def _write_curve(file, header, voltages, values):
    """Write one row per point, in the order given, as `header`; a float is
    written in the shortest form that reads back as the same double."""
    with open(file, "w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow(header)
        writer.writerows((repr(float(voltage)), repr(float(value))) for voltage, value in zip(voltages, values, strict=True))


def draw_iv(V, I, path):  # noqa: E741
    """Write the IV points as `iv.csv` and draw `iv` into `<path>/plots`.

    V [V] and I [A] are lists of the same length; the figure shows |V| and |I|.
    """
    _write_curve(os.path.join(path, "iv.csv"), ("voltage_V", "current_A"), V, I)
    draw_curve(os.path.join(path, "iv.csv"), path)


def draw_curve(file, path):
    """Render a saved IV or CV table without changing it."""
    with open(file, newline="", encoding="utf-8") as stream:
        rows = csv.reader(stream)
        voltage, quantity = next(rows)
        if voltage != "voltage_V":
            raise ValueError(f"{file}: expected voltage_V, got {voltage}")
        values = np.asarray(list(rows), dtype=float)
        if values.ndim != 2 or values.shape[1] != 2:
            raise ValueError(f"{file}: expected pairs of voltage and {quantity}")
        voltages, samples = values.T
    if quantity == "current_A":
        _plot_iv(voltages, samples, path)
    else:
        powers = {column: power for power, column in CAPACITANCE_COLUMN.items()}
        _plot_cv(voltages, samples, path, powers[quantity])


def _plot_iv(voltage, amperes, path):
    figure, axis = figures.new()
    # a point far below the rest of its curve, as the one at 0 V beside
    # currents of pA, hides the curve on the log axis: it is left out of the
    # figure (the file keeps it). A curve that is small as a whole is drawn
    # as it is
    bias, current = np.abs(voltage), np.abs(amperes)
    kept = current > np.median(current) / 10**OUTLIER_DECADES
    axis.plot(bias[kept], current[kept], color=figures.TOTAL, marker="o", markersize=3)
    axis.set_yscale("log")
    axis.set_xlabel(figures.label("Reverse bias", "V"))
    axis.set_ylabel(figures.label("Leakage current", "A"))
    figures.save(figure, os.path.join(path, "plots"), "iv")


def draw_cv(V, C, path, *, per_cm_power=0):
    """Write the CV points as `cv.csv` and draw `cv` into `<path>/plots`.

    V [V] and C [pF/cm^per_cm_power] are lists of the same length; the figure
    shows C and 1/C^2 against |V|.
    """
    _write_curve(os.path.join(path, "cv.csv"), ("voltage_V", CAPACITANCE_COLUMN[per_cm_power]), V, C)
    draw_curve(os.path.join(path, "cv.csv"), path)


def _plot_cv(V, C, path, per_cm_power):
    bias = np.abs(V)
    capacitance = np.asarray(C, dtype=float)
    figure, (left, right) = figures.new(1, 2)
    unit = {0: "pF", 1: "pF/cm", 2: "pF/cm$^2$"}[per_cm_power]
    inverse_square_unit = "pF$^{-2}$"
    if per_cm_power:
        inverse_square_unit = f"cm$^{{{2 * per_cm_power}}}$ {inverse_square_unit}"
    left.plot(bias, capacitance, color=figures.TOTAL, marker="o", markersize=3)
    left.set_xlabel(figures.label("Reverse bias", "V"))
    left.set_ylabel(f"Capacitance [{unit}]")
    right.plot(bias, 1 / capacitance**2, color=figures.TOTAL, marker="o", markersize=3)
    right.set_xlabel(figures.label("Reverse bias", "V"))
    right.set_ylabel(f"$1/C^2$ [{inverse_square_unit}]")
    figures.save(figure, os.path.join(path, "plots"), "cv")

def doping_boundaries(depth, doping):
    """Depths [um] of the boundaries inside the device, ascending.

    depth is the ascending depth [um]; doping is the net doping at the same
    points, in any unit. A boundary lies midway between two neighbouring points
    whose |doping| differs by more than a factor of ten (one of them may be 0).
    Boundaries closer than 0.5 um to each other are merged into their mean.
    """
    magnitude = np.abs(np.asarray(doping, dtype=float))
    depth = np.asarray(depth, dtype=float)
    low = np.minimum(magnitude[:-1], magnitude[1:])
    high = np.maximum(magnitude[:-1], magnitude[1:])
    middles = 0.5 * (depth[:-1] + depth[1:])[(high > 10 * low) & (high > 0)]
    merged = []
    group: list[float] = []
    for position in middles:
        if group and position - group[-1] >= 0.5:
            merged.append(float(np.mean(group)))
            group = []
        group.append(float(position))
    if group:
        merged.append(float(np.mean(group)))
    return merged


def draw_profile(x, curves, ylabel, path, name, *suffixes, log=False, boundaries=(), undepleted=()):
    """Draw curves against the depth into `<path>/plots` as `<name>_<suffixes>`.

    x is the depth [um]; curves is a list of (y, color, legend text or None),
    y in the unit of ylabel; log makes the vertical axis logarithmic;
    boundaries are the depths [um] of the boundaries inside the device, each
    drawn as a thin dashed vertical line; undepleted are (start, end) depth
    intervals [um], each filled light gray and labelled "Undepleted".
    """
    figure, axis = figures.new()
    for depth in boundaries:
        axis.axvline(depth, color="0.5", linestyle="--", linewidth=0.8)
    for number, (start, end) in enumerate(undepleted):
        axis.axvspan(start, end, color="0.9", label="Undepleted" if number == 0 else None)
    for y, color, text in curves:
        axis.plot(x, y, color=color, label=text)
    if log:
        axis.set_yscale("log")
    axis.set_xlabel(figures.label("Depth", "um"))
    axis.set_ylabel(ylabel)
    if undepleted or any(text is not None for _, _, text in curves):
        axis.legend()
    figures.save(figure, os.path.join(path, "plots"), name, *suffixes)


PROFILE_POINTS = 400  # points of a profile line
SLICE_POINTS = 200  # points of a 3D slice along each of its two directions
SLICE_EQUAL_ASPECT_LIMIT = 4.0  # slices with aspect <= this use equal axis scales
PAIRS_PER_CHUNK = 2_000_000  # point-element pairs judged at once
INSIDE_TOLERANCE = 1e-9  # barycentric coordinates down to this below 0 are inside


def _um(x_cm):
    """Positions [cm] of the field solver in um."""
    return np.asarray(x_cm) * 1e-2 / figures.UNIT["um"]


def _simplices(points, elements):
    """Origin vertex, edge matrix (rows: the other vertices minus the origin)
    and its determinant of each simplex; points (N, d), elements (M, d + 1)."""
    points = np.asarray(points, dtype=float)
    elements = np.asarray(elements, dtype=int)
    if points.ndim != 2 or elements.ndim != 2 or elements.shape[1] != points.shape[1] + 1:
        raise ValueError(
            f"points {points.shape} and elements {elements.shape} do not make simplices: "
            "elements must be (M, d + 1) for points (N, d)")
    vertices = points[elements]  # (M, d + 1, d)
    origin = vertices[:, 0, :]
    edges = vertices[:, 1:, :] - origin[:, None, :]
    return origin, edges, np.linalg.det(edges)


def field_strength_at_nodes(points, elements, potential):
    """|grad potential| at the nodes of a mesh of triangles (d = 2) or tetrahedra (d = 3).

    points (N, d) [cm], elements (M, d + 1) node indices, potential (N,) [V].
    On each element the potential is linear between its nodes, which gives a
    constant gradient; a node takes the mean of the moduli of its elements,
    weighted by their area (volume). Returns (N,) [V/cm]; a node of no
    element, or of degenerate elements only, is nan.
    """
    potential = np.asarray(potential, dtype=float)
    elements = np.asarray(elements, dtype=int)
    origin, edges, determinant = _simplices(points, elements)
    if potential.shape != (len(np.asarray(points)),):
        raise ValueError(f"potential {potential.shape} does not match {len(np.asarray(points))} points")
    proper = determinant != 0
    dimension = edges.shape[1]
    factorial = float(np.prod(np.arange(1, dimension + 1)))
    measure = np.abs(determinant[proper]) / factorial
    drop = potential[elements[proper][:, 1:]] - potential[elements[proper][:, :1]]
    gradient = np.linalg.solve(edges[proper], drop[:, :, None])[:, :, 0]
    modulus = np.linalg.norm(gradient, axis=1)
    nodes = elements[proper].ravel()
    count = len(potential)
    weight = np.bincount(nodes, weights=np.repeat(measure, dimension + 1), minlength=count)
    total = np.bincount(nodes, weights=np.repeat(measure * modulus, dimension + 1), minlength=count)
    strength = np.full(count, np.nan)
    covered = weight > 0
    strength[covered] = total[covered] / weight[covered]
    return strength


def _row_cells(chunk, origin, inverse):
    """Keep cells that may contain a sample on an axis-aligned slice row."""
    ends = np.stack((chunk.min(axis=0), chunk.max(axis=0)))
    if np.count_nonzero(ends[0] != ends[1]) > 1:
        return slice(None)
    # Each coordinate is monotone along this row. Bound lambda_0 separately:
    # the other coordinates need not reach their minima at the same end.
    a, b = np.einsum("kmj,mji->kmi", ends[:, None, :] - origin, inverse)
    outside = (np.maximum(a, b) < -INSIDE_TOLERANCE).any(axis=1)
    outside |= 1.0 - np.minimum(a, b).sum(axis=1) < -INSIDE_TOLERANCE
    return np.flatnonzero(~outside)


def interpolate_on_elements(points, elements, values, queries):
    """Linear interpolation of node values on simplices at query points.

    points (N, d), elements (M, d + 1), values (N,), queries (K, d), in the
    same unit of length. A query inside an element, its boundary included
    (barycentric coordinates down to -1e-9), takes the barycentric
    interpolation of that element; one inside none is nan. Returns (K,).
    """
    values = np.asarray(values, dtype=float)
    queries = np.asarray(queries, dtype=float)
    elements = np.asarray(elements, dtype=int)
    origin, edges, determinant = _simplices(points, elements)
    if queries.ndim != 2 or queries.shape[1] != origin.shape[1]:
        raise ValueError(f"queries {queries.shape} do not match points of dimension {origin.shape[1]}")
    result = np.full(len(queries), np.nan)
    proper = determinant != 0
    elements, origin, edges = elements[proper], origin[proper], edges[proper]
    if len(elements) == 0 or len(queries) == 0:
        return result

    # only the elements whose box meets the box of the queries are judged
    vertices = np.asarray(points, dtype=float)[elements]
    low, high = vertices.min(axis=1), vertices.max(axis=1)
    meets = np.all((high >= queries.min(axis=0)) & (low <= queries.max(axis=0)), axis=1)
    elements, origin, edges = elements[meets], origin[meets], edges[meets]
    if len(elements) == 0:
        return result

    # lambda_1..d = (q - origin) inverse(edges); lambda_0 = 1 - their sum
    inverse = np.linalg.inv(edges)
    node_values = values[elements]
    step = max(1, PAIRS_PER_CHUNK // len(elements))
    slice_rows = queries.shape[1] == 3 and len(queries) >= SLICE_POINTS and step > 2
    if slice_rows:
        step = min(step, SLICE_POINTS)
    for start in range(0, len(queries), step):
        chunk = queries[start:start + step]
        cells = _row_cells(chunk, origin, inverse) if slice_rows else slice(None)
        origins = origin[cells]
        if not len(origins):
            continue
        offset = chunk[:, None, :] - origins  # (k, m, d)
        coordinates = np.einsum("kmj,mji->kmi", offset, inverse[cells])
        first = 1.0 - coordinates.sum(axis=2)
        inside = np.all(coordinates >= -INSIDE_TOLERANCE, axis=2) & (first >= -INSIDE_TOLERANCE)
        found = inside.any(axis=1)
        which = inside.argmax(axis=1)[found]
        rows = np.flatnonzero(found)
        selected = node_values[cells][which]
        interpolated = first[rows, which] * selected[:, 0] + np.einsum(
            "ki,ki->k", coordinates[rows, which], selected[:, 1:]
        )
        result[start + rows] = interpolated
    return result


def profile_positions(axes, points, electrode=None):
    """The profile lines drawn of a 2D or 3D field.

    axes is the tuple of mesh_axes, points (N, d) the nodes in that order.
    Returns a list of (name, start, end, along): the line runs from start to
    end (arrays of d coordinates) along the axis `along`. "Middle" is
    (min + max) / 2 of the coordinate over the points.

    - with a depth ("z" in axes): "depth" along z, at the middle of the
      lateral coordinates, or at their mean over the electrode nodes (n, d)
      when given; "lateral" along x, at the middle of the others;
    - a cross section ("x", "y"): "x" along x at the middle of y, "y" along
      y at the middle of x.
    """
    points = np.asarray(points, dtype=float)
    axes = tuple(axes)
    if points.ndim != 2 or points.shape[1] != len(axes):
        raise ValueError(f"points {points.shape} do not match the axes {axes}")
    low, high = points.min(axis=0), points.max(axis=0)
    middle = (low + high) / 2

    def line(along, at):
        start, end = np.array(at, dtype=float), np.array(at, dtype=float)
        start[axes.index(along)], end[axes.index(along)] = low[axes.index(along)], high[axes.index(along)]
        return start, end

    if "z" not in axes:
        if axes != ("x", "y"):
            raise ValueError(f"axes {axes} have neither a depth nor the cross section (x, y)")
        return [(name, *line(name, middle), name) for name in ("x", "y")]

    depth_at = middle.copy()
    if electrode is not None:
        electrode = np.asarray(electrode, dtype=float)
        if electrode.ndim != 2 or electrode.shape[1] != len(axes) or len(electrode) == 0:
            raise ValueError(f"electrode {electrode.shape} does not match the axes {axes}")
        depth_at = electrode.mean(axis=0)
    return [("depth", *line("z", depth_at), "z"), ("lateral", *line("x", middle), "x")]


NEARLY_CONSTANT_SPREAD = 0.01  # a panel varying less than this fraction of its largest magnitude starts from 0


def value_limits(values):
    """Limits of the axis or colour scale of a panel whose values hardly vary,
    where the usual scaling would stretch numerical noise into a variation.

    m is the largest absolute value among the finite `values`. None (the usual
    scaling) when m is 0 or max - min is at least NEARLY_CONSTANT_SPREAD * m;
    otherwise the range containing 0: (0, 1.05 max) for values all >= 0,
    (1.05 min, 0) for values all <= 0.
    """
    values = np.asarray(values, dtype=float)
    values = values[np.isfinite(values)]
    if values.size == 0:
        return None
    low, high = values.min(), values.max()
    largest = max(abs(low), abs(high))
    if largest == 0 or high - low >= NEARLY_CONSTANT_SPREAD * largest:
        return None
    if low >= 0:
        return 0.0, 1.05 * high
    if high <= 0:
        return 1.05 * low, 0.0
    return None


def profile_title(axes, start, along):
    """Title of a profile: the coordinates that stay fixed on the line, in the
    order of `axes` without `along`, in um, e.g. "x = 50.0, y = 20.0 μm".

    axes the mesh_axes, start (d,) [cm] a point of the line, along its axis;
    the axis "z" is named "Depth".
    """
    def coordinate(value):
        um = float(_um(value))
        return f"{um:.1f}" if np.isclose(um, round(um, 1), atol=1e-12, rtol=0) else f"{um:.4g}"

    parts = [
        f"{'Depth' if axis == 'z' else axis} = {coordinate(start[index])}"
        for index, axis in enumerate(axes)
        if axis != along
    ]
    return ", ".join(parts) + " μm"


def _axis_label(along):
    return figures.label("Depth" if along == "z" else along, "um")


def boundaries_on_line(points, doping, axes, start, end, along):
    """Depths [um] of the boundaries inside the device along a depth profile.

    points (N, d) [cm] are nodes carrying the net doping `doping` (N,), in the
    order of `axes`; they may be the nodes of one cell of a row of cells, into
    which the line is then folded. The line from start to end along `along`
    is sampled at PROFILE_POINTS positions, each taking the
    doping of its nearest node, so that steps stay steps, and the result is
    that of doping_boundaries.
    """
    points = np.asarray(points, dtype=float)
    doping = np.asarray(doping, dtype=float)
    parameter = np.linspace(0.0, 1.0, PROFILE_POINTS)
    line = start[None, :] + parameter[:, None] * (end - start)[None, :]
    low, high = points.min(axis=0), points.max(axis=0)
    for index in range(len(axes)):
        width = high[index] - low[index]
        if width > 0:
            line[:, index] = low[index] + np.mod(line[:, index] - low[index], width * (1 + 1e-12))
    nearest = np.empty(len(line), dtype=int)
    step = max(1, PAIRS_PER_CHUNK // len(points))
    for begin in range(0, len(line), step):
        part = line[begin:begin + step]
        distance = ((part[:, None, :] - points[None, :, :]) ** 2).sum(axis=2)
        nearest[begin:begin + len(part)] = distance.argmin(axis=1)
    return doping_boundaries(_um(line[:, axes.index(along)]), doping[nearest])


def _along_line(points, elements, values, axes, start, end, along):
    """The coordinate along the line [um] and the values on it."""
    line = np.linspace(start, end, PROFILE_POINTS)
    return _um(line[:, axes.index(along)]), interpolate_on_elements(points, elements, values, line)


def _slice_spans(axes, points):
    """The spans [cm] of the two plotted axes of a slice: across x, and along
    y in a 2D depth slice or z in a 3D one, never the slice normal y."""
    across = axes.index("x")
    along = axes.index("z" if "z" in axes else "y")
    return float(np.ptp(points[:, across])), float(np.ptp(points[:, along]))


def _should_use_equal_aspect(axes, dx, dy):
    """Whether a slice of the two plotted spans dx, dy [cm] takes an equal
    aspect ratio: always on a lateral cross section, and otherwise when both
    spans are positive and at most SLICE_EQUAL_ASPECT_LIMIT apart. A zero or
    NaN span has no ratio to judge and stays on automatic stretching."""
    if set(axes) == {"x", "y"}:
        return True
    return bool(
        dx > 0.0 and dy > 0.0 and max(dx, dy) / min(dx, dy) <= SLICE_EQUAL_ASPECT_LIMIT
    )


def peak_depth_cm(points, elements, strength, axes):
    """Depth of the strongest finite sample on the central field profile."""
    if "z" not in axes:
        return None
    _, start, end, _ = profile_positions(axes, points)[0]
    # Keep both endpoints exactly on the mesh, even for a peak on the back face.
    line = np.linspace(start, end, PROFILE_POINTS)
    field = interpolate_on_elements(points, elements, strength, line)
    finite = np.isfinite(field)
    if not finite.any() or np.allclose(field[finite], field[finite][0], atol=0, rtol=1e-12):
        return None
    return float(line[finite, axes.index("z")][np.argmax(field[finite])])


def draw_field_map(points, elements, values, axes, label, path, name, *suffixes,
                   electrode=None, boundaries=(), strength=None):
    """Draw a field of a 2D or 3D device into `<path>/plots`: the slice, the
    profile along the depth and the profile across it.

    points (N, d) [cm] and elements (M, d + 1) are the mesh, values (N,) the
    field at its nodes in the unit of `label` (an axis title such as
    "Electric field [kV/cm]"), axes the mesh_axes of the points. The slice is
    the whole mesh in 2D and, in 3D, the x-depth plane through the middle of y.
    electrode (n, d) places the depth profile under that electrode;
    boundaries are the depths [um] drawn on the depth profile as thin dashed
    vertical lines.
    """
    points = np.asarray(points, dtype=float)
    values = np.asarray(values, dtype=float)
    axes = tuple(axes)
    vertical = "z" if "z" in axes else "y"
    horizontal = axes.index("x")
    figure, (surface, first, second) = figures.new(1, 3)
    limits = value_limits(values) or (None, None)

    if len(axes) == 2:
        triangulation = matplotlib.tri.Triangulation(
            _um(points[:, horizontal]), _um(points[:, axes.index(vertical)]), np.asarray(elements, dtype=int))
        shown = surface.tripcolor(
            triangulation, values, shading="gouraud", cmap="viridis",
            vmin=limits[0], vmax=limits[1])
    else:
        low, high = points.min(axis=0), points.max(axis=0)
        across = np.linspace(low[horizontal], high[horizontal], SLICE_POINTS)
        depth = np.linspace(low[axes.index("z")], high[axes.index("z")], SLICE_POINTS)
        grid_across, grid_depth = np.meshgrid(across, depth)
        queries = np.empty((grid_across.size, 3))
        queries[:, horizontal] = grid_across.ravel()
        queries[:, axes.index("z")] = grid_depth.ravel()
        middle_y = (low[axes.index("y")] + high[axes.index("y")]) / 2
        queries[:, axes.index("y")] = middle_y
        slice_values = interpolate_on_elements(points, elements, values, queries).reshape(grid_across.shape)
        shown = surface.pcolormesh(
            _um(grid_across), _um(grid_depth), np.ma.masked_invalid(slice_values), shading="auto", cmap="viridis",
            vmin=limits[0], vmax=limits[1])
        surface.set_title(f"y = {_um(middle_y):.1f} μm", fontsize=10)
    colorbar = figure.colorbar(shown, ax=surface)
    colorbar.set_label(label)
    surface.set_xlabel(_axis_label("x"))
    surface.set_ylabel(_axis_label(vertical))
    if _should_use_equal_aspect(axes, *_slice_spans(axes, points)):
        surface.set_aspect("equal", adjustable="box")

    profiles = profile_positions(axes, points, electrode)
    if name in ("potential", "electric_field") and "z" in axes:
        if strength is None:
            strength = values if name == "electric_field" else field_strength_at_nodes(points, elements, values)
        depth_cm = peak_depth_cm(points, elements, strength, axes)
        if depth_cm is not None:
            _, start, end, _ = profiles[1]
            start[axes.index("z")] = end[axes.index("z")] = depth_cm
    for axis, (_, start, end, along) in zip((first, second), profiles):
        if along == "z":
            for depth in boundaries:
                axis.axvline(depth, color="0.5", linestyle="--", linewidth=0.8)
        position, line_values = _along_line(points, elements, values, axes, start, end, along)
        axis.plot(position, line_values, color=figures.TOTAL)
        line_limits = value_limits(line_values)
        if line_limits is not None:
            axis.set_ylim(*line_limits)
        axis.set_title(profile_title(axes, start, along), fontsize=10)
        axis.set_xlabel(_axis_label(along))
        axis.set_ylabel(label)
    figures.save(figure, os.path.join(path, "plots"), name, *suffixes)


def draw_depth_profiles(points, elements, curves, axes, ylabel, path, name, *suffixes, log=False, boundaries=()):
    """Draw curves of node values along the first profile line of the mesh
    (the depth; along x in a cross section) into `<path>/plots`.

    points (N, d) [cm], elements (M, d + 1), axes the mesh_axes of the
    points; curves is a list of (values (N,), color, legend text or None),
    values in the unit of ylabel; log makes the vertical axis logarithmic.
    """
    points = np.asarray(points, dtype=float)
    axes = tuple(axes)
    _, start, end, along = profile_positions(axes, points)[0]
    figure, axis = figures.new()
    if along == "z":
        for depth in boundaries:
            axis.axvline(depth, color="0.5", linestyle="--", linewidth=0.8)
    shown = []
    for values, color, text in curves:
        position, line_values = _along_line(points, elements, values, axes, start, end, along)
        shown.append(line_values)
        axis.plot(position, line_values, color=color, label=text)
    if log:
        axis.set_yscale("log")
    else:
        limits = value_limits(np.concatenate([line for line in shown]))
        if limits is not None:
            axis.set_ylim(*limits)
    axis.set_xlabel(_axis_label(along))
    axis.set_ylabel(ylabel)
    if any(text is not None for _, _, text in curves):
        axis.legend(title=profile_title(axes, start, along))
    figures.save(figure, os.path.join(path, "plots"), name, *suffixes)
