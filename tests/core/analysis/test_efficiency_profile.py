from __future__ import annotations

from functools import partial

import numpy as np
import pytest

from raser.core.analysis.efficiency_profile import (
    linear_transimpedance_peak,
    profile_half_width,
    threshold_efficiency_profile,
)


def test_threshold_efficiency_retains_subthreshold_tracks_in_denominator() -> None:
    edges = np.array([-30.0, -10.0, 10.0, 30.0])
    # Bin 0: 0/4 pass; Bin 1: 3/4 pass; Bin 2: 2/4 pass (zero amplitudes kept in denominator).
    positions = np.array([-25, -20, -15, -12, -5, 0, 5, 8, 12, 18, 22, 28], dtype=float)
    amplitudes = np.array(
        [0.0, 10.0, 39.9, 40.0, 40.1, 80.0, 100.0, 15.0, 50.0, 60.0, 0.0, 20.0]
    )

    result = threshold_efficiency_profile(
        positions, amplitudes, threshold=40.0, bin_edges_um=edges
    )

    np.testing.assert_array_equal(result["total_tracks"], [4, 4, 4])
    np.testing.assert_array_equal(result["passed_tracks"], [0, 3, 2])
    np.testing.assert_allclose(
        result["efficiency"], [0.0, 0.75, 0.5], rtol=0.0, atol=1e-12
    )
    np.testing.assert_allclose(
        result["uncertainty"],
        [0.0, np.sqrt(0.75 * 0.25 / 4.0), np.sqrt(0.5 * 0.5 / 4.0)],
        rtol=0.0,
        atol=1e-12,
    )


def test_profile_half_width_extracts_exact_linear_crossings_and_plateau_rms() -> None:
    # Linear ramp from 0 at -520 um to 0.98 at -480 um, plateau across [-400, +400],
    # linear fall from 0.98 at +480 um to 0 at +520 um -> exact 50% crossings at +-500 um.
    positions = np.array(
        [-600.0, -520.0, -480.0, -200.0, 0.0, 200.0, 480.0, 520.0, 600.0]
    )
    efficiency = np.array([0.0, 0.0, 0.98, 0.97, 0.98, 0.99, 0.98, 0.0, 0.0])

    width = profile_half_width(
        positions, efficiency, plateau_window_um=(-250.0, 250.0), fraction=0.5
    )

    assert width["plateau_mean"] == pytest.approx(0.98, rel=0.0, abs=1e-12)
    assert width["plateau_rms"] == pytest.approx(
        np.sqrt(2.0 / 3.0) * 0.01, rel=0.0, abs=1e-12
    )
    assert width["target_efficiency"] == pytest.approx(0.49, rel=0.0, abs=1e-12)
    assert width["left_um"] == pytest.approx(-500.0, rel=0.0, abs=1e-12)
    assert width["right_um"] == pytest.approx(+500.0, rel=0.0, abs=1e-12)
    assert width["width_um"] == pytest.approx(1000.0, rel=0.0, abs=1e-12)
    assert width["center_um"] == pytest.approx(0.0, rel=0.0, abs=1e-12)
    assert width["left_bracket_um"] == (-520.0, -480.0)
    assert width["right_bracket_um"] == (480.0, 520.0)


def test_width_rejects_duplicate_positions_even_when_not_adjacent() -> None:
    with pytest.raises(ValueError, match="duplicates"):
        profile_half_width(
            [-4, -2, 0, 2, -2, 4], [0, 0.4, 1, 0.6, 0.8, 0], plateau_value=1
        )


def test_width_uses_first_outward_crossing_and_exact_sample() -> None:
    result = profile_half_width(
        [0, -4, -2, 2, 4, -6, 6], [1, 0, 0.5, 1, 0, 0.8, 0.8], plateau_value=1
    )
    assert result["left_bracket_um"] == (-2, -2)
    assert result["right_bracket_um"] == (2, 4)
    assert result["left_um"] == -2
    assert result["right_um"] == 3
    assert result["width_um"] == 5
    assert result["center_um"] == 0.5
    assert result["plateau_rms"] is None


def test_efficiency_profile_rejects_invalid_inputs_and_missing_crossings() -> None:
    edges = np.array([-10.0, 0.0, 10.0])
    with pytest.raises(ValueError, match="finite"):
        threshold_efficiency_profile([0.0, 5.0], [50.0, float("nan")], 40.0, edges)
    with pytest.raises(ValueError, match="strictly increasing"):
        threshold_efficiency_profile([0.0], [50.0], 40.0, [0.0, 0.0, 10.0])

    # Flat 100% profile has no half-maximum crossing.
    with pytest.raises(ValueError, match="no left crossing"):
        profile_half_width(
            [-100.0, 0.0, 100.0], [1.0, 1.0, 1.0], plateau_window_um=(-50.0, 50.0)
        )

    # Ambiguous plateau specification (both or neither) is refused.
    with pytest.raises(ValueError, match="exactly one"):
        profile_half_width([-100.0, 0.0, 100.0], [0.0, 1.0, 0.0])


def test_width_requires_observed_edges_and_complete_track_coverage() -> None:
    with pytest.raises(ValueError, match="cover"):
        threshold_efficiency_profile([0, 3], [50, 50], 40, [0, 1])
    for values in ([0, 1, np.nan, 0], [0, 0.5, 0]):
        with pytest.raises(ValueError):
            profile_half_width(range(len(values)), values, plateau_value=1)


@pytest.mark.parametrize("scope", [None, 1.6e9, 2e9, 3e9])
def test_exact_response_to_a_negative_current_step(scope: float | None) -> None:
    times = np.arange(1, 11) * 1e-11
    result = linear_transimpedance_peak(
        times,
        np.full(times.shape, -2e-5),
        transimpedance_ohm=4700,
        bandwidth_hz=1.6e9,
        scope_bandwidth_hz=scope,
    )
    a = 2 * np.pi * 1.6e9 * times[-1]
    if scope is None:
        response = 1 - np.exp(-a)
    elif scope == 1.6e9:
        response = 1 - (1 + a) * np.exp(-a)
    else:
        b = 2 * np.pi * scope * times[-1]
        response = 1 - (b * np.exp(-a) - a * np.exp(-b)) / (b - a)
    assert result["charge_c"] == pytest.approx(-2e-15, rel=1e-12, abs=0)
    assert result["signed_peak_v"] == pytest.approx(-0.094 * response, rel=1e-12)
    assert result["peak_mv"] == pytest.approx(94 * response, rel=1e-12)
    assert result["t_peak_s"] == times[-1]


def test_noise_once_after_both_poles_and_refuse_bad_times() -> None:
    times = np.arange(10) * 1e-11
    filter_peak = partial(
        linear_transimpedance_peak,
        transimpedance_ohm=4700.0,
        bandwidth_hz=1.6e9,
        noise_rms_v=0.0022,
    )
    noise = np.random.default_rng(17).normal(0, 0.0022, size=10)
    peak = filter_peak(
        times, times * 0, scope_bandwidth_hz=2e9, rng=np.random.default_rng(17)
    )
    assert peak["signed_peak_v"] == noise[np.argmax(np.abs(noise))]
    with pytest.raises(ValueError, match="rng"):
        filter_peak(times, times * 0)
    with pytest.raises(ValueError, match="uniform"):
        filter_peak([0, 1e-11, 3e-11], [0, 0, 0])
