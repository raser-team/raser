"""ADC quantisation and conversion of codes back to bin-centre voltages."""

from fractions import Fraction
import math

import numpy as np

from .settings import DigitizerSettings, validate_adc_range


def quantize(samples, settings: DigitizerSettings):
    """Return clipped ``int16`` codes and one ``int64`` count per electrode."""
    validate_adc_range(settings.bits, settings.full_scale_V, settings.offset_V)
    values = np.asarray(samples, dtype=np.float64)
    if values.ndim != 2:
        raise ValueError(
            f"samples has shape {values.shape}, expected (electrodes, bins)"
        )
    if np.isnan(values).any():
        raise ValueError("samples must not contain NaN")
    lowest = -(1 << (settings.bits - 1))
    highest = (1 << (settings.bits - 1)) - 1
    top = 1 << (settings.bits - 1)
    # Compare the voltage with the rails themselves. Dividing first rounds a
    # top-rail voltage just below the integer rail, which would hide the clip.
    low_rail_V = settings.offset_V + lowest * settings.lsb_V
    high_rail_V = settings.offset_V + top * settings.lsb_V
    below = values < low_rail_V
    above = values >= high_rail_V
    clipped = np.sum(below | above, axis=1, dtype=np.int64)
    codes = np.empty(values.shape, dtype=np.int16)
    codes[below] = 0
    codes[above] = (1 << settings.bits) - 1

    inside = ~(below | above)
    if np.any(inside):
        v_in = values[inside]
        k = np.floor(
            np.clip((v_in - settings.offset_V) / settings.lsb_V, lowest, highest)
        ).astype(np.int64)
        bound = settings.offset_V + k * settings.lsb_V
        upper = settings.offset_V + (k + 1) * settings.lsb_V
        tol = 4.0 * np.spacing(
            np.maximum(
                np.abs(v_in),
                np.maximum(
                    abs(settings.offset_V),
                    np.maximum(np.abs(k) * settings.lsb_V, settings.lsb_V),
                ),
            )
        )
        near = (v_in <= bound + tol) | (v_in >= upper - tol)
        if np.any(near):
            f_offset = Fraction(float(settings.offset_V))
            f_lsb = Fraction(float(settings.lsb_V))
            near_idx = np.flatnonzero(near)
            for pos in near_idx:
                exact_k = math.floor((Fraction(float(v_in[pos])) - f_offset) / f_lsb)
                k[pos] = max(lowest, min(highest, exact_k))
        codes[inside] = (k + top).astype(np.int16)
    return codes, clipped


def to_volts(codes, bits, lsb_V, offset_V):
    """Convert ADC codes to the midpoint voltage of their quantisation bin."""
    return (np.asarray(codes) - (1 << (int(bits) - 1)) + 0.5) * float(lsb_V) + float(
        offset_V
    )
