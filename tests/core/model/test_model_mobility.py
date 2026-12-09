import math

import pytest

from raser.core.model.material import Material


@pytest.mark.parametrize(("charge", "low_field"), [(+1, 2064.0), (-1, 1714.0)])
def test_diamond_mobility_at_low_field_is_the_fitted_low_field_mobility(
    charge: int, low_field: float
) -> None:
    mobility = Material("Diamond").cal_mobility(300.0, 0.0, charge, 1.0)

    assert mobility == pytest.approx(low_field, rel=1e-3)


@pytest.mark.parametrize(("charge", "measured"), [(+1, 7.5e6), (-1, 5.6e6)])
def test_diamond_drift_velocity_matches_the_measurement_at_0p8_v_per_um(
    charge: int, measured: float
) -> None:
    # Pernegger et al., J. Appl. Phys. 97 (2005) 073704, section IV: the drift
    # velocities measured at 0.8 V/um, in cm/s.
    field = 8.0e3
    velocity = Material("Diamond").cal_mobility(300.0, 0.0, charge, field) * field

    assert velocity == pytest.approx(measured, rel=2e-2)


@pytest.mark.parametrize("doping", [1.94e17, -1.94e17])
def test_sic_electron_mobility_is_halved_at_the_reference_doping(doping: float) -> None:
    # Schaffer et al., MRS Proc. 339 (1994) 595, 4H-SiC perpendicular to c:
    # mu_max 947 cm^2/(V s), mu_min 0 and N_ref 1.94e17 cm^-3 for electrons.
    mobility = Material("SiC").cal_mobility(300.0, doping, -1, 0.0)

    assert mobility == pytest.approx(947.0 / 2, rel=1e-12)


@pytest.mark.parametrize("temperature", [300.0, 254.0])
@pytest.mark.parametrize("charge", [+1, -1])
def test_reggiani_mobility_is_continuous_at_zero_doping(
    temperature: float, charge: int
) -> None:
    # The lattice term and the second-stage drop both tend to mu_L as N -> 0,
    # so the doping at zero does not leave either side behind.
    t = temperature / 300.0
    if charge > 0:
        lattice = 470.50 * math.pow(t, -2.16)
    else:
        lattice = 1441.0 * math.pow(t, -2.45 + 0.07 * t)
    material = Material("Si", mobility_model="Reggiani")
    zero_doping = material.cal_mobility(temperature, 0.0, charge, 0.0)
    donor_side = material.cal_mobility(temperature, 1e-3, charge, 0.0)
    acceptor_side = material.cal_mobility(temperature, -1e-3, charge, 0.0)

    assert zero_doping == pytest.approx(lattice, rel=1e-12)
    assert donor_side == pytest.approx(zero_doping, rel=1e-6, abs=0)
    assert acceptor_side == pytest.approx(zero_doping, rel=1e-6, abs=0)


def _reggiani_low_field_and_mu_0(doping: float, charge: int) -> tuple[float, float]:
    """The Reggiani low-field mobility of 300 K at `doping`, with the -2 exponent."""
    if charge > 0:
        mu_l, mu_0_d, mu_0_a, mu_1_d, mu_1_a = 470.50, 90.0, 44.0, 28.2, 28.2
        alpha_d, alpha_a = 0.77, 0.719
        c_r_d, c_r_a = 1.30e18, 2.45e17
        c_s_d, c_s_a = 1.10e18, 6.10e20
    else:
        mu_l, mu_0_d, mu_0_a, mu_1_d, mu_1_a = 1441.0, 62.2, 132.0, 48.6, 73.5
        alpha_d, alpha_a = 0.68, 0.72
        c_r_d, c_r_a = 8.30e16, 1.22e17
        c_s_d, c_s_a = 4e20, 7e20
    n_d = max(doping, 0.0)
    n_a = max(-doping, 0.0)
    mu_0 = mu_0_d if doping >= 0 else mu_0_a
    mu_1 = mu_1_d if doping >= 0 else mu_1_a
    u = n_d / c_s_d + n_a / c_s_a
    lattice_term = (n_d / c_r_d) ** alpha_d + (n_a / c_r_a) ** alpha_a
    low_field = mu_0 + (mu_l - mu_0) / (1.0 + lattice_term) - mu_1 / (1.0 + u**-2)
    return low_field, mu_0


@pytest.mark.parametrize("doping", [1e21, -1e21])
@pytest.mark.parametrize("charge", [+1, -1])
def test_reggiani_ultra_high_doping_follows_the_minus_two_exponent(
    doping: float, charge: int
) -> None:
    # Reggiani et al., VLSI Design 10 (2000) 467: the second-stage drop falls
    # as u^-2 in u = N_D / C_s_d + N_A / C_s_a, so at 1e21 cm^-3 both carriers
    # are below mu_0 by nearly the whole mu_1.
    material = Material("Si", mobility_model="Reggiani")
    low_field, mu_0 = _reggiani_low_field_and_mu_0(doping, charge)

    assert material.cal_mobility(300.0, doping, charge, 0.0) == pytest.approx(
        low_field, rel=1e-12
    )
    assert low_field < 0.9 * mu_0


@pytest.mark.parametrize(
    ("material", "mobility_model"),
    [("Si", "Selberherr"), ("Si", "Reggiani"), ("SiC", "Das"), ("Diamond", "Pernegger")],
)
def test_a_negative_field_is_refused(material: str, mobility_model: str) -> None:
    # The models take the field magnitude, so a negative field is a caller error.
    with pytest.raises(ValueError, match="electric_field must be non-negative, got -10000.0"):
        Material(material, mobility_model=mobility_model).cal_mobility(300.0, 0.0, -1, -1e4)
