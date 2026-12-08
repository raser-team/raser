"""The alpha spectrum of p + 11B -> 3 alpha and the energy from a time of flight."""

from __future__ import annotations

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
