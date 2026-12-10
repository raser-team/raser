"""Features and estimators of the three-strip angle."""

import numpy as np
import pytest

from raser.core.analysis.strip_angle.features import FeatureConfig
from raser.core.analysis.strip_angle.strip_regression import (
    StripRegressor,
    regression_inputs,
    strip_vector,
)


def pulses(slope, entrance, event_id, rng, channels=("1", "2", "3")):
    """Three noised waveform channels of one event, as the regression makes them."""
    time = np.linspace(-12, 8, 2001) * 1e-9
    shapes = []
    for index in range(3):
        fraction = (0.3, 1.0, 0.3)[index] * (1 + 0.06 * (index - 1) * entrance)
        delay = 0.9 + 0.5 * (index - 1) * slope
        voltage = -fraction * np.exp(-0.5 * ((time * 1e9 - delay) / 0.16) ** 2)
        shapes.append(voltage + rng.normal(0, 0.0004, len(time)))
    selected = [shapes[int(c) - 1] for c in channels]
    return {
        "event_id": event_id,
        "times_s": [time] * len(channels),
        "signals": selected,
    }


def test_features_see_relative_time_and_leave_out_a_missing_channel() -> None:
    """A common clock shift keeps the features and a missing channel stays zero."""
    event = pulses(0.3, -1.0, "x", np.random.default_rng(81))
    config = FeatureConfig()
    first, *_ = strip_vector(
        event["times_s"], event["signals"], ["1", "2", "3"], config=config
    )
    shifted, *_ = strip_vector(
        [t + 0.04e-9 for t in event["times_s"]],
        event["signals"],
        ["1", "2", "3"],
        config=config,
    )
    np.testing.assert_allclose(first, shifted, atol=2e-3)
    two, *_ = strip_vector(
        event["times_s"][:2], event["signals"][:2], ["1", "2"], config=config
    )
    assert np.all(two[21:117].reshape(3, 32)[2] == 0)


def test_swapping_left_and_right_reverses_the_difference_waveform() -> None:
    """An L, C, R event and its R, C, L mirror have opposite difference traces."""
    config = FeatureConfig()
    event = pulses(0.31, 0, "x", np.random.default_rng(82))
    left, *_ = strip_vector(
        event["times_s"], event["signals"], ["1", "2", "3"], config=config
    )
    mirrored, *_ = strip_vector(
        event["times_s"], event["signals"][::-1], ["1", "2", "3"], config=config
    )
    a = regression_inputs(left[None], "difference-waveform", "waveform", 32)
    b = regression_inputs(mirrored[None], "difference-waveform", "waveform", 32)
    np.testing.assert_allclose(a, -b, atol=1e-12)
    assert left[9] == pytest.approx(-mirrored[10], abs=2e-3)


@pytest.mark.parametrize(
    "estimator", ["ridge", "mlp", "difference-peak", "difference-waveform"]
)
def test_training_and_reloading_recover_held_out_signed_slopes(
    estimator, tmp_path
) -> None:
    """Every estimator recovers the held-out slopes and reloads bit for bit."""
    rng = np.random.default_rng(83)
    x = rng.normal(0, 1, (200, 3))
    y = np.c_[0.12 * x[:, 0] - 0.08 * x[:, 1], x[:, 2]]
    model = StripRegressor.fit(estimator, x, y, metadata={}, epochs=220)
    new_x = rng.normal(0, 0.6, (24, 3))
    expected = np.c_[0.12 * new_x[:, 0] - 0.08 * new_x[:, 1], new_x[:, 2]]
    predicted = model.predict(new_x)
    # the regression threshold
    assert np.sqrt(np.mean((predicted[:, 0] - expected[:, 0]) ** 2)) < 0.025
    # the regression threshold
    assert np.sqrt(np.mean((predicted[:, 1] - expected[:, 1]) ** 2)) < 0.15
    path = tmp_path / "model.npz"
    model.save(path)
    np.testing.assert_array_equal(predicted, StripRegressor.load(path).predict(new_x))
    with pytest.raises(FileExistsError):
        model.save(path)


def test_ridge_matches_the_explicit_normal_equations() -> None:
    """The ridge weights are the normal-equation solution at lambda 0.1."""
    rng = np.random.default_rng(84)
    x = rng.normal(size=(80, 5))
    target = x[:, :2]
    model = StripRegressor.fit("ridge", x, target, metadata={})
    a = model.arrays
    z = np.clip((x - a["xmean"]) / a["xstd"], -8, 8) - a["xoffset"]
    weights = np.linalg.solve(
        z.T @ z / len(z) + 0.1 * np.eye(5),
        z.T @ ((target - a["ymean"]) / a["ystd"] - a["intercept"]) / len(z),
    )
    np.testing.assert_allclose(a["weights"], weights)
