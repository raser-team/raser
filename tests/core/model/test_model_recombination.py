import math

import pytest

from raser.core.model.recombination import TAT_FIELD_ENHANCEMENT


@pytest.mark.parametrize(
    ("temperature", "f_gamma"),
    [(250.0, 302_202.115246500), (300.0, 397_254.997071081)],
)
def test_sic_tat_at_the_hurkx_characteristic_field(
    temperature: float, f_gamma: float
) -> None:
    # Evaluating (A2) at the scale of (A3) leaves the same factor at either temperature.
    assert TAT_FIELD_ENHANCEMENT.value(
        E=f_gamma, F_sat=1e6, T=temperature
    ) == pytest.approx(2 * math.sqrt(3 * math.pi) * math.e, rel=1e-10)
