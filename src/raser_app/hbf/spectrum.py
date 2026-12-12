"""The alphas of p + 11B -> 3 alpha, in the lab: the spectrum of the app.

The reaction runs at the proton lab energy T_p = 0.675 MeV (the 16.576 MeV
J^pi = 2-, T = 1 resonance of 12C*: J. H. Kelley, J. E. Purcell, and
C. G. Sheu, Nucl. Phys. A 968 (2017) 71, Table 12.19,
doi:10.1016/j.nuclphysa.2017.07.015; H. W. Becker, C. Rolfs, and
H. P. Trautvetter, Z. Phys. A 327 (1987) 341, doi:10.1007/BF01284459)
through 12C* -> alpha_1 + 8Be* -> 3 alpha, with 8Be* in its first excited 2+
resonance at E_x = 3.03 +- 0.01 MeV and width Gamma = 1513 +- 15 keV
(D. R. Tilley et al., Nucl. Phys. A 745 (2004) 155, Table 8.9,
doi:10.1016/j.nuclphysa.2004.09.059). The primary alpha and the
8Be* share the centre-of-mass energy of the 12C*; the pair from 8Be* is back
to back in its rest frame, each with half its mass, and is boosted into the
centre-of-mass frame with the velocity of the 8Be*. The ground-state channel
alpha_0 is left out: 2- -> 0+ + 0+ is forbidden by parity. Directions are
isotropic; the l = 3 correlation of S. Stave et al., Phys. Lett. B 696
(2011) 26 (doi:10.1016/j.physletb.2010.12.015) is not modelled.
"""

from __future__ import annotations

import math

import numpy as np

# Atomic mass unit [MeV] (CODATA 2018: E. Tiesinga et al., Rev. Mod. Phys. 93
# (2021) 025010, doi:10.1103/RevModPhys.93.025010).
ATOMIC_MASS_UNIT = 931.49410242
# Electron mass [MeV] (CODATA 2018).
ELECTRON_MASS = 0.51099895000
# Atomic masses [u] (AME2020: M. Wang et al., Chin. Phys. C 45 (2021) 030003,
# doi:10.1088/1674-1137/abddaf). 1H uses the unrounded table (mass_1.mas20);
# 4He, 8Be, and 11B use the published rounded table (massround.mas20).
# 1H: 1.007825031898(14) u.
HYDROGEN_ATOMIC_MASS = 1.007825031898
# 4He: 4.00260325413(16) u.
HELIUM4_ATOMIC_MASS = 4.00260325413
# 8Be: 8.00530510(4) u.
BERYLLIUM8_ATOMIC_MASS = 8.00530510
# 11B: 11.009305167(13) u.
BORON11_ATOMIC_MASS = 11.009305167

# Nuclear masses [MeV]: the atom less its Z electrons.
NUCLEAR_MASS_MEV = {
    "p": HYDROGEN_ATOMIC_MASS * ATOMIC_MASS_UNIT - 1 * ELECTRON_MASS,
    "alpha": HELIUM4_ATOMIC_MASS * ATOMIC_MASS_UNIT - 2 * ELECTRON_MASS,
    "8Be": BERYLLIUM8_ATOMIC_MASS * ATOMIC_MASS_UNIT - 4 * ELECTRON_MASS,
    "11B": BORON11_ATOMIC_MASS * ATOMIC_MASS_UNIT - 5 * ELECTRON_MASS,
}

# Centre [MeV] (3.03 +- 0.01 MeV) and c.m. full width [MeV] (1513 +- 15 keV)
# of the 8Be 2+ resonance (D. R. Tilley et al., Nucl. Phys. A 745 (2004) 155,
# Table 8.9, doi:10.1016/j.nuclphysa.2004.09.059).
RESONANCE_ENERGY = 3.03
RESONANCE_WIDTH = 1.513


def primary_energy_cm(s: float, excitation: float) -> float:
    """The kinetic energy [MeV] of alpha_1 in the centre-of-mass frame.

    s is the square [MeV^2] of the centre-of-mass energy of the p + 11B
    system; excitation is the energy [MeV] of 8Be* above its ground state.
    In the two-body decay 12C* -> alpha_1 + 8Be* the alpha carries the
    energy (s + m_alpha^2 - M*^2) / (2 sqrt(s)), M* = m_8Be + excitation.
    """
    m_alpha = NUCLEAR_MASS_MEV["alpha"]
    m_star = NUCLEAR_MASS_MEV["8Be"] + excitation
    return (s + m_alpha**2 - m_star**2) / (2.0 * math.sqrt(s)) - m_alpha


def reactions(
    proton_energy: float,
    count: int,
    rng: np.random.Generator,
) -> np.ndarray:
    """The three alphas of `count` reactions p + 11B -> 3 alpha, in the lab.

    proton_energy is the kinetic energy [MeV] of the proton, the 11B at
    rest; rng draws the excitation of 8Be* and the directions. Returns an
    array (count, 3, 4) of the four-momenta (E, px, py, pz) [MeV] of the
    alphas: index 0 is the primary alpha of the 12C* decay, indices 1 and
    2 the pair of the 8Be* decay. Every alpha of every reaction is kept.
    """
    m_p = NUCLEAR_MASS_MEV["p"]
    m_b = NUCLEAR_MASS_MEV["11B"]
    m_be = NUCLEAR_MASS_MEV["8Be"]
    m_alpha = NUCLEAR_MASS_MEV["alpha"]

    s = (m_p + m_b) ** 2 + 2.0 * m_b * proton_energy
    root_s = math.sqrt(s)

    excitation = _excitation(s, count, rng)
    m_star = m_be + excitation

    # 12C* -> alpha_1 + 8Be*, two bodies in the centre-of-mass frame.
    e_primary = (s + m_alpha**2 - m_star**2) / (2.0 * root_s)
    p_primary = np.sqrt(e_primary**2 - m_alpha**2)
    p_alpha1 = p_primary[:, None] * _direction(count, rng)
    # The 8Be* recoils against alpha_1; beta = p / E.
    beta_be = -p_alpha1 / (root_s - e_primary)[:, None]

    # 8Be* -> alpha + alpha, back to back in its rest frame, each with M* / 2.
    p_pair = np.sqrt(m_star**2 / 4.0 - m_alpha**2)
    direction = _direction(count, rng)
    e_one, p_one = _boost(m_star / 2.0, p_pair[:, None] * direction, beta_be)
    e_two, p_two = _boost(m_star / 2.0, -p_pair[:, None] * direction, beta_be)

    energy = np.stack([e_primary, e_one, e_two], axis=1)
    momentum = np.stack([p_alpha1, p_one, p_two], axis=1)

    # Centre-of-mass frame -> lab, along +z with the velocity of p + 11B.
    e_proton = m_p + proton_energy
    beta_cm = math.sqrt(e_proton**2 - m_p**2) / (e_proton + m_b)
    gamma_cm = 1.0 / math.sqrt(1.0 - beta_cm**2)
    energy_lab = gamma_cm * (energy + beta_cm * momentum[..., 2])
    pz_lab = gamma_cm * (momentum[..., 2] + beta_cm * energy)
    return np.stack(
        [energy_lab, momentum[..., 0], momentum[..., 1], pz_lab], axis=-1
    )


def alpha_energies(
    proton_energy: float,
    values: int,
    reactions_count: int,
    seed: int,
) -> np.ndarray:
    """`values` kinetic energies [MeV] of the alphas of p + 11B -> 3 alpha.

    proton_energy is the kinetic energy [MeV] of the proton; reactions_count
    reactions are drawn with numpy.random.default_rng(seed), so the result
    is deterministic for a seed. The kinetic energies of their
    3 * reactions_count alphas are sorted and sampled at the quantiles
    (i + 0.5) / values, i = 0 .. values - 1, and rounded to 1e-4 MeV. The
    spectrum is angle integrated: every alpha counts.
    """
    alphas = reactions(proton_energy, reactions_count, np.random.default_rng(seed))
    energies = np.sort((alphas[:, :, 0] - NUCLEAR_MASS_MEV["alpha"]).ravel())
    quantiles = (np.arange(values) + 0.5) / values
    return np.round(np.quantile(energies, quantiles), 4)


def _excitation(s: float, count: int, rng: np.random.Generator) -> np.ndarray:
    """`count` excitation energies [MeV] of 8Be*.

    A Breit-Wigner of centre RESONANCE_ENERGY and full width RESONANCE_WIDTH,
    truncated to 0 < E* < sqrt(s) - m_alpha - m_8Be, the energy the
    two-body decay has left. A row drawn outside the window is drawn again,
    and only the rejected rows are drawn again.
    """
    upper = math.sqrt(s) - NUCLEAR_MASS_MEV["alpha"] - NUCLEAR_MASS_MEV["8Be"]
    scale = RESONANCE_WIDTH / 2.0
    excitation = np.empty(count)
    pending = np.arange(count)
    while pending.size:
        drawn = RESONANCE_ENERGY + scale * rng.standard_cauchy(pending.size)
        inside = (drawn > 0.0) & (drawn < upper)
        excitation[pending[inside]] = drawn[inside]
        pending = pending[~inside]
    return excitation


def _direction(count: int, rng: np.random.Generator) -> np.ndarray:
    """`count` unit vectors, isotropic on the sphere."""
    vector = rng.normal(size=(count, 3))
    return vector / np.linalg.norm(vector, axis=1)[:, None]


def _boost(
    energy: np.ndarray,
    momentum: np.ndarray,
    beta: np.ndarray,
) -> tuple[np.ndarray, np.ndarray]:
    """Four-momenta boosted by the velocity vector beta [c] of each row.

    energy [MeV] and momentum [MeV] describe one row each; beta has the
    three components of the velocity. Returns the energy [MeV] and the
    momentum [MeV] in the frame that moves with beta.
    """
    beta_squared = np.einsum("ij,ij->i", beta, beta)
    gamma = 1.0 / np.sqrt(1.0 - beta_squared)
    along = np.einsum("ij,ij->i", beta, momentum)
    factor = (gamma - 1.0) * along / beta_squared + gamma * energy
    return gamma * (energy + along), momentum + factor[:, None] * beta
