"""The range of a digitizer taken from the waveforms of its node."""

import math
from decimal import Decimal, ROUND_HALF_UP

import numpy as np

from raser.supports.steps import ceil_step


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
    overall maximum and ``lower`` is the overall minimum. Round the minimum
    span up to a standard full scale and the midpoint to a twentieth of it.
    If either extreme would clip, advance to the next scale and recentre.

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

    codes = 1 << bits

    def covers(span, offset, *, end_codes=False):
        half = span / 2
        lsb = span / codes
        low, high = offset - half, offset + half
        if not (lsb > 0 and -math.inf < low <= lower <= upper < high < math.inf):
            return False
        first, last = np.floor((np.array([lower, upper]) - offset) / lsb) + codes // 2
        if end_codes:
            return first == 0 and last == codes - 1
        return 0 <= first <= last < codes

    # Check precision before rounding: a wider step can mask a lost ADC bin.
    span_raw = (upper - lower) * codes / (codes - 1)
    if not covers(span_raw, (upper + lower) / 2, end_codes=True):
        raise ValueError(
            f"the waveforms span {lower!r} V to {upper!r} V, too narrow to "
            f"quantize: the range has to be given in {full_scale_key} "
            f"and {offset_key}"
        )

    midpoint = (Decimal(str(lower)) + Decimal(str(upper))) / 2
    full_scale_V = ceil_step(span_raw)
    while True:
        step = Decimal(str(full_scale_V)) / 20
        index = (midpoint / step).to_integral_value(rounding=ROUND_HALF_UP)
        offset_V = float(index * step)
        if covers(full_scale_V, offset_V):
            return full_scale_V, offset_V, lower, upper, 0
        # The next standard scale is always more than one centre step away.
        increment = max(float(step), math.ulp(full_scale_V))
        full_scale_V = ceil_step(full_scale_V + increment)
