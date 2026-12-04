"""ADC quantisation and conversion of codes back to bin-centre voltages."""

import numpy as np

from .settings import DigitizerSettings


def quantize(samples, settings: DigitizerSettings):
    """Return clipped ``int16`` codes and one ``int64`` count per electrode."""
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
    clipped = np.sum(
        (values < low_rail_V) | (values >= high_rail_V), axis=1, dtype=np.int64
    )
    scaled = (values - settings.offset_V) / settings.lsb_V
    codes = (
        np.floor(np.clip(scaled, lowest, highest)).astype(np.int64)
        + (1 << (settings.bits - 1))
    ).astype(np.int16)
    return codes, clipped


def to_volts(codes, bits, lsb_V, offset_V):
    """Convert ADC codes to the midpoint voltage of their quantisation bin."""
    return (np.asarray(codes) - (1 << (int(bits) - 1)) + 0.5) * float(lsb_V) + float(
        offset_V
    )
