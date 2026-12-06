import math
from decimal import Decimal, localcontext

import pytest

from raser.core.model.incomplete_ionization import free_holes, ionized_fraction

K_EV = 8.617333262e-5


def test_a_donor_is_half_ionized_where_g_n_equals_n1() -> None:
    # Si:P, 0.046 eV, g = 2, at 300 K with N_c = 2.82e19 /cm3.
    n1 = 2.82e19 * math.exp(-0.046 / (K_EV * 300.0))
    fraction = ionized_fraction("Si", "P")

    assert fraction.value(carriers=n1 / 2, N_band=2.82e19, T=300.0) == pytest.approx(0.5)
    assert fraction.value(carriers=1e10, N_band=2.82e19, T=300.0) == pytest.approx(1.0, abs=1e-8)


def test_an_acceptor_is_half_ionized_where_g_p_equals_p1() -> None:
    # Si:B, 0.044 eV, g = 4, at 300 K with N_v = 1.83e19 /cm3.
    p1 = 1.83e19 * math.exp(-0.044 / (K_EV * 300.0))

    assert ionized_fraction("Si", "B").value(carriers=p1 / 4, N_band=1.83e19, T=300.0) == pytest.approx(0.5)


def test_the_two_sites_of_nitrogen_in_4h_sic_ionize_apart() -> None:
    # Half on the hexagonal site (53.3 meV), half on the cubic one (99.6 meV),
    # at 254 K: where the hexagonal site is half ionized the cubic one is far less.
    n1_hex = 1.7e19 * math.exp(-0.0533 / (K_EV * 254.0))
    n1_cubic = 1.7e19 * math.exp(-0.0996 / (K_EV * 254.0))
    electrons = n1_hex / 2
    expected = 0.5 * 0.5 + 0.5 / (1 + 2 * electrons / n1_cubic)

    fraction = ionized_fraction("SiC", "N").value(carriers=electrons, N_band=1.7e19, T=254.0)

    assert fraction == pytest.approx(expected)
    assert fraction < 0.4


def test_a_frozen_out_dopant_is_not_ionized_unless_there_are_no_carriers() -> None:
    # Diamond N, 1.7 eV deep, at 20 K: n1 underflows to zero.
    fraction = ionized_fraction("Diamond", "N")

    assert fraction.value(carriers=1.0, N_band=1e18, T=20.0) == 0.0
    assert fraction.value(carriers=0.0, N_band=1e18, T=20.0) == 1.0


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


def test_a_dense_dopant_ionizes_more_as_its_level_falls() -> None:
    sparse = ionized_fraction("SiC", "Al", 1e16).value(carriers=1e17, N_band=2.49e19, T=300.0)
    dense = ionized_fraction("SiC", "Al", 1e20).value(carriers=1e17, N_band=2.49e19, T=300.0)

    assert dense > 1.5 * sparse
