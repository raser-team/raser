import numpy as np
import pytest

from raser.core.readout.spectral_noise import (
    band_power,
    fft_bin_edges,
    noise_from_spectrum,
    power_spectrum,
)

DT_S = 1e-11
BINS = 200  # a 2 ns waveform


def _events(frequencies_hz, density, count):
    generator = np.random.default_rng(7)
    return np.array(
        [
            noise_from_spectrum(frequencies_hz, density, BINS, DT_S, generator)
            for _ in range(count)
        ]
    )


def test_seeded_noise_keeps_only_the_requested_samples():
    args = ([0.0, 0.5 / DT_S], [1e-5, 1e-5], BINS, DT_S)
    trace = noise_from_spectrum(*args, np.random.default_rng(7))
    repeat = noise_from_spectrum(*args, np.random.default_rng(7))

    assert trace.base is None
    assert trace.size == BINS
    np.testing.assert_array_equal(trace, repeat)


def test_white_spectrum_gives_its_rms():
    # 1e-5 / sqrt(Hz) up to the highest frequency of the bins, 50 GHz
    highest_hz = 0.5 / DT_S
    events = _events([0.0, highest_hz], [1e-5, 1e-5], 400)

    assert events.std() == pytest.approx(1e-5 * np.sqrt(highest_hz), rel=0.02)
    # white noise: neighbouring bins have nothing to do with one another
    neighbours = np.mean(events[:, 1:] * events[:, :-1]) / events.var()
    assert abs(neighbours) < 0.02


def test_spectrum_strictly_above_nyquist_gives_no_noise():
    nyquist = 1.0 / (2 * DT_S)
    edges = fft_bin_edges(BINS, DT_S)
    assert edges[-1] == nyquist
    # The entire band would have fallen into the old, unclamped Nyquist bin.
    width = edges[-1] - edges[-2]
    events = _events([np.nextafter(nyquist, np.inf), nyquist + width], [1e-5] * 2, 4)
    assert np.var(events) == 0
    assert not np.any(events)


def test_narrow_band_power_survives_a_large_lower_frequency_contribution():
    frequencies, power = power_spectrum([0, 1, 1.000001, 2], [1e8, 1e8, 1, 1])
    result = band_power(frequencies, power, np.array([0, 1.000001, 2]))
    assert result[0] >= 1e16
    assert result[1] == pytest.approx(0.999999, rel=0, abs=1e-15)


def test_bin_integrates_the_local_slope_of_the_power_density():
    frequencies, power = power_spectrum([1, 3], [0, 2])
    result = band_power(frequencies, power, np.array([0, 2, 3, 4]))
    np.testing.assert_array_equal(result, [1, 3, 0])


def test_noise_slower_than_the_waveform_is_an_offset_of_each_event():
    # 1e-3 / sqrt(Hz) between 10 and 100 kHz: a period is five thousand
    # waveforms and more, longer than the record the noise is made on
    events = _events([1e4, 1e5], [1e-3, 1e-3], 2000)

    rms = 1e-3 * np.sqrt(9e4)
    assert events.mean(axis=1).std() == pytest.approx(rms, rel=0.05)
    # within one waveform it does not move
    assert np.median(events.std(axis=1)) < 0.01 * rms


def test_noise_does_not_repeat_with_the_length_of_the_waveform():
    # 1e-5 / sqrt(Hz) between 0.3 and 0.7 GHz, around one over the 2 ns of the
    # waveform: its two ends, 1.99 ns apart, are correlated by
    # cos(2 pi 0.5 GHz 1.99 ns) sinc(0.4 GHz 1.99 ns) = 0.24, not by 1
    events = _events([0.3e9, 0.7e9], [1e-5, 1e-5], 2000)

    ends = np.mean(events[:, 0] * events[:, -1]) / events.var()
    assert ends == pytest.approx(0.24, abs=0.08)


def test_noise_around_one_frequency_swings_at_it():
    # 1e-5 / sqrt(Hz) between 4.5 and 5.5 GHz: ten periods in a waveform
    events = _events([4.5e9, 5.5e9], [1e-5, 1e-5], 400)

    assert events.std() == pytest.approx(1e-5 * np.sqrt(1e9), rel=0.05)
    # half a period later the noise is the opposite
    half_period = round(0.5 / 5e9 / DT_S)
    opposite = np.mean(events[:, half_period:] * events[:, :-half_period])
    assert opposite / events.var() == pytest.approx(-0.98, abs=0.05)


def _exact_autocorrelation(in_band, bins):
    from scipy.fft import irfft

    from raser.core.readout.spectral_noise import RECORD

    record = RECORD * bins
    values = np.asarray(in_band, dtype=np.float64)
    scale = float(np.max(values))
    if scale == 0.0:
        return 0.0, np.zeros(bins, dtype=np.float64)
    spec = (values / scale) * record
    spec[1:-1] *= 0.5
    raw = np.asarray(irfft(spec, n=record)[:bins], dtype=np.float64)
    r0_scaled = float(raw[0])
    return scale * r0_scaled, raw / r0_scaled


def _exact_autocovariance(in_band, bins):
    variance, corr = _exact_autocorrelation(in_band, bins)
    return corr * variance


def _plan_row_covariance(plan, row, *, include_dc=True):
    from scipy.fft import irfft

    from raser.core.readout.spectral_noise import (
        _ChebyshevPlan,
        _CirculantPlan,
        _EndpointPlan,
    )

    bins = plan.bins
    lags = np.abs(np.arange(bins) - row)
    dc = plan.std_dc**2 if include_dc else 0.0
    if isinstance(plan, _EndpointPlan):
        return dc + (plan.std_nyq**2) * ((-1.0) ** lags)
    if isinstance(plan, _CirculantPlan):
        eig = np.empty_like(plan.sigma)
        eig[0] = (plan.sigma[0] ** 2) / plan.fft_len
        eig[-1] = (plan.sigma[-1] ** 2) / plan.fft_len
        eig[1:-1] = (2.0 * plan.sigma[1:-1] ** 2) / plan.fft_len
        autocov = np.asarray(irfft(eig, n=plan.fft_len)[:bins], dtype=np.float64)
        return (
            (plan.sqrt_scale**2) * autocov[lags]
            + dc
            + (plan.std_nyq**2) * ((-1.0) ** lags)
        )
    assert isinstance(plan, _ChebyshevPlan)
    n_coarse = plan.fft_len // 2 + 1
    degree = plan.basis.shape[0]
    rank = plan.factor.shape[2]
    cov_q = np.zeros((n_coarse, degree, degree), dtype=np.float64)
    if plan.active.size and rank:
        cov_q[plan.active] = np.einsum("qpr,qsr->qps", plan.factor, plan.factor)
    ip = (1j) ** np.arange(degree)
    wa = plan.basis[:, row] * ip
    mq = np.einsum("p,qpr->qr", wa, cov_q)
    q_idx = np.arange(n_coarse, dtype=np.float64)
    freq = (
        mq.T
        * np.exp(1j * (2.0 * np.pi * row / plan.fft_len) * q_idx)[None, :]
        * np.conj(ip)[:, None]
    )
    z = np.conj(freq) * (0.5 * plan.fft_len)
    z[:, 0] = 2.0 * z[:, 0].real
    z[:, -1] = 2.0 * z[:, -1].real
    modes = np.asarray(irfft(z, n=plan.fft_len, axis=-1), dtype=np.float64)
    if plan.fft_len >= bins:
        cov = np.einsum("pb,pb->b", plan.basis, modes[:, :bins])
    else:
        cov = np.empty(bins, dtype=np.float64)
        for start in range(0, bins, plan.fft_len):
            end = min(start + plan.fft_len, bins)
            cov[start:end] = np.einsum(
                "pb,pb->b", plan.basis[:, start:end], modes[:, : end - start]
            )
    return (plan.sqrt_scale**2) * cov + dc + (plan.std_nyq**2) * ((-1.0) ** lags)


def test_accelerated_plans_match_exact_extended_autocovariance_across_all_lags():
    from raser.core.readout.spectral_noise import (
        RECORD,
        _ChebyshevPlan,
        _CirculantPlan,
        _EndpointPlan,
        noise_from_bin_power,
        prepare_noise_plan,
    )

    # 1. Smooth 1/f + white + rolloff -> Circulant plan
    freqs = np.geomspace(1e3, 0.5 / DT_S, 400)
    dens = 1e-8 * np.sqrt(1.0 + 1e7 / freqs) / np.sqrt(1.0 + (freqs / 3e9) ** 2)
    grid, psd = power_spectrum(freqs, dens)
    ib_smooth = band_power(grid, psd, fft_bin_edges(256, DT_S))

    # 2. Brickwall cutoff on divisible (200) and prime (149) bin counts -> Chebyshev plan
    ib_bw_div = band_power(grid, psd, fft_bin_edges(200, DT_S), cutoff_hz=6e9)
    ib_bw_prime = band_power(grid, psd, fft_bin_edges(149, DT_S), cutoff_hz=6e9)

    # 3. Extreme DC + small AC dynamic range (1e16 ratio)
    ib_huge_dc = np.full(RECORD * 64 // 2 + 1, 1.0)
    ib_huge_dc[0] = 1e16

    # 4. Single interior spectral line (including subnormal power 2^-1074)
    ib_line = np.zeros(RECORD * 64 // 2 + 1)
    ib_line[85] = 1.0
    ib_sub = np.zeros(RECORD * 64 // 2 + 1)
    ib_sub[85] = np.nextafter(0.0, 1.0)

    # 5. Pure DC (short and long) and pure Nyquist
    ib_dc_short = np.zeros(RECORD * 10 // 2 + 1)
    ib_dc_short[0] = 4.0
    ib_dc = np.zeros(RECORD * 64 // 2 + 1)
    ib_dc[0] = 4.0
    ib_nyq = np.zeros(RECORD * 64 // 2 + 1)
    ib_nyq[-1] = 9.0

    cases = [
        ("smooth_256", ib_smooth, 256, _CirculantPlan),
        ("bw_div_200", ib_bw_div, 200, _ChebyshevPlan),
        ("bw_prime_149", ib_bw_prime, 149, _ChebyshevPlan),
        ("huge_dc_64", ib_huge_dc, 64, _CirculantPlan),
        ("line_64", ib_line, 64, _ChebyshevPlan),
        ("subnormal_64", ib_sub, 64, _ChebyshevPlan),
        ("pure_dc_10", ib_dc_short, 10, _EndpointPlan),
        ("pure_dc_64", ib_dc, 64, _EndpointPlan),
        ("pure_nyq_64", ib_nyq, 64, _EndpointPlan),
    ]
    for label, in_band, bins, expected_type in cases:
        plan = prepare_noise_plan(in_band, bins)
        assert isinstance(plan, expected_type), f"{label}: got {type(plan).__name__}"
        if isinstance(plan, _CirculantPlan):
            assert not plan.sigma.flags.writeable
        elif isinstance(plan, _ChebyshevPlan):
            for arr in (plan.active, plan.factor, plan.phase, plan.basis):
                assert not arr.flags.writeable
        ref = _exact_autocovariance(in_band, bins)
        for row in (0, bins // 3, bins - 1):
            actual = _plan_row_covariance(plan, row)
            expected = ref[np.abs(np.arange(bins) - row)]
            rel_err = float(np.max(np.abs(actual - expected)) / ref[0])
            assert rel_err < 1e-12, f"{label} row={row}: rel_err={rel_err:.2e}"
        draw = noise_from_bin_power(plan, bins, np.random.default_rng(11))
        assert draw.shape == (bins,) and draw.dtype == np.float64 and draw.base is None
        assert np.all(np.isfinite(draw))

    # Huge DC + small AC must keep full precision on the AC part independently of DC.
    diff_plan = prepare_noise_plan(ib_huge_dc, 64)
    c0_ac = _plan_row_covariance(diff_plan, 0, include_dc=False)
    ac_ref = _exact_autocovariance(np.concatenate(([0.0], ib_huge_dc[1:])), 64)
    np.testing.assert_allclose(c0_ac, ac_ref, rtol=1e-12, atol=1e-12 * ac_ref[0])


class _UnitVectorGenerator:
    """Stub generator injecting a single standard-normal basis vector e_j."""

    def __init__(self, active_index: int | None):
        self._active = active_index
        self.cursor = 0

    def normal(self, loc=0.0, scale=1.0, size=None):
        scale_arr = np.asarray(scale, dtype=np.float64)
        loc_arr = np.asarray(loc, dtype=np.float64)
        if size is None:
            shape = np.broadcast_shapes(loc_arr.shape, scale_arr.shape)
        else:
            shape = (size,) if isinstance(size, int) else tuple(size)
        count = int(np.prod(shape, dtype=np.int64)) if shape else 1
        out = np.zeros(count, dtype=np.float64)
        if self._active is not None:
            offset = self._active - self.cursor
            if 0 <= offset < count:
                out[offset] = 1.0
        self.cursor += count
        if not shape:
            return float(loc_arr + scale_arr * out[0])
        return np.broadcast_to(loc_arr, shape) + np.broadcast_to(
            scale_arr, shape
        ) * out.reshape(shape)


def _exact_draw_linear_map(plan) -> np.ndarray:
    probe = _UnitVectorGenerator(None)
    zero_out = plan.draw(probe)
    np.testing.assert_array_equal(zero_out, np.zeros(plan.bins, dtype=np.float64))
    n_draws = probe.cursor
    columns = np.empty((plan.bins, n_draws), dtype=np.float64)
    for col in range(n_draws):
        stub = _UnitVectorGenerator(col)
        columns[:, col] = plan.draw(stub)
        assert stub.cursor == n_draws
    return columns


def test_draw_linear_map_reproduces_exact_toeplitz_covariance():
    from raser.core.readout.spectral_noise import (
        RECORD,
        _ChebyshevPlan,
        _CirculantPlan,
        _EndpointPlan,
        prepare_noise_plan,
    )

    freqs = np.geomspace(1e3, 0.5 / DT_S, 300)
    dens = 1e-8 * np.sqrt(1.0 + 1e7 / freqs) / np.sqrt(1.0 + (freqs / 3e9) ** 2)
    grid, psd = power_spectrum(freqs, dens)

    ib_direct = band_power(grid, psd, fft_bin_edges(16, DT_S), cutoff_hz=6e9)
    ib_smooth = band_power(grid, psd, fft_bin_edges(64, DT_S))
    ib_bw_div = band_power(grid, psd, fft_bin_edges(64, DT_S), cutoff_hz=6e9)
    ib_bw_prime = band_power(grid, psd, fft_bin_edges(73, DT_S), cutoff_hz=6e9)

    ib_huge_dc = np.full(RECORD * 64 // 2 + 1, 1.0)
    ib_huge_dc[0] = 1e16

    ib_boundary = np.zeros(RECORD * 64 // 2 + 1)
    ib_boundary[1] = 2.0  # coarse bin q = 0
    ib_boundary[-2] = 3.0  # coarse bin q = fft_len // 2
    ib_boundary[0] = 0.5
    ib_boundary[-1] = 0.25

    ib_sub = np.zeros(RECORD * 64 // 2 + 1)
    ib_sub[85] = np.nextafter(0.0, 1.0)

    ib_ep = np.zeros(RECORD * 64 // 2 + 1)
    ib_ep[0] = 4.0
    ib_ep[-1] = 9.0

    cases = [
        ("direct_16", ib_direct, 16, _CirculantPlan),
        ("smooth_64", ib_smooth, 64, _CirculantPlan),
        ("huge_dc_64", ib_huge_dc, 64, _CirculantPlan),
        ("bw_div_64", ib_bw_div, 64, _ChebyshevPlan),
        ("bw_prime_73", ib_bw_prime, 73, _ChebyshevPlan),
        ("boundary_64", ib_boundary, 64, _ChebyshevPlan),
        ("subnormal_64", ib_sub, 64, _ChebyshevPlan),
        ("endpoints_64", ib_ep, 64, _EndpointPlan),
    ]
    for label, in_band, bins, expected_type in cases:
        plan = prepare_noise_plan(in_band, bins)
        assert isinstance(plan, expected_type), f"{label}: got {type(plan).__name__}"
        matrix_a = _exact_draw_linear_map(plan)
        variance, corr = _exact_autocorrelation(in_band, bins)
        norm_a = matrix_a / np.sqrt(variance)
        actual_corr = np.einsum("ik,jk->ij", norm_a, norm_a)
        idx = np.arange(bins)
        expected_corr = corr[np.abs(idx[:, None] - idx[None, :])]
        rel_err = float(np.max(np.abs(actual_corr - expected_corr)))
        assert rel_err < 1e-12, f"{label}: max|A A^T - T(R)| / R[0] = {rel_err:.2e}"


def test_chebyshev_symmetric_root_is_invariant_to_eigenvector_signs_and_degeneracy(
    monkeypatch,
):
    from scipy.linalg import eigh as scipy_eigh

    from raser.core.readout import spectral_noise as sn

    # 1. Construct a 3-line spectrum inside coarse bin q = 1 whose Chebyshev
    # covariance has an exact multiplicity-2 nonzero eigenvalue plus a
    # multi-dimensional nullspace, so both nonzero and zero degenerate
    # subspaces are exercised.
    bins = 64
    record = sn.RECORD * bins
    fft_len, divisible = sn._choose_chebyshev_fft_len(bins, record)
    assert divisible
    block = record // fft_len
    theta_max = np.pi * (bins - 1) / (2.0 * fft_len)
    degree = next(
        d
        for d in range(2, 128)
        if 2.0 * abs(float(sn.jv(d, theta_max))) < sn._CHEB_TRUNC_TOL
    )
    transform = sn._chebyshev_transform_matrix(theta_max, degree)
    best = None
    for cand in range(1, block // 2):
        xi_1 = (2.0 * cand) / float(block)
        poly_col = sn._chebyshev_poly(np.array([xi_1]), degree)[:, 0]
        vec_plus = np.einsum("pj,j->p", transform, poly_col)
        e_sq = float(np.dot(vec_plus[0::2], vec_plus[0::2]))
        o_sq = float(np.dot(vec_plus[1::2], vec_plus[1::2]))
        e0_sq = float(vec_plus[0] ** 2)
        if o_sq > e_sq > e0_sq and (best is None or o_sq - e_sq > best[0]):
            best = (o_sq - e_sq, cand, e_sq, o_sq, e0_sq)
    assert best is not None
    _, offset, e_sq, o_sq, e0_sq = best
    w_0 = 2.0 * o_sq * (o_sq - e_sq) / (o_sq - (e_sq - e0_sq))
    assert w_0 > 0.0

    in_band_deg = np.zeros(record // 2 + 1, dtype=np.float64)
    center = block
    in_band_deg[center] = w_0
    in_band_deg[center - offset] = 1.0
    in_band_deg[center + offset] = 1.0

    # 2. Also include a realistic brickwall spectrum on a prime bin count.
    freqs = np.geomspace(1e3, 0.5 / DT_S, 300)
    dens = 1e-8 * np.sqrt(1.0 + 1e7 / freqs) / np.sqrt(1.0 + (freqs / 3e9) ** 2)
    grid, psd = power_spectrum(freqs, dens)
    in_band_bw = band_power(grid, psd, fft_bin_edges(149, DT_S), cutoff_hz=6e9)

    real_eigh = np.linalg.eigh
    saw_nonzero_deg = False

    def rotated_and_flipped_eigh(matrix):
        nonlocal saw_nonzero_deg
        evals, evecs = real_eigh(matrix)
        perturbed = evecs.copy()
        rng = np.random.default_rng(12345)
        # Flip eigenvector column signs across every batch entry.
        signs = rng.choice([-1.0, 1.0], size=perturbed.shape[:-1])
        perturbed *= signs[:, None, :]
        # Apply arbitrary orthogonal rotations inside every degenerate cluster
        # whose square-root eigenvalues match (both exact nonzero multiplicity
        # >= 2 and the non-positive nullspace).
        rotated_nonzero_deg = False
        for q in range(evals.shape[0]):
            vals = evals[q]
            roots = np.sqrt(np.maximum(vals, 0.0))
            root_scale = max(float(np.max(roots)), 1.0)
            i = 0
            while i < vals.size:
                j = i + 1
                while j < vals.size and abs(roots[j] - roots[i]) <= 1e-13 * root_scale:
                    j += 1
                if j - i >= 2:
                    q_mat, _ = np.linalg.qr(rng.normal(size=(j - i, j - i)))
                    perturbed[q, :, i:j] = np.einsum(
                        "ik,kj->ij", perturbed[q, :, i:j], q_mat
                    )
                    if roots[i] > 1e-12 * root_scale:
                        rotated_nonzero_deg = True
                i = j
        # Confirm the perturbed eigenpairs still reconstruct the exact matrix.
        reconstructed = np.einsum("qik,qk,qjk->qij", perturbed, evals, perturbed)
        np.testing.assert_allclose(reconstructed, matrix, rtol=1e-12, atol=1e-12)
        saw_nonzero_deg |= rotated_nonzero_deg
        return evals, perturbed

    def scipy_evd_eigh(matrix):
        n_q, dim, _ = matrix.shape
        evals = np.empty((n_q, dim), dtype=np.float64)
        evecs = np.empty((n_q, dim, dim), dtype=np.float64)
        for q in range(n_q):
            evals[q], evecs[q] = scipy_eigh(matrix[q], driver="evd")
        return evals, evecs

    ib_bw_1600 = band_power(grid, psd, fft_bin_edges(1600, 62.5e-12), cutoff_hz=6e9)

    for label, in_band, count, expect_nonzero_deg, lapack_tol in [
        ("degenerate_3line_64", in_band_deg, bins, True, 1e-7),
        ("brickwall_prime_149", in_band_bw, 149, False, 1e-11),
        ("brickwall_1600", ib_bw_1600, 1600, False, 1e-11),
    ]:
        baseline_plan = sn.prepare_noise_plan(in_band, count)
        assert isinstance(baseline_plan, sn._ChebyshevPlan)
        baseline_draw = baseline_plan.draw(np.random.default_rng(77))
        sigma = float(np.sqrt(np.sum(in_band)))

        saw_nonzero_deg = False
        with monkeypatch.context() as mp:
            mp.setattr(np.linalg, "eigh", rotated_and_flipped_eigh)
            perturbed_plan = sn.prepare_noise_plan(in_band, count)
        if expect_nonzero_deg:
            assert saw_nonzero_deg
        perturbed_draw = perturbed_plan.draw(np.random.default_rng(77))
        diff = float(np.max(np.abs(perturbed_draw - baseline_draw)) / sigma)
        assert diff < 1e-12, f"{label} rotated/flipped diff={diff:.2e} sigma"

        with monkeypatch.context() as mp:
            mp.setattr(np.linalg, "eigh", scipy_evd_eigh)
            scipy_plan = sn.prepare_noise_plan(in_band, count)
        scipy_draw = scipy_plan.draw(np.random.default_rng(77))
        scipy_diff = float(np.max(np.abs(scipy_draw - baseline_draw)) / sigma)
        assert scipy_diff < lapack_tol, f"{label} scipy evd diff={scipy_diff:.2e} sigma"


def test_mutable_in_band_changes_are_never_masked_by_cache():
    from raser.core.readout.spectral_noise import RECORD, noise_from_bin_power

    bins = 64
    # Case 1: plain writable array mutated in place.
    powers = np.full(RECORD * bins // 2 + 1, 1e-6, dtype=np.float64)
    first = noise_from_bin_power(powers, bins, np.random.default_rng(5))
    powers *= 1e4
    scaled = noise_from_bin_power(powers, bins, np.random.default_rng(5))
    np.testing.assert_allclose(scaled, 100.0 * first, rtol=1e-12)
    powers[10] = -1.0
    with pytest.raises(ValueError, match="non-negative"):
        noise_from_bin_power(powers, bins, np.random.default_rng(5))
    powers[10] = np.nan
    with pytest.raises(ValueError, match="finite"):
        noise_from_bin_power(powers, bins, np.random.default_rng(5))

    # Case 2: writable view created before freezing the owning array.
    owner = np.full(RECORD * bins // 2 + 1, 1e-6, dtype=np.float64)
    writable_view = owner.view()
    owner.flags.writeable = False
    base_a = noise_from_bin_power(owner, bins, np.random.default_rng(5))
    writable_view *= 1e4
    scaled_a = noise_from_bin_power(owner, bins, np.random.default_rng(5))
    np.testing.assert_allclose(scaled_a, 100.0 * base_a, rtol=1e-12)
    writable_view[10] = -1.0
    with pytest.raises(ValueError, match="non-negative"):
        noise_from_bin_power(owner, bins, np.random.default_rng(5))
    writable_view[10] = np.nan
    with pytest.raises(ValueError, match="finite"):
        noise_from_bin_power(owner, bins, np.random.default_rng(5))

    # Case 3: owning array frozen, later re-enabled, mutated, and re-frozen.
    toggled = np.full(RECORD * bins // 2 + 1, 1e-6, dtype=np.float64)
    toggled.flags.writeable = False
    base_b = noise_from_bin_power(toggled, bins, np.random.default_rng(5))
    toggled.flags.writeable = True
    toggled *= 1e4
    toggled.flags.writeable = False
    scaled_b = noise_from_bin_power(toggled, bins, np.random.default_rng(5))
    np.testing.assert_allclose(scaled_b, 100.0 * base_b, rtol=1e-12)
    toggled.flags.writeable = True
    toggled[10] = -1.0
    toggled.flags.writeable = False
    with pytest.raises(ValueError, match="non-negative"):
        noise_from_bin_power(toggled, bins, np.random.default_rng(5))
    toggled.flags.writeable = True
    toggled[10] = np.nan
    toggled.flags.writeable = False
    with pytest.raises(ValueError, match="finite"):
        noise_from_bin_power(toggled, bins, np.random.default_rng(5))


def test_noise_from_bin_power_rejects_invalid_inputs_and_is_thread_safe():
    from concurrent.futures import ThreadPoolExecutor

    from raser.core.readout.spectral_noise import (
        RECORD,
        noise_from_bin_power,
        prepare_noise_plan,
    )

    bins = 64
    valid = np.full(RECORD * bins // 2 + 1, 1e-6, dtype=np.float64)
    for bad_in_band, bad_bins in [
        (valid, 0),
        (valid, -4),
        (valid, True),
        (valid[:-1], bins),
        (valid.reshape(1, -1), bins),
        (1j * valid, bins),
        (np.ones_like(valid, dtype=bool), bins),
        (np.zeros(valid.size, dtype="timedelta64[ns]"), bins),
        (-valid, bins),
    ]:
        with pytest.raises(ValueError):
            noise_from_bin_power(bad_in_band, bad_bins, np.random.default_rng(0))

    plan = prepare_noise_plan(valid, bins)
    with pytest.raises(ValueError, match="prepared for"):
        noise_from_bin_power(plan, bins + 1, np.random.default_rng(0))

    # Concurrent draws on shared immutable plan and raw arrays match serial draws.
    readonly = valid.copy()
    readonly.flags.writeable = False
    seeds = list(range(16))
    serial_w = [
        noise_from_bin_power(valid, bins, np.random.default_rng(s)) for s in seeds
    ]
    serial_p = [plan.draw(np.random.default_rng(s)) for s in seeds]
    with ThreadPoolExecutor(max_workers=4) as pool:
        par_p = list(pool.map(lambda s: plan.draw(np.random.default_rng(s)), seeds))
        par_r = list(
            pool.map(
                lambda s: noise_from_bin_power(
                    readonly, bins, np.random.default_rng(s)
                ),
                seeds,
            )
        )
    for a, b, c, d in zip(serial_w, serial_p, par_p, par_r, strict=True):
        np.testing.assert_array_equal(a, b)
        np.testing.assert_array_equal(b, c)
        np.testing.assert_array_equal(a, d)


def test_brickwall_chebyshev_draws_match_wiener_khinchin_statistics():
    from raser.core.readout.spectral_noise import (
        RECORD,
        noise_from_bin_power,
        prepare_noise_plan,
    )

    bins, dt, baseline, n_draws = 128, 62.5e-12, 24, 4000
    freqs = np.geomspace(1e3, 1e10, 300)
    dens = 1e-8 * np.sqrt(1.0 + 1e7 / freqs) / np.sqrt(1.0 + (freqs / 3e9) ** 2)
    grid, psd = power_spectrum(freqs, dens)
    in_band = band_power(grid, psd, fft_bin_edges(bins, dt), cutoff_hz=6e9)
    ref_cov = _exact_autocovariance(in_band, bins)
    sigma = float(np.sqrt(ref_cov[0]))
    rho = float(ref_cov[1] / ref_cov[0])
    half = np.pi * np.arange(len(in_band)) / (RECORD * bins)
    kernel = np.ones(len(in_band))
    kernel[1:] = (np.sin(baseline * half[1:]) / (baseline * np.sin(half[1:]))) ** 2
    sigma_b = float(np.sqrt(np.sum(kernel * in_band)))

    plan = prepare_noise_plan(in_band, bins)
    rng = np.random.default_rng(2026)
    draws = np.array([noise_from_bin_power(plan, bins, rng) for _ in range(n_draws)])
    emp_var = float(np.mean(draws**2))
    emp_rho = float(np.mean(draws[:, :-1] * draws[:, 1:]) / emp_var)
    emp_sigma_b = float(np.std(draws[:, :baseline].mean(axis=1), ddof=1))

    assert emp_var == pytest.approx(sigma**2, rel=0.05)
    assert emp_rho == pytest.approx(rho, abs=0.015)
    assert emp_sigma_b == pytest.approx(sigma_b, rel=0.05)
    for lag in range(1, 16):
        emp_r = float(np.mean(draws[:, :-lag] * draws[:, lag:]))
        assert abs(emp_r - ref_cov[lag]) < 5.0 * ref_cov[0] / np.sqrt(n_draws)
