"""The levels of a dopant at its concentration, and its free holes.

`_levels` gives each level [eV, fraction] with the ionization energy lowered
by the concentration of the dopant as the table gives it. `free_holes` solves
the compensated p-type neutrality for a single-level acceptor: Sze and Ng,
Physics of Semiconductor Devices, 3rd ed. (2007), section 1.4.3, p. 22;
Spera et al., Mater. Sci. Semicond. Process. 93 (2019) 274, eqs. 5, 6; TCAD
Parameters for 4H-SiC: A Review, arXiv:2410.06798, section 10.1.
"""

import math

from .band_structure import BAND_STRUCTURE
from .dopants import DOPANTS
from .impact_ionization import BOLTZMANN_EV_PER_K


def _levels(dopant, concentration_cm3):
    """(ionization energy [eV], fraction) of each level at this concentration."""
    fall_ev = dopant.fall_ev_cm * concentration_cm3 ** (1 / 3)
    return [(energy - fall_ev, fraction) for energy, fraction in dopant.levels]


def free_holes(material, element, acceptors_cm3, donors_cm3, temperature_k):
    """Free holes [cm^-3] of a layer of `material` with `acceptors_cm3` of the
    acceptor `element`, partly ionized, and `donors_cm3` of compensating
    donors, fully ionized; electrons and n_i neglected. The neutrality
    p (p + N_D + a) = a (N_A - N_D), a = N_v exp(-dE/kT) / g, solved for p:
    Spera et al., Mater. Sci. Semicond. Process. 93 (2019) 274, eqs. 5, 6.

    In units of s = sqrt(a (N_A - N_D)) the neutrality is q^2 + t q = 1 with
    q = p / s and t = (N_D + a) / s, and its positive root is
    q = 2 / (t + sqrt(t^2 + 4)): nothing is subtracted, so that the holes
    of a frozen-out layer, many orders below N_D, keep their digits, and s
    is a number where a itself is below the smallest one. More donors than
    acceptors leave no hole to solve for and raise ValueError.
    """
    dopant = DOPANTS[material][element]
    if dopant.kind != "acceptor" or len(dopant.levels) != 1:
        raise ValueError(f"{element} in {material} is not an acceptor of one level")
    if acceptors_cm3 < donors_cm3:
        raise ValueError(
            f"{donors_cm3} donors per cm^3 compensate all of the {acceptors_cm3} "
            f"acceptors of {element} in {material}"
        )
    ((level_ev, _),) = _levels(dopant, acceptors_cm3)
    states_cm3 = BAND_STRUCTURE[material]["N_v"].value(T=temperature_k) / dopant.degeneracy
    uncompensated_cm3 = acceptors_cm3 - donors_cm3
    # exp(-dE/2kT) may underflow where its product with the densities does
    # not: it is multiplied in as two factors, after their square root
    frozen = math.exp(-level_ev / (4 * BOLTZMANN_EV_PER_K * temperature_k))
    scale_cm3 = math.sqrt(states_cm3 * uncompensated_cm3) * frozen * frozen
    if scale_cm3 == 0:  # no acceptor uncompensated, or none ionized
        return 0.0
    taken = (
        donors_cm3 / scale_cm3
        + math.sqrt(states_cm3 / uncompensated_cm3) * frozen * frozen
    )
    return 2 * scale_cm3 / (taken + math.hypot(taken, 2))
