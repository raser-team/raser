"""The level of an edge trigger set from the waveforms, Eq. (4) of core/trigger."""

import math

import numpy as np

from ..digitizer.quantize import to_volts

K_NOISE = 5  # the level lies this many noise widths from the baseline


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



def align_level_to_code(
    level: float,
    slope: str,
    bits: int,
    lsb_V: float,
    offset_V: float,
) -> float:
    """Align an automatic 5-sigma level [V] away from baseline onto the nearest
    reachable ADC code-centre voltage of ``(bits, lsb_V, offset_V)`` via exact
    binary search over ``to_volts(code, bits, lsb_V, offset_V)``.

    Inside ``[v_min, v_max]``, ``"falling"`` returns the greatest code centre
    ``<= level`` and ``"rising"`` returns the least code centre ``>= level``,
    so exact code centres stay bit-identical and the 5-sigma rejection is never
    relaxed. In the outer half-code (``[lower_rail, v_min)`` for ``"falling"``
    or ``(v_max, upper_rail]`` for ``"rising"``), clamping to the extreme code
    centre ``v_min`` / ``v_max`` keeps the level on a reachable code centre
    within ``rails_V`` (relaxing the threshold by at most 0.5 LSB). Levels
    strictly outside ``rails_V`` are returned unchanged for downstream
    ``require_representable`` checks."""
    if slope not in {"falling", "rising"}:
        raise ValueError(f"slope {slope!r} is not 'falling' or 'rising'")
    bits_i = int(bits)
    if bits_i < 1:
        raise ValueError(f"bits must be at least 1, got {bits!r}")
    lsb = float(lsb_V)
    offset = float(offset_V)
    value = float(level)
    if not (
        math.isfinite(value)
        and math.isfinite(lsb)
        and lsb > 0.0
        and math.isfinite(offset)
    ):
        raise ValueError(
            f"level {level!r}, lsb_V {lsb_V!r}, and offset_V {offset_V!r} "
            "must be finite with lsb_V > 0"
        )
    half_codes = 1 << (bits_i - 1)
    max_code = (1 << bits_i) - 1
    lower_rail = offset - half_codes * lsb
    upper_rail = offset + half_codes * lsb
    if value < lower_rail or value > upper_rail:
        return value

    def _code_voltage(code: int) -> float:
        return float(to_volts(code, bits_i, lsb, offset))

    v_min = _code_voltage(0)
    v_max = _code_voltage(max_code)

    if slope == "falling":
        if value < v_min:
            return v_min
        lo, hi = 0, max_code
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if _code_voltage(mid) <= value:
                lo = mid
            else:
                hi = mid - 1
        return _code_voltage(lo)

    if value > v_max:
        return v_max
    lo, hi = 0, max_code
    while lo < hi:
        mid = (lo + hi) // 2
        if _code_voltage(mid) >= value:
            hi = mid
        else:
            lo = mid + 1
    return _code_voltage(lo)
