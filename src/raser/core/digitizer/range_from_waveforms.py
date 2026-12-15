"""The range of a digitizer taken from the waveforms of its node."""

import numpy as np


def range_from_waveforms(
    maxima,
    minima,
    bits,
    *,
    full_scale_key="digitizer.full_scale_V",
    offset_key="digitizer.offset_V",
):
    """Return the range that holds all sampled waveforms of one node.

    ``maxima`` and ``minima`` are the largest and smallest sampled voltage of
    each sampled event (including pure-noise windows), in V. ``upper`` is the
    overall maximum and ``lower`` is the overall minimum. The full scale puts
    ``upper`` in the middle of the top code and ``lower`` in the middle of
    code 0, half a code from either end, so that neither is clipped.

    Returns ``(full_scale_V, offset_V, lower, upper, beyond)``, where
    ``beyond`` is ``0`` because all finite extrema lie inside the range. Flat
    waveforms, a span too narrow for the floating point to put ``upper`` and
    ``lower`` in the top code and code 0, and an empty input raise ValueError;
    the two failures that ask for a given range name ``full_scale_key`` and
    ``offset_key``, the keys in effect.
    """
    maxima = np.asarray(maxima, dtype=np.float64)
    minima = np.asarray(minima, dtype=np.float64)
    if maxima.shape != minima.shape:
        raise ValueError(
            f"the maxima and minima have shapes {maxima.shape} and {minima.shape}"
        )
    if maxima.size == 0:
        raise ValueError("there is no waveform to set the range from")
    if not np.all(np.isfinite(maxima)) or not np.all(np.isfinite(minima)):
        raise ValueError("the maxima and minima must be finite")
    if np.any(minima > maxima):
        raise ValueError("a minimum is above its maximum")
    if isinstance(bits, bool) or not isinstance(bits, int) or not 1 <= bits <= 15:
        raise ValueError("bits must be an integer from 1 through 15")

    upper = float(np.max(maxima))
    lower = float(np.min(minima))

    if upper == lower:
        raise ValueError(
            "the waveforms are flat: the range has to be given in "
            f"{full_scale_key} and {offset_key}"
        )

    codes = 1 << int(bits)
    full_scale_V = (upper - lower) * codes / (codes - 1)
    offset_V = (upper + lower) / 2
    lsb_V = full_scale_V / codes
    half_span = full_scale_V / 2
    rail_low = offset_V - half_span
    rail_high = offset_V + half_span
    ends = np.floor((np.array([lower, upper]) - offset_V) / lsb_V) + codes // 2
    if (
        ends[0] != 0
        or ends[1] != codes - 1
        or not (rail_low <= lower and upper < rail_high)
    ):
        raise ValueError(
            f"the waveforms span {lower!r} V to {upper!r} V, too narrow to "
            f"quantize: the range has to be given in {full_scale_key} "
            f"and {offset_key}"
        )
    return full_scale_V, offset_V, lower, upper, 0
