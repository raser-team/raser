#!/usr/bin/env python3
# -*- encoding: utf-8 -*-
"""
@Description: Draw and plot drift path and induced current
@Date       : 2021/08/31 11:09:40
@Author     : Yuhang Tan
@version    : 1.0
"""

import itertools

from matplotlib import patheffects
from matplotlib.collections import LineCollection
from matplotlib.lines import Line2D
from matplotlib.ticker import MaxNLocator
from mpl_toolkits.mplot3d.art3d import Line3DCollection
import numpy as np

from raser.supports import figures

# What lies above what, in both views: the deposits above the carriers that
# start at them, and those above the gain carriers, which are many times as
# many and would cover the track they come from.
BOX_LAYER, GAIN_LAYER, CARRIER_LAYER, DEPOSIT_LAYER = 1, 2, 3, 4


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


def _box_edges(l_x, l_y, l_z):
    """The twelve edges of the box of the device, as pairs of corners."""
    corners = np.array(
        list(itertools.product((0, l_x), (0, l_y), (0, l_z))), dtype=float
    )
    return [
        (corners[i], corners[j])
        for i, j in itertools.combinations(range(8), 2)
        if np.count_nonzero(corners[i] != corners[j]) == 1
    ]


def draw_drift_path(my_d, deposits, my_f, my_current, path, event, track_ids=None):
    """Draw the drift paths of every carrier and the deposits as
    `drift_path_<event>`: in 3D inside the box of the device above, and
    projected on x-z over the whole depth of the device below.

    `track_ids` holds the track of each deposit. The deposits of one track
    are joined in the order of its steps, a secondary particle being a track
    of its own; without `track_ids` the deposits are points only, as nothing
    tells which particle made each."""
    gain = getattr(my_current, "gain_current", None)
    species = [
        (
            _paths(getattr(my_current, "hole_system", None)),
            figures.HOLE,
            "holes",
            CARRIER_LAYER,
        ),
        (
            _paths(getattr(my_current, "electron_system", None)),
            figures.ELECTRON,
            "electrons",
            CARRIER_LAYER,
        ),
    ]
    if gain:
        species += [
            (
                _paths(getattr(gain, "hole_system", None)),
                figures.GAIN_HOLE,
                "gain holes",
                GAIN_LAYER,
            ),
            (
                _paths(getattr(gain, "electron_system", None)),
                figures.GAIN_ELECTRON,
                "gain electrons",
                GAIN_LAYER,
            ),
        ]

    figure, (top, bottom) = figures.new(rows=2)
    top.remove()
    # The layers order the 3D view too. Left to itself it orders whole
    # collections by depth, and the gain carriers cover the deposits.
    space = figure.add_subplot(2, 1, 1, projection="3d", computed_zorder=False)
    space.add_collection3d(
        Line3DCollection(
            _box_edges(my_d.l_x, my_d.l_y, my_d.l_z),
            colors="black",
            linewidths=0.5,
            zorder=BOX_LAYER,
        )
    )
    for paths, color, _, layer in species:
        if paths:
            # The device sets the limits. Autoscaling assumes equal path lengths.
            space.add_collection3d(
                Line3DCollection(paths, colors=color, linewidths=0.8, zorder=layer),
                autolim=False,
            )
            bottom.add_collection(
                LineCollection(
                    [p[:, [0, 2]] for p in paths],
                    colors=color,
                    linewidths=0.8,
                    zorder=layer,
                )
            )
    points = np.asarray([step[:3] for step in deposits], dtype=float).reshape(-1, 3)
    tracks = [] if track_ids is None else _tracks(points, track_ids)
    # a white edge keeps the deposits apart from the paths they lie on
    edge = [patheffects.withStroke(linewidth=2.4, foreground="white")]
    if tracks:
        space.add_collection3d(
            Line3DCollection(
                tracks,
                colors=figures.DEPOSIT,
                linewidths=1.2,
                zorder=DEPOSIT_LAYER,
                path_effects=edge,
            ),
            autolim=False,
        )
        bottom.add_collection(
            LineCollection(
                [track[:, [0, 2]] for track in tracks],
                colors=figures.DEPOSIT,
                linewidths=1.2,
                zorder=DEPOSIT_LAYER,
                path_effects=edge,
            )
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
        bottom.scatter(
            points[:, 0],
            points[:, 2],
            color=figures.DEPOSIT,
            s=6,
            zorder=DEPOSIT_LAYER,
        )
    space.set_xlim(0, my_d.l_x)
    space.set_ylim(0, my_d.l_y)
    space.set_zlim(0, my_d.l_z)
    for name, axis in (("x", space.xaxis), ("y", space.yaxis), ("z", space.zaxis)):
        axis.set_major_locator(MaxNLocator(5))
        axis.set_label_text(figures.label(name, "um"))
    # Both surfaces of the device are in the frame wherever the deposits are:
    # an event that leaves its energy in a thin layer shows where that layer is.
    bottom.dataLim.update_from_data_y(np.array([0.0, my_d.l_z]), ignore=False)
    bottom.autoscale()
    bottom.set_xlabel(figures.label("x", "um"))
    bottom.set_ylabel(figures.label("z", "um"))
    if not any(len(line) > 1 for paths, *_ in species for line in paths):
        figures.in_frame_note(bottom, "No drifting carriers")

    # the legend lies above the frame of the projection, which the paths may fill
    handles = [
        Line2D(
            [],
            [],
            color=figures.DEPOSIT,
            marker="o",
            linestyle="-" if tracks else "none",
        )
    ]
    handles += [Line2D([], [], color=color) for _, color, _, _ in species]
    names = ["deposits"] + [name for _, _, name, _ in species]
    bottom.legend(
        handles,
        names,
        ncol=min(len(names), 3),
        loc="lower center",
        bbox_to_anchor=(0.5, 1.0),
    )
    figures.save(figure, path, "drift_path", event)
