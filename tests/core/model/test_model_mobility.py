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


@pytest.mark.parametrize("charge", [+1, -1])
def test_reggiani_mobility_at_zero_doping_is_the_donor_side_limit(charge: int) -> None:
    # Zero doping takes the donor-side Reggiani mobility limit.
    material = Material("Si", mobility_model="Reggiani")
    zero_doping = material.cal_mobility(300.0, 0.0, charge, 0.0)
    donor_side = material.cal_mobility(300.0, 1e-3, charge, 0.0)

    assert zero_doping == pytest.approx(donor_side, rel=1e-6, abs=0)
