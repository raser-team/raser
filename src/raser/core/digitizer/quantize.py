"""ADC quantisation and conversion of codes back to bin-centre voltages."""

import numpy as np

from .settings import DigitizerSettings


def quantize(samples, settings: DigitizerSettings):
    """Return clipped ``int16`` codes and one ``int64`` count per electrode."""
    if settings.ideal:
        raise ValueError("an ideal digitizer does not quantize waveforms")
    values = np.asarray(samples, dtype=np.float64)
    if values.ndim != 2:
        raise ValueError(
            f"samples has shape {values.shape}, expected (electrodes, bins)"
        )
    if not np.all(np.isfinite(values)):
        raise ValueError("samples must contain only finite voltages")
    if values.size == 0:
        return (
            np.empty(values.shape, dtype=np.int16),
            np.zeros(values.shape[0], dtype=np.int64),
        )
    offset = settings.offset_V
    if settings.bits is None or offset is None:
        raise ValueError("the range and bit depth of the digitizer are not set yet")
    lower, upper = settings.rails_V
    maximum = (1 << settings.bits) - 1
    clipped = np.sum((values < lower) | (values >= upper), axis=1, dtype=np.int64)
    limited = np.clip(values, lower, upper)
    raw = np.floor((limited - offset) / settings.lsb_V) + (
        1 << (settings.bits - 1)
    )
    codes = np.clip(raw, 0, maximum)
    codes[limited == lower] = 0
    codes[limited == upper] = maximum
    return codes.astype(np.int16), clipped


def to_volts(codes, bits, lsb_V, offset_V):
    """Convert ADC codes to the midpoint voltage of their quantisation bin."""
    return (np.asarray(codes) - (1 << (int(bits) - 1)) + 0.5) * float(lsb_V) + float(
        offset_V
    )
