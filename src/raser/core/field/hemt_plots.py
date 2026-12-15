"""Transfer and final-profile plots for one solved HEMT field node."""

import math
from itertools import pairwise
from statistics import median

import numpy as np
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure

from raser.supports.paths import refuse_in_templates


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


def plot_transport(folder, transfer, profile, interface_nm, sheet):
    """Draw PNG and PDF files in the field node."""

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
        [r["Vg_V"] for r in transfer], [r["Id_mA_per_mm"] for r in transfer], "o-", ms=3
    )
    ax.set(xlabel="Gate voltage (V)", ylabel="Drain current magnitude (mA/mm)")
    ax.grid(alpha=0.3)
    save(fig, "IdVg")

    positive = [r for r in profile if r["electrons_cm3"] > 0.0]
    if positive:
        fig, ax = figure()
        points = ax.scatter(
            [r["x_um"] for r in positive],
            [r["y_nm"] for r in positive],
            c=[math.log10(r["electrons_cm3"]) for r in positive],
            s=5,
            linewidths=0,
            rasterized=True,
        )
        ax.axhline(interface_nm, linestyle="--", color="black", linewidth=1)
        ax.invert_yaxis()
        ax.set(xlabel="Lateral position (µm)", ylabel="Depth (nm)")
        fig.colorbar(points, ax=ax, label="log₁₀ electron concentration (cm⁻³)")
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
