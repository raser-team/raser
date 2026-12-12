"""The timing across three neighbouring strips, against the true angle.

Of each event the centre strip C is the electrode above threshold with
the largest amplitude, L and R the electrodes before and after it; an
event whose C has no traced neighbour on either side is left out. For
each constant fraction of the event table, from its CFD column:

    dt_CL, dt_RC, dt_RL   CFD time differences [s]
    order                 "LCR" when L, C, R rank in this order, "RCL"
                          in the reverse order, "other" otherwise

The ranks, the opposite lobe and the aligned samples of the pulses are
computed here from the CFD times and the digitized waveforms; the event
table holds none of them.
"""

from __future__ import annotations

from typing import Any

import numpy as np

from raser.supports import figures

ORDERS = ("LCR", "RCL", "other")
QUANTITIES = ("dt_CL", "dt_RC", "dt_RL")
# The names this analysis writes, in one place until they are settled: the
# keys of result.json and the stems of the figures.
TIMING_RESULT = "strip_timing"
ANGLE_RESULT = "strip_angle"
ORDER_FIGURE = "strip_order_vs_angle"
DT_FIGURE = "strip_dt_vs_angle"
ANGLE_FIGURE = "angle_reco_vs_true"
# The aligned pulse samples of FeatureConfig: 32 samples from 0.3 ns before
# to 2.5 ns after the CFD time of the strip of the largest amplitude.
SHAPE_WINDOW = (-0.3e-9, 2.5e-9)  # [s]
SHAPE_SAMPLES = 32


def ranks(times):
    """Rank of each time among the finite ones, 0 for the earliest and the
    same rank for the same time; -1 for a time that is NaN."""
    times = np.asarray(times, dtype="float64")
    finite = times[np.isfinite(times)]
    return [int(np.sum(finite < time)) if np.isfinite(time) else -1 for time in times]


def opposite_area(samples, dt):
    """Integral of the largest run of samples below zero of a pulse turned
    positive, taken positive [unit of the samples times s]; 0 when no sample
    is below zero."""
    samples = np.asarray(samples, dtype="float64")
    if not np.isfinite(samples).all() or not np.isfinite(dt) or dt <= 0:
        raise ValueError("opposite_area requires finite samples and positive finite dt")
    below = np.where(samples < 0, -samples, 0.0)
    runs = np.split(below, np.flatnonzero(below == 0))
    return float(max(run.sum() for run in runs) * dt)


def aligned_samples(times, pulses, anchor):
    """The pulses of one event at the SHAPE_SAMPLES times anchor +
    linspace(*SHAPE_WINDOW) [unit of the pulses], one row per pulse,
    interpolated linearly. Every pulse is read on the same times, so the
    delays between the strips stay in the samples.

    times  : the sample times of each pulse [s]
    pulses : the pulses, turned positive, without their baseline
    anchor : the CFD time of the strip of the largest amplitude [s]

    A window not inside the times of a pulse is a ValueError."""
    if not np.isfinite(anchor):
        raise ValueError("aligned_samples requires a finite anchor time")
    grid = anchor + np.linspace(*SHAPE_WINDOW, SHAPE_SAMPLES)
    rows = []
    for t, v in zip(times, pulses, strict=True):
        t_arr = np.asarray(t, dtype="float64")
        v_arr = np.asarray(v, dtype="float64")
        if (
            len(t_arr) < 2
            or t_arr.shape != v_arr.shape
            or not np.isfinite(t_arr).all()
            or not np.isfinite(v_arr).all()
            or np.any(np.diff(t_arr) <= 0)
        ):
            raise ValueError(
                "aligned_samples requires finite strictly increasing times and matching samples"
            )
        if not (grid[0] >= t_arr[0] and grid[-1] <= t_arr[-1]):
            raise ValueError(
                f"the window {grid[0]:.3e} to {grid[-1]:.3e} s is not inside the pulse, "
                f"{t_arr[0]:.3e} to {t_arr[-1]:.3e} s"
            )
        rows.append(np.interp(grid, t_arr, v_arr))
    return np.array(rows)


def triplets(table):
    """The rows of the events with three strips and their L, C, R
    electrodes: (rows, left, centre, right), arrays of indices."""
    columns = table.columns
    if columns["amplitude"].shape[1] < 3:
        empty = np.zeros(0, dtype=np.intp)
        return empty, empty, empty, empty
    amplitude = np.where(
        columns["above"] & np.isfinite(columns["amplitude"]),
        columns["amplitude"],
        -np.inf,
    )
    centre = np.argmax(amplitude, axis=1)
    rows = np.arange(len(centre))
    has = np.isfinite(amplitude[rows, centre])
    inside = (centre >= 1) & (centre <= amplitude.shape[1] - 2)
    rows, centre = rows[has & inside], centre[has & inside]
    traced = columns["traced"]
    both = traced[rows, centre - 1] & traced[rows, centre + 1]
    rows, centre = rows[both], centre[both]
    return rows, centre - 1, centre, centre + 1


def order_of(t_l, t_c, t_r):
    """ "LCR", "RCL" or "other" for each event of the CFD times of its L, C
    and R strips [s], by their ranks."""
    kinds = []
    for times in zip(t_l, t_c, t_r):
        left, centre, right = ranks(times)
        hit = min(left, centre, right) >= 0
        if hit and left < centre < right:
            kinds.append("LCR")
        elif hit and right < centre < left:
            kinds.append("RCL")
        else:
            kinds.append("other")
    return np.array(kinds, dtype=object)


def strip_timing(table) -> dict:
    """For each fraction of `table`, the quantities of the module docstring
    of its events with three strips, each an array over those events:
    {fraction: {"events", "dt_CL", "dt_RC", "dt_RL", "order"}}."""
    rows, left, centre, right = triplets(table)
    cfd = table.columns["CFD"]
    result = {}
    for at, fraction in enumerate(table.fractions):
        t_l, t_c, t_r = (cfd[rows, k, at] for k in (left, centre, right))
        result[float(fraction)] = {
            "events": table.columns["event"][rows],
            "dt_CL": t_c - t_l,
            "dt_RC": t_r - t_c,
            "dt_RL": t_r - t_l,
            "order": order_of(t_l, t_c, t_r),
        }
    return result


def summary(points) -> list[dict]:
    """One entry per point of `points`, pairs (true angle [degree], what
    `strip_timing` gives of each of its jobs): for each fraction the number
    of events, the share of each order, and the mean and sample standard
    deviation [s] (ddof 1) of each time difference over the events where it
    is finite. No point, no job at a point, no fraction in a job, jobs with
    different fractions, and points with different fractions are errors."""
    points = list(points)
    if not points:
        raise ValueError("summary requires at least one point")
    entries = []
    first_fractions: set | None = None
    for angle, timings in points:
        timings = list(timings)
        if not timings:
            raise ValueError(f"angle {angle} has no timing jobs")
        if not timings[0]:
            raise ValueError(f"angle {angle} has no fractions")
        fractions = set(timings[0])
        for one in timings[1:]:
            if set(one) != fractions:
                raise ValueError(f"angle {angle} has jobs with different fractions")
        if first_fractions is None:
            first_fractions = fractions
        elif fractions != first_fractions:
            raise ValueError("summary requires the same fractions at every angle")
        fractions_map: dict[float, dict[str, Any]] = {}
        entry: dict[str, Any] = {"angle": float(angle), "fractions": fractions_map}
        for fraction in timings[0]:
            joined = {
                key: np.concatenate([t[fraction][key] for t in timings])
                for key in (*QUANTITIES, "order")
            }
            count = len(joined["order"])
            part: dict[str, Any] = {"events": count}
            part["order"] = {
                kind: (
                    float(np.mean(joined["order"] == kind)) if count else float("nan")
                )
                for kind in ORDERS
            }
            for key in QUANTITIES:
                values = joined[key][np.isfinite(joined[key])]
                part[key] = {
                    "events": int(len(values)),
                    "mean": float(values.mean()) if len(values) else float("nan"),
                    "std": float(values.std(ddof=1))
                    if len(values) > 1
                    else float("nan"),
                }
            fractions_map[fraction] = part
        entries.append(entry)
    return sorted(entries, key=lambda entry: entry["angle"])


def _curves(entries):
    """The angles and the fractions of `entries`, and one colour per fraction."""
    if not entries or not entries[0]["fractions"]:
        raise ValueError("drawing the timing needs at least one fraction")
    first = set(entries[0]["fractions"])
    if any(set(entry["fractions"]) != first for entry in entries[1:]):
        raise ValueError("drawing the timing needs the same fractions at every angle")
    angles = [entry["angle"] for entry in entries]
    fractions = sorted(entries[0]["fractions"])
    return angles, fractions, figures.series(len(fractions), ordered=True)


def draw_order_vs_angle(entries, path):
    """One panel per order, its share against the true angle with one curve
    per fraction, as ORDER_FIGURE in the folder `path`."""
    angles, fractions, colours = _curves(entries)
    figure, axes = figures.new(1, len(ORDERS))
    for axis, kind in zip(axes, ORDERS):
        for fraction, colour in zip(fractions, colours):
            shares = [entry["fractions"][fraction]["order"][kind] for entry in entries]
            axis.plot(
                angles, shares, "o-", color=colour, label=f"CFD{round(fraction * 100)}"
            )
        axis.set_title(kind)
        axis.set_xlabel("true angle [degree]")
        axis.set_ylim(0, 1)
    axes[0].set_ylabel("share of events")
    axes[0].legend()
    return figures.save(figure, path, ORDER_FIGURE)


def draw_dt_vs_angle(entries, path):
    """The mean of dt_RL against the true angle, its standard deviation as
    the bar, one curve per fraction, as DT_FIGURE in the folder
    `path`."""
    angles, fractions, colours = _curves(entries)
    figure, axis = figures.new()
    for fraction, colour in zip(fractions, colours):
        parts = [entry["fractions"][fraction]["dt_RL"] for entry in entries]
        axis.errorbar(
            angles,
            [part["mean"] / figures.UNIT["ns"] for part in parts],
            yerr=[part["std"] / figures.UNIT["ns"] for part in parts],
            fmt="o-",
            color=colour,
            capsize=3,
            label=f"CFD{round(fraction * 100)}",
        )
    axis.set_xlabel("true angle [degree]")
    axis.set_ylabel(figures.label("t_R - t_L", "ns"))
    axis.legend()
    return figures.save(figure, path, DT_FIGURE)
