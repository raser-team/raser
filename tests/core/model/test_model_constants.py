"""The basic constants are the CODATA 2018 values, and the model reads them."""

import math

import pytest

from raser.core.model import constants
from raser.core.model.band_structure import BAND_STRUCTURE
from raser.core.model.impact_ionization import BOLTZMANN_EV_PER_K


def test_the_constants_are_the_codata_2018_values() -> None:
    assert constants.ELEMENTARY_CHARGE_C == 1.602176634e-19
    assert constants.BOLTZMANN_J_PER_K == 1.380649e-23
    assert constants.BOLTZMANN_EV_PER_K == 8.617333262e-5
    assert constants.VACUUM_PERMITTIVITY_F_PER_M == 8.8541878128e-12
    assert constants.VACUUM_PERMITTIVITY_F_PER_CM == 8.8541878128e-14


def test_the_ev_boltzmann_is_the_si_one_over_the_charge() -> None:
    assert BOLTZMANN_EV_PER_K is constants.BOLTZMANN_EV_PER_K
    assert constants.BOLTZMANN_EV_PER_K == pytest.approx(
        constants.BOLTZMANN_J_PER_K / constants.ELEMENTARY_CHARGE_C, rel=1e-10
    )


@pytest.mark.parametrize(
    ("material", "gap_ev"), [("Si", 1.12), ("SiC", 3.26), ("Diamond", 5.47)]
)
def test_the_band_gap_is_the_gap_in_ev_times_the_codata_charge(
    material: str, gap_ev: float
) -> None:
    assert (
        BAND_STRUCTURE[material]["E_g"].value(T=300.0)
        == gap_ev * constants.ELEMENTARY_CHARGE_C
    )


@pytest.mark.parametrize(
    ("material", "intrinsic_at_300_k"),
    [
        # sqrt(N_c N_v) exp(-E_g / (2 k T)) with the CODATA 2018 q and k
        ("Si", 8.887183614950495e9),
        ("SiC", 8.500595959156117e-9),
        ("Diamond", 1.8608188313616406e-27),
    ],
)
def test_the_intrinsic_density_at_300_k_is_the_codata_one(
    material: str, intrinsic_at_300_k: float
) -> None:
    n_i = BAND_STRUCTURE[material]["n_i"].value(T=300.0)

    assert n_i == pytest.approx(intrinsic_at_300_k, rel=1e-12)
    assert n_i == pytest.approx(
        math.sqrt(
            BAND_STRUCTURE[material]["N_c"].value(T=300.0)
            * BAND_STRUCTURE[material]["N_v"].value(T=300.0)
        )
        * math.exp(
            -BAND_STRUCTURE[material]["E_g"].value(T=300.0)
            / (2 * constants.BOLTZMANN_J_PER_K * 300.0)
        ),
        rel=1e-12,
    )
