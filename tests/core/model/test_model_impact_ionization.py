import math

import numpy as np
import pytest

from raser.core.model.impact_ionization import OKUTO, THORNBER, VAN_OVERSTRAETEN, thornber


def test_van_overstraeten_holes_take_the_low_field_set_below_e0() -> None:
    # At 3e5 V/cm < E0 = 4e5 V/cm, holes take a = 1.582e6 /cm, b = 2.036e6 V/cm;
    # gamma = tanh(0.063/(2 k 293 K)) / tanh(0.063/(2 k 300 K)) at 300 K.
    k = 8.617333262e-5
    gamma = math.tanh(0.063 / (2 * k * 293.0)) / math.tanh(0.063 / (2 * k * 300.0))
    expected_3e5 = gamma * 1.582e6 * math.exp(-gamma * 2.036e6 / 3e5)
    expected_17e4 = gamma * 1.582e6 * math.exp(-gamma * 2.036e6 / 1.7e5)

    assert VAN_OVERSTRAETEN["hole"].value(E=3e5, T=300.0) == pytest.approx(expected_3e5, rel=1e-12)
    # Smooth extrapolation below 1.75e5 V/cm (was 0.0 before removing the 1.75e5 step)
    assert VAN_OVERSTRAETEN["hole"].value(E=1.7e5, T=300.0) == pytest.approx(expected_17e4, rel=1e-12)
    # Continuous across 1.75e5 V/cm with zero step
    below = VAN_OVERSTRAETEN["electron"].value(E=1.74999e5, T=300.0)
    above = VAN_OVERSTRAETEN["electron"].value(E=1.75001e5, T=300.0)
    assert below > 500.0 and above == pytest.approx(below, rel=1e-3)
    # Numerical underflow floor at E <= 1e3 V/cm
    assert VAN_OVERSTRAETEN["electron"].value(E=1e3, T=300.0) == 0.0
    assert VAN_OVERSTRAETEN["hole"].value(E=0.0, T=300.0) == 0.0


def test_van_overstraeten_ionization_grows_as_the_lattice_cools() -> None:
    # Fewer optical phonons at 254 K: a carrier gains more energy between collisions.
    warm = VAN_OVERSTRAETEN["electron"].value(E=3e5, T=300.0)
    cold = VAN_OVERSTRAETEN["electron"].value(E=3e5, T=254.0)

    assert cold > 1.2 * warm


def test_okuto_electrons_follow_the_squared_exponent_with_linear_temperature_terms() -> None:
    # Okuto and Crowell (1975), silicon electrons: a = 0.426 /V, b = 4.81e5 V/cm,
    # c = 3.05e-4 /K, d = 6.86e-4 /K, T0 = 300 K, gamma = 1, delta = 2.
    field, temperature = 3e5, 320.0
    expected = (
        0.426
        * (1 + 3.05e-4 * 20.0)
        * field
        * math.exp(-((4.81e5 * (1 + 6.86e-4 * 20.0) / field) ** 2))
    )

    assert OKUTO["electron"].value(E=field, T=temperature) == pytest.approx(expected, rel=1e-12)
    assert OKUTO["electron"].value(E=1e5, T=temperature) == 0.0


@pytest.mark.parametrize("field", [3e6, 5e6])
def test_thornber_coefficients_of_4h_sic_take_the_konstantinov_parameters(field: float) -> None:
    # Konstantinov et al. (1997) as tabulated by Burin et al., arXiv:2410.06798
    # (Kons97, the original not checked): electrons 10.0 eV and 29.9 Angstrom,
    # high-field asymptote only; holes 7.0 eV and 32.5 Angstrom; 3 x 120 meV,
    # E_kT = 0. The fields lie in the measured ranges, 2.5-10 MV/cm for
    # electrons and 1.5-10 MV/cm for holes. In eV and cm, q F lambda = F lambda.
    electron = field / 10.0 * math.exp(-10.0 * 0.36 / (field * 29.9e-8) ** 2)
    hole = field / 7.0 * math.exp(-7.0 / ((field * 32.5e-8) ** 2 / 0.36 + field * 32.5e-8))

    assert THORNBER["electron"].value(E=field, T=300.0) == pytest.approx(electron, rel=1e-12)
    assert THORNBER["hole"].value(E=field, T=300.0) == pytest.approx(hole, rel=1e-12)


@pytest.mark.parametrize("field", [0.0, 1e-160, 1e-320, np.float64(1e-160), np.float64(1e-320)])
def test_thornber_coefficients_are_zero_at_zero_field(field: float) -> None:
    # the limit of both expressions as the field goes to zero, without underflow division by zero
    assert THORNBER["electron"].value(E=field, T=300.0) == 0.0
    assert THORNBER["hole"].value(E=field, T=300.0) == 0.0


def test_the_konstantinov_parameter_set_builds_thornber() -> None:
    built = thornber("Konstantinov")

    for carrier in ("electron", "hole"):
        for field in (3e6, 5e6):
            assert built[carrier].value(E=field, T=300.0) == THORNBER[carrier].value(E=field, T=300.0)


def test_an_unknown_thornber_parameter_set_name_is_refused() -> None:
    with pytest.raises(ValueError, match="Thornber parameter set 'Burin' is not defined"):
        thornber("Burin")
