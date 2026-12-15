"""Shared style, units, colours and file names for every figure RASER draws."""

from __future__ import annotations

import itertools
import math
import re
from pathlib import Path

import matplotlib
import matplotlib.axes
import matplotlib.colors
import matplotlib.pyplot as plt
import matplotlib.ticker
import numpy as np

from raser.supports.paths import refuse_in_templates
from raser.supports.root import ROOT

WIDTH_INCHES = 6.0
HEIGHT_INCHES = 4.0
DPI = 200
CANVAS_WIDTH = 1200
CANVAS_HEIGHT = 800
# the 12 pt titles and 10 pt labels of the matplotlib figures at DPI, in the
# pixels in which font 43 of ROOT counts
TITLE_PIXELS = round(12 * DPI / 72)
LABEL_PIXELS = round(10 * DPI / 72)

STYLE = {
    "savefig.dpi": DPI,
    "savefig.bbox": "tight",
    "axes.labelsize": 12,
    "xtick.labelsize": 10,
    "ytick.labelsize": 10,
    "legend.fontsize": 10,
    "legend.frameon": False,
    "axes.formatter.useoffset": False,
    "xtick.direction": "in",
    "ytick.direction": "in",
    "xtick.top": True,
    "ytick.right": True,
}


def in_frame_note(axis, text: str, *, three_dimensional: bool = False) -> None:
    """Put a small explanatory note in the upper-left of a plot frame."""
    method = axis.text2D if three_dimensional else axis.text
    method(
        0.02,
        0.98,
        text,
        transform=axis.transAxes,
        ha="left",
        va="top",
        fontsize=8,
        bbox={"facecolor": "white", "alpha": 0.8, "edgecolor": "none", "pad": 1.5},
    )


UNIT: dict[str, float] = {
    "ns": 1e-9,
    "ps": 1e-12,
    "uA": 1e-6,
    "A": 1.0,
    "V": 1.0,
    "mV": 1e-3,
    "um": 1e-6,
    "mm": 1e-3,
    "kV/cm": 1e5,
    "cm-3": 1e6,
    "s-1": 1.0,
    "pF": 1e-12,
    "fC": 1e-15,
    "keV": 1.602176634e-16,
    "cm-1": 100.0,
}

_DISPLAY = {"cm-3": "cm⁻³", "s-1": "s⁻¹", "cm-1": "cm⁻¹"}
_ROOT_DISPLAY = {"cm-3": "cm^{-3}", "s-1": "s^{-1}", "cm-1": "cm^{-1}"}

ELECTRON = "#1f6fb4"
HOLE = "#d1352b"
GAIN_ELECTRON = "#5bb6e8"
GAIN_HOLE = "#f08a3c"
TOTAL = "black"
DEPOSIT = "#808080"
HISTOGRAM = "#6c8ebf"

# the tallest bin over the lowest non-empty bin above which a count axis is log
LOG_COUNT_RATIO = 30
# the fraction of the peak amplitude above which a waveform counts as signal
SIGNAL_FRACTION = 0.01
# the margin on each side of the signal, as a fraction of its length
SIGNAL_MARGIN = 0.2

OKABE_ITO = [
    "#000000",
    "#e69f00",
    "#56b4e9",
    "#009e73",
    "#f0e442",
    "#0072b2",
    "#d55e00",
    "#cc79a7",
]

_WORD = re.compile(r"[a-z0-9]+(_[a-z0-9]+)*")
_UNIT_WORD = re.compile(r"[A-Za-z]+")
_canvas_count = itertools.count()


def new(rows: int = 1, columns: int = 1):
    """Return a styled matplotlib figure and its axes, 6 x 4 inches per panel."""
    matplotlib.rcParams.update(STYLE)
    return plt.subplots(
        rows,
        columns,
        figsize=(WIDTH_INCHES * columns, HEIGHT_INCHES * rows),
        layout="constrained",
    )


def canvas(columns: int = 1, rows: int = 1) -> ROOT.TCanvas:
    """Put ROOT in batch mode, set gStyle and return a canvas of 1200 x 800
    pixels per pad."""
    ROOT.gROOT.SetBatch(True)
    style = ROOT.gStyle
    style.SetOptStat(0)
    style.SetOptTitle(0)
    style.SetTextFont(43)
    style.SetLegendFont(43)
    style.SetLegendBorderSize(0)
    style.SetLegendTextSize(LABEL_PIXELS)
    style.SetLabelFont(43, "XYZ")
    style.SetTitleFont(43, "XYZ")
    style.SetTitleSize(TITLE_PIXELS, "XYZ")
    style.SetLabelSize(LABEL_PIXELS, "XYZ")
    style.SetPadTickX(1)
    style.SetPadTickY(1)
    style.SetPalette(ROOT.kViridis)
    result = ROOT.TCanvas(
        f"raser_canvas_{next(_canvas_count)}",
        "",
        CANVAS_WIDTH * columns,
        CANVAS_HEIGHT * rows,
    )
    result.SetCanvasSize(CANVAS_WIDTH * columns, CANVAS_HEIGHT * rows)
    if columns > 1 or rows > 1:
        result.Divide(columns, rows)
    return result


def _number(value: int | float) -> str:
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return repr(value)


def _is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _suffix(value) -> str:
    if _is_number(value):
        return _number(value)
    if isinstance(value, str) and _WORD.fullmatch(value):
        return value
    if (
        isinstance(value, tuple)
        and len(value) == 2
        and _is_number(value[0])
        and isinstance(value[1], str)
        and _UNIT_WORD.fullmatch(value[1])
    ):
        return f"{_number(value[0])}{value[1]}"
    raise ValueError(f"figure name must be lowercase words joined by _: {value}")


def file_name(name: str, *suffixes) -> str:
    """Join a figure name and its suffixes into a file name without extension."""
    if not isinstance(name, str) or not _WORD.fullmatch(name):
        raise ValueError(f"figure name must be lowercase words joined by _: {name}")
    return "_".join([name, *(_suffix(suffix) for suffix in suffixes)])


def label(quantity: str, unit: str | None = None, root: bool = False) -> str:
    """Return the axis title `quantity [unit]`, or the quantity alone."""
    if unit is None:
        return quantity
    if unit not in UNIT:
        raise ValueError(f"unknown unit: {unit}")
    special = _ROOT_DISPLAY if root else _DISPLAY
    if unit in special:
        shown = special[unit]
    elif unit.startswith("u"):
        shown = ("#mu" if root else "μ") + unit[1:]
    else:
        shown = unit
    return f"{quantity} [{shown}]"


def log_counts(counts) -> bool:
    """Whether the bin `counts` call for a log axis: the tallest bin is more
    than LOG_COUNT_RATIO times the lowest non-empty bin."""
    filled = np.asarray(list(counts), dtype=float)
    filled = filled[filled > 0]
    if filled.size == 0 or filled.max() == filled.min():
        return False
    return bool(filled.max() / filled.min() > LOG_COUNT_RATIO)


def integers(axis, which: str = "x") -> None:
    """Give an axis integer ticks only: the `which` axis of a matplotlib Axes,
    or a ROOT TAxis, whose range is widened to a multiple of the tick step
    (1, 2, 5, 10, 20, 50, ... with at most 10 steps) so that every major tick
    is an integer."""
    if hasattr(axis, "GetXmin"):
        low = axis.GetXmin()
        high = axis.GetXmax()
        step = 1
        while (high - low) / step > 10:
            step = _next_step(step)
        first = math.floor(low / step) * step
        last = math.ceil(high / step) * step
        if last == first:
            last = first + step
        axis.SetLimits(first, last)
        axis.SetNdivisions(round((last - first) / step), False)
        return
    if which not in ("x", "y"):
        raise ValueError(f"unknown axis: {which}")
    target = axis.xaxis if which == "x" else axis.yaxis
    target.set_major_locator(matplotlib.ticker.MaxNLocator(integer=True))


def _next_step(step: int) -> int:
    """The step after `step` in 1, 2, 5, 10, 20, 50, ..."""
    return step * 5 // 2 if str(step)[0] == "2" else step * 2


def signal_window(time, values) -> tuple[float, float]:
    """Return the (start, stop) of the signal in a waveform, in the unit of
    `time`: from the first to the last sample whose amplitude exceeds
    SIGNAL_FRACTION of the peak, with SIGNAL_MARGIN of that length on each
    side, within the range of `time`. `values` is (points,) or (curves,
    points); the amplitude is the pointwise largest absolute value. A waveform
    that is zero throughout gives the whole range."""
    time = np.asarray(time, dtype=float)
    amplitude = np.abs(np.asarray(values, dtype=float))
    if amplitude.ndim == 2:
        amplitude = amplitude.max(axis=0)
    if amplitude.shape != time.shape or time.ndim != 1:
        raise ValueError("time and values must have the same number of points")
    peak = amplitude.max()
    if peak == 0:
        return float(time[0]), float(time[-1])
    above = np.flatnonzero(amplitude > SIGNAL_FRACTION * peak)
    first, last = above[0], above[-1]
    width = time[last] - time[first]
    if width == 0:
        width = time[1] - time[0]
    margin = SIGNAL_MARGIN * width
    return (
        float(max(time[0], time[first] - margin)),
        float(min(time[-1], time[last] + margin)),
    )


def events(axis: matplotlib.axes.Axes, which: str = "y", counts=None) -> None:
    """Title a count axis `Events`. It is log when the bin `counts` call for it
    (see `log_counts`) and otherwise has integer ticks only."""
    if which not in ("x", "y"):
        raise ValueError(f"unknown axis: {which}")
    log = counts is not None and log_counts(counts)
    if which == "y":
        axis.set_ylabel("Events")
        if log:
            axis.set_yscale("log")
        else:
            integers(axis, "y")
    else:
        axis.set_xlabel("Events")
        if log:
            axis.set_xscale("log")
        else:
            integers(axis, "x")


def series(count: int, ordered: bool) -> list[str]:
    """Return colours for `count` curves of the same kind."""
    if ordered:
        colormap = matplotlib.colormaps["viridis"]
        return [
            matplotlib.colors.to_hex(colormap(position))
            for position in np.linspace(0.0, 0.9, count)
        ]
    return [OKABE_ITO[index % len(OKABE_ITO)] for index in range(count)]


def root_color(color: str) -> int:
    """Return the ROOT colour index of a matplotlib colour."""
    return ROOT.TColor.GetColor(matplotlib.colors.to_hex(color))


def save(figure, folder: str | Path, name: str, *suffixes) -> Path:
    """Write `<file_name>.png` and `.pdf` into `folder`, close the figure, return the png.
    A folder or file in the built-in templates, through any link, is refused."""
    stem = file_name(name, *suffixes)
    destination = Path(folder)
    png, pdf = destination / f"{stem}.png", destination / f"{stem}.pdf"
    for path in (destination, png, pdf):
        refuse_in_templates(path)
    destination.mkdir(parents=True, exist_ok=True)
    figure.savefig(png, dpi=DPI, bbox_inches="tight")
    figure.savefig(pdf, bbox_inches="tight")
    plt.close(figure)
    return png


def save_canvas(canvas: ROOT.TCanvas, folder: str | Path, name: str, *suffixes) -> Path:
    """Write `<file_name>.png`, `.pdf` and `.root` into `folder`, return the png.
    A folder or file in the built-in templates, through any link, is refused."""
    stem = file_name(name, *suffixes)
    destination = Path(folder)
    written = [destination / f"{stem}.{suffix}" for suffix in ("png", "pdf", "root")]
    for path in (destination, *written):
        refuse_in_templates(path)
    destination.mkdir(parents=True, exist_ok=True)
    for path in written:
        canvas.SaveAs(str(path))
    png = written[0]
    return png
