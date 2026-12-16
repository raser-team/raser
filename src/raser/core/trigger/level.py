"""The level of an edge trigger set from the waveforms, Eq. (4) of core/trigger."""

import math

import numpy as np

from raser.supports.steps import round_away_sigfigs

K_NOISE = 5  # the level lies this many noise widths from the baseline


def level_from_waveforms(volts, slope):
    """(level, baseline, noise) [V] of an edge trigger with the slope
    "falling" or "rising" on the pre-pulse samples `volts` [V] of its source
    channel: the baseline is their mean, the noise their sample standard
    deviation, the level the baseline minus (falling) or plus (rising) K_NOISE
    noise widths, rounded away from baseline to three significant figures.
    Fewer than two samples, samples that are not finite, and
    samples without noise (a noise of 0) are a ValueError."""
    if slope not in {"falling", "rising"}:
        raise ValueError(f"slope {slope!r} is not 'falling' or 'rising'")
    volts = np.asarray(volts, dtype=np.float64)
    if volts.size < 2:
        raise ValueError(
            "at least 2 samples are needed to set the trigger level from their noise"
        )
    if not np.all(np.isfinite(volts)):
        raise ValueError("the samples to set the trigger level from must be finite")
    # the statistics of the samples divided by their largest magnitude, so
    # that neither the squares overflow nor a small noise underflows to 0
    scale = float(np.max(np.abs(volts)))
    unit = volts / scale if scale > 0.0 else volts
    spread = 0.0 if np.ptp(unit) == 0.0 else float(np.std(unit, ddof=1))
    noise = scale * spread
    # a noise below the smallest normal float has lost its precision: none
    if noise < np.finfo(np.float64).tiny:
        raise ValueError(
            "the samples before the pulse have no noise (sigma = 0): the 5-sigma "
            "auto-trigger is only for a real digitizer with verified noise; use an "
            "ideal digitizer (digitizer.device='ideal' with trigger.mode='all') or "
            "write trigger.level_V"
        )
    mean = float(np.mean(unit))
    baseline = scale * mean
    sign = -1.0 if slope == "falling" else 1.0
    # Use the reported baseline and noise directly, including exact cancellation.
    # Near the float limit, five widths can overflow even if their sum does not.
    delta = sign * K_NOISE * noise
    level = (
        baseline + delta
        if math.isfinite(delta)
        else scale * (mean + sign * K_NOISE * spread)
    )
    if level == baseline:  # A nonzero displacement smaller than half an ulp.
        level = math.nextafter(baseline, sign * math.inf)
    level = round_away_sigfigs(level, baseline)
    if not (math.isfinite(level) and math.isfinite(noise)):
        raise ValueError(
            f"the trigger level {level!r} V set from the samples (noise {noise!r} V) "
            "is not finite"
        )
    return level, baseline, noise
