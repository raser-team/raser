#!/usr/bin/env python3
# -*- encoding: utf-8 -*-
'''
@Description: Draw and plot drift path and induced current       
@Date       : 2021/08/31 11:09:40
@Author     : Yuhang Tan
@version    : 1.0
'''

import itertools

from matplotlib.collections import LineCollection
from matplotlib.lines import Line2D
from matplotlib.ticker import MaxNLocator
from mpl_toolkits.mplot3d.art3d import Line3DCollection
import numpy as np

from raser.supports import figures


def _paths(system):
    """The (x, y, z) [um] of every drift path of `system` that has a step."""
    if not system:
        return []
    return [
        np.asarray(path, dtype=float)[:, :3] for path in system.paths if len(path) > 0
    ]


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


def draw_drift_path(my_d, deposits, my_f, my_current, path, event):
    """Draw the drift paths of every carrier and the deposits as
    `drift_path_<event>`: in 3D inside the box of the device above, and
    projected on x-z below."""
    gain = getattr(my_current, "gain_current", None)
    species = [
        (_paths(getattr(my_current, "hole_system", None)), figures.HOLE, "holes"),
        (
            _paths(getattr(my_current, "electron_system", None)),
            figures.ELECTRON,
            "electrons",
        ),
    ]
    if gain:
        species += [
            (
                _paths(getattr(gain, "hole_system", None)),
                figures.GAIN_HOLE,
                "gain holes",
            ),
            (
                _paths(getattr(gain, "electron_system", None)),
                figures.GAIN_ELECTRON,
                "gain electrons",
            ),
        ]

    figure, (top, bottom) = figures.new(rows=2)
    top.remove()
    space = figure.add_subplot(2, 1, 1, projection="3d")
    space.add_collection3d(
        Line3DCollection(
            _box_edges(my_d.l_x, my_d.l_y, my_d.l_z), colors="black", linewidths=0.5
        )
    )
    for paths, color, _ in species:
        if paths:
            # The device sets the limits. Autoscaling assumes equal path lengths.
            space.add_collection3d(
                Line3DCollection(paths, colors=color, linewidths=0.8), autolim=False
            )
            bottom.add_collection(
                LineCollection(
                    [p[:, [0, 2]] for p in paths], colors=color, linewidths=0.8
                )
            )
    # the deposits, as points: the deposits do not tell which particle made
    # each, so a line through them would join different particles
    points = np.asarray([step[:3] for step in deposits], dtype=float).reshape(-1, 3)
    if len(points):
        space.scatter(
            points[:, 0],
            points[:, 1],
            points[:, 2],
            color=figures.DEPOSIT,
            s=6,
            depthshade=False,
        )
        bottom.scatter(points[:, 0], points[:, 2], color=figures.DEPOSIT, s=6)
    space.set_xlim(0, my_d.l_x)
    space.set_ylim(0, my_d.l_y)
    space.set_zlim(0, my_d.l_z)
    for name, axis in (("x", space.xaxis), ("y", space.yaxis), ("z", space.zaxis)):
        axis.set_major_locator(MaxNLocator(5))
        axis.set_label_text(figures.label(name, "um"))
    bottom.autoscale()
    bottom.set_xlabel(figures.label("x", "um"))
    bottom.set_ylabel(figures.label("z", "um"))

    # the legend lies above the frame of the projection, which the paths may fill
    handles = [Line2D([], [], color=figures.DEPOSIT, marker="o", linestyle="none")]
    handles += [Line2D([], [], color=color) for _, color, _ in species]
    names = ["deposits"] + [name for _, _, name in species]
    bottom.legend(
        handles,
        names,
        ncol=min(len(names), 3),
        loc="lower center",
        bbox_to_anchor=(0.5, 1.0),
    )
    figures.save(figure, path, "drift_path", event)
