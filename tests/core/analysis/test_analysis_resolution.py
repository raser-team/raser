import numpy as np
import pytest

from raser.core.analysis.resolution import NoSpread, coincidence_width, core_width, truncated_gaussian


def test_coincidence_fit_does_not_report_a_wide_unfinished_peak():
    rng = np.random.default_rng(815)
    peak = rng.normal(-150e-12, 65e-12, 580)
    noise = rng.uniform(-20e-9, 200e-9, 690)
    values = np.concatenate((peak, noise))
    result = coincidence_width(values)
    assert result["sigma"] == pytest.approx(65e-12, rel=0.15, abs=0)
    assert result["events"] == len(values)
    assert result == coincidence_width(values[::-1])
    assert result == coincidence_width([np.nan, *values])
    with pytest.raises(ValueError, match="shape"):
        coincidence_width(values.reshape(2, -1))
    assert len(result["iterations"]) == result["rounds"]
    assert abs(result["sigma"] / result["iterations"][-2]["sigma"] - 1) <= 0.005


def test_coincidence_starts_with_the_same_full_sample_window_as_core_width():
    values = np.random.default_rng(815).normal(2e-10, 65e-12, 100)
    center = np.median(values)
    radius = 8 * np.median(abs(values - center))
    fit = coincidence_width(values)
    assert fit["iterations"][0]["window"] == (center - radius, center + radius)
    assert fit["sigma"] == pytest.approx(65e-12, rel=0.25, abs=0)


def test_failed_second_window_has_its_own_round(monkeypatch):
    calls = iter([(0.0, 0.1, 0.01, 0.001)])
    monkeypatch.setattr("raser.core.analysis.resolution.truncated_gaussian", lambda *args: next(calls))
    result = coincidence_width(np.linspace(-1, 1, 40))
    assert "fewer than" in result["error"] and "sigma" not in result
    assert result["rounds"] == 2
    assert result["iterations"][1]["window_events"] == 0
    assert "sigma" not in result["iterations"][1]


def test_unstable_coincidence_has_diagnostics_but_no_width(monkeypatch):
    alternating = iter([1.0, 0.8, 1.0])
    monkeypatch.setattr("raser.core.analysis.resolution.truncated_gaussian",
                        lambda *args: (0.0, 0.1, next(alternating), 0.1))
    result = coincidence_width(np.random.default_rng(42).normal(size=500))
    assert "cycle" in result["error"]
    assert "sigma" not in result and len(result["iterations"]) == 3
    assert "error" in coincidence_width(np.zeros(50))
    assert "error" in coincidence_width(np.full(50, np.nan))


def test_values_inside_one_sigma_give_the_width_of_the_whole_gaussian() -> None:
    values = np.random.default_rng(1).normal(5.0, 30.0, 200000)
    inside = values[(values >= -25.0) & (values <= 35.0)]
    assert np.std(inside) < 17.0  # what is inside is much narrower than 30

    mean, mean_error, sigma, sigma_error = truncated_gaussian(inside, -25.0, 35.0)

    assert mean == pytest.approx(5.0, abs=5 * mean_error)
    assert sigma == pytest.approx(30.0, abs=5 * sigma_error)
    # the cut costs information: 4.8 times the sigma / sqrt(2 N) of an uncut sample
    assert sigma_error == pytest.approx(4.8 * 30.0 / np.sqrt(2 * len(inside)), rel=0.05)


# A window this much wider than the values: the fit starts at its minimum,
# where a likelihood summed over the values had only round-off as gradient.
@pytest.mark.parametrize(("seed", "half_width"), [(4, 10.0), (11, 7.0)])
def test_a_window_much_wider_than_the_values_gives_their_mean_and_spread(seed, half_width) -> None:
    values = np.random.default_rng(seed).normal(0.0, 1.0, 3000)
    edge = half_width * np.std(values)

    mean, _, sigma, _ = truncated_gaussian(values, -edge, edge)

    assert mean == pytest.approx(np.mean(values), abs=1e-3)
    assert sigma == pytest.approx(np.std(values), rel=1e-4)


def test_fit_of_a_tail_without_a_core_keeps_its_mean_inside_the_window() -> None:
    # values that only rise towards the upper edge: a Gaussian far beyond
    # it with a large sigma fits them best, unless the mean is held inside
    values = 1.0 + np.log(np.random.default_rng(4).uniform(np.exp(-3.0), 1.0, 2000)) / 3.0

    mean, _, sigma, _ = truncated_gaussian(values, 0.0, 1.0)

    assert 0.0 <= mean <= 1.0
    assert sigma < 1.0


def test_fit_of_a_tail_towards_the_lower_edge_keeps_its_mean_inside_the_window() -> None:
    # the values of the test before, mirrored: they rise towards the lower edge
    values = -np.log(np.random.default_rng(4).uniform(np.exp(-3.0), 1.0, 2000)) / 3.0

    mean, _, sigma, _ = truncated_gaussian(values, 0.0, 1.0)

    assert 0.0 <= mean <= 1.0
    assert sigma < 1.0


def test_core_width_is_the_width_of_the_core_under_a_wide_tail() -> None:
    rng = np.random.default_rng(2)
    values = np.concatenate([rng.normal(100.0, 30.0, 20000), rng.normal(100.0, 600.0, 4000)])
    assert np.std(values) > 200.0

    width = core_width(values)

    # a tenth of the tail lies under the core and widens it by a few percent
    assert width["sigma"] == pytest.approx(31.0, abs=1.5)
    assert width["mean"] == pytest.approx(100.0, abs=1.0)
    low, high = width["window"]
    assert low == pytest.approx(width["mean"] - 2 * width["sigma"], rel=0.02)
    assert high == pytest.approx(width["mean"] + 2 * width["sigma"], rel=0.02)
    # a Gaussian cut at +-2 sigma has its 16 % and 84 % at +-0.933 sigma
    assert width["sigma68"] == pytest.approx(0.933 * width["sigma"], rel=0.03)
    assert width["events"] == 24000
    assert 0.9 * 20000 < width["window_events"] < 20000


def test_width_of_a_few_values_is_the_width_of_their_gaussian() -> None:
    # 300 points of 25 events each; the sigma of 25 values scatters by about 15 %
    sigmas = np.array([core_width(np.random.default_rng(seed).normal(0.0, 1.0, 25))["sigma"] for seed in range(300)])

    assert np.median(sigmas) == pytest.approx(1.0, abs=0.05)
    assert np.mean(sigmas > 1.5) < 0.1
    assert sigmas.max() < 2.5


def test_first_window_with_too_few_values_is_an_error() -> None:
    values = np.random.default_rng(3).normal(0.0, 1.0, 100)
    inside = int(np.sum((values >= 1.5) & (values <= 4.0)))
    with pytest.raises(ValueError, match=f"{inside} of 100 values .* fewer than 20"):
        core_width(values, window=(1.5, 4.0))


def test_no_values_is_an_error_that_says_so() -> None:
    with pytest.raises(ValueError, match="^0 values, fewer than 20$"):
        core_width(np.empty(0))


@pytest.mark.parametrize("tail", [[], [-1.0, 1.0]])
def test_zero_spread_from_equal_values_at_the_core(tail: list[float]) -> None:
    values = np.concatenate([np.full(24, 0.1), tail])
    low, high = 0.0, 0.2
    inside = values[(low <= values) & (values <= high)]

    with pytest.raises(NoSpread, match=r"the window \[.*\] is empty"):
        core_width(values)
    with pytest.raises(NoSpread, match="zero spread"):
        core_width(values, window=(low, high))
    with pytest.raises(NoSpread, match="zero spread"):
        truncated_gaussian(inside, low, high)


@pytest.mark.parametrize("bounds", [(0.1, 0.1), (1.0, 0.0), (np.nan, 1.0)])
def test_explicit_invalid_window_raises_plain_value_error(
    bounds: tuple[float, float],
) -> None:
    values = np.full(24, 0.1)

    with pytest.raises(ValueError, match="window .* is empty") as core_error:
        core_width(values, window=bounds)
    assert type(core_error.value) is ValueError

    with pytest.raises(ValueError, match="window .* is empty") as fit_error:
        truncated_gaussian(values, *bounds)
    assert type(fit_error.value) is ValueError
