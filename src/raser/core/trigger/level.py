"""The level of an edge trigger set from the waveforms, Eq. (4) of core/trigger."""

import math

import numpy as np

K_NOISE = 5  # the level lies this many noise widths from the baseline
RINGING_S = 1.0e-9  # pre-ringing of the digitizer's zero-phase brickwall filter [s]


def samples_before_pulse(pre_window, sampling_period):
    """The number of samples in the pre-window, after the digitizer's
    zero-phase brickwall bandwidth filter (and its band-limited resampling)
    leaves its non-causal pre-ringing of RINGING_S before the pulse."""
    for name, value in (
        ("pre_window", pre_window),
        ("sampling_period", sampling_period),
    ):
        if (
            isinstance(value, bool)
            or not isinstance(value, int | float)
            or not math.isfinite(value)
        ):
            raise ValueError(f"{name} must be a finite number")
    pre_window = float(pre_window)
    sampling_period = float(sampling_period)
    if sampling_period <= 0:
        raise ValueError("sampling_period must be positive")
    if pre_window < 0:
        raise ValueError("pre_window must not be negative")
    if pre_window <= RINGING_S:
        raise ValueError(
            f"pre_window {pre_window!r} s leaves no sample before the {RINGING_S!r} s "
            "pre-ringing of the digitizer"
        )
    ratio = (pre_window - RINGING_S) / sampling_period
    nearest = round(ratio)
    if abs(ratio - nearest) <= 1e-12 * max(1.0, abs(ratio)):
        ratio = float(nearest)
    count = int(math.floor(ratio))
    if count <= 0:
        raise ValueError("the pre-window holds no sample before the pulse")
    return count


def level_from_waveforms(volts, slope):
    """(level, baseline, noise) [V] of an edge trigger with the slope
    "falling" or "rising" on the pre-pulse samples `volts` [V] of its source
    channel: the baseline is their mean, the noise their sample standard
    deviation, the level the baseline minus (falling) or plus (rising) K_NOISE
    noise widths. Fewer than two samples, samples that are not finite, and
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
    baseline = scale * float(np.mean(unit))
    sign = -1.0 if slope == "falling" else 1.0
    # the level in the same scaled units, so that K_NOISE * noise cannot overflow
    level = scale * (float(np.mean(unit)) + sign * K_NOISE * spread)
    if not (math.isfinite(level) and math.isfinite(noise)):
        raise ValueError(
            f"the trigger level {level!r} V set from the samples (noise {noise!r} V) "
            "is not finite"
        )
    return level, baseline, noise
