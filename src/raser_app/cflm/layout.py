"""The static layout of cflm at true scale: the copper beam pipe, the two
sides of 6 x 2 pads on its outer surface and the lost electrons of a bunch drawn
straight on from their start, from the source component and the pad device alone."""

from pathlib import Path

import numpy as np
from matplotlib.patches import Rectangle

from raser.supports import figures

from .analysis import COLS
from .analysis import ROWS
from .analysis import SIDES

COPPER = "#c87533"
PAD = figures.OKABE_ITO[5]
ELECTRON = figures.OKABE_ITO[0]
UM = 1e-3  # mm per um


def _through_pipe(start, direction, outer, z_end):
    """The point where a straight line from `start` [mm] leaves the pipe:
    through its outer surface of radius `outer` or its end at `z_end`."""
    p, d = np.asarray(start, float), np.asarray(direction, float)
    a = d[0] ** 2 + d[1] ** 2
    b = 2 * (p[0] * d[0] + p[1] * d[1])
    c = p[0] ** 2 + p[1] ** 2 - outer**2
    t_end = (z_end - p[2]) / d[2]
    t_out = (-b + np.sqrt(b * b - 4 * a * c)) / (2 * a) if a > 0 else np.inf
    return p + min(t_end, t_out) * d


def draw_layout(devices, source, output):
    """Draw `<output>.png`: the side view x-z of the pipe with the pads and the
    lost electrons drawn straight on to where they leave the pipe, the cross-section x-y at the pads, and a zoom of the pads
    of side II, every panel at equal scale [mm]."""
    ((_, device),) = devices.items()
    # placed as cflmDetectorConstruction.pads places them: l_x along y,
    # l_y along the beam, l_z thick
    l_x, l_y, l_z = device.l_x * UM, device.l_y * UM, device.l_z * UM
    pipe = source["pipe"]
    inner, outer = float(pipe["Rmin"]), float(pipe["Rmax"])
    z_mid, half = float(pipe["position_z"]), float(pipe["Pipe_Z"]) / 2
    z_from = float(source["pads_from_z_mm"])
    z_pads = z_from + len(COLS) * l_y

    figure, unused = figures.new(1, 1)
    unused.remove()
    figure.set_size_inches(14, 7.5)
    grid = figure.add_gridspec(2, 2, width_ratios=(1.0, 1.0), height_ratios=(1.0, 1.25))
    side = figure.add_subplot(grid[0, :])
    cross = figure.add_subplot(grid[1, 0])
    zoom = figure.add_subplot(grid[1, 1])

    def wall_x(axis, z0, z1):
        for sign in (-1, 1):
            axis.add_patch(
                Rectangle(
                    (z0, inner if sign > 0 else -outer),
                    z1 - z0,
                    outer - inner,
                    color=COPPER,
                    alpha=0.55,
                    lw=0,
                )
            )

    def pads_x(axis):
        for sign in (-1, 1):
            for j in range(len(COLS)):
                axis.add_patch(
                    Rectangle(
                        (z_from + j * l_y, outer if sign > 0 else -outer - l_z),
                        l_y,
                        l_z,
                        facecolor=PAD,
                        edgecolor=PAD,
                        lw=1.5,
                        zorder=4,
                    )
                )

    # side view x-z, over the whole pipe
    wall_x(side, z_mid - half, z_mid + half)
    pads_x(side)
    starts = []
    for start, direction in zip(source["par_in"], source["par_direct"], strict=True):
        end = _through_pipe(start, direction, outer, z_mid + half)
        starts.append(start)
        for axis in (side, zoom):
            axis.plot(
                [start[2], end[2]], [start[0], end[0]], color=ELECTRON, lw=1.0, zorder=5
            )
    side.plot(
        [s[2] for s in starts],
        [s[0] for s in starts],
        "o",
        color=ELECTRON,
        ms=3,
        zorder=5,
    )
    side.set_xlim(z_mid - half, z_mid + half)
    side.set_ylim(-1.25 * outer, 1.25 * outer)
    side.set_aspect("equal")
    side.set_xlabel("z [mm]")
    side.set_ylabel("x [mm]")
    side.set_title("Side view (x–z), equal scale")
    for sign, name in ((-1, "I"), (1, "II")):
        side.annotate(
            f"side {name}",
            (z_pads, sign * outer),
            xytext=(z_pads + 25, sign * 1.12 * outer),
            fontsize=8,
            va="center",
            arrowprops={"arrowstyle": "-", "lw": 0.6},
        )

    # cross-section x-y at the pads
    theta = np.linspace(0.0, 2 * np.pi, 361)
    cross.fill(
        np.r_[outer * np.cos(theta), inner * np.cos(theta[::-1])],
        np.r_[outer * np.sin(theta), inner * np.sin(theta[::-1])],
        color=COPPER,
        alpha=0.55,
        lw=0,
    )
    for sign in (-1, 1):
        for i in ROWS:
            cross.add_patch(
                Rectangle(
                    (outer if sign > 0 else -outer - l_z, i * l_x),
                    l_z,
                    l_x,
                    facecolor=PAD,
                    edgecolor=PAD,
                    lw=1.2,
                )
            )
    cross.set_xlim(-1.25 * outer, 1.25 * outer)
    cross.set_ylim(-1.25 * outer, 1.25 * outer)
    cross.set_aspect("equal")
    cross.set_xlabel("x [mm]")
    cross.set_ylabel("y [mm]")
    cross.set_title(f"Cross-section (x–y) at z = {z_from:g}–{z_pads:g} mm")

    # zoom on the pads of side II, x-z
    wall_x(zoom, z_from - 10, z_pads + 10)
    pads_x(zoom)
    zoom.set_xlim(z_from - 10, z_pads + 10)
    zoom.set_ylim(inner - 1.5, outer + 1.0)
    zoom.set_aspect("equal")
    zoom.set_xlabel("z [mm]")
    zoom.set_ylabel("x [mm]")
    zoom.set_title("Zoom on the pads of side II (x–z), equal scale")

    handles = [
        Rectangle(
            (0, 0),
            1,
            1,
            color=COPPER,
            alpha=0.55,
            label=f"{pipe['material']} beam pipe, R {inner:g}–{outer:g} mm",
        ),
        Rectangle(
            (0, 0),
            1,
            1,
            color=PAD,
            label=f"{len(SIDES)} × {len(ROWS)} × {len(COLS)} pads, {device.det_name} "
            f"{l_x:g} × {l_y:g} × {l_z:g} mm",
        ),
        side.plot([], [], "o-", color=ELECTRON, ms=3, lw=1.0)[0],
    ]
    energies = ", ".join(f"{e:g}" for e in source["par_energy"])
    handles[-1].set_label(
        f"lost {source['par_type']} ({energies} {source['energy_unit']}), straight on from their start"
    )
    figure.legend(
        handles=handles, loc="lower center", ncol=3, frameon=False, fontsize=9
    )
    figure.set_layout_engine("none")
    figure.subplots_adjust(bottom=0.13, hspace=0.45, wspace=0.25)
    output = Path(output)
    figures.save(figure, output.parent, output.name)
