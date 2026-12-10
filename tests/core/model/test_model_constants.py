"""The basic constants are the CODATA 2018 values, and the model reads them."""

import math

import pytest

from raser.core.model import constants
from raser.core.model.band_structure import (
    BAND_STRUCTURE,
    BANDGAP_NARROWING,
    SLOTBOOM_MIN_TEMPERATURE_K,
    silicon_thermal_velocities,
    slotboom_reference_shift_j,
)
from raser.core.model.impact_ionization import BOLTZMANN_EV_PER_K
from raser.core.model.material import Material


def test_the_constants_are_the_codata_2018_values() -> None:
    assert constants.ELEMENTARY_CHARGE_C == 1.602176634e-19
    assert constants.BOLTZMANN_J_PER_K == 1.380649e-23
    assert constants.BOLTZMANN_EV_PER_K == 8.617333262e-5
    assert constants.PLANCK_J_S == 6.62607015e-34
    assert constants.LIGHT_SPEED_M_S == 2.99792458e8
    assert constants.ELECTRON_MASS_KG == 9.1093837015e-31
    assert constants.VACUUM_PERMITTIVITY_F_PER_M == 8.8541878128e-12
    assert constants.VACUUM_PERMITTIVITY_F_PER_CM == 8.8541878128e-14


def test_the_effective_masses_use_the_codata_electron_mass() -> None:
    si = Material("Si")
    sic = Material("SiC")

    assert si.electron_mass == 0.26 * constants.ELECTRON_MASS_KG
    assert si.hole_mass == 0.386 * constants.ELECTRON_MASS_KG
    assert sic.electron_mass == 0.29 * constants.ELECTRON_MASS_KG
    assert sic.hole_mass == 1.0 * constants.ELECTRON_MASS_KG


def test_the_ev_boltzmann_is_the_si_one_over_the_charge() -> None:
    assert BOLTZMANN_EV_PER_K is constants.BOLTZMANN_EV_PER_K
    assert constants.BOLTZMANN_EV_PER_K == pytest.approx(
        constants.BOLTZMANN_J_PER_K / constants.ELEMENTARY_CHARGE_C, rel=1e-10
    )


@pytest.mark.parametrize(
    ("material", "gap_ev"),
    [
        # Si: Varshni (1967) / Thurmond (1975) Eq. [21] at 300 K
        ("Si", 1.1700 - 4.73e-4 * 300.0**2 / (300.0 + 636.0)),
        ("SiC", 3.26),
        ("Diamond", 5.47),
    ],
)
def test_the_band_gap_is_the_gap_in_ev_times_the_codata_charge(
    material: str, gap_ev: float
) -> None:
    assert BAND_STRUCTURE[material]["E_g"].value(T=300.0) == pytest.approx(
        gap_ev * constants.ELEMENTARY_CHARGE_C, rel=1e-12, abs=0
    )


@pytest.mark.parametrize(
    ("material", "intrinsic_at_300_k"),
    [
        # Si: Green (1990) N_c, N_v with Thurmond (1975) E_g at 300 K (was 8.88718e9 before Green/Thurmond)
        ("Si", 10675519814.763193),
        ("SiC", 8.500595959156117e-9),
        ("Diamond", 1.8608188313616406e-27),
    ],
)
def test_the_intrinsic_density_at_300_k_is_the_codata_one(
    material: str, intrinsic_at_300_k: float
) -> None:
    n_i = BAND_STRUCTURE[material]["n_i"].value(T=300.0)

    assert n_i == pytest.approx(intrinsic_at_300_k, rel=1e-12, abs=0)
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
        abs=0,
    )


def test_silicon_green_1990_dos_thermal_velocities_and_temperature_dependence() -> None:
    # Green (1990) Table I at 300 K: N_c ~ 2.86e19, N_v ~ 3.10e19 cm^-3;
    # thermal velocities 2.046e7 and 1.681e7 cm/s.
    assert BAND_STRUCTURE["Si"]["N_c"].value(T=300.0) == pytest.approx(2.8566e19, rel=1e-4)
    assert BAND_STRUCTURE["Si"]["N_v"].value(T=300.0) == pytest.approx(3.1047e19, rel=1e-4)
    assert BAND_STRUCTURE["Si"]["E_g"].value(T=253.15) > BAND_STRUCTURE["Si"]["E_g"].value(T=300.0)

    v_n, v_p = silicon_thermal_velocities(300.0)
    assert v_n == pytest.approx(2.0460e7, rel=1e-4)
    assert v_p == pytest.approx(1.6805e7, rel=1e-4)
    with pytest.raises(ValueError, match="positive"):
        silicon_thermal_velocities(0.0)


def test_slotboom_bgn_matches_1976_and_1977_papers_and_enforces_250_k_floor() -> None:
    # Slotboom & de Graaff (1976) Eq. (18): at N = N0 = 1e17 cm^-3, Delta V_g0 = V1 * sqrt(0.5).
    bgn_at_n0 = BANDGAP_NARROWING["Si"]["Slotboom"].value(N=1.0e17)
    assert bgn_at_n0 == pytest.approx(
        9.0e-3 * math.sqrt(0.5) * constants.ELEMENTARY_CHARGE_C, rel=1e-12
    )
    # Effective n_ie with reference shift recovers Slotboom (1977) Eq. (1) n_i0,Slotboom(T)
    # times exp(q * Delta V_g0(N) / (2 k T)).
    for temperature in (253.15, 300.0):
        ref_shift = slotboom_reference_shift_j(temperature)
        n_i_green = BAND_STRUCTURE["Si"]["n_i"].value(T=temperature)
        k_t = constants.BOLTZMANN_J_PER_K * temperature
        n_i_slotboom = math.sqrt(
            9.61e32 * temperature**3 * math.exp(-1.206 * constants.ELEMENTARY_CHARGE_C / k_t)
        )
        assert n_i_green * math.exp(ref_shift / (2.0 * k_t)) == pytest.approx(
            n_i_slotboom, rel=1e-12
        )

    assert SLOTBOOM_MIN_TEMPERATURE_K == 250.0
    slotboom_reference_shift_j(250.0)
    with pytest.raises(ValueError, match="250.0 K"):
        slotboom_reference_shift_j(249.9)
