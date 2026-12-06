from __future__ import annotations

import math

import pytest

from raser.core.field import small_signal


@pytest.mark.parametrize("excitation_v", [1.0, 2.0, 1j, 0.3 - 0.4j])
def test_a_capacitor_has_its_capacitance_under_any_excitation(
    excitation_v: complex,
) -> None:
    # 1 pF at 1 kHz: the source carries -j 2 pi f C times the voltage on it
    frequency_hz, farad = 1e3, 1e-12
    current_a = -2j * math.pi * frequency_hz * farad * excitation_v

    solved = small_signal.capacitance(current_a, excitation_v, frequency_hz)

    assert solved == pytest.approx(farad, rel=1e-12, abs=0)


def test_a_conductance_beside_the_capacitor_adds_no_capacitance() -> None:
    # 1 uS beside 1 pF, excited out of phase: the conductance is the real part
    frequency_hz, farad, siemens = 1e3, 1e-12, 1e-6
    excitation_v = 0.6 + 0.8j
    current_a = -(siemens + 2j * math.pi * frequency_hz * farad) * excitation_v

    solved = small_signal.capacitance(current_a, excitation_v, frequency_hz)

    assert solved == pytest.approx(farad, rel=1e-9, abs=0)


@pytest.mark.parametrize("current_a", [complex(math.nan, -1e-6), complex(0, math.inf)])
def test_a_current_that_is_not_finite_gives_no_capacitance(current_a: complex) -> None:
    with pytest.raises(RuntimeError, match="no finite capacitance"):
        small_signal.capacitance(current_a, 1 + 0j, 1e3)


def test_settings_are_the_frequency_and_the_complex_excitation() -> None:
    assert small_signal.settings("1000", "0", "2") == (1000.0, 2j)


@pytest.mark.parametrize(
    ("frequency_hz", "real_v", "imaginary_v", "named"),
    [
        (0.0, 1.0, 0.0, "frequency"),
        (-1.0, 1.0, 0.0, "frequency"),
        (math.inf, 1.0, 0.0, "frequency"),
        (math.nan, 1.0, 0.0, "frequency"),
        (1e3, 0.0, 0.0, "excitation"),
        (1e3, math.nan, 0.0, "excitation"),
        (1e3, 0.0, math.inf, "excitation"),
    ],
)
def test_settings_that_give_no_capacitance_are_refused(
    frequency_hz: float, real_v: float, imaginary_v: float, named: str
) -> None:
    with pytest.raises(ValueError, match=named):
        small_signal.settings(frequency_hz, real_v, imaginary_v)
