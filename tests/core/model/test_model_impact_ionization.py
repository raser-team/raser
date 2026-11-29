import math

import pytest

from raser.core.model.impact_ionization import OKUTO, VAN_OVERSTRAETEN


def test_van_overstraeten_holes_take_the_low_field_set_below_e0() -> None:
    # At 3e5 V/cm < E0 = 4e5 V/cm, holes take a = 1.582e6 /cm, b = 2.036e6 V/cm;
    # gamma = tanh(0.063/(2 k 293 K)) / tanh(0.063/(2 k 300 K)) at 300 K.
    k = 8.617333262e-5
    gamma = math.tanh(0.063 / (2 * k * 293.0)) / math.tanh(0.063 / (2 * k * 300.0))
    expected = gamma * 1.582e6 * math.exp(-gamma * 2.036e6 / 3e5)

    assert VAN_OVERSTRAETEN["hole"].value(E=3e5, T=300.0) == pytest.approx(expected, rel=1e-12)
    assert VAN_OVERSTRAETEN["hole"].value(E=1.7e5, T=300.0) == 0.0
    # the fit holds from 1.75e5 V/cm on, that end included
    assert VAN_OVERSTRAETEN["electron"].value(E=1.75e5, T=300.0) > 500.0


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
