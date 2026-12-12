from __future__ import annotations

import math

import pytest

from raser.core.field import physics_avalanche
from raser.core.model.impact_ionization import hatakeyama
from raser.core.model.material import Material

# Hatakeyama et al., Appl. Phys. Lett. 85 (2004) 1380, 4H-SiC [1/cm, V/cm]
_A = {"n": (1.76e8, 2.10e7), "p": (3.41e8, 2.96e7)}  # a_0001, a_1120
_B = {"n": (3.30e7, 1.70e7), "p": (2.50e7, 1.60e7)}  # b_0001, b_1120


def _hatakeyama(carrier: str, field: float, angle_deg: float, temperature: float) -> float:
    """The anisotropic coefficient of the paper, the field `angle_deg` off <0001>."""
    if field <= 1e4:
        return 0.0
    a0001, a1120 = _A[carrier]
    b0001, b1120 = _B[carrier]
    e0001 = field * math.cos(math.radians(angle_deg))
    e1120 = field * math.sin(math.radians(angle_deg))
    big_b = field / math.sqrt((e1120 / b1120) ** 2 + (e0001 / b0001) ** 2)
    a = a1120 ** ((big_b * e1120 / (b1120 * field)) ** 2) * a0001 ** ((big_b * e0001 / (b0001 * field)) ** 2)
    big_a = math.log(a0001 / a1120)
    b = big_b * math.sqrt(1 - big_a**2 * (big_b * e1120 * e0001 / (field * b1120 * b0001)) ** 2)
    k = 8.617333262e-5
    gamma = math.tanh(0.19 / (2 * k * 300.0)) / math.tanh(0.19 / (2 * k * temperature))
    return gamma * a * math.exp(-gamma * b / field)


def _solver_coefficients(field: float, temperature: float) -> tuple[float, float]:
    """Ion_coeff_n, Ion_coeff_p as the solver gets them, evaluated at an edge field."""
    names = {
        "ElectricField": field, "T": temperature,
        "abs": abs, "exp": math.exp, "log": math.log, "pow": math.pow, "tanh": math.tanh,
        "ifelse": lambda condition, if_true, if_false: if_true if condition else if_false,
    }
    electron, hole = physics_avalanche.ImpactCoefficients(Material("SiC").impact_ionization)
    return (
        eval(electron, {"__builtins__": {}}, names),
        eval(hole, {"__builtins__": {}}, names),
    )


@pytest.mark.parametrize("field", [5e3, 2e6, 3e6])
@pytest.mark.parametrize("temperature", [254.0, 300.0])
def test_the_solver_takes_hatakeyama_at_four_degrees(field: float, temperature: float) -> None:
    # The solver keeps its field 1 V/cm off zero: 1e-6 of the field here.
    electron, hole = _solver_coefficients(-field, temperature)

    assert electron == pytest.approx(_hatakeyama("n", field, 4.0, temperature), rel=1e-4, abs=0.0)
    assert hole == pytest.approx(_hatakeyama("p", field, 4.0, temperature), rel=1e-4, abs=0.0)


@pytest.mark.parametrize("angle", [4.0, 30.0, 90.0])
def test_hatakeyama_between_the_two_axes(angle: float) -> None:
    # The anisotropy of b grows with the angle; along <11-20> the law is that axis's.
    for carrier, name in (("electron", "n"), ("hole", "p")):
        value = hatakeyama(carrier, angle).value(E=3e6, T=300.0)
        assert value == pytest.approx(_hatakeyama(name, 3e6, angle, 300.0), rel=1e-12)


@pytest.mark.parametrize("field", [5e3, 2e6, 3e6])
def test_the_drift_takes_hatakeyama_at_four_degrees_as_the_solver(field: float) -> None:
    coefficient = Material("SiC").cal_coefficient

    assert coefficient(field, -1, 254.0) == pytest.approx(_hatakeyama("n", field, 4.0, 254.0), rel=1e-12)
    assert coefficient(field, +1, 254.0) == pytest.approx(_hatakeyama("p", field, 4.0, 254.0), rel=1e-12)


def test_the_high_field_coefficient_reaches_the_real_domain_boundary() -> None:
    material = Material("SiC")
    solved = _solver_coefficients(1.2e8, 300.0)
    angle = math.radians(4.0)
    for carrier, sign, from_solver in zip(("n", "p"), (-1, 1), solved, strict=True):
        along_c = (math.cos(angle) / _B[carrier][0]) ** 2
        along_a = (math.sin(angle) / _B[carrier][1]) ** 2
        saturation = _A[carrier][0] ** (along_c / (along_c + along_a)) * _A[carrier][1] ** (
            along_a / (along_c + along_a)
        )
        assert material.cal_coefficient(1.2e8, sign, 300.0) == pytest.approx(saturation)
        assert from_solver == pytest.approx(saturation)
        assert 0.0 < material.cal_coefficient(8e7, sign, 300.0) < saturation
