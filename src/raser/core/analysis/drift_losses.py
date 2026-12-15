"""The carriers lost along the drift, by the depth they were lost at, from
the step-by-step drift record of the currents (drift_steps.h5).

See docs/cn/core/analysis.md. What a loss is — trapping, lifetime decay, or
the two together — is the attribute `loss` of the record, never decided here.
"""

from __future__ import annotations

import numpy as np

from raser.core.current.drift_steps import DriftSteps

GROUPS = ("electron", "hole", "gain_electron", "gain_hole")


def losses_by_depth(record: DriftSteps, edges) -> dict[str, dict]:
    """Of each group of GROUPS that has clusters in `record`:

      clusters      number of clusters
      set_off       carriers they set off with, without sign
      lost          carriers lost on the way: the sum over their steps of
                    those at the start of the step less those at its end
      lost_outside  those of `lost` whose step middle lies outside `edges`
      profile       (bins,), the carriers lost in each bin of depth

    edges : (bins + 1,) [um], rising; the depth of a loss is the mean z of
        the two ends of its step, an estimate of where it happened
    """
    edges = np.asarray(edges, dtype="float64")
    if edges.ndim != 1 or len(edges) < 2 or not np.all(np.diff(edges) > 0):
        raise ValueError("edges must be a rising array of two values at least")
    steps = record.points - 1
    if np.any(record.points < 1) or int(steps.sum()) != len(record.step_end):
        raise ValueError(
            f"{len(record)} clusters of {int(steps.sum())} steps, with {len(record.step_end)} step ends"
        )
    cluster = np.repeat(np.arange(len(record)), steps)
    # the point a step starts at: the points of the clusters before it, and one more for each of them
    first = np.arange(len(record.step_end)) + cluster
    middle = (record.path[first, 2] + record.path[first + 1, 2]) / 2
    start = np.empty(len(record.step_end))
    start[1:] = record.step_end[:-1]
    has_steps = steps > 0
    start[(np.cumsum(steps) - steps)[has_steps]] = record.carriers[has_steps]
    lost = np.abs(start) - np.abs(record.step_end)
    inside = (middle >= edges[0]) & (middle <= edges[-1])
    found = {}
    for name in GROUPS:
        gain = name.startswith("gain_")
        members = (record.gain == gain) & ((record.carriers < 0) == name.endswith("electron"))
        if not np.any(members):
            continue
        of_group = members[cluster]
        profile, _ = np.histogram(middle[of_group & inside], bins=edges, weights=lost[of_group & inside])
        found[name] = {
            "clusters": int(np.count_nonzero(members)),
            "set_off": float(np.abs(record.carriers[members]).sum()),
            "lost": float(lost[of_group].sum()),
            "lost_outside": float(lost[of_group & ~inside].sum()),
            "profile": profile,
        }
    return found


def merged_losses(parts) -> dict[str, dict]:
    """The sum of what `losses_by_depth` gave of several records with the
    same edges."""
    merged: dict[str, dict] = {}
    for part in parts:
        for name, group in part.items():
            if name not in merged:
                merged[name] = {**group, "profile": np.array(group["profile"], dtype="float64")}
                continue
            for key in ("clusters", "set_off", "lost", "lost_outside"):
                merged[name][key] += group[key]
            merged[name]["profile"] = merged[name]["profile"] + group["profile"]
    return {name: merged[name] for name in GROUPS if name in merged}
