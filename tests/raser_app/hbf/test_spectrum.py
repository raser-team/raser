"""The alpha spectrum of p + 11B -> 3 alpha and the energy from a time of flight."""

from __future__ import annotations

import json
from pathlib import Path
from decimal import Decimal
from decimal import localcontext
from fractions import Fraction
import math

import numpy as np
import pytest

from raser_app.hbf.spectrum import NUCLEAR_MASS_MEV
from raser_app.hbf.spectrum import primary_energy_cm
from raser_app.hbf.spectrum import reactions
from raser_app.hbf.tof import SPEED_OF_LIGHT
from raser_app.hbf.tof import tof_energy


def test_the_three_alphas_conserve_energy_and_momentum() -> None:
    proton_energy = 0.675
    alphas = reactions(proton_energy, 10_000, np.random.default_rng(7))
    m_alpha = NUCLEAR_MASS_MEV["alpha"]
    m_proton = NUCLEAR_MASS_MEV["p"]
    q_value = m_proton + NUCLEAR_MASS_MEV["11B"] - 3.0 * m_alpha

    kinetic = alphas[:, :, 0] - m_alpha
    assert np.sum(kinetic, axis=1) == pytest.approx(
        proton_energy + q_value, rel=0.0, abs=1e-9
    )

    p_proton = math.sqrt((m_proton + proton_energy) ** 2 - m_proton**2)
    total = np.sum(alphas[:, :, 1:], axis=1)
    assert total == pytest.approx(
        np.tile([0.0, 0.0, p_proton], (len(total), 1)), rel=0.0, abs=1e-9
    )


def test_the_primary_alpha_has_the_resonance_energy() -> None:
    proton_energy = 0.675
    excitation = 3.03
    m_proton = NUCLEAR_MASS_MEV["p"]
    m_boron = NUCLEAR_MASS_MEV["11B"]
    m_alpha = NUCLEAR_MASS_MEV["alpha"]
    m_star = NUCLEAR_MASS_MEV["8Be"] + excitation
    s = (m_proton + m_boron) ** 2 + 2.0 * m_boron * proton_energy

    expected = (s + m_alpha**2 - m_star**2) / (2.0 * math.sqrt(s)) - m_alpha
    energy = primary_energy_cm(s, excitation)

    assert energy == pytest.approx(expected, rel=0.0, abs=1e-12)
    assert 4.0 < energy < 4.3


def test_the_time_of_flight_returns_the_energy() -> None:
    energy = 4.0
    gamma = 1.0 + energy / NUCLEAR_MASS_MEV["alpha"]
    beta = math.sqrt(1.0 - 1.0 / gamma**2)
    time_s = 1.0 / (beta * SPEED_OF_LIGHT)

    assert tof_energy(1.0, time_s) == pytest.approx(energy, rel=1e-12)


@pytest.mark.parametrize(
    "distance_m", [0.25, 0.5, 0.85, 1.0, 1.5, 2.0, SPEED_OF_LIGHT]
)
def test_tof_energy_refuses_light_speed_threshold_and_handles_adjacent_floats(
    distance_m: float,
) -> None:
    light_time = distance_m / SPEED_OF_LIGHT
    below = float(np.nextafter(light_time, -np.inf))
    above = float(np.nextafter(light_time, np.inf))

    for candidate in (below, light_time, above):
        if Fraction(299792458) * Fraction(candidate) <= Fraction(distance_m):
            with pytest.raises(ValueError, match="light time"):
                tof_energy(distance_m, candidate)
        else:
            energy = tof_energy(distance_m, candidate)
            assert math.isfinite(energy) and energy > 0.0


def test_tof_energy_handles_huge_finite_inputs_without_overflow() -> None:
    energy = tof_energy(1.0e308, 1.0e300)
    beta = (1.0e308 / 1.0e300) / SPEED_OF_LIGHT
    expected = NUCLEAR_MASS_MEV["alpha"] * (1.0 / math.sqrt(1.0 - beta**2) - 1.0)
    assert math.isfinite(energy)
    assert energy == pytest.approx(expected, rel=1e-12)
    assert energy == pytest.approx(226.445755365, rel=1e-6)


def test_tof_energy_matches_high_precision_reference_near_light_speed_and_subnormals() -> None:
    cases = [
        (1.0, float(np.nextafter(1.0 / SPEED_OF_LIGHT, np.inf))),
        (1.1e-315, 1.0e-323),
    ]
    for distance_m, time_s in cases:
        beta_exact = Fraction(distance_m) / (Fraction(299792458) * Fraction(time_s))
        with localcontext() as ctx:
            ctx.prec = 100
            beta_d = Decimal(beta_exact.numerator) / Decimal(beta_exact.denominator)
            expected = float(
                Decimal.from_float(NUCLEAR_MASS_MEV["alpha"])
                * (Decimal(1) / (Decimal(1) - beta_d * beta_d).sqrt() - Decimal(1))
            )
        assert tof_energy(distance_m, time_s) == pytest.approx(expected, rel=1e-12)
    assert tof_energy(1.1e-315, 1.0) == 0.0


def test_ame2020_q_value_and_pb11_alpha_component_table() -> None:
    q_value = NUCLEAR_MASS_MEV["p"] + NUCLEAR_MASS_MEV["11B"] - 3.0 * NUCLEAR_MASS_MEV["alpha"]
    assert q_value == pytest.approx(8.681932, abs=1.0e-5)

    source_path = (
        Path(__file__).resolve().parents[3]
        / "src/raser/components/source/fusion/pB11_alpha.json"
    )
    data = json.loads(source_path.read_text())
    energies = np.asarray(data["par_energy"], dtype=float)
    assert len(energies) == 200
    assert np.all(np.isfinite(energies))
    assert np.all(np.diff(energies) > 0.0)
    assert 0.0 < energies[0] < 0.2 and 6.0 < energies[-1] < 7.0
    assert "Tilley" in data["description"] and "Stave" in data["description"]
    assert "AME2020" in data["description"]
