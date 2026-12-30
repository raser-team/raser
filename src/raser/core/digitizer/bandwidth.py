"""Zero-phase analogue response filtering and band-limited interpolation."""

from fractions import Fraction
import math

import numpy as np

RINGING_S = 1.0e-9  # pre-ringing of the digitizer's zero-phase brickwall filter [s]
# sin(tau) gives the rounding error in the float64 value of 2 pi.
_TAU = Fraction(math.tau) - Fraction(math.sin(math.tau))
_PHASE_TOL = 1e-15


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


def _validate_voltage(voltage, dt):
    values = np.asarray(voltage, dtype=np.float64)
    if values.ndim != 2:
        raise ValueError(
            f"voltage has shape {values.shape}, expected (electrodes, bins)"
        )
    if not np.isfinite(dt) or dt <= 0:
        raise ValueError("dt must be positive")
    return values


def response_values(frequencies_hz, response, bandwidth_hz=None):
    """Return the magnitude response in equation (1)."""
    frequencies = np.asarray(frequencies_hz, dtype=np.float64)
    if response == "none":
        if bandwidth_hz is not None:
            raise ValueError("bandwidth_hz must be absent for response 'none'")
        return np.ones_like(frequencies)
    if response != "brickwall":
        raise ValueError("response must be 'brickwall' or 'none'")
    if bandwidth_hz is None or not np.isfinite(bandwidth_hz) or bandwidth_hz <= 0:
        raise ValueError("bandwidth_hz must be positive for response 'brickwall'")
    return (frequencies <= float(bandwidth_hz)).astype(np.float64)


def _detrended_spectrum(voltage, dt, response, bandwidth_hz):
    values = _validate_voltage(voltage, dt)
    bins = values.shape[1]
    centres = (np.arange(bins, dtype=np.float64) + 0.5) * dt
    if bins <= 1:
        slopes = np.zeros(values.shape[0], dtype=np.float64)
    else:
        slopes = (values[:, -1] - values[:, 0]) / ((bins - 1) * dt)
    trend = values[:, :1] + slopes[:, None] * (centres[None, :] - centres[0])
    residual = values - trend
    frequencies = np.fft.rfftfreq(bins, dt)
    transfer = response_values(frequencies, response, bandwidth_hz)
    spectrum = np.fft.rfft(residual, axis=1) * transfer[None, :]
    return spectrum, trend[:, 0], slopes, centres[0], frequencies


def filter_waveform(voltage, dt, response, bandwidth_hz=None):
    """Filter a waveform at its original bin centres."""
    values = _validate_voltage(voltage, dt)
    if values.shape[1] == 0:
        return values.copy()
    spectrum, first, slopes, first_centre, _ = _detrended_spectrum(
        values, dt, response, bandwidth_hz
    )
    filtered = np.fft.irfft(spectrum, n=values.shape[1], axis=1)
    centres = (np.arange(values.shape[1], dtype=np.float64) + 0.5) * dt
    trend = first[:, None] + slopes[:, None] * (centres[None, :] - first_centre)
    return filtered + trend


def _grid_difference(values, step):
    """Subtract k * step without first rounding the whole product to float64."""
    # Reserve enough significand bits for the index so k * high is exact.
    # Only the scalar split needs rational arithmetic, even on platforms
    # where longdouble has no more precision than double.
    mantissa, exponent = math.frexp(step)
    bits = 53 - values.size.bit_length()
    high = math.ldexp(round(math.ldexp(mantissa, bits)), exponent - bits)
    low = float(step - Fraction(high))
    index = np.arange(values.size)
    return (values - index * high) - index * low


def _two_sum(a, b):
    """Return a rounded sum and its signed rounding error (TwoSum)."""
    total = a + b
    part = total - a
    return total, (a - (total - part)) + (b - part)


def _fft_grid(times, duration, frequencies, first_centre):
    """Find a commensurate grid and the residual phase at the highest tone."""
    if times.size < 16 or frequencies.size < 2:
        return None
    step = (float(times[-1]) - float(times[0])) / (times.size - 1)
    if not 0 < step < math.inf:
        return None
    ratio = duration / step
    # Avoid padding a short excerpt to a much longer transform.
    if not 1.5 <= ratio <= 4 * times.size:
        return None
    size = round(ratio)
    if abs(size * step - duration) > 1e-12 * duration:
        # A uniform but incommensurate clock is not aperture jitter. For
        # jittered clocks the endpoints alone cannot measure the period.
        rounding = 2 * np.spacing(max(abs(times[0]), abs(times[-1])))
        linear = times[0] + np.arange(times.size) * step
        if np.max(np.abs(times - linear)) <= rounding:
            return None

    # Even a clock without jitter has rounded time stamps. Remove the
    # common offset before subtracting the grid, retaining both sum errors.
    period = 1 / (size * Fraction(float(frequencies[1])))
    offsets = times - first_centre
    start = float(offsets[0])
    relative, tail = _two_sum(offsets, -start)
    delta = _grid_difference(relative, period) + tail
    mid = (delta.max() + delta.min()) / 2
    origin, tail = _two_sum(start, mid)
    phase = (delta - mid + tail) * (2 * np.pi * frequencies[-1])
    if not np.max(np.abs(phase)) <= 0.25:
        return None
    return size, origin, phase


def _folded_ifft(coefficients, size):
    """Sum modes k modulo size, with the positive sign and no 1/size factor."""
    if coefficients.shape[1] > size:
        blocks, tail = divmod(coefficients.shape[1], size)
        stop = blocks * size
        folded = coefficients[:, :stop].reshape(len(coefficients), blocks, size).sum(1)
        folded[:, :tail] += coefficients[:, stop:]
        coefficients = folded
    return np.fft.ifft(coefficients, n=size, axis=1, norm="forward").real


def _fft_interpolate(spectrum, frequencies, weights, values, extent, grid):
    size, origin, phase = grid
    omega = 2 * np.pi * frequencies
    coefficients = spectrum * (weights / values.shape[1])
    theta = np.max(np.abs(phase))
    # On long, broadband records the direct sum itself loses phase bits.
    # Keep its rounding when a one-ulp phase perturbation has appreciable
    # spectral energy relative to the input peak.
    ulps = np.hypot(np.spacing(omega * extent), np.spacing(omega * abs(origin)))
    errors = np.abs(coefficients) * ulps
    if frequencies.size > size // 2 + 1:
        # Aliases, including opposite frequencies in the real part, can
        # add coherently. Combine them before taking the spectral norm.
        index = np.arange(frequencies.size) % size
        folded = np.zeros((len(values), size // 2 + 1))
        np.add.at(folded.T, np.minimum(index, size - index), errors.T)
        errors = folded
    sensitivity = np.linalg.norm(errors, axis=1)
    if np.any(sensitivity > 1e-13 * np.max(np.abs(values), axis=1)):
        return None

    # omega_k is rounded independently in (7). Its tiny departure from
    # k * 2 pi * df accumulates over the record. Correct it to first order.
    df = Fraction(float(frequencies[1]))
    drift = _grid_difference(omega, _TAU * df)
    elapsed = np.arange(phase.size) / float(size * df)
    drift_bound = np.max(np.abs(drift)) * elapsed[-1]
    if drift_bound**2 / 2 > _PHASE_TOL:
        return None

    coefficients *= np.exp(1j * omega * origin)
    indices = np.arange(phase.size) % size if phase.size > size else slice(phase.size)
    result = _folded_ifft(coefficients, size)[:, indices]
    if theta <= _PHASE_TOL and drift_bound <= _PHASE_TOL:
        return result

    # Split (i omega_k delta)^p / p! into bounded frequency and time
    # factors. Differentiate *before* folding: aliases have different k.
    factor = 1j * (frequencies / frequencies[-1])
    power = np.ones_like(phase)
    order = 0
    bound = 1.0
    while True:
        if bound * drift_bound > _PHASE_TOL:
            correction = _folded_ifft(coefficients * (1j * drift), size)[:, indices]
            result += correction * elapsed * power
        order += 1
        bound *= theta / order
        if bound <= _PHASE_TOL:
            break
        coefficients *= factor
        power *= phase / order
        result += _folded_ifft(coefficients, size)[:, indices] * power
    return result


def bandlimited_interpolate(
    voltage, dt, response, bandwidth_hz, times, chunk_size=100_000
):
    """Evaluate equation (7) at arbitrary times."""
    values = _validate_voltage(voltage, dt)
    times = np.asarray(times, dtype=np.float64)
    if times.ndim != 1:
        raise ValueError("times must be one-dimensional")
    if not np.isfinite(times).all():
        raise ValueError("times must be finite")
    if values.shape[1] == 0:
        return np.empty((values.shape[0], times.size), dtype=np.float64)
    if chunk_size <= 0:
        raise ValueError("chunk_size must be positive")

    spectrum, first, slopes, first_centre, frequencies = _detrended_spectrum(
        values, dt, response, bandwidth_hz
    )
    bins = values.shape[1]
    weights = np.full(frequencies.shape, 2.0, dtype=np.float64)
    weights[0] = 1.0
    if bins % 2 == 0:
        weights[-1] = 1.0
    if response == "brickwall":
        # Only the original even-length Nyquist bin has unit weight besides DC.
        keep = frequencies <= float(bandwidth_hz)
        frequencies = frequencies[keep]
        spectrum = spectrum[:, keep]
        weights = weights[keep]
    block = min(int(chunk_size), max(1, 5_000_000 // frequencies.size))
    grid = _fft_grid(times, bins * dt, frequencies, first_centre)
    if grid is not None and block > 0:
        extent = max(
            float(np.max(np.abs(times - first_centre))),
            float(times[-1]) - float(times[0]),
        )
        filtered = _fft_interpolate(
            spectrum, frequencies, weights, values, extent, grid
        )
        if filtered is not None:
            trend = first[:, None] + slopes[:, None] * (times - first_centre)
            return filtered + trend

    # Arbitrary times and large phase excursions use the direct sum in (7).
    result = np.empty((values.shape[0], times.size), dtype=np.float64)
    for start in range(0, times.size, block):
        stop = min(start + block, times.size)
        phase = np.exp(
            2j * np.pi * frequencies[:, None] * (times[None, start:stop] - first_centre)
        )
        filtered = (
            np.real(np.einsum("ek,kj->ej", spectrum * weights[None, :], phase)) / bins
        )
        trend = first[:, None] + slopes[:, None] * (
            times[None, start:stop] - first_centre
        )
        result[:, start:stop] = filtered + trend
    return result
