"""Edge triggers on noise-only windows by discrete 1/K conditional sampling,
for a real digitizer with a fixed range and a fixed level (off by default)."""

from dataclasses import dataclass
from fractions import Fraction
import math

import numpy as np

from ..digitizer.conditional_noise import (
    finite_real,
    real_array,
    require_fixed_range_settings,
    sample_conditional_noise_volts,
    strict_int,
)
from ..digitizer.noise_only import prepare_sampled_power
from ..digitizer.quantize import quantize, to_volts
from ..digitizer.settings import DigitizerSettings
from ..readout.spectral_noise import fft_bin_edges
from .crossing import first_crossing


def code_level(
    level_V: float, slope: str, bits: int, lsb_V: float, offset_V: float
) -> float | None:
    """The nominal analog threshold u [V] of Z = sign * X (sign +1 for
    "rising", -1 for "falling"), the same as `raser.core.analysis.pairs`: the
    lower edge of the first code whose midpoint (`to_volts`) is at or above
    `level_V` (rising), or minus the upper edge of the last code whose
    midpoint is at or below it (falling). In real arithmetic an edge through
    `level_V` on the codes requires Z >= u (rising) or Z > u (falling, where
    the upper bin edge belongs to the next code; equal to Z >= u a.s. under a
    continuous non-degenerate distribution). None when no two codes lie on
    both sides of the level: it never triggers. In floats `quantize` does not
    invert this edge exactly; the exact float sampling boundary is
    `_quantized_analog_threshold`."""
    if not isinstance(slope, str) or slope not in {"rising", "falling"}:
        raise ValueError(f"slope {slope!r} is not 'rising' or 'falling'")
    depth = strict_int(bits, "bits", minimum=1, maximum=15)
    level = finite_real(level_V, "level_V")
    offset = finite_real(offset_V, "offset_V")
    lsb = finite_real(lsb_V, "lsb_V")
    if lsb <= 0.0:
        raise ValueError(f"lsb_V must be finite and positive, got {lsb_V!r}")
    middle, top = 1 << (depth - 1), (1 << depth) - 1

    def above(strictly):
        # the first code whose midpoint is above the level, or at it too
        low, high = 0, top + 1
        while low < high:
            code = (low + high) // 2
            midpoint = float(to_volts(code, depth, lsb, offset))
            if midpoint > level or (midpoint == level and not strictly):
                high = code
            else:
                low = code + 1
        return low

    if slope == "rising":
        code = above(strictly=False)
        if not 0 < code <= top:
            return None
        return offset + (code - middle) * lsb
    code = above(strictly=True) - 1
    if not 0 <= code < top:
        return None
    return -(offset + (code + 1 - middle) * lsb)


def _ordered(value: float) -> int:
    # the float64 as an integer of the same order (-0.0 and 0.0 both 0)
    bits = int(np.float64(value).view(np.int64))
    return bits if bits >= 0 else -(bits & 0x7FFFFFFFFFFFFFFF)


def _from_ordered(key: int) -> float:
    pattern = key if key >= 0 else (-key) | (1 << 63)
    return float(np.uint64(pattern).view(np.float64))


def _quantized_analog_threshold(
    level_V: float, slope: str, settings: DigitizerSettings
) -> float | None:
    """The smallest float u_q of Z = sign * X whose sample is quantized to the
    trigger side of `level_V` by the real float `quantize` and `to_volts`:
    to_volts(quantize(u_q)) >= level_V (rising) or to_volts(quantize(-u_q)) <=
    level_V (falling). Both sides are monotone in Z, so Z_i >= u_q holds
    exactly for the samples whose code is on the trigger side, and every
    window that `first_crossing` triggers on has K >= 1. Found by bisection
    over the ordered float64 values (at most 64 steps); None where
    `code_level` is None. It differs from the nominal `code_level` by float
    rounding only."""
    bits, lsb, offset = require_fixed_range_settings(settings, range_from="config")
    if code_level(level_V, slope, bits, lsb, offset) is None:
        return None
    level = float(level_V)
    sign = 1.0 if slope == "rising" else -1.0

    def on_trigger_side(z: float) -> bool:
        codes, _ = quantize(np.array([[sign * z]]), settings)
        volts = float(to_volts(codes, bits, lsb, offset)[0, 0])
        return volts >= level if slope == "rising" else volts <= level

    low = _ordered(-float(np.finfo(np.float64).max))
    high = _ordered(float(np.finfo(np.float64).max))
    while low < high:
        key = (low + high) // 2
        if on_trigger_side(_from_ordered(key)):
            high = key
        else:
            low = key + 1
    return _from_ordered(low)


def weighted_mean_and_se(values, weights) -> tuple[float, float]:
    """Mean and standard error of y_m = w_m f(X_m) over independent draws:
    with `values` f(X_m) (finite real numbers or boolean indicators) and
    `weights` w_m = S/K_m (finite non-negative real numbers, not booleans),
    the mean is an unbiased estimate of E[f(X) 1{K > 0}] of a free window, so
    of E[f(X)] only for an f that is 0 where K = 0 (a probability when f is
    the indicator of such an event); its standard error (s_(y/scale) /
    sqrt(n)) * scale avoids intermediate overflow and underflow; nan with one
    draw. A mean of f over the windows of an event E (E[f | E]) is the ratio
    of two such means, see `weighted_conditional_mean`."""
    product = _products(values, weights)
    scale = float(np.max(np.abs(product)))
    if scale == 0.0:
        return 0.0, (math.nan if product.size == 1 else 0.0)
    scaled = product / scale
    mean = float(np.mean(scaled)) * scale
    if product.size == 1:
        return mean, math.nan
    return mean, (float(np.std(scaled, ddof=1)) / math.sqrt(product.size)) * scale


def _exact_weighted_ratio(data: np.ndarray, weight: np.ndarray) -> float:
    # sum(data * weight) / sum(weight) via exact integer-significand alignment
    # (53-bit mantissas and binary exponents), so extreme weight/value spans
    # and exact cancellations round only once at the final float conversion
    num_terms: list[tuple[int, int]] = []
    den_terms: list[tuple[int, int]] = []
    for x_val, w_val in zip(data.tolist(), weight.tolist()):
        mw, ew = math.frexp(w_val)
        iw = int(math.ldexp(mw, 53))
        den_terms.append((iw, ew - 53))
        if x_val != 0.0:
            mx, ex = math.frexp(x_val)
            ix = int(math.ldexp(mx, 53))
            num_terms.append((ix * iw, ex + ew - 106))
    if not num_terms:
        return 0.0
    min_en = min(exp for _, exp in num_terms)
    num_int = sum(coeff << (exp - min_en) for coeff, exp in num_terms)
    if num_int == 0:
        return 0.0
    min_ed = min(exp for _, exp in den_terms)
    den_int = sum(coeff << (exp - min_ed) for coeff, exp in den_terms)
    shift = min_en - min_ed
    if shift >= 0:
        return float(Fraction(num_int << shift, den_int))
    return float(Fraction(num_int, den_int << (-shift)))


def weighted_conditional_mean(values, weights) -> float:
    """sum w f / sum w, the mean of f(X) over free windows of the event the
    weights are nonzero on (E[f | E]), for weights that are 0 wherever K = 0
    (the event needs K >= 1); a ratio estimate, consistent but not unbiased
    at finite n. `values` may be finite real numbers or boolean indicators;
    `weights` must be finite non-negative real numbers (not booleans). All
    entries are validated, while the ratio is accumulated exactly on positive-
    weight entries so zero-weight entries, large dynamic ranges and exact
    cancellations cannot overflow or underflow prematurely. For the mean over
    triggered windows pass the `trigger_weights` (not the `envelope_weights`),
    and filter the untriggered windows out of values such as `trigger_times_s`
    (nan there) first. nan when all weights are 0."""
    data, weight = _checked_values_and_weights(values, weights)
    positive = weight > 0.0
    if not np.any(positive):
        return math.nan
    return _exact_weighted_ratio(data[positive], weight[positive])


def _checked_values_and_weights(values, weights) -> tuple[np.ndarray, np.ndarray]:
    data = real_array(values, "values", allow_bool=True)
    weight = real_array(weights, "weights", allow_bool=False)
    if data.ndim != 1 or data.shape != weight.shape or data.size == 0:
        raise ValueError(
            "values and weights must be equally long, non-empty 1-D arrays"
        )
    if not (np.all(np.isfinite(data)) and np.all(np.isfinite(weight))) or np.any(
        weight < 0
    ):
        raise ValueError("values must be finite and weights finite and not negative")
    return data, weight


def _products(values, weights):
    data, weight = _checked_values_and_weights(values, weights)
    product = data * weight
    if not np.all(np.isfinite(product)):
        raise ValueError("values * weights is not representable as finite floats")
    return product


@dataclass(frozen=True)
class ConditionalTriggerBatch:
    """Conditionally drawn noise-only windows and their edge triggers.

    level_V, slope : the edge trigger on the codes
    analog_threshold_V : u_q, the exact sampling boundary of
        `_quantized_analog_threshold` on Z = sign * X: a sample is quantized
        to the trigger side of the level by the real float `quantize` and
        `to_volts` exactly when Z >= u_q; it truncates z*, and gives S and K.
        Within float rounding of the nominal `code_level`. None when the level
        is never crossed; then no window is drawn and every per-window array
        has 0 rows
    expected_exceedances : S, the expected number of samples with Z >= u_q in
        a free window (a count, not a probability); 0 without u_q
    codes : (n, bins) int16 ADC codes of the windows
    exceedance_counts, envelope_weights : (n,) K and S/K of each window
    triggered : (n,) bool, `first_crossing` found the edge on the codes
    trigger_times_s : (n,) the edge time [s], nan where not triggered
    trigger_weights : (n,) S/K where triggered, else 0
    trigger_probability, trigger_probability_se : the mean of the trigger
        weights, an unbiased estimate of the probability that a free window
        triggers, and its standard error (nan for one window), formed as S
        times the mean and error of 1{triggered}/K
    """

    level_V: float
    slope: str
    analog_threshold_V: float | None
    expected_exceedances: float
    codes: np.ndarray
    exceedance_counts: np.ndarray
    envelope_weights: np.ndarray
    triggered: np.ndarray
    trigger_times_s: np.ndarray
    trigger_weights: np.ndarray
    trigger_probability: float
    trigger_probability_se: float


def sample_conditional_triggered_noise(
    frequencies_hz,
    density,
    bins: int,
    period_s: float,
    settings: DigitizerSettings,
    level_V: float | None,
    slope: str,
    n_draws: int,
    generator: np.random.Generator,
    *,
    enabled: bool = False,
    range_from: str = "waveforms",
    t0_s: float = 0.0,
) -> ConditionalTriggerBatch:
    """Edge triggers at the fixed `level_V` [V] with `slope` on `n_draws`
    noise-only windows of `bins` samples every `period_s` [s] of the noise
    spectrum (`frequencies_hz` [Hz], amplitude `density` [V/sqrt(Hz)]),
    drawn on condition that the edge is possible (K >= 1) and weighted S/K.

    Off unless `enabled` is True; only for a real digitizer whose range is
    fixed by the configuration (`range_from` "config", explicit full_scale_V
    and offset_V) and an explicit finite `level_V`: the 5-sigma level set
    from the waveforms (`level_V` None) and a range set from them are
    ValueErrors."""
    if enabled is not True:
        raise ValueError(
            "discrete 1/K conditional sampling is off by default: pass enabled=True, "
            f"got {enabled!r}"
        )
    bits, lsb, offset = require_fixed_range_settings(settings, range_from=range_from)
    if level_V is None:
        raise ValueError(
            "discrete 1/K conditional sampling needs a fixed finite level_V, got "
            "None: the 5-sigma level set from the waveforms is not supported"
        )
    level = finite_real(level_V, "level_V")
    if not isinstance(slope, str) or slope not in {"rising", "falling"}:
        raise ValueError(f"slope {slope!r} is not 'rising' or 'falling'")
    count = strict_int(bins, "bins", minimum=2)
    period = finite_real(period_s, "period_s")
    if period <= 0.0:
        raise ValueError(f"period_s must be finite and positive, got {period_s!r}")
    draws = strict_int(n_draws, "n_draws", minimum=1)
    start = finite_real(t0_s, "t0_s")
    frequencies = real_array(frequencies_hz, "frequencies_hz")
    amplitudes = real_array(density, "density")
    bandwidth_hz = (
        None
        if settings.bandwidth_GHz is None
        else finite_real(settings.bandwidth_GHz, "bandwidth_GHz") * 1e9
    )
    sampled_power = prepare_sampled_power(
        frequencies, amplitudes, settings.response, bandwidth_hz
    )
    threshold = _quantized_analog_threshold(level, slope, settings)
    if threshold is None:
        empty = np.zeros(0)
        return ConditionalTriggerBatch(
            level,
            slope,
            None,
            0.0,
            np.zeros((0, count), dtype=np.int16),
            np.zeros(0, dtype=np.int64),
            empty,
            np.zeros(0, dtype=bool),
            empty.copy(),
            empty.copy(),
            0.0,
            0.0,
        )
    powers = sampled_power(fft_bin_edges(count, period))
    sign = 1.0 if slope == "rising" else -1.0
    sample = sample_conditional_noise_volts(
        powers, count, threshold, draws, generator, sign=sign
    )
    codes, _ = quantize(sample.waveforms, settings)
    volts = to_volts(codes, bits, lsb, offset)
    times = np.full(draws, np.nan)
    for row in range(draws):
        time = first_crossing(volts[row], level, slope, start, period)
        if time is not None:
            times[row] = time
    triggered = np.isfinite(times)
    weights = sample.envelope_weights * triggered
    # S times the mean of 1{triggered}/K: S may be tiny but representable
    share, share_error = weighted_mean_and_se(
        triggered.astype(np.float64), sample.inv_k
    )
    probability = sample.expected_exceedances * share
    error = sample.expected_exceedances * share_error
    return ConditionalTriggerBatch(
        level,
        slope,
        threshold,
        sample.expected_exceedances,
        codes,
        sample.exceedance_counts,
        sample.envelope_weights,
        triggered,
        times,
        weights,
        probability,
        error,
    )
