"""The range of a digitizer taken from the waveforms of its node."""

import numpy as np


def range_from_waveforms(maxima, minima, bits):
    """Return the range that holds the sampled waveforms of one node.

    ``maxima`` and ``minima`` are the largest and smallest sampled voltage of
    each event with an electrode, in V. The far fences of Tukey keep the few
    events far outside the bulk from stretching the range: ``upper`` is the
    largest maximum not above ``Q3(maxima) + 3 IQR(maxima)`` and ``lower`` the
    smallest minimum not below ``Q1(minima) - 3 IQR(minima)``. The full scale
    leaves one code of margin above ``upper`` and below ``lower``, so that
    neither falls outside the codes of the quantizer.

    Returns ``(full_scale_V, offset_V, lower, upper, beyond)``, where
    ``beyond`` counts the events whose maximum is above ``upper`` or whose
    minimum is below ``lower``. Flat waveforms and an empty node raise
    ValueError.
    """
    maxima = np.asarray(maxima, dtype=np.float64)
    minima = np.asarray(minima, dtype=np.float64)
    if maxima.shape != minima.shape:
        raise ValueError(
            f"the maxima and minima have shapes {maxima.shape} and {minima.shape}"
        )
    if maxima.size == 0:
        raise ValueError("there is no waveform to set the range from")

    q1, q3 = np.percentile(maxima, [25, 75])
    above = maxima[maxima <= q3 + 3 * (q3 - q1)]
    upper = float(np.max(above))

    q1, q3 = np.percentile(minima, [25, 75])
    below = minima[minima >= q1 - 3 * (q3 - q1)]
    lower = float(np.min(below))

    if upper == lower:
        raise ValueError(
            "the waveforms are flat: the range has to be given in "
            "digitizer.full_scale_V and digitizer.offset_V"
        )

    codes = 1 << int(bits)
    full_scale_V = (upper - lower) * codes / (codes - 1)
    offset_V = (upper + lower) / 2
    beyond = int(np.count_nonzero((maxima > upper) | (minima < lower)))
    return full_scale_V, offset_V, lower, upper, beyond
