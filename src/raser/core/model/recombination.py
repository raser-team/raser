"""Shockley-Read-Hall recombination, in cm^-3 s^-1.

U = (n p - n_i^2) / (tau_p (n + n1) + tau_n (p + p1)), of the electron and
hole densities n, p [cm^-3], the intrinsic density n_i, n1 and p1 of the
trap level [cm^-3] and the lifetimes tau_n, tau_p [s] (Sze and Ng, Physics
of Semiconductor Devices, 3rd ed. (2007), section 1.5.4).
The field solver places the trap at the intrinsic level (n1 = p1 = n_i).
At midgap the ratio would be n1/p1 = N_c/N_v.
"""

from .formula import Formula

SRH = Formula(
    "(n*p - n_i^2)/(tau_p*(n + n1) + tau_n*(p + p1))",
    ["n", "p", "n_i", "n1", "p1", "tau_n", "tau_p"],
)

# Lifetimes [s]. Si takes 1 ms, the order of magnitude of detector-grade
# silicon and not the value of one wafer or process: from leakage currents,
# Zhang et al., arXiv:1410.0799, take 1.35 ms for both carriers, and Dalla
# Betta et al., arXiv:1612.00608, find a generation lifetime of 1 to 10 ms.
# The source of the diamond values is not recorded.
# For 4H-SiC these are the zero-doping limits at 300 K of the lifetime
# law in Zhao et al., Solid-State Electronics 47 (2003), p. 378, Eq. (7),
# and p. 379, Table 1 (doi:10.1016/S0038-1101(02)00223-X). The hole
# lifetime is 0.2 times the electron lifetime. Li et al., JINST 21 (2026)
# P03010, Table III, measured 484 ns by TRPL on an unirradiated NJU-PiN
# epitaxial layer, supporting the 0.5 us hole value. Zhao uses ionized
# impurity concentration; N_dop is the local total dopant concentration [cm^-3].
SRH_LIFETIME = {
    "Si": {"tau_n": 1e-3, "tau_p": 1e-3},
    "SiC": {"tau_n": 2.5e-6, "tau_p": 5e-7},
    "Diamond": {"tau_n": 5.6e-7, "tau_p": 2.4e-7},
}

SIC_SRH_LIFETIME = Formula(
    "tau0*(T/300)^1.72/(1+(N_dop/3e17)^0.3)",
    ["tau0", "T", "N_dop"],
)
