import math
from decimal import Decimal, localcontext

import pytest

from raser.core.model import incomplete_ionization
from raser.core.model.dopants import DOPANTS
from raser.core.model.incomplete_ionization import _levels, free_holes

K_EV = 8.617333262e-5


def test_levels_fall_with_the_cube_root_of_the_concentration() -> None:
    sparse = _levels(DOPANTS["SiC"]["Al"], 1e16)
    dense = _levels(DOPANTS["SiC"]["Al"], 1e20)

    assert len(sparse) == len(dense) == 1
    assert sparse[0][0] == pytest.approx(0.216 - 3e-8 * 1e16 ** (1 / 3))
    assert dense[0][0] == pytest.approx(0.216 - 3e-8 * 1e20 ** (1 / 3))
    assert dense[0][0] < sparse[0][0]
    assert sparse[0][1] == dense[0][1] == 1.0


def test_levels_keep_the_two_sites_and_fractions_of_nitrogen_in_sic() -> None:
    levels = _levels(DOPANTS["SiC"]["N"], 1e17)

    assert [energy for energy, _ in levels] == [
        pytest.approx(0.0533),
        pytest.approx(0.0996),
    ]
    assert [fraction for _, fraction in levels] == [0.5, 0.5]


def test_aluminium_in_sic_frees_holes_as_the_neutrality_gives() -> None:
    # p + N_D = N_A p1/g / (p1/g + p), p1/g = N_v exp(-dE/kT)/4 at 300 K,
    # dE = 216 meV - 3e-8 eV cm N_A^(1/3)
    acceptors = 1e17
    level = 0.216 - 3e-8 * acceptors ** (1 / 3)
    p1_g = 4.8e15 * 300.0**1.5 / 4 * math.exp(-level / (K_EV * 300.0))

    for donors in (0.0, 5e16):
        holes = free_holes("SiC", "Al", acceptors, donors, 300.0)
        assert holes + donors == pytest.approx(acceptors * p1_g / (p1_g + holes), rel=1e-9)
    assert free_holes("SiC", "Al", acceptors, 5e16, 300.0) < 0.5 * free_holes("SiC", "Al", acceptors, 0.0, 300.0)


def _holes_of_the_neutrality(acceptors: float, donors: float, kelvin: float) -> float:
    """Free holes [cm^-3] of SiC:Al from p^2 + (N_D + a) p - a (N_A - N_D) = 0,
    a = N_v exp(-dE/kT)/4, by the usual root in 700 digits: at 3.3 K the
    two terms it subtracts agree in their first 318."""
    level = 0.216 - 3e-8 * acceptors ** (1 / 3)
    with localcontext() as context:
        context.prec = 700
        a = Decimal(4.8e15 * kelvin**1.5 / 4) * (-Decimal(level) / (Decimal(K_EV) * Decimal(kelvin))).exp()
        taken = Decimal(donors) + a
        root = (taken * taken + 4 * a * (Decimal(acceptors) - Decimal(donors))).sqrt()
        return float((root - taken) / 2)


@pytest.mark.parametrize(
    ("acceptors", "donors", "kelvin", "about"),
    [
        (1e17, 5e16, 300.0, 4e15),
        (1e16, 1e15, 30.0, 1e-17),  # 32 orders below the donors
        (1e16, 0.0, 3.0, 8e-161),  # a itself is below the smallest double
        (1e16, 1e15, 3.3, 6e-304),  # N_D / s is 1e159: its square is no double
    ],
)
def test_frozen_out_aluminium_in_sic_keeps_the_holes_of_the_neutrality(
    acceptors: float, donors: float, kelvin: float, about: float
) -> None:
    exact = _holes_of_the_neutrality(acceptors, donors, kelvin)

    assert exact == pytest.approx(about, rel=0.5, abs=0)
    assert free_holes("SiC", "Al", acceptors, donors, kelvin) == pytest.approx(exact, rel=1e-12, abs=0)


def test_acceptors_all_compensated_free_no_hole_and_fewer_than_the_donors_are_refused() -> None:
    assert free_holes("SiC", "Al", 1e16, 1e16, 300.0) == 0.0
    with pytest.raises(ValueError, match="compensate all"):
        free_holes("SiC", "Al", 1e16, 2e16, 300.0)


def test_the_module_defines_only_one_public_function() -> None:
    public_functions = [
        name
        for name, value in vars(incomplete_ionization).items()
        if not name.startswith("_")
        and getattr(value, "__module__", None) == incomplete_ionization.__name__
    ]

    assert public_functions == ["free_holes"]
