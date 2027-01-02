"""Noise-only windows drawn on condition that a sample reaches a fixed analog
threshold, weighted by 1/K (discrete conditional sampling, off by default)."""

from dataclasses import dataclass
import math
from numbers import Integral, Real

import numpy as np
from scipy.stats import norm

from raser.core.readout.spectral_noise import RECORD, prepare_noise_plan

from .bandwidth import response_values
from .settings import DigitizerSettings

# above this standardized threshold the tail is drawn by Robert's exponential
# rejection, below it by the inverse survival function
_TAIL_FROM = 3.0

# above this correlation magnitude, 1 - |rho| is computed directly from positive
# sin^2 / cos^2 terms so FFT rounding cannot collapse a non-degenerate lag to 1
_HIGH_CORRELATION = 1.0 - 1e-6


def strict_int(value, name: str, *, minimum: int, maximum: int | None = None) -> int:
    """Validate that `value` is a real integer (not bool or timedelta64) in bounds."""
    if isinstance(
        value, (bool, np.bool_, np.timedelta64, np.datetime64)
    ) or not isinstance(value, Integral):
        raise ValueError(f"{name} must be an integer, got {value!r}")
    result = int(value)
    if result < minimum or (maximum is not None and result > maximum):
        if maximum is None:
            raise ValueError(
                f"{name} must be an integer of at least {minimum}, got {value!r}"
            )
        raise ValueError(
            f"{name} must be an integer from {minimum} through {maximum}, got {value!r}"
        )
    return result


def finite_real(value, name: str) -> float:
    """Validate that `value` is a finite real scalar (not bool or timedelta64)."""
    if isinstance(
        value, (bool, np.bool_, np.timedelta64, np.datetime64)
    ) or not isinstance(value, Real):
        raise ValueError(f"{name} must be a real number, got {value!r}")
    try:
        result = float(value)
    except OverflowError as error:
        raise ValueError(f"{name} must be finite, got {value!r}") from error
    if not math.isfinite(result):
        raise ValueError(f"{name} must be finite, got {value!r}")
    return result


def _check_real_items(values, name: str, allow_bool: bool) -> None:
    if isinstance(values, (str, bytes, bytearray, np.timedelta64, np.datetime64)):
        raise ValueError(f"{name} must be real numbers")
    if isinstance(values, (bool, np.bool_)):
        if not allow_bool:
            raise ValueError(f"{name} must be real numbers, not booleans")
        return
    if isinstance(values, np.ma.MaskedArray):
        if np.ma.is_masked(values):
            raise ValueError(f"{name} must not contain masked values")
        values = np.asarray(values.data)
    if isinstance(values, np.ndarray):
        if np.iscomplexobj(values) or values.dtype.kind in ("m", "M"):
            raise ValueError(f"{name} must be real numbers")
        if values.dtype == np.bool_:
            if not allow_bool:
                raise ValueError(f"{name} must be real numbers, not booleans")
            return
        if values.dtype == object:
            for item in values.flat:
                if isinstance(item, (bool, np.bool_)):
                    if not allow_bool:
                        raise ValueError(f"{name} must be real numbers, not booleans")
                elif isinstance(
                    item, (np.timedelta64, np.datetime64)
                ) or not isinstance(item, Real):
                    raise ValueError(f"{name} must be real numbers")
            return
        if not np.issubdtype(values.dtype, np.number):
            raise ValueError(f"{name} must be real numbers")
        return
    if isinstance(values, Real):
        return
    if isinstance(values, (list, tuple)):
        for item in values:
            _check_real_items(item, name, allow_bool)
        return
    raise ValueError(f"{name} must be real numbers")


def real_array(values, name: str, *, allow_bool: bool = False) -> np.ndarray:
    """Convert `values` to a float64 array after rejecting complex/non-real,
    timedelta/datetime, masked inputs (and booleans unless `allow_bool` is
    True) before numpy widens them."""
    _check_real_items(values, name, allow_bool)
    raw = np.asarray(values.data) if isinstance(values, np.ma.MaskedArray) else values
    try:
        return np.asarray(raw, dtype=np.float64)
    except (TypeError, ValueError, OverflowError) as error:
        raise ValueError(f"{name} must be finite real numbers") from error


def _normalized_autocovariance(powers, bins) -> tuple[np.ndarray, np.ndarray, float]:
    count = strict_int(bins, "bins", minimum=1)
    values = real_array(powers, "powers")
    record = RECORD * count
    if values.shape != (record // 2 + 1,):
        raise ValueError(
            f"powers has shape {values.shape}, expected ({record // 2 + 1},) "
            f"for {bins} bins"
        )
    if not np.all(np.isfinite(values)) or np.any(values < 0):
        raise ValueError("powers must be finite and not negative")
    scale = float(np.max(values))
    if scale == 0.0:
        return values, np.zeros(count), 0.0
    spectrum = (values / scale) * record
    # irfft weighs the inner frequencies twice, DC and Nyquist once
    spectrum[1:-1] *= 0.5
    normalized = np.fft.irfft(spectrum, n=record)[:count].copy()
    if not np.all(np.isfinite(normalized)) or normalized[0] <= 0.0:
        raise ValueError("the autocovariance of powers is not representable")
    return values, normalized, scale


def stationary_autocovariance(powers, bins) -> np.ndarray:
    """The autocovariance R[0 .. bins-1] [V^2] of the samples of a window of
    `bins` samples that `noise_from_bin_power(powers, bins, ...)` draws, from
    its folded one-sided bin powers `powers` [V^2] (DC and Nyquist included):
    R[l] = sum_k P_k cos(2 pi k l / (RECORD bins)), one inverse real FFT of
    the powers scaled by their largest value (finite for any representable
    autocovariance)."""
    _, normalized, scale = _normalized_autocovariance(powers, bins)
    if scale == 0.0:
        return normalized
    covariance = normalized * scale
    if not np.all(np.isfinite(covariance)):
        raise ValueError("the autocovariance of powers is not representable")
    return covariance


def require_fixed_range_settings(
    settings: DigitizerSettings, *, range_from: str
) -> tuple[int, float, float]:
    """(bits, lsb_V, offset_V) of a real digitizer whose range is fixed by the
    configuration; anything else is a ValueError. Discrete 1/K conditional
    sampling needs the ADC calibration before it draws: a range set from the
    waveforms would depend on the conditioned windows it calibrates."""
    if settings.ideal:
        raise ValueError(
            "discrete 1/K conditional sampling is only for a real oscilloscope with "
            "a fixed range; an ideal digitizer has no ADC codes to condition on"
        )
    if range_from != "config":
        raise ValueError(
            f"discrete 1/K conditional sampling needs range_from 'config', got "
            f"{range_from!r}: a range set from the waveforms depends on the windows "
            "it calibrates (dropping the conditioned noise windows narrows the rails "
            "and clips; feeding them in widens the rails, inflates lsb_V and changes "
            "the codes of the signal windows)"
        )
    if settings.full_scale_V is None or settings.offset_V is None:
        raise ValueError(
            "discrete 1/K conditional sampling needs an explicit full_scale_V and "
            "offset_V of the oscilloscope; an automatic range is not supported"
        )
    bits = strict_int(settings.bits, "the bit depth", minimum=1, maximum=15)
    full_scale = finite_real(settings.full_scale_V, "full_scale_V")
    offset = finite_real(settings.offset_V, "offset_V")
    if full_scale <= 0.0:
        raise ValueError(
            f"full_scale_V must be positive, got {settings.full_scale_V!r}"
        )
    lsb = finite_real(settings.lsb_V, "lsb_V")
    if lsb <= 0.0:
        raise ValueError(f"lsb_V must be finite and positive, got {lsb!r}")
    lower, upper = settings.rails_V
    if not (math.isfinite(lower) and math.isfinite(upper) and lower < offset < upper):
        raise ValueError(
            "full_scale_V and offset_V must give finite ADC rails bracketing offset_V"
        )
    if not isinstance(settings.response, str) or not settings.response:
        raise ValueError(
            f"response must be a non-empty string, got {settings.response!r}"
        )
    bandwidth_hz: float | None = None
    if settings.bandwidth_GHz is not None:
        bandwidth = finite_real(settings.bandwidth_GHz, "bandwidth_GHz")
        if bandwidth <= 0.0 or not math.isfinite(bandwidth * 1e9):
            raise ValueError(
                "bandwidth_GHz must be positive and representable in Hz, "
                f"got {settings.bandwidth_GHz!r}"
            )
        bandwidth_hz = bandwidth * 1e9
    response_values(np.empty(0), settings.response, bandwidth_hz)
    return bits, lsb, offset


def sample_truncated_standard_normal_ge(
    z0: float, generator: np.random.Generator
) -> float:
    """One draw of Z ~ N(0, 1) given Z >= z0, finite and >= z0 for any finite
    z0: by the inverse survival function below _TAIL_FROM (skipping exact
    random() == 0 and redrawing where norm.isf rounds to -inf) and by Robert's
    exponential rejection (Stat. Comput. 5 (1995) 121) above it, where the
    survival function underflows. The rate (a + sqrt(a^2 + 4)) / 2 and the
    acceptance exponent are formed without squaring a, so they stay finite up
    to the largest float; where the step is below half the float spacing at z0
    it rounds back to z0."""
    start = finite_real(z0, "z0")
    if start < _TAIL_FROM:
        tail = float(norm.sf(start))
        while True:
            raw = float(generator.random())
            if raw == 0.0:
                continue
            value = float(norm.isf((1.0 - raw) * tail))
            if math.isfinite(value):
                return max(start, value)
    rate = 0.5 * start + 0.5 * math.hypot(start, 2.0)
    while True:
        step = float(generator.exponential(1.0)) / rate
        uniform = 1.0 - float(generator.random())  # in (0, 1]
        miss = step + (start - rate)
        if math.log(uniform) <= -0.5 * miss * miss:
            return start + step


def _exact_periodicity(nonzero_bins: np.ndarray, record: int) -> tuple[int, bool]:
    """Return `(stride, flips)` of the exact integer-phase periodicity implied
    by `nonzero_bins` on an extended record of length `record`:
    for every sample i, X[i + stride] == (-1 if flips else +1) * X[i] holds
    identically from integer multiples of 2*pi*k/record (never from a float
    tolerance on rho)."""
    gcd_k = math.gcd(record, *(int(k) for k in nonzero_bins))
    period = record // gcd_k
    if period % 2 == 0 and all((int(k) // gcd_k) % 2 == 1 for k in nonzero_bins):
        return period // 2, True
    return period, False


def _correlation_model(
    values: np.ndarray, normalized: np.ndarray, scale: float, count: int
) -> tuple[np.ndarray, np.ndarray, np.ndarray, int, bool]:
    """Return `(rho_fft, one_minus_rho, one_plus_rho, stride, flips)`.

    `stride, flips` describe the exact integer-phase periodicity of the active
    FFT bins. On non-degenerate lags where |rho_fft| > _HIGH_CORRELATION,
    1 - rho or 1 + rho is computed directly from positive sin^2 / cos^2 sums
    so sub-ULP non-degenerate differences are never rounded to 1 or -1."""
    record = RECORD * count
    nonzero_bins = np.flatnonzero(values)
    stride, flips = _exact_periodicity(nonzero_bins, record)
    rho_fft = normalized / float(normalized[0])
    one_minus_rho = np.full(count, np.nan)
    one_plus_rho = np.full(count, np.nan)
    if stride == 1:
        return rho_fft, one_minus_rho, one_plus_rho, stride, flips
    unit: np.ndarray | None = None
    denom = 0.0
    for lag in range(1, count):
        if lag % stride == 0:
            continue
        if rho_fft[lag] > _HIGH_CORRELATION:
            if unit is None:
                unit = values[nonzero_bins] / scale
                denom = math.fsum(unit.tolist())
            phase = ((nonzero_bins * lag) % record) / record
            reduced = np.minimum(phase, 1.0 - phase)
            terms = unit * (np.sin(np.pi * reduced) ** 2)
            one_minus_rho[lag] = 2.0 * math.fsum(terms.tolist()) / denom
        elif rho_fft[lag] < -_HIGH_CORRELATION:
            if unit is None:
                unit = values[nonzero_bins] / scale
                denom = math.fsum(unit.tolist())
            phase = ((nonzero_bins * lag) % record) / record
            reduced = np.minimum(phase, 1.0 - phase)
            terms = unit * (np.sin(np.pi * np.abs(0.5 - reduced)) ** 2)
            one_plus_rho[lag] = 2.0 * math.fsum(terms.tolist()) / denom
    return rho_fft, one_minus_rho, one_plus_rho, stride, flips


@dataclass(frozen=True)
class ConditionalNoiseSample:
    """Windows drawn on condition that Z = sign * X reaches the threshold u.

    waveforms : (n_draws, bins) [V], the noise X itself (sign applied back)
    exceedance_counts : (n_draws,) int64, K = number of samples with Z >= u
    expected_exceedances : S = bins * P(Z_0 >= u), the expected number of
        samples at or above u in a free window; a count, not a probability
    inv_k : (n_draws,) 1/K
    envelope_weights : (n_draws,) S/K; the mean of w f(X) over the draws is
        an unbiased estimate of E[f(X)] of a free window for any f that is
        0 where K = 0
    """

    waveforms: np.ndarray
    exceedance_counts: np.ndarray
    expected_exceedances: float
    inv_k: np.ndarray
    envelope_weights: np.ndarray


def sample_conditional_noise_volts(
    powers, bins, threshold_V, n_draws, generator, *, sign=1.0
) -> ConditionalNoiseSample:
    """Draw `n_draws` noise-only windows of `bins` samples with the bin powers
    `powers` of `noise_from_bin_power`, each on condition that some sample of
    Z = sign * X is at or above `threshold_V` (u, may be of either sign).

    Each draw takes J uniformly from 0 .. bins-1 (the noise is stationary, so
    every sample is as likely to exceed), z* from Z_J given Z_J >= u, a free
    window W (drawn from the same validated float64 bin powers), and forms the
    independent Gaussian residual (W - rho W_J) plus conditional mean rho z*,
    where rho comes directly from the normalized autocovariance. Exact integer-
    phase periodicities implied by the active FFT bins (including pure DC and
    pure Nyquist) are enforced directly so FFT rounding cannot violate exact
    sample identities; non-degenerate high-correlation lags compute 1 - |rho|
    from positive sin^2 / cos^2 sums so near-1 correlations never round to 1.
    It returns the windows with their K and the weights S/K (see
    `ConditionalNoiseSample`); S = exp(log bins + log Q(u / sigma)) underflows
    to 0 only where it is below the smallest float, not where the event is
    impossible.

    Without noise power (R[0] = 0) every window is 0: if u <= 0 all samples
    exceed (K = bins, S = bins, weight 1); if u > 0 none can (K = 0, S = 0,
    1/K and weights 0). A u / sigma beyond the float range is a ValueError."""
    values, normalized, scale = _normalized_autocovariance(powers, bins)
    sign_value = finite_real(sign, "sign")
    if sign_value not in (1.0, -1.0):
        raise ValueError(f"sign must be +1.0 or -1.0, got {sign!r}")
    draws = strict_int(n_draws, "n_draws", minimum=1)
    level = finite_real(threshold_V, "threshold_V")
    count = int(bins)
    if scale == 0.0:
        exceeded = count if level <= 0.0 else 0
        counts = np.full(draws, exceeded, dtype=np.int64)
        inverse = np.full(draws, 1.0 / exceeded if exceeded else 0.0)
        weights = np.full(draws, 1.0 if exceeded else 0.0)
        return ConditionalNoiseSample(
            np.zeros((draws, count)), counts, float(exceeded), inverse, weights
        )
    sigma = math.sqrt(float(normalized[0])) * math.sqrt(scale)
    if not (math.isfinite(sigma) and sigma > 0.0):
        raise ValueError("the noise standard deviation of powers is not representable")
    z0 = level / sigma
    if not math.isfinite(z0):
        raise ValueError(
            f"threshold_V / sigma = {level!r} / {sigma!r} V is beyond the float "
            "range; the standardized threshold is not representable"
        )
    expected = math.exp(math.log(count) + float(norm.logsf(z0)))
    rho_fft, one_minus_rho, one_plus_rho, stride, flips = _correlation_model(
        values, normalized, scale, count
    )
    has_high_pos = bool(np.any(np.isfinite(one_minus_rho)))
    has_high_neg = bool(np.any(np.isfinite(one_plus_rho)))
    positions = np.arange(count)
    phase_index = positions % stride if stride < count else positions
    phase_sign = (
        np.where((positions // stride) % 2 == 0, 1.0, -1.0)
        if flips and stride < count
        else None
    )
    waveforms = np.empty((draws, count))
    counts = np.empty(draws, dtype=np.int64)
    free_plan = None if stride == 1 else prepare_noise_plan(values, count)
    for row in range(draws):
        place = int(generator.integers(0, count))
        value = max(level, sigma * sample_truncated_standard_normal_ge(z0, generator))
        if stride == 1:
            if flips:
                conditioned = np.where((positions - place) % 2 == 0, value, -value)
            else:
                conditioned = np.full(count, value)
        else:
            assert free_plan is not None
            free = sign_value * free_plan.draw(generator)
            lags = np.abs(positions - place)
            rho = rho_fft[lags]
            conditioned = (free - rho * free[place]) + rho * value
            if has_high_pos:
                deltas = one_minus_rho[lags]
                high_pos = np.isfinite(deltas)
                if np.any(high_pos):
                    shift = (free[high_pos] - free[place]) + deltas[high_pos] * (
                        free[place] - value
                    )
                    conditioned[high_pos] = value + shift
            if has_high_neg:
                etas = one_plus_rho[lags]
                high_neg = np.isfinite(etas)
                if np.any(high_neg):
                    shift = (free[high_neg] + free[place]) - etas[high_neg] * (
                        free[place] - value
                    )
                    conditioned[high_neg] = -value + shift
            conditioned[place] = value
            if stride < count:
                # enforce exact integer-phase periodic/anti-periodic copies
                # from one representative per phase class, with the selected
                # sample's class anchored strictly to +/- value
                place_phase = place % stride
                place_parity = (place // stride) % 2
                base = conditioned[:stride].copy()
                if flips:
                    base[place_phase] = -value if place_parity else value
                    assert phase_sign is not None
                    conditioned = base[phase_index] * phase_sign
                else:
                    base[place_phase] = value
                    conditioned = base[phase_index]
        if not np.all(np.isfinite(conditioned)):
            raise ValueError("conditioned noise window is not finite")
        counts[row] = int(np.count_nonzero(conditioned >= level))
        waveforms[row] = sign_value * conditioned
    inverse = 1.0 / counts
    return ConditionalNoiseSample(
        waveforms, counts, expected, inverse, expected * inverse
    )
