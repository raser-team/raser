"""Where the read-out strips of a strip device sit, and where a cluster is.

The strips of a device sit at known places [um], and a cluster's centre is a
continuous electrode index from the first strip. The modules here place the
strips (``strip_electrode_centers``), weight a cluster by another quantity of
its members (``weighted_cluster_centers``), and equalise the reconstructed
intra-cell offset so that a centroid reads back where the particle went
(``eta_correct_positions``). The histogram and the Gaussian fit of the
centroid residual, and the map the correction is drawn in, are
``waveform_stats.WaveformStatistics.gravity_center_fill``,
``gravity_center_error_fit`` and ``ita_calibration``.

The strip coordinate of a read-out strip k is

    x_ele,k = x0 + (k + 1/2) p_x                         (single strip)
    x_ele,k = x0 + (m_first,k + m_last,k + 1) p_x / 2    (resistive layer)

with x0 = (l_x - N_x p_x) / 2 and the RC-cell pitch p_x [um]. A resistive
layer gathers several RC cells into one read-out strip, so the pitch of the
strips that are read out is x_ele,1 - x_ele,0 and not p_x. The true incidence
is measured in the same axis, u = (x_truth - x_ele,0) / p_read, so the
residual of event i is g_i - u_i [pitch], and its value in um is the p_read
multiple of this dimensionless residual.

The eta correction is Turchetta's (Nucl. Instrum. Methods A 335 (1993) 44)
non-parametric inversion: a uniform true offset gives every reconstructed
offset the density its charge sharing makes, so the empirical cumulative
distribution of the reconstructed offset, minus one half, is the true offset
that the reconstructed one is mapped to. It needs a uniform true incidence in
each cell; a non-uniform beam polarises the map, and `truth_covers_a_cell`
tells whether the true positions of a sample fill a cell at all.
"""

from __future__ import annotations

from fractions import Fraction
from typing import TYPE_CHECKING

import numpy as np

from ..reconstruction.event_table import cluster_members
from .waveform_stats import cell_offset

if TYPE_CHECKING:
    from raser.core.device.build_device import Detector
    from raser.core.reconstruction.event_table import EventTable

# The weights a cluster centre is taken with. "amplitude" is the one the
# reconstruction already writes, "area" and "ToT" are taken over its members.
WEIGHTS = ("amplitude", "area", "ToT")


def readout_strip_count(device: Detector) -> int:
    """The read-out strips of a strip device: the strips of its resistive
    layer when it has one, otherwise its read-out electrodes."""
    if not device.is_strip:
        raise ValueError(f"{device.det_name}: electrodes = {device.electrodes!r}, not a strip device")
    layer = device.device_dict.get("resistive_layer")
    if isinstance(layer, dict) and "strips" in layer:
        return len(layer["strips"])
    return int(device.read_ele_num)


def strip_electrode_centers(device: Detector, electrodes=None) -> tuple[np.ndarray, float]:
    """Centres [um] of the read-out strips in the device coordinate, and the
    pitch [um] of the evenly spaced strips that are read out.

    `electrodes`, the names of the read-out columns of the table, pair the
    strips of a resistive layer with their spans by name: the spans are a
    mapping, and a reader that sorts its keys, as writing the device into a
    node record does, need not keep the order the table was built in. Without
    it the spans are taken in the order of the mapping.

    A device whose read-out strips are not evenly spaced is refused, and so is
    a column order that puts their centres out of order: their centres are no
    single pitch apart, and a coordinate divided by one would be wrong by the
    unevenness.
    """
    count = readout_strip_count(device)
    if count < 2:
        raise ValueError(f"{device.det_name}: {count} read-out strip(s), centres need at least 2")
    if electrodes is not None:
        electrodes = list(electrodes)
        if len(electrodes) != count:
            raise ValueError(
                f"{device.det_name}: {len(electrodes)} read-out electrodes {electrodes} "
                f"and {count} read-out strips"
            )
        if len(set(electrodes)) != len(electrodes):
            raise ValueError(f"{device.det_name}: the read-out electrodes {electrodes} repeat one")
    pitch = float(device.p_x)
    if not np.isfinite(pitch) or pitch <= 0:
        raise ValueError(f"{device.det_name}: the RC-cell pitch p_x is {pitch!r}, not a positive length")
    first_x = (float(device.l_x) - float(device.x_ele_num) * pitch) / 2.0
    layer = device.device_dict.get("resistive_layer")
    names = None
    if isinstance(layer, dict) and "strips" in layer:
        strips = layer["strips"]
        names = list(strips) if electrodes is None else electrodes
        if len(strips) != count:
            raise ValueError(
                f"{device.det_name}: {count} read-out strips and {len(strips)} spans of resistive_layer.strips"
            )
        spans = [_span_of(device, strips, name) for name in names]
        first = np.array([float(span[0]) for span in spans], dtype="float64")
        last = np.array([float(span[1]) for span in spans], dtype="float64")
        if np.any(last < first):
            raise ValueError(
                f"{device.det_name}: a strip of resistive_layer ends before it starts: {spans!r}"
            )
        centers = first_x + 0.5 * (first + last + 1.0) * pitch
    else:
        centers = first_x + (np.arange(count, dtype="float64") + 0.5) * pitch
    steps = np.diff(centers)
    if np.any(steps <= 0):
        raise ValueError(
            f"{device.det_name}: the read-out electrodes {names} are not in the order of their "
            f"strips: the centres {np.round(centers, 9).tolist()} [um] do not rise"
        )
    read_pitch = float(steps[0])
    if not np.allclose(steps, read_pitch, rtol=1e-12, atol=1e-9):
        raise ValueError(
            f"{device.det_name}: the read-out strips are not evenly spaced [um]: "
            f"{np.round(steps, 9).tolist()}"
        )
    return centers, read_pitch


def _span_of(device: Detector, strips, name):
    """The RC cells `[first, last]` of the read-out electrode `name`."""
    try:
        return strips[name]
    except KeyError:
        raise ValueError(
            f"{device.det_name}: the read-out electrode {name!r} is not one of "
            f"resistive_layer.strips {list(strips)}"
        ) from None


def weighted_cluster_centers(table: EventTable, weight: str) -> np.ndarray:
    """The cluster centre of every event of `table` [electrode index], with
    `weight` in "amplitude", "area" or "ToT".

    "amplitude" is the centre the reconstruction wrote (`cluster_center`).
    "area" and "ToT" weight the members of that cluster. The member set is
    the one `event_table.cluster_members` takes: every electrode whose
    amplitude reaches `amplitude_threshold`, and its immediate neighbours
    whose amplitude reaches `threshold`, so a run of electrodes above the
    threshold that no seed reaches is left out. An event without a cluster,
    with a non-finite member weight, or whose weights do not add up to a
    positive value has NaN.
    """
    rows = table.columns
    if weight == "amplitude":
        return np.asarray(rows["cluster_center"], dtype="float64").copy()
    if weight not in ("area", "ToT"):
        raise ValueError(f"weight {weight!r}: one of {', '.join(WEIGHTS)}")
    values = np.asarray(rows[weight], dtype="float64")
    amplitude = np.asarray(rows["amplitude"], dtype="float64")
    if values.shape != amplitude.shape or amplitude.ndim != 2:
        raise ValueError(
            f"{weight} has shape {values.shape}; a weight is one value per event and electrode, "
            f"as amplitude has {amplitude.shape}"
        )
    places = np.arange(amplitude.shape[1], dtype="float64")
    centers = np.full(amplitude.shape[0], np.nan)
    for row, (amps, weights) in enumerate(zip(amplitude, values, strict=True)):
        members = cluster_members(amps, float(table.threshold), float(table.amplitude_threshold))
        member_weights = weights[members]
        total = float(member_weights.sum())
        if len(members) and np.all(np.isfinite(member_weights)) and total > 0:
            centers[row] = float(np.dot(places[members], member_weights) / total)
    return centers


def _within(low: float, high: float, tol: float, *, period: float = 0.0) -> bool:
    """Whether `high + period - low` is `tol` or less, for float64 `low` and
    `high` close enough that the difference is one rounding of the exact one.

    A rounded difference below or above `tol` is so exactly as well; one that
    rounds onto `tol` is taken again in exact rational arithmetic, so that the
    rounding does not choose the side."""
    gap = (high - low) if period == 0.0 else (period / 2 - low) + (high + period / 2)
    if gap != tol:
        return gap < tol
    return Fraction(high) + Fraction(period) - Fraction(low) <= Fraction(tol)


def _offset_groups(offsets: np.ndarray, tol: float = 1e-12) -> tuple[np.ndarray, np.ndarray, list[np.ndarray]]:
    """Sort the offsets of the periodic cell, group the neighbouring raw
    values within `tol`, and choose each group's side of the +0.5/-0.5 seam.

    Only the differences of neighbouring sorted raw values are compared, so a
    value just below +0.5 keeps the float64 spacing it was read with. The run
    at the +0.5 end meets the seam when its largest value is `tol` or less
    below +0.5; the whole run is then taken one pitch down, so that the
    integer part `centre - normalized_offset` steps to the strip above for
    every member of the run. The run at the -0.5 end joins it into one group
    when the two pieces `0.5 - last` and `first + 0.5` add up to `tol` or
    less; its members keep their side, one pitch from the members of the
    +0.5 run, as the positions are."""
    normalized = np.array(offsets, dtype="float64")
    order = np.argsort(normalized, kind="mergesort")
    sorted_offsets = normalized[order]
    gaps = np.diff(sorted_offsets)
    apart = gaps > tol
    for index in np.flatnonzero(gaps == tol):
        apart[index] = not _within(sorted_offsets[index], sorted_offsets[index + 1], tol)
    boundaries = np.flatnonzero(apart) + 1
    starts = np.concatenate(([0], boundaries))
    ends = np.concatenate((boundaries, [len(sorted_offsets)]))
    groups = [order[start:end] for start, end in zip(starts, ends, strict=True)]
    last, first = float(sorted_offsets[-1]), float(sorted_offsets[0])
    if _within(last, 0.5, tol):
        normalized[groups[-1]] -= 1.0
        if len(groups) > 1 and _within(last, first, tol, period=1.0):
            # the first and the last run meet across the seam: one run, one rank
            groups[0] = np.concatenate((groups.pop(), groups[0]))
    sorted_offsets = np.sort(normalized)
    groups.sort(key=lambda group: float(np.min(normalized[group])))
    return normalized, sorted_offsets, groups


def eta_correct_positions(centers: np.ndarray) -> np.ndarray:
    """The centres after Turchetta's inversion of their intra-cell offset
    [electrode index].

    The reconstructed offset is d_g = cell_offset(g) in [-0.5, 0.5); the map
    eta(d_g) = F(d_g) - 1/2 is the empirical cumulative distribution F of the
    offsets of these events, a monotone map from a reconstructed offset to
    the true offset a uniform beam gives it. Events that share an offset
    within floating-point rounding tolerance (including +0.5 - eps wrapped
    onto -0.5) take one rank, the middle of the whole group, so that a
    repeated offset is not pushed to the end of its rank. The corrected
    centre is round(g) + eta(d_g), the integer part taken as g - d_g so that
    the -0.5 of a halfway point stays with the strip above it.

    Returns one value per event, NaN where `centers` is not finite, and NaNs
    for every event of an empty or all-NaN input. A sample whose finite
    offsets all fall in one group has no intra-cell position to infer, and
    every value is NaN: the caller reports that it has no eta calibration.
    """
    centers = np.asarray(centers, dtype="float64")
    if centers.ndim != 1:
        raise ValueError(f"centres of shape {centers.shape}: one value per event")
    finite = np.isfinite(centers)
    offsets = np.array([cell_offset(value) for value in centers[finite]], dtype="float64")
    corrected = np.full(centers.shape, np.nan)
    if not len(offsets):
        return corrected
    normalized_offsets, _, groups = _offset_groups(offsets)
    if len(groups) < 2:
        return corrected
    # the middle rank of each group of equal offsets, as a fraction of the
    # whole sample, from -1/2 to 1/2
    ranks = np.empty(len(offsets), dtype="float64")
    before = 0
    total = len(offsets)
    for group in groups:
        count = len(group)
        ranks[group] = (before + 0.5 * count) / total - 0.5
        before += count
    corrected[finite] = (centers[finite] - normalized_offsets) + ranks
    return corrected


def truth_covers_a_cell(truth: np.ndarray, *, min_unique: int = 5, min_span: float = 0.5) -> bool:
    """Whether true positions [pitch] fill a cell: at least `min_unique`
    intra-cell offsets (within floating-point tolerance), covering at least
    `min_span` of the periodic cell (`1 - largest_gap` around the circle).

    The non-parametric eta correction takes the true incidence in each cell
    as uniform. A fixed focus, a narrow beam straddling a strip boundary, or
    any beam whose events fall at one place in the cell does not satisfy
    that, whatever the reconstructed spread is, and the correction must not
    run on it."""
    values = np.asarray(truth, dtype="float64")
    offsets = np.array([cell_offset(value) for value in values if np.isfinite(value)], dtype="float64")
    if not len(offsets):
        return False
    _, sorted_offsets, groups = _offset_groups(offsets)
    if len(groups) < min_unique:
        return False
    wrap_gap = float((sorted_offsets[0] + 1.0) - sorted_offsets[-1])
    max_gap = max(float(np.max(np.diff(sorted_offsets))), wrap_gap) if len(sorted_offsets) > 1 else 1.0
    return (1.0 - max_gap) >= min_span
