import math

import pytest

from raser.supports.steps import ceil_step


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
