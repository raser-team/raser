"""The level of an edge trigger set from the waveforms, Eq. (4) of core/trigger."""

import numpy as np

K_NOISE = 5  # the level lies this many noise widths from the baseline
MAD_TO_SIGMA = 1.4826  # 1 / Phi^-1(3/4): the MAD of Gaussian noise times it is its rms


def level_from_waveforms(volts, slope):
    """(level, baseline, noise) [V] of an edge trigger with the slope
    "falling" or "rising" on the samples `volts` [V] of its source channel:
    the baseline is their median, the noise 1.4826 times their median absolute
    deviation, the level the baseline minus (falling) or plus (rising) K_NOISE
    noise widths. Samples without noise (a noise of 0) are a ValueError."""
    if slope not in {"falling", "rising"}:
        raise ValueError(f"slope {slope!r} is not 'falling' or 'rising'")
    volts = np.asarray(volts, dtype=np.float64)
    if volts.size == 0:
        raise ValueError("no samples to set the trigger level from")
    baseline = float(np.median(volts))
    noise = MAD_TO_SIGMA * float(np.median(np.abs(volts - baseline)))
    if noise == 0:
        raise ValueError("the waveforms have no noise to set the trigger level from: write trigger.level_V")
    sign = -1.0 if slope == "falling" else 1.0
    return baseline + sign * K_NOISE * noise, baseline, noise
