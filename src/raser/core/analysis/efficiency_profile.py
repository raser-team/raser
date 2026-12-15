"""Spatial threshold detection-efficiency profile and half-plateau width.

Follows the beam-test efficiency definition in C. Allaire et al.,
arXiv:1804.00622v3, Sec. 5.2 and Table 3: efficiency in each position bin is
the fraction of reconstructed tracks crossing that bin whose response amplitude
exceeds the amplitude threshold, retaining all sub-threshold tracks in the
denominator. Plateau dispersion is the RMS of the efficiency values on the
plateau, and width at a given fraction (e.g. 50% or 99.9%) is the distance
between the left and right crossings of ``fraction * plateau``.
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np


def _as_finite_1d(values: Any, name: str) -> np.ndarray:
    arr = np.asarray(values, dtype=np.float64)
    if arr.ndim != 1 or arr.size == 0:
        raise ValueError(f"{name} must be a non-empty 1D array, got shape {arr.shape}")
    if not np.all(np.isfinite(arr)):
        raise ValueError(f"{name} must contain only finite values")
    return arr


def threshold_efficiency_profile(
    positions_um: Any,
    amplitudes: Any,
    threshold: float,
    bin_edges_um: Any,
) -> dict[str, Any]:
    """Compute position-binned threshold detection efficiency.

    Every reconstructed track in ``positions_um`` is counted in the bin
    denominator regardless of whether its amplitude exceeds ``threshold``.
    """
    positions = _as_finite_1d(positions_um, "positions_um")
    amps = _as_finite_1d(amplitudes, "amplitudes")
    if positions.shape != amps.shape:
        raise ValueError(
            f"positions_um {positions.shape} and amplitudes {amps.shape} must have the same length"
        )
    if isinstance(threshold, bool) or not isinstance(threshold, (int, float)) or not math.isfinite(threshold) or threshold < 0.0:
        raise ValueError(f"threshold must be a finite non-negative number, got {threshold!r}")
    edges = _as_finite_1d(bin_edges_um, "bin_edges_um")
    if edges.size < 2 or not np.all(np.diff(edges) > 0.0):
        raise ValueError("bin_edges_um must have at least 2 strictly increasing values")

    if np.any((positions < edges[0]) | (positions > edges[-1])):
        raise ValueError("bin_edges_um must cover every reconstructed track")
    passed_mask = amps > float(threshold)
    total_counts, _ = np.histogram(positions, bins=edges)
    passed_counts, _ = np.histogram(positions[passed_mask], bins=edges)
    total = total_counts.astype(np.int64)
    passed = passed_counts.astype(np.int64)

    efficiency = np.full(total.shape, np.nan, dtype=np.float64)
    uncertainty = np.full(total.shape, np.nan, dtype=np.float64)
    occupied = total > 0
    efficiency[occupied] = passed[occupied] / total[occupied]
    uncertainty[occupied] = np.sqrt(
        efficiency[occupied] * (1.0 - efficiency[occupied]) / total[occupied]
    )

    return {
        "bin_edges_um": edges,
        "bin_centers_um": 0.5 * (edges[:-1] + edges[1:]),
        "total_tracks": total,
        "passed_tracks": passed,
        "efficiency": efficiency,
        "uncertainty": uncertainty,
        "threshold": float(threshold),
    }


def _find_crossing(
    xs: np.ndarray,
    efficiency: np.ndarray,
    start_idx: int,
    step: int,
    target: float,
    side: str,
) -> tuple[float, tuple[float, float]]:
    """Start above the target and interpolate the first outward crossing."""
    for idx in range(start_idx + step, xs.size if step > 0 else -1, step):
        if efficiency[idx] > target:
            continue
        if efficiency[idx] == target:
            x = float(xs[idx])
            return x, (x, x)
        prev = idx - step
        fraction = (target - efficiency[prev]) / (efficiency[idx] - efficiency[prev])
        x = float(xs[prev] + fraction * (xs[idx] - xs[prev]))
        lo, hi = sorted((prev, idx))
        return x, (float(xs[lo]), float(xs[hi]))
    raise ValueError(f"no {side} crossing found for target efficiency {target:.6g}")


def profile_half_width(
    positions_um: Any,
    efficiency: Any,
    *,
    plateau_window_um: tuple[float, float] | None = None,
    plateau_value: float | None = None,
    fraction: float = 0.5,
) -> dict[str, Any]:
    """Extract plateau mean/RMS and left/right crossings at ``fraction * plateau``.

    Exactly one of ``plateau_window_um`` or ``plateau_value`` must be provided.
    Every position must be unique. All samples must be finite.
    """
    positions = _as_finite_1d(positions_um, "positions_um")
    eff_raw = _as_finite_1d(efficiency, "efficiency")
    if eff_raw.ndim != 1 or eff_raw.shape != positions.shape:
        raise ValueError(
            f"positions_um {positions.shape} and efficiency {eff_raw.shape} must be 1D arrays of equal length"
        )
    if isinstance(fraction, bool) or not isinstance(fraction, (int, float)) or not (0.0 < float(fraction) < 1.0):
        raise ValueError(f"fraction must lie strictly in (0, 1), got {fraction!r}")
    if (plateau_window_um is None) == (plateau_value is None):
        raise ValueError("provide exactly one of plateau_window_um or plateau_value")

    order = np.argsort(positions)
    xs, samples = positions[order], eff_raw[order]
    if xs.size < 2 or np.any(xs[1:] == xs[:-1]):
        raise ValueError("positions_um must contain at least two positions and no duplicates")

    if plateau_window_um is not None:
        if len(plateau_window_um) != 2:
            raise ValueError(f"plateau_window_um must be a (low, high) pair, got {plateau_window_um!r}")
        lo, hi = float(plateau_window_um[0]), float(plateau_window_um[1])
        if not (math.isfinite(lo) and math.isfinite(hi) and lo < hi):
            raise ValueError(f"plateau_window_um must satisfy finite low < high, got {plateau_window_um!r}")
        in_window = (xs >= lo) & (xs <= hi)
        if not np.any(in_window):
            raise ValueError(f"no valid efficiency bins inside plateau_window_um=({lo}, {hi})")
        plateau_vals = samples[in_window]
        plateau_mean = float(np.mean(plateau_vals))
        plateau_rms = float(np.std(plateau_vals, ddof=0))
        center_ref = 0.5 * (lo + hi)
    else:
        assert plateau_value is not None
        if isinstance(plateau_value, bool) or not isinstance(plateau_value, (int, float)) or not math.isfinite(plateau_value):
            raise ValueError(f"plateau_value must be a finite number, got {plateau_value!r}")
        plateau_mean = float(plateau_value)
        plateau_rms = None
        above = xs[samples >= float(fraction) * plateau_mean]
        if above.size == 0:
            raise ValueError("no efficiency sample reaches the target fraction of plateau_value")
        center_ref = float(0.5 * (above[0] + above[-1]))

    if plateau_mean <= 0.0:
        raise ValueError(f"plateau efficiency must be positive, got {plateau_mean}")

    target = float(fraction) * plateau_mean
    start_idx = int(np.argmin(np.abs(xs - center_ref)))
    if samples[start_idx] <= target:
        raise ValueError(
            f"profile efficiency at plateau center ({xs[start_idx]:.6g} um) is {samples[start_idx]:.6g}, "
            f"not above target {target:.6g}"
        )

    left_um, left_bracket = _find_crossing(xs, samples, start_idx, -1, target, "left")
    right_um, right_bracket = _find_crossing(xs, samples, start_idx, +1, target, "right")
    return {
        "plateau_mean": plateau_mean,
        "plateau_rms": plateau_rms,
        "fraction": float(fraction),
        "target_efficiency": target,
        "left_um": left_um,
        "right_um": right_um,
        "width_um": right_um - left_um,
        "center_um": 0.5 * (left_um + right_um),
        "left_bracket_um": left_bracket,
        "right_bracket_um": right_bracket,
    }


def linear_transimpedance_peak(
    time_s: Any,
    current_a: Any,
    *,
    transimpedance_ohm: float,
    bandwidth_hz: float,
    scope_bandwidth_hz: float | None = None,
    noise_rms_v: float = 0.0,
    rng: np.random.Generator | None = None,
) -> dict[str, float]:
    """Filter bin-averaged current, sampling at the right edges of the bins."""
    time = _as_finite_1d(time_s, "time_s")
    current = _as_finite_1d(current_a, "current_a")
    if len(time) < 2 or time.shape != current.shape:
        raise ValueError("time_s and current_a need at least two paired samples")
    steps = np.diff(time)
    dt = float(steps[0])
    if dt <= 0 or not np.isfinite(steps).all() or not np.allclose(steps, dt, rtol=1e-9, atol=0):
        raise ValueError("time_s must be strictly increasing and uniform")
    for name, value in (
        ("transimpedance_ohm", transimpedance_ohm),
        ("bandwidth_hz", bandwidth_hz),
        ("noise_rms_v", noise_rms_v),
        ("scope_bandwidth_hz", scope_bandwidth_hz),
    ):
        if name == "scope_bandwidth_hz" and value is None:
            continue
        if (isinstance(value, bool) or not isinstance(value, (float, int))
                or not math.isfinite(value) or value < 0 or (not value and name != "noise_rms_v")):
            raise ValueError(f"invalid {name}: {value!r}")

    # Exact zero-order-hold update of two cascaded RC stages. The second
    # stage integrates the exponential output of the first throughout a bin.
    a = 2 * math.pi * bandwidth_hz * dt
    b = 2 * math.pi * scope_bandwidth_hz * dt if scope_bandwidth_hz else a
    alpha, beta = -math.expm1(-a), -math.expm1(-b)
    gap = abs(a - b)
    coupling = b * math.exp(-min(a, b)) * (-math.expm1(-gap) / gap if gap else 1.0)
    first = second = 0.0
    output = np.empty_like(current)
    for index, drive in enumerate(current * transimpedance_ohm):
        second += beta * (drive - second) + coupling * (first - drive)
        first += alpha * (drive - first)
        output[index] = first if scope_bandwidth_hz is None else second
    if noise_rms_v:
        if not isinstance(rng, np.random.Generator):
            raise ValueError("nonzero noise requires a numpy.random.Generator as rng")
        output += rng.normal(0.0, noise_rms_v, size=time.size)
    peak = int(np.argmax(np.abs(output)))
    signed = float(output[peak])
    charge = float(np.sum(current) * dt)
    if not (np.all(np.isfinite(output)) and math.isfinite(charge) and math.isfinite(1e3 * signed)):
        raise ValueError("non-finite voltage or charge")
    return {
        "peak_v": abs(signed),
        "peak_mv": 1e3 * abs(signed),
        "signed_peak_v": signed,
        "t_peak_s": float(time[peak]),
        "charge_c": charge,
    }
