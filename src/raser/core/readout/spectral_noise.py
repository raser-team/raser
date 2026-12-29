"""Noise of a given spectrum on the time bins of a waveform."""

from collections import OrderedDict
from dataclasses import dataclass
import math
from threading import Lock

import numpy as np
from scipy.fft import irfft, next_fast_len, rfft
from scipy.special import jv

# the record the noise is made on is this many times longer than the waveform,
# so that frequencies far below one over its length are in it
RECORD = 256

_MAX_CACHE_ENTRIES = 16
_MAX_CACHE_BYTES = 64 * 1024 * 1024
_DIRECT_MAX_BINS = 4
_CIRCULANT_MIN_EIG_TOL = -1e-14
_CIRCULANT_COV_TOL = 1e-13
_CHEB_TRUNC_TOL = 1e-15
_CHEB_EIG_TOL = 1e-16


def fft_bin_edges(bins, dt):
    """Edges [Hz] of the extended real FFT, including DC and Nyquist."""
    if bins <= 0 or not np.isfinite(dt) or dt <= 0:
        raise ValueError("Noise synthesis needs positive bins and a finite positive dt")
    nyquist = 0.5 / dt
    half_record = RECORD * bins // 2
    interior = np.arange(0.5, half_record) * (nyquist / half_record)
    return np.concatenate(([0.0], interior, [nyquist]))


def power_spectrum(frequencies_hz, density):
    """Validate a one-sided amplitude spectrum and square its sampled values."""
    frequencies = np.asarray(frequencies_hz, dtype=np.float64)
    values = np.asarray(density, dtype=np.float64)
    if frequencies.ndim != 1 or frequencies.shape != values.shape:
        raise ValueError("Frequencies and density must be equally sized 1-D arrays")
    if (
        frequencies.size < 2
        or not np.isfinite(frequencies).all()
        or frequencies[0] < 0
        or np.any(np.diff(frequencies) <= 0)
    ):
        raise ValueError(
            "A noise spectrum needs increasing non-negative finite frequencies"
        )
    if not np.isfinite(values).all() or np.any(values < 0):
        raise ValueError("Noise density must be finite and non-negative")
    return frequencies, values**2


def band_power(frequencies_hz, power_density, edges_hz, cutoff_hz=np.inf):
    """Integrate a piecewise-linear PSD within each interval of ordered edges."""
    low = max(frequencies_hz[0], edges_hz[0])
    high = min(frequencies_hz[-1], edges_hz[-1], cutoff_hz)
    count = len(edges_hz) - 1
    if low >= high:
        return np.zeros(count)
    # Each segment of the combined grid lies in one FFT bin and one PSD interval.
    spectrum_inner = frequencies_hz[(frequencies_hz > low) & (frequencies_hz < high)]
    bin_inner = edges_hz[(edges_hz > low) & (edges_hz < high)]
    points = np.unique(np.concatenate(([low], bin_inner, spectrum_inner, [high])))
    levels = np.interp(points, frequencies_hz, power_density)
    areas = np.diff(points) * (levels[:-1] / 2 + levels[1:] / 2)
    indices = np.searchsorted(edges_hz, points[:-1], side="right") - 1
    return np.bincount(indices, weights=areas, minlength=count)


def noise_from_spectrum(frequencies_hz, density, bins, dt, generator):
    """One realisation of the noise on `bins` time bins of width dt [s], in
    the unit of the density.

    The noise is stationary and Gaussian. It is made on a record RECORD times
    longer than the waveform, of which the waveform is the beginning: each
    frequency of the record gets the power the spectrum has around it, and
    the constant gets the power below the lowest one, so a waveform carries
    the slow part of the noise as an offset that differs from event to event.

    generator : numpy random Generator.
    """
    frequencies, power_density = power_spectrum(frequencies_hz, density)
    in_band = band_power(frequencies, power_density, fft_bin_edges(bins, dt))
    return noise_from_bin_power(in_band, bins, generator)


def _add_endpoints(
    out: np.ndarray, std_dc: float, std_nyq: float, generator
) -> np.ndarray:
    if std_dc > 0.0:
        out += generator.normal(0.0, std_dc)
    if std_nyq > 0.0:
        nyq = generator.normal(0.0, std_nyq)
        out[0::2] += nyq
        out[1::2] -= nyq
    return out


def _chebyshev_poly(x: np.ndarray, count: int) -> np.ndarray:
    poly = np.empty((count, x.shape[0]), dtype=np.float64)
    poly[0] = 1.0
    if count > 1:
        poly[1] = x
        two_x = 2.0 * x
        for order in range(2, count):
            poly[order] = two_x * poly[order - 1] - poly[order - 2]
    return poly


@dataclass(frozen=True)
class _EndpointPlan:
    """Exact sampler for zero or pure DC/Nyquist spectra."""

    bins: int
    std_dc: float
    std_nyq: float
    nbytes: int = 64

    def draw(self, generator) -> np.ndarray:
        if self.std_dc == 0.0 and self.std_nyq == 0.0:
            return np.zeros(self.bins, dtype=np.float64)
        if self.std_nyq == 0.0:
            return np.full(
                self.bins, generator.normal(0.0, self.std_dc), dtype=np.float64
            )
        return _add_endpoints(
            np.zeros(self.bins, dtype=np.float64), self.std_dc, self.std_nyq, generator
        )


@dataclass(frozen=True)
class _CirculantPlan:
    """Exact circulant-embedding (or tiny direct-record) FFT sampler."""

    bins: int
    fft_len: int
    sigma: np.ndarray
    sqrt_scale: float
    std_dc: float
    std_nyq: float
    nbytes: int

    def draw(self, generator) -> np.ndarray:
        spectrum = generator.normal(0.0, self.sigma) + 1j * generator.normal(
            0.0, self.sigma
        )
        spectrum[0] = generator.normal(0.0, float(self.sigma[0]))
        spectrum[-1] = generator.normal(0.0, float(self.sigma[-1]))
        out = np.asarray(
            irfft(spectrum, n=self.fft_len)[: self.bins], dtype=np.float64
        ).copy()
        out *= self.sqrt_scale
        return _add_endpoints(out, self.std_dc, self.std_nyq, generator)


@dataclass(frozen=True)
class _ChebyshevPlan:
    """Exact spectral-grouped Chebyshev sampler for arbitrary non-negative PSDs."""

    bins: int
    fft_len: int
    active: np.ndarray
    factor: np.ndarray  # (n_act, degree, rank)
    phase: np.ndarray  # (degree, n_act)
    basis: np.ndarray  # (degree, bins)
    sqrt_scale: float
    std_dc: float
    std_nyq: float
    nbytes: int

    def draw(self, generator) -> np.ndarray:
        degree = self.basis.shape[0]
        rank = self.factor.shape[2]
        n_coarse = self.fft_len // 2 + 1
        if self.active.size and rank:
            spectrum = np.zeros((degree, n_coarse), dtype=np.complex128)
            draws = generator.normal(0.0, 1.0, size=(self.active.size, rank, 2))
            coeffs = self.factor @ draws
            complex_coeffs = (coeffs[:, :, 0] + 1j * coeffs[:, :, 1]).T * self.phase
            spectrum[:, self.active] = complex_coeffs
            if self.active[0] == 0:
                spectrum[:, 0] = 2.0 * spectrum[:, 0].real
            if self.active[-1] == n_coarse - 1:
                spectrum[:, -1] = 2.0 * spectrum[:, -1].real
            modes = np.asarray(
                irfft(spectrum, n=self.fft_len, axis=-1), dtype=np.float64
            )
            if self.fft_len >= self.bins:
                out = np.einsum("pm,pm->m", self.basis, modes[:, : self.bins])
            else:
                out = np.empty(self.bins, dtype=np.float64)
                for start in range(0, self.bins, self.fft_len):
                    end = min(start + self.fft_len, self.bins)
                    out[start:end] = np.einsum(
                        "pm,pm->m", self.basis[:, start:end], modes[:, : end - start]
                    )
            out *= self.sqrt_scale
        else:
            out = np.zeros(self.bins, dtype=np.float64)
        return _add_endpoints(out, self.std_dc, self.std_nyq, generator)


_Plan = _EndpointPlan | _CirculantPlan | _ChebyshevPlan


@dataclass(frozen=True)
class _CacheEntry:
    bins: int
    plan: _Plan
    snapshot: np.ndarray
    readonly_ref: np.ndarray | None
    nbytes: int


_CACHE_LOCK = Lock()
_READONLY_CACHE: OrderedDict[tuple[int, int], _CacheEntry] = OrderedDict()
_CONTENT_CACHE: OrderedDict[int, _CacheEntry] = OrderedDict()
_CACHE_SEQ = 0
_CACHE_BYTES = 0


def _even_fast_len(minimum: int) -> int:
    length = int(next_fast_len(max(4, minimum), real=True))
    if length % 2:
        length = int(next_fast_len(length + 1, real=True))
        if length % 2:
            length += 1
    return length


def _try_circulant_plan(
    interior: np.ndarray,
    bins: int,
    record: int,
    sqrt_scale: float,
    std_dc: float,
    std_nyq: float,
) -> _CirculantPlan | None:
    # A wide exact zero stopband (e.g., brickwall filter) causes negative
    # circulant sidelobes; skip the full-record autocovariance FFT for it.
    if np.count_nonzero(interior) < 0.95 * interior.size:
        return None
    spectrum = np.empty(record // 2 + 1, dtype=np.float64)
    spectrum[0] = 0.0
    spectrum[-1] = 0.0
    spectrum[1:-1] = interior * (0.5 * record)
    autocov = np.asarray(irfft(spectrum, n=record), dtype=np.float64)
    r0 = float(autocov[0])
    if not (math.isfinite(r0) and r0 > 0.0):
        return None
    tried: set[int] = set()
    for mult in (2, 4, 8):
        fft_len = _even_fast_len(mult * bins)
        if fft_len >= record // 2 or fft_len in tried:
            continue
        tried.add(fft_len)
        half = fft_len // 2
        row = np.empty(fft_len, dtype=np.float64)
        row[: half + 1] = autocov[: half + 1]
        row[half + 1 :] = autocov[half - 1 : 0 : -1]
        eig = np.asarray(rfft(row).real, dtype=np.float64)
        eig_min, eig_max = float(np.min(eig)), float(np.max(eig))
        if eig_min < _CIRCULANT_MIN_EIG_TOL * eig_max:
            continue
        if eig_min < 0.0:
            eig = np.maximum(eig, 0.0)
            check = np.asarray(irfft(eig, n=fft_len)[:bins], dtype=np.float64)
            if float(np.max(np.abs(check - autocov[:bins]))) > _CIRCULANT_COV_TOL * r0:
                continue
        sigma = np.sqrt((0.5 * fft_len) * eig)
        sigma[0] = math.sqrt(fft_len * float(eig[0]))
        sigma[-1] = math.sqrt(fft_len * float(eig[-1]))
        return _CirculantPlan(
            bins, fft_len, sigma, sqrt_scale, std_dc, std_nyq, sigma.nbytes
        )
    return None


def _choose_chebyshev_fft_len(bins: int, record: int) -> tuple[int, bool]:
    target = max(4, bins) if bins <= 32 else max(16, bins // 4)
    divisors = (bins, 2 * bins) if bins <= 32 else (bins // 4, bins // 2, bins, 2 * bins)
    for candidate in divisors:
        if (
            candidate >= 4
            and candidate % 2 == 0
            and record % candidate == 0
            and (record // candidate) % 2 == 0
            and candidate == int(next_fast_len(candidate, real=True))
        ):
            return candidate, True
    return _even_fast_len(target), False


def _chebyshev_transform_matrix(theta_max: float, degree: int) -> np.ndarray:
    """Real matrix G with a_p(theta_max * xi) = sum_j G[p, j] T_j(xi) on [-1, 1]."""
    nodes_n = degree + 4
    angles = (np.arange(nodes_n, dtype=np.float64) + 0.5) * (math.pi / nodes_n)
    theta = theta_max * np.cos(angles)
    values = np.empty((degree, nodes_n), dtype=np.float64)
    values[0] = jv(0, theta)
    for p in range(1, degree):
        values[p] = 2.0 * jv(p, theta)
    cos_mat = np.cos(np.arange(degree, dtype=np.float64)[:, None] * angles[None, :])
    transform = (2.0 / nodes_n) * np.einsum("pk,jk->pj", values, cos_mat)
    transform[:, 0] *= 0.5
    return transform


def _chebyshev_moments(
    interior: np.ndarray, record: int, fft_len: int, n_moments: int, divisible: bool
) -> tuple[np.ndarray, np.ndarray]:
    if divisible:
        block = record // fft_len
        half_block = block // 2
        n_coarse = fft_len // 2 + 1
        padded = np.zeros(n_coarse * block, dtype=np.float64)
        padded[half_block + 1 : half_block + record // 2] = interior
        blocks = padded.reshape(n_coarse, block)
        active = np.flatnonzero(np.any(blocks > 0.0, axis=1))
        if active.size == 0:
            return active, np.empty((n_moments, 0), dtype=np.float64)
        xi = (2.0 * np.arange(-half_block, half_block, dtype=np.float64)) / float(block)
        poly = _chebyshev_poly(xi, n_moments)
        return active, np.einsum("qr,sr->sq", blocks[active], poly)

    nonzero = np.flatnonzero(interior > 0.0)
    if nonzero.size == 0:
        return np.empty(0, dtype=np.int64), np.empty((n_moments, 0), dtype=np.float64)
    bins_k = nonzero + 1
    weights = interior[nonzero]
    coarse = (2 * bins_k * fft_len + record) // (2 * record)
    xi = (2 * (bins_k * fft_len - coarse * record)).astype(np.float64) / float(record)
    change = np.empty(coarse.size, dtype=bool)
    change[0] = True
    change[1:] = coarse[1:] != coarse[:-1]
    starts = np.flatnonzero(change)
    active = coarse[starts]
    moments = np.empty((n_moments, active.size), dtype=np.float64)
    prev2 = np.ones_like(xi)
    moments[0] = np.add.reduceat(weights, starts)
    if n_moments > 1:
        prev1 = xi
        moments[1] = np.add.reduceat(weights * prev1, starts)
        two_xi = 2.0 * xi
        for s in range(2, n_moments):
            curr = two_xi * prev1 - prev2
            moments[s] = np.add.reduceat(weights * curr, starts)
            prev2, prev1 = prev1, curr
    return active, moments


def _build_chebyshev_plan(
    interior: np.ndarray,
    bins: int,
    record: int,
    sqrt_scale: float,
    std_dc: float,
    std_nyq: float,
) -> _ChebyshevPlan:
    fft_len, divisible = _choose_chebyshev_fft_len(bins, record)
    theta_max = math.pi * (bins - 1) / (2.0 * fft_len)
    degree = next(
        d for d in range(2, 128) if 2.0 * abs(float(jv(d, theta_max))) < _CHEB_TRUNC_TOL
    )
    active, moments = _chebyshev_moments(
        interior, record, fft_len, 2 * degree - 1, divisible
    )
    if active.size:
        bin_scale = moments[0]
        norm_moments = (moments / bin_scale[None, :]).T
        idx = np.arange(degree)
        hankel = 0.5 * (
            norm_moments[:, idx[:, None] + idx[None, :]]
            + norm_moments[:, np.abs(idx[:, None] - idx[None, :])]
        )
        transform = _chebyshev_transform_matrix(theta_max, degree)
        cov = np.einsum(
            "qpk,rk->qpr", np.einsum("pj,qjk->qpk", transform, hankel), transform
        )
        cov = 0.5 * (cov + np.swapaxes(cov, -1, -2))
        evals, evecs = np.linalg.eigh(cov)
        evals = np.maximum(evals, 0.0)
        rank = int(np.max(np.sum(evals > (_CHEB_EIG_TOL * evals[:, -1:]), axis=1)))
        scaled = np.sqrt(evals[:, None, degree - rank :]) * np.sqrt(bin_scale)[
            :, None, None
        ]
        factor = np.ascontiguousarray(evecs[:, :, degree - rank :] * scaled)
        shift = (0.5 * fft_len) * np.exp(
            -1j * (math.pi * (bins - 1) / fft_len) * active.astype(np.float64)
        )
        phase = ((1j) ** np.arange(degree))[:, None] * shift[None, :]
    else:
        factor = np.empty((0, degree, 0), dtype=np.float64)
        phase = np.empty((degree, 0), dtype=np.complex128)

    basis = _chebyshev_poly(np.linspace(-1.0, 1.0, bins), degree)
    nbytes = factor.nbytes + phase.nbytes + basis.nbytes + active.nbytes
    return _ChebyshevPlan(
        bins, fft_len, active, factor, phase, basis, sqrt_scale, std_dc, std_nyq, nbytes
    )


def _validate_inputs(in_band, bins) -> tuple[np.ndarray, int]:
    if isinstance(bins, (bool, np.bool_)) or not isinstance(bins, (int, np.integer)):
        raise ValueError(f"bins must be a positive integer, got {bins!r}")
    count = int(bins)
    if count <= 0:
        raise ValueError(f"bins must be a positive integer, got {bins!r}")
    if np.iscomplexobj(in_band):
        raise ValueError("in_band must be real-valued")
    values = np.asarray(in_band, dtype=np.float64)
    expected = RECORD * count // 2 + 1
    if values.ndim != 1 or values.shape[0] != expected:
        raise ValueError(
            f"in_band has shape {values.shape}, expected ({expected},) for {count} bins"
        )
    if not np.all(np.isfinite(values)) or np.any(values < 0.0):
        raise ValueError("in_band must be finite and non-negative")
    return values, count


def _build_plan(values: np.ndarray, bins: int) -> _Plan:
    record = RECORD * bins
    scale_all = float(np.max(values))
    if scale_all == 0.0:
        return _EndpointPlan(bins=bins, std_dc=0.0, std_nyq=0.0)
    if bins <= _DIRECT_MAX_BINS:
        normalized = values / scale_all
        sigma = (0.5 * record) * np.sqrt(normalized)
        sigma[0] = record * math.sqrt(float(normalized[0]))
        sigma[-1] = record * math.sqrt(float(normalized[-1]))
        return _CirculantPlan(
            bins, record, sigma, math.sqrt(scale_all), 0.0, 0.0, sigma.nbytes
        )

    std_dc, std_nyq = math.sqrt(float(values[0])), math.sqrt(float(values[-1]))
    interior_raw = values[1:-1]
    scale_int = float(np.max(interior_raw))
    if scale_int == 0.0:
        return _EndpointPlan(bins=bins, std_dc=std_dc, std_nyq=std_nyq)

    interior = interior_raw / scale_int
    sqrt_scale = math.sqrt(scale_int)
    circulant = _try_circulant_plan(
        interior, bins, record, sqrt_scale, std_dc, std_nyq
    )
    if circulant is not None:
        return circulant
    return _build_chebyshev_plan(interior, bins, record, sqrt_scale, std_dc, std_nyq)


def _evict_cache() -> None:
    global _CACHE_BYTES
    while (len(_READONLY_CACHE) + len(_CONTENT_CACHE)) > _MAX_CACHE_ENTRIES or (
        _CACHE_BYTES > _MAX_CACHE_BYTES
        and (len(_READONLY_CACHE) + len(_CONTENT_CACHE)) > 1
    ):
        _, dropped = (
            _CONTENT_CACHE.popitem(last=False)
            if _CONTENT_CACHE
            else _READONLY_CACHE.popitem(last=False)
        )
        _CACHE_BYTES -= dropped.nbytes


def _lookup_content_cache(values: np.ndarray, count: int) -> _Plan | None:
    mid = values.shape[0] // 2
    v0, vm, v1 = float(values[0]), float(values[mid]), float(values[-1])
    for seq, entry in reversed(list(_CONTENT_CACHE.items())):
        snap = entry.snapshot
        if (
            entry.bins == count
            and snap.shape == values.shape
            and float(snap[0]) == v0
            and float(snap[mid]) == vm
            and float(snap[-1]) == v1
            and np.array_equal(snap, values)
        ):
            _CONTENT_CACHE.move_to_end(seq)
            return entry.plan
    return None


def _cache_readonly(array: np.ndarray, count: int, plan: _Plan) -> None:
    global _CACHE_BYTES
    entry_bytes = plan.nbytes + array.nbytes
    _READONLY_CACHE[(id(array), count)] = _CacheEntry(
        count, plan, array, array, entry_bytes
    )
    _CACHE_BYTES += entry_bytes
    _evict_cache()


def _get_plan(in_band, bins) -> _Plan:
    global _CACHE_SEQ, _CACHE_BYTES
    valid_bins = isinstance(bins, (int, np.integer)) and not isinstance(
        bins, (bool, np.bool_)
    )
    is_f64_1d = (
        valid_bins
        and isinstance(in_band, np.ndarray)
        and in_band.dtype == np.float64
        and in_band.ndim == 1
        and in_band.size > 0
    )
    is_immutable = is_f64_1d and in_band.base is None and not in_band.flags.writeable

    if is_immutable:
        ro_key = (id(in_band), int(bins))
        with _CACHE_LOCK:
            entry = _READONLY_CACHE.get(ro_key)
            if entry is not None and entry.readonly_ref is in_band:
                _READONLY_CACHE.move_to_end(ro_key)
                return entry.plan
    elif is_f64_1d and int(bins) > 0:
        count = int(bins)
        if in_band.shape[0] == RECORD * count // 2 + 1:
            with _CACHE_LOCK:
                hit = _lookup_content_cache(in_band, count)
                if hit is not None:
                    return hit

    values, count = _validate_inputs(in_band, bins)
    with _CACHE_LOCK:
        if is_immutable:
            ro_key = (id(in_band), count)
            entry = _READONLY_CACHE.get(ro_key)
            if entry is not None and entry.readonly_ref is in_band:
                _READONLY_CACHE.move_to_end(ro_key)
                return entry.plan

        hit = _lookup_content_cache(values, count)
        if hit is not None:
            if is_immutable:
                _cache_readonly(in_band, count, hit)
            return hit

        plan = _build_plan(values, count)
        if is_immutable:
            _cache_readonly(in_band, count, plan)
        else:
            snapshot = values.copy()
            entry_bytes = plan.nbytes + snapshot.nbytes
            _CACHE_SEQ += 1
            _CONTENT_CACHE[_CACHE_SEQ] = _CacheEntry(
                count, plan, snapshot, None, entry_bytes
            )
            _CACHE_BYTES += entry_bytes
            _evict_cache()
        return plan


def noise_from_bin_power(in_band, bins, generator):
    """Draw a waveform from the one-sided FFT bin powers of an extended record."""
    return _get_plan(in_band, bins).draw(generator)
