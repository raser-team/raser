"""Transfer and final-profile plots for one solved HEMT field node."""

import csv
import math
from itertools import pairwise
from statistics import median
from typing import TypedDict

import numpy as np
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.colors import LogNorm
from matplotlib.figure import Figure

from raser.supports.paths import refuse_in_templates


class _Sample(TypedDict):
    region: str
    x_um: float
    y_nm: float
    electrons_cm3: float


def _gan_columns(profile):
    """Group GaN samples within the 1e-8 µm lateral mesh tolerance."""
    samples = sorted(
        (row["x_um"], row["y_nm"], row["electrons_cm3"])
        for row in profile
        if row["region"] == "GaN_buffer"
    )
    columns: dict[float, list[tuple[float, float]]] = {}
    representative = -math.inf
    for x_um, depth, density in samples:
        if x_um - representative >= 1e-8:
            representative = x_um
            columns[representative] = []
        columns[representative].append((depth, density))
    return columns


def interface_sheet_density(profile, interface_nm):
    """Integrate excess GaN electrons from the interface to 60 nm below it."""
    result = []
    bottom = interface_nm + 60.0
    for x_um, column in _gan_columns(profile).items():
        depths, density = zip(*sorted(column))
        bulk = [n for depth, n in zip(depths, density) if depth >= interface_nm + 480.0]
        if not bulk or depths[0] > interface_nm + 1e-8 or depths[-1] < bottom:
            continue
        background = median(bulk)
        samples = [
            interface_nm,
            *(y for y in depths if interface_nm < y < bottom),
            bottom,
        ]
        excess = np.maximum(np.interp(samples, depths, density) - background, 0.0)
        integral = sum(
            (right - left) * (a + b) / 2
            for (left, right), (a, b) in zip(pairwise(samples), pairwise(excess))
        )
        result.append(
            {
                "x_um": x_um,
                "background_cm3": background,
                "sheet_density_cm-2": float(integral * 1e-7),  # nm to cm
            }
        )
    return result


def _density_map(ax, profile, interface_nm) -> bool:
    """Shade each material's grid, returning False for an all-zero profile."""
    grids = []
    for region in ("AlGaN_barrier", "GaN_buffer"):
        x, y, density = np.array(
            [
                (row["x_um"], row["y_nm"], row["electrons_cm3"])
                for row in profile
                if row["region"] == region
            ]
        ).T
        lateral, ix = np.unique(x, return_inverse=True)
        depth, iy = np.unique(y, return_inverse=True)
        grid = np.full((len(depth), len(lateral)), np.nan)
        grid[iy, ix] = density
        if grid.size != len(density) or not np.isfinite(grid).all():
            raise ValueError(
                f"{region}: expected one finite density at each grid point"
            )
        if (grid < 0).any():
            raise ValueError(f"{region}: negative electron density")
        grids.append((lateral, depth, grid))

    # Zero is underflow. Clip only its colour, leaving the saved grid intact.
    positive = [row["electrons_cm3"] for row in profile if row["electrons_cm3"] > 0]
    if not positive:
        return False
    norm = LogNorm(min(positive), max(positive), clip=True)
    for lateral, depth, grid in grids:
        image = ax.pcolormesh(
            lateral,
            depth,
            grid,
            shading="gouraud",
            norm=norm,
            cmap="viridis",
            rasterized=True,
        )
    ax.axhline(interface_nm, linestyle="--", color="white", linewidth=0.8)
    ax.invert_yaxis()
    ax.set(xlabel="Lateral position (µm)", ylabel="Depth (nm)")
    ax.figure.colorbar(image, ax=ax, label="Electron concentration (cm⁻³)")
    return True


def plot_transport(folder, *, output=None):
    """Draw the saved transfer and final profile without loading DEVSIM."""
    with (folder / "HEMT_TRANSPORT_IdVg.csv").open(encoding="utf-8") as stream:
        transfer = list(csv.DictReader(stream))
    with (folder / "HEMT_TRANSPORT_final_profile.csv").open(encoding="utf-8") as stream:
        profile: list[_Sample] = [
            {
                "region": row["region"],
                "x_um": float(row["x_um"]),
                "y_nm": float(row["y_nm"]),
                "electrons_cm3": float(row["electrons_cm3"]),
            }
            for row in csv.DictReader(stream)
        ]
    interface_nm = min(r["y_nm"] for r in profile if r["region"] == "GaN_buffer")
    sheet = interface_sheet_density(profile, interface_nm)
    folder = folder if output is None else output
    refuse_in_templates(folder)
    folder.mkdir(parents=True, exist_ok=True)

    def figure():
        fig = Figure(figsize=(7.2, 4.8), layout="constrained")
        FigureCanvasAgg(fig)
        return fig, fig.subplots()

    def save(fig, name):
        written = [folder / f"HEMT_TRANSPORT_{name}.{ext}" for ext in ("png", "pdf")]
        for out in written:
            refuse_in_templates(out)
        for out in written:
            fig.savefig(out, dpi=180)
        fig.clear()

    fig, ax = figure()
    ax.plot(
        [float(r["Vg_V"]) for r in transfer],
        [float(r["Id_mA_per_mm"]) for r in transfer],
        "o-",
        ms=3,
    )
    ax.set(xlabel="Gate voltage (V)", ylabel="Drain current magnitude (mA/mm)")
    ax.grid(alpha=0.3)
    save(fig, "IdVg")

    fig, ax = figure()
    if _density_map(ax, profile, interface_nm):
        save(fig, "electron_density_2D")

    columns = _gan_columns(profile)
    xs = list(columns)
    center = min(xs, key=lambda x: abs(x - (xs[0] + xs[-1]) / 2))
    cut = sorted(columns[center])
    zoom = [(y, n) for y, n in cut if y <= interface_nm + 100.0]
    for name, points in (("2DEG_profile", cut), ("2DEG_interface_zoom", zoom)):
        if len(points) < 2 or not any(n > 0 for _, n in points):
            continue
        depths, density = zip(*points)
        fig, ax = figure()
        ax.semilogy(depths, density, "o-", ms=3)
        ax.axvline(interface_nm, linestyle="--", color="black", linewidth=1)
        ax.set(
            title=f"GaN at x = {center:g} µm",
            xlabel="Depth (nm)",
            ylabel="Electron concentration (cm⁻³)",
        )
        ax.grid(alpha=0.3)
        save(fig, name)

    if sheet:
        fig, ax = figure()
        ax.plot(
            [r["x_um"] for r in sheet],
            [r["sheet_density_cm-2"] for r in sheet],
            "o-",
            ms=3,
        )
        ax.set(
            xlabel="Lateral position (µm)",
            ylabel="Estimated excess sheet density (cm⁻²)",
        )
        ax.grid(alpha=0.3)
        save(fig, "2DEG_sheet_density")
