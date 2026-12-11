"""Shockley-Read-Hall recombination, in cm^-3 s^-1.

U = (n p - n_i^2) / (tau_p (n + n1) + tau_n (p + p1)), of the electron and
hole densities n, p [cm^-3], the intrinsic density n_i, n1 and p1 of the
trap level [cm^-3] and the lifetimes tau_n, tau_p [s] (Sze and Ng, Physics
of Semiconductor Devices, 3rd ed. (2007), section 1.5.4).
"""

import math

from .constants import (
    BOLTZMANN_J_PER_K,
    ELECTRON_MASS_KG,
    ELEMENTARY_CHARGE_C,
    PLANCK_J_S,
)
from .formula import Formula

SRH = Formula(
    "(n*p - n_i^2)/(tau_p*(n + n1) + tau_n*(p + p1))",
    ["n", "p", "n_i", "n1", "p1", "tau_n", "tau_p"],
)

# The lifetimes [s] the field solver has taken; their sources are not
# recorded in the code they come from and have not been found. The trap is
# taken at the intrinsic level: n1 = p1 = n_i (at midgap n1/p1 would be
# N_c/N_v).
SRH_LIFETIME = {
    "Si": {"tau_n": 7e-3, "tau_p": 7e-3},
    "SiC": {"tau_n": 2.5e-6, "tau_p": 0.5e-6},
    "Diamond": {"tau_n": 5.6e-7, "tau_p": 2.4e-7},
}

# Hurkx, Klaassen and Knuvers, IEEE Trans. Electron Devices 39 (1992) 338,
# Eqs. (A2)-(A3). Use the longitudinal 4H-SiC electron mass measured by
# Son et al., Appl. Phys. Lett. 66 (1995) 1074, doi:10.1063/1.113576,
# as the tunnelling mass in units of m_0.
SIC_TAT_TUNNEL_MASS = 0.29
TAT_F_GAMMA_300_K = math.sqrt(
    24 * SIC_TAT_TUNNEL_MASS * ELECTRON_MASS_KG * (BOLTZMANN_J_PER_K * 300) ** 3
) / (100 * ELEMENTARY_CHARGE_C * (PLANCK_J_S / (2 * math.pi)))  # V/cm

# Historical empirical cutoff of the (A2) approximation. Hurkx uses a
# trap-energy-dependent expression (A4) in the strong-field limit.
TAT_SATURATION_FIELD = 1e5
TAT_FIELD_ENHANCEMENT = Formula(
    "2*(3*pi)^0.5*scaled_field*exp(scaled_field^2)",
    ["E", "F_sat", "T"],
    scaled_field="ifelse(E < F_sat, E, F_sat)/(F_gamma_300*(T/300)^1.5)",
    F_gamma_300=TAT_F_GAMMA_300_K,
    pi=math.pi,
)


def tat_a2_upper_bound(temperature_k: float, barrier_j: float) -> float:
    """Upper field bound F_Gamma(T)*sqrt(Delta_E/(3*k_B*T)) [V/cm] of Hurkx Eq. (A2)."""
    f_gamma = TAT_F_GAMMA_300_K * (temperature_k / 300.0) ** 1.5
    return f_gamma * math.sqrt(barrier_j / (3.0 * BOLTZMANN_J_PER_K * temperature_k))
