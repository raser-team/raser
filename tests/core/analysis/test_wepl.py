import numpy as np
import pytest
from numpy.typing import ArrayLike
from scipy.integrate import solve_ivp

from raser.core.analysis.wepl import WATER_DENSITY
from raser.core.analysis.wepl import water_stopping_power
from raser.core.analysis.wepl import wepl

# NIST PSTAR for liquid water (material 276), electronic stopping power [MeV cm2/g].
# https://physics.nist.gov/PhysRefData/Star/Text/PSTAR-t.html
PSTAR_ELECTRONIC = {
    10.0: 45.64,
    50.0: 12.44,
    100.0: 7.286,
    150.0: 5.443,
    200.0: 4.491,
    250.0: 3.910,
}


def test_stopping_power_matches_pstar_within_one_percent() -> None:
    stopping_power = water_stopping_power(np.array(list(PSTAR_ELECTRONIC)))

    assert stopping_power == pytest.approx(list(PSTAR_ELECTRONIC.values()), rel=0.01)
    assert np.all(np.diff(stopping_power) < 0)


def test_wepl_recovers_water_thickness_from_energy_transport() -> None:
    solution = solve_ivp(
        lambda x, energy: -WATER_DENSITY * water_stopping_power(energy) / 10,
        [0.0, 100.0],
        [200.0],
        method="DOP853",
        rtol=1e-12,
        atol=1e-12,
    )

    assert solution.success
    assert float(wepl(200.0, solution.y[0, -1])) == pytest.approx(100.0, rel=1e-6)


@pytest.mark.parametrize(
    ("e_in", "e_out", "range_in", "range_out"),
    [
        (200.0, 10.0, 25.96, 0.1230),
        (200.0, 100.0, 25.96, 7.718),
        (250.0, 10.0, 37.94, 0.1230),
    ],
)
def test_wepl_matches_pstar_csda_range_difference_within_one_percent(
    e_in: float, e_out: float, range_in: float, range_out: float
) -> None:
    # PSTAR CSDA range in g/cm2, converted to mm at 1 g/cm3.
    assert float(wepl(e_in, e_out)) == pytest.approx(
        (range_in - range_out) * 10, rel=0.01
    )


def test_wepl_is_monotone_and_additive() -> None:
    full, upper, zero = wepl(200.0, [10.0, 100.0, 200.0])
    lower = float(wepl(100.0, 10.0))

    assert full > upper > zero == 0.0
    assert full > lower > 0.0
    assert full == pytest.approx(upper + lower, abs=1e-9, rel=0)


def test_scalar_and_broadcast_array_results() -> None:
    scalar = wepl(200, np.float32(100))
    stopping_power = water_stopping_power(200)
    pairwise = wepl([[200], [150]], np.array([10, 100, 150]))

    assert isinstance(scalar, np.ndarray) and scalar.shape == ()
    assert isinstance(stopping_power, np.ndarray) and stopping_power.shape == ()
    assert pairwise.shape == (2, 3)
    assert scalar.dtype == stopping_power.dtype == pairwise.dtype == np.float64
    assert pairwise[0, 1] == float(scalar)
    assert pairwise[1, 2] == 0.0
    assert wepl(np.empty((0, 1)), [100, 150]).shape == (0, 2)


def test_roundoff_reversal_includes_limit_and_rejects_next_float() -> None:
    entrance = 200.0
    limit = entrance + 1e-9
    next_above = np.nextafter(limit, np.inf)
    next_below = np.nextafter(entrance, -np.inf)

    thickness = wepl(
        entrance, [next_below, entrance, np.nextafter(entrance, np.inf), limit]
    )

    assert thickness[0] > 0.0
    np.testing.assert_array_equal(thickness[1:], 0.0)
    with pytest.raises(ValueError, match=r"e_out exceeds e_in.*indices \[\[1\]\]"):
        wepl(entrance, [limit, next_above])
    with pytest.raises(ValueError, match=r"e_out exceeds e_in"):
        wepl(150.0, 200.0)


@pytest.mark.parametrize(
    "energy",
    [
        -1.0,
        0.0,
        np.nextafter(10.0, -np.inf),
        np.nextafter(250.0, np.inf),
        1e300,
        np.nan,
        np.inf,
        -np.inf,
    ],
)
def test_energy_bounds_apply_to_stopping_power_and_both_endpoints(
    energy: float,
) -> None:
    with pytest.raises(ValueError, match=r"energy at indices \[\[1\]\].*\[10, 250\]"):
        water_stopping_power([100.0, energy])
    with pytest.raises(ValueError, match=r"e_in at indices.*\[10, 250\]"):
        wepl(energy, 100.0)
    with pytest.raises(ValueError, match=r"e_out at indices.*\[10, 250\]"):
        wepl(200.0, energy)


@pytest.mark.parametrize(
    "energy",
    [True, np.array([False]), [200.0, np.bool_(True)], "200", np.array([200 + 1j])],
)
def test_nonnumeric_energy_is_rejected_before_casting(energy: ArrayLike) -> None:
    with pytest.raises(ValueError, match="energy must contain real numbers"):
        water_stopping_power(energy)
    with pytest.raises(ValueError, match="e_in must contain real numbers"):
        wepl(energy, 100.0)
    with pytest.raises(ValueError, match="e_out must contain real numbers"):
        wepl(200.0, energy)


def test_invalid_energies_are_rejected_before_empty_broadcast() -> None:
    with pytest.raises(ValueError, match="e_in at indices"):
        wepl(np.nan, np.empty(0))
    with pytest.raises(ValueError, match="e_out at indices"):
        wepl(np.empty(0), 300.0)


def test_masked_values_and_incompatible_shapes_raise() -> None:
    with pytest.raises(ValueError, match="e_out contains masked energies"):
        wepl(200.0, np.ma.array([150.0, 100.0], mask=[True, False]))
    with pytest.raises(ValueError, match=r"e_in shape \(2,\).*e_out shape \(3,\)"):
        wepl([200, 150], [100, 50, 20])
