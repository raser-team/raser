import math

import pytest

from raser.supports.steps import ceil_step, round_away_sigfigs


@pytest.mark.parametrize("scale", [1e-12, 1.0, 1e8])
def test_steps_keep_boundary_roundoff_and_advance_to_the_next_decade(scale):
    steps = [1.0, 2.0, 2.5, 4.0, 5.0, 8.0, 10.0]
    for step, following in zip(steps, steps[1:]):
        assert ceil_step(math.nextafter(step * scale, math.inf)) == pytest.approx(
            step * scale, rel=1e-15, abs=0
        )
        assert ceil_step(step * scale * (1 + 2e-12)) == pytest.approx(
            following * scale, rel=1e-15, abs=0
        )


@pytest.mark.parametrize("value", [0.0, -1.0, math.nan, math.inf])
def test_invalid_scope_step(value):
    with pytest.raises(ValueError):
        ceil_step(value)


@pytest.mark.parametrize(
    "value,baseline,expected",
    [
        (0.0, -0.5, 0.0),
        (0.013427, 0.0, 0.0135),
        (-0.013427, 0.0, -0.0135),
        (0.013427, 0.02, 0.0134),
        (-0.013427, -0.02, -0.0134),
        (0.0135, 0.0, 0.0135),
        (math.nextafter(0.0135, math.inf), 0.0, 0.0136),
        (math.nextafter(-0.0135, -math.inf), 0.0, -0.0136),
        (9.9999e-260, 0.0, 1e-259),
    ],
)
def test_level_rounding_uses_the_side_of_the_baseline(value, baseline, expected):
    assert round_away_sigfigs(value, baseline) == expected
