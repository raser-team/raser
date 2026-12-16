#!/usr/bin/env python3
# -*- encoding: utf-8 -*-
"""
@Description: Draw and plot drift path and induced current
@Date       : 2021/08/31 11:09:40
@Author     : Yuhang Tan
@version    : 1.0
"""

import itertools
from typing import Any

from matplotlib import patheffects
from matplotlib.collections import LineCollection
from matplotlib.lines import Line2D
from matplotlib.ticker import MaxNLocator
import matplotlib.pyplot as plt
from mpl_toolkits.mplot3d.art3d import Line3DCollection
import numpy as np

from raser.supports import figures

# What lies above what, in every view: the deposits above the carriers that
# start at them, and those above the gain carriers, which are many times as
# many and would cover the track they come from. The start of each gain path
# lies above the primary carriers, which would hide where it is.
BOX_LAYER, GAIN_LAYER, CARRIER_LAYER, GAIN_START_LAYER, DEPOSIT_LAYER = 1, 2, 3, 4, 5
# The primary carriers stand out over the gain carriers, which are many more.
CARRIER_WIDTH, GAIN_WIDTH, GAIN_ALPHA = 1.3, 0.5, 0.5
# The colour of the start of the gain paths, apart from every carrier.
GAIN_START = "black"
# The slice reaches this much beyond the envelope of the event, and is never
# narrower than the device is thick.
SLICE_MARGIN = 1.2
# The top view reaches this much of the envelope beyond each side of it.
PLAN_MARGIN = 0.1


def _paths(system):
    """The (x, y, z) [um] of every drift path of `system` that has a step."""
    if not system:
        return []
    return [
        np.asarray(path, dtype=float)[:, :3] for path in system.paths if len(path) > 0
    ]


def _tracks(points, track_ids):
    """The deposits (x, y, z) [um] of each track in the order of its steps,
    for every track that has two deposits or more."""
    tracks: dict[int, list] = {}
    for point, track in zip(points, track_ids, strict=True):
        tracks.setdefault(int(track), []).append(point)
    return [np.asarray(track) for track in tracks.values() if len(track) > 1]


def _box_edges(low, high):
    """The twelve edges of the box from the corner `low` to `high`, as pairs
    of corners."""
    corners = np.array(list(itertools.product(*zip(low, high))), dtype=float)
    return [
        (corners[i], corners[j])
        for i, j in itertools.combinations(range(8), 2)
        if np.count_nonzero(corners[i] != corners[j]) == 1
    ]


def _slice(low, high, length, thickness):
    """The (first, last) [um] of one lateral side of the slice: centred on
    the envelope `low`..`high` of the event, SLICE_MARGIN times as wide or as
    wide as the device is thick, whichever is wider, inside 0..`length`."""
    width = min(max(SLICE_MARGIN * (high - low), thickness), length)
    first = min(max((low + high - width) / 2, 0.0), length - width)
    return first, first + width


def _square(low, high, floor):
    """The (first, last) of each of the two sides of a square around the
    envelope from `low` to `high` (x, y), PLAN_MARGIN wider on every side and
    at least `floor` wide."""
    side = max((1 + 2 * PLAN_MARGIN) * float(np.max(high - low)), floor)
    centre = (low + high) / 2
    return [(c - side / 2, c + side / 2) for c in centre]


def draw_drift_path(my_d, deposits, my_f, my_current, path, event, track_ids=None):
    """Draw the drift paths of every carrier and the deposits as
    `drift_path_<event>`, all three panels to true scale: above, a 3D slice
    of the device around the event over its whole depth; below, the
    projection on x-z over the slice and the whole depth, and the top view
    on x-y around the event, where the start of every gain path is a dot.

    `track_ids` holds the track of each deposit. The deposits of one track
    are joined in the order of its steps, a secondary particle being a track
    of its own; without `track_ids` the deposits are points only, as nothing
    tells which particle made each."""
    gain = getattr(my_current, "gain_current", None)
    primary = {"linewidths": CARRIER_WIDTH, "zorder": CARRIER_LAYER}
    multiplied = {"linewidths": GAIN_WIDTH, "alpha": GAIN_ALPHA, "zorder": GAIN_LAYER}
    species = [
        (
            _paths(getattr(my_current, "hole_system", None)),
            figures.HOLE,
            "holes",
            primary,
        ),
        (
            _paths(getattr(my_current, "electron_system", None)),
            figures.ELECTRON,
            "electrons",
            primary,
        ),
    ]
    if gain:
        species += [
            (
                _paths(getattr(gain, "hole_system", None)),
                figures.GAIN_HOLE,
                "gain holes",
                multiplied,
            ),
            (
                _paths(getattr(gain, "electron_system", None)),
                figures.GAIN_ELECTRON,
                "gain electrons",
                multiplied,
            ),
        ]
    points = np.asarray([step[:3] for step in deposits], dtype=float).reshape(-1, 3)
    everything = np.concatenate(
        [points] + [p for paths, *_ in species for p in paths]
    ).reshape(-1, 3)
    low, high = everything.min(axis=0), everything.max(axis=0)
    (x0, x1), (y0, y1) = (
        _slice(low[i], high[i], length, my_d.l_z)
        for i, length in ((0, my_d.l_x), (1, my_d.l_y))
    )

    plt.rcParams.update(figures.STYLE)
    figure = plt.figure(
        figsize=(1.6 * figures.WIDTH_INCHES, 2.2 * figures.HEIGHT_INCHES),
        layout="constrained",
    )
    above, below = figure.subfigures(2, 1, height_ratios=(1.25, 1))
    projection = below.add_subplot(1, 2, 1)
    # The layers order the 3D view too. Left to itself it orders whole
    # collections by depth, and the gain carriers cover the deposits.
    space = above.add_subplot(projection="3d", computed_zorder=False)
    plan = below.add_subplot(1, 2, 2)
    space.add_collection3d(
        Line3DCollection(
            _box_edges((x0, y0, 0.0), (x1, y1, my_d.l_z)),
            colors="black",
            linewidths=0.5,
            zorder=BOX_LAYER,
        )
    )
    for paths, color, _, style in species:
        if paths:
            # The slice sets the limits. Autoscaling assumes equal path lengths.
            space.add_collection3d(
                Line3DCollection(paths, colors=color, **style), autolim=False
            )
            for axes, columns in ((projection, [0, 2]), (plan, [0, 1])):
                axes.add_collection(
                    LineCollection(
                        [p[:, columns] for p in paths], colors=color, **style
                    ),
                    autolim=False,
                )
    # a gain hole and a gain electron start at one point: one dot for both
    starts = [
        p[0] for paths, _, _, style in species if style is multiplied for p in paths
    ]
    if starts:
        unique_starts = np.unique(np.asarray(starts)[:, :2], axis=0)
        plan.scatter(
            unique_starts[:, 0],
            unique_starts[:, 1],
            color=GAIN_START,
            s=12,
            edgecolors="white",
            linewidths=0.4,
            zorder=GAIN_START_LAYER,
        )
    tracks = [] if track_ids is None else _tracks(points, track_ids)
    # a white edge keeps the deposits apart from the paths they lie on
    edge = [patheffects.withStroke(linewidth=2.4, foreground="white")]
    deposit_line: dict[str, Any] = {
        "colors": figures.DEPOSIT,
        "linewidths": 1.2,
        "zorder": DEPOSIT_LAYER,
        "path_effects": edge,
    }
    if tracks:
        space.add_collection3d(Line3DCollection(tracks, **deposit_line), autolim=False)
        for axes, columns in ((projection, [0, 2]), (plan, [0, 1])):
            axes.add_collection(
                LineCollection([t[:, columns] for t in tracks], **deposit_line),
                autolim=False,
            )
    if len(points):
        space.scatter(
            points[:, 0],
            points[:, 1],
            points[:, 2],
            color=figures.DEPOSIT,
            s=6,
            depthshade=False,
            zorder=DEPOSIT_LAYER,
        )
        for axes, columns in ((projection, [0, 2]), (plan, [0, 1])):
            axes.scatter(
                points[:, columns[0]],
                points[:, columns[1]],
                color=figures.DEPOSIT,
                s=6,
                zorder=DEPOSIT_LAYER,
            )
    space.set_xlim(x0, x1)
    space.set_ylim(y0, y1)
    space.set_zlim(0, my_d.l_z)
    space.set_box_aspect((x1 - x0, y1 - y0, my_d.l_z))
    for name, axis in (("x", space.xaxis), ("y", space.yaxis), ("z", space.zaxis)):
        axis.set_major_locator(MaxNLocator(5))
        axis.set_label_text(figures.label(name, "um"))
    if x1 - x0 < my_d.l_x or y1 - y0 < my_d.l_y:
        figures.in_frame_note(
            space,
            f"Slice x {x0:.4g}–{x1:.4g} µm, y {y0:.4g}–{y1:.4g} µm",
            three_dimensional=True,
        )
    # Both surfaces of the device are in the frame wherever the deposits are:
    # an event that leaves its energy in a thin layer shows where that layer is.
    projection.set(xlim=(x0, x1), ylim=(0.0, my_d.l_z), aspect="equal")
    projection.set_xlabel(figures.label("x", "um"))
    projection.set_ylabel(figures.label("z", "um"))
    (u0, u1), (v0, v1) = _square(low[:2], high[:2], 1e-3 * my_d.l_z)
    plan.set(xlim=(u0, u1), ylim=(v0, v1), aspect="equal")
    plan.set_xlabel(figures.label("x", "um"))
    plan.set_ylabel(figures.label("y", "um"))
    for axes in (projection, plan):
        axes.xaxis.set_major_locator(MaxNLocator(5))
    if not any(len(line) > 1 for paths, *_ in species for line in paths):
        figures.in_frame_note(projection, "No drifting carriers")

    # the legend lies above the frames of both lower panels
    handles = [
        Line2D(
            [],
            [],
            color=figures.DEPOSIT,
            marker="o",
            linestyle="-" if tracks else "none",
        )
    ]
    handles += [
        Line2D([], [], color=color, linewidth=style["linewidths"])
        for _, color, _, style in species
    ]
    names = ["deposits"] + [name for _, _, name, _ in species]
    if gain:
        handles.append(Line2D([], [], color=GAIN_START, marker="o", linestyle="none"))
        names.append("gain starts")
    below.legend(handles, names, ncol=min(len(names), 3), loc="outside upper center")
    figures.save(figure, path, "drift_path", event)
