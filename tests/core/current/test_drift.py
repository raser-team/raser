import json
import pickle
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from raser.supports import seeding
from raser.core.current import drift as drift_module
from raser.core.current.cal_current import CalCurrent, spread_over_bins
from raser.core.current.drift import Cluster, advance, drift, e0
from raser.core.current.drift import induced_charges
from raser.core.current.drift import max_drift_time_of
from raser.core.current.drift import surviving, surviving_and_ends
from raser.core.device.geometry import Placement
from raser.core.field.devsim_field import DevsimField

MOBILITY = 1000.0  # cm^2/V/s
FIELD = 1.0e4  # V/cm, so carriers move at 1e7 cm/s = 100 um/ns
MAX_TIME = 100e-9  # s


class _Field:
    """FIELD along z above z = 10 um, none below; no doping."""

    def get_e_field(self, x, y, z):
        return (0.0, 0.0, FIELD if z >= 10.0 else 0.0)

    def get_doping(self, x, y, z):
        return 0.0

    def get_conductive(self, x, y, z):
        return False

    def get_w_p(self, x, y, z, electrode):
        # two electrodes facing each other at z = 0 and z = 50 um
        return 1.0 - z / 50.0 if electrode == 0 else z / 50.0


def _device():
    return SimpleNamespace(l_x=100.0, l_y=100.0, l_z=50.0, temperature=300.0)


def _mobility(temperature, doping, charge, field):
    return MOBILITY


def _um_ps(point):
    """x, y, z [um] and t [ps] of a point of a path, so that t is not below the tolerance."""
    return [point[0], point[1], point[2], point[3] * 1.0e12]


def test_hole_drifts_along_the_field_and_stops_on_the_surface() -> None:
    # 100 um/ns from z = 25 um: the surface at 50 um is reached after 250 ps
    path, reason = drift(
        50.0, 50.0, 25.0, 1.0e-9, 100.0, _device(), _Field(), _mobility, 3.0e-11, MAX_TIME, diffusion=False
    )

    assert reason == "left_device"
    assert _um_ps(path[1]) == pytest.approx([50.0, 50.0, 28.0, 1030.0])
    assert _um_ps(path[-1]) == pytest.approx([50.0, 50.0, 50.0, 1250.0])
    assert len(path) == 10


class _LateralField:
    """FIELD along z at x = l_x/2, half of FIELD at the quarter points."""

    axes = ("z", "x")

    def get_e_field(self, x, y, z):
        return 0.0, 0.0, FIELD if abs(x - 50.0) < 1e-9 else 0.5 * FIELD

    def get_doping(self, x, y, z):
        return 0.0


def test_max_drift_time_takes_the_slowest_column_of_a_2d_field() -> None:
    # The old centre line alone saw FIELD = 1e4 V/cm and estimated 5 ns; the
    # quarter points at x = 25 and 75 um carry 5e3 V/cm and need 10 ns.
    estimate = max_drift_time_of(_device(), _LateralField(), _mobility)

    assert estimate == pytest.approx(10.0 * 1e-4 * 0.1 * 500 / (MOBILITY * 0.5 * FIELD))
    assert estimate == pytest.approx(1e-8)


def test_a_carrier_stops_by_time_after_the_longest_drift_it_is_given() -> None:
    # 100 um/ns in steps of 30 ps: the final step is clamped to the remaining 10 ps, stopping at 35 um
    path, reason = drift(
        50.0, 50.0, 25.0, 1.0e-9, 100.0, _device(), _Field(), _mobility, 3.0e-11, 1.0e-10, diffusion=False
    )

    assert reason == "time_out"
    assert _um_ps(path[-1]) == pytest.approx([50.0, 50.0, 35.0, 1100.0])


def test_final_drift_step_is_clamped_to_max_drift_time_for_drift_and_diffusion() -> None:
    # max_drift_time = 1 ps with delta_t = 5 ps: must advance 1 ps (0.1 um), not 5 ps (0.5 um)
    path, reason = drift(
        50.0, 50.0, 25.0, 0.0, 100.0, _device(), _Field(), _mobility, 5.0e-12, 1.0e-12, diffusion=False
    )

    assert reason == "time_out"
    assert len(path) == 2
    assert _um_ps(path[-1]) == pytest.approx([50.0, 50.0, 25.1, 1.0])

    # with diffusion enabled, variance on x uses dt_eff = 1 ps (2 D * 1 ps), not delta_t = 5 ps
    seeding.seed_generators(13)
    ends = []
    for _ in range(600):
        diff_path, diff_reason = drift(
            50.0, 50.0, 25.0, 0.0, 100.0, _device(), _Field(), _mobility, 5.0e-12, 1.0e-12, diffusion=True
        )
        assert diff_reason == "time_out"
        assert len(diff_path) == 2
        ends.append(diff_path[-1])

    ends_arr = np.array(ends)
    expected_var = 2.0 * drift_module.kboltz * 300.0 * MOBILITY * 1.0e-12 * 1.0e8
    assert ends_arr[:, 3] * 1.0e12 == pytest.approx(1.0)
    assert ends_arr[:, 0].var() == pytest.approx(expected_var, rel=0.2)


def test_timeout_step_at_nonzero_start_time_stays_strictly_increasing_and_finite() -> None:
    # t0 = 1 ns, delta_t = 2 ps, max_drift_time_ns = 0.002: float subtraction leaves a tiny
    # positive remainder under (max_drift_time - (t - t0)), which must not append a zero-dt point.
    path, reason = drift(
        50.0, 50.0, 25.0, 1.0e-9, -100.0, _device(), _Field(), _mobility, 2.0e-12, 0.002 * 1.0e-9, diffusion=False
    )
    assert reason == "time_out"
    assert len(path) == 2
    assert np.all(np.diff(path[:, 3]) > 0.0)

    # End-to-end CalCurrent produces finite net charge instead of NaN
    class _PlanarField(_Field):
        axes = ("z",)
        cells_either_side = 0
        placement = Placement(("z",))

    device = SimpleNamespace(
        dimension=1,
        is_plugin=lambda: False,
        material="Si",
        temperature=300.0,
        l_x=100.0,
        l_y=100.0,
        l_z=50.0,
        p_x=100.0,
        p_y=100.0,
        x_ele_num=1,
        y_ele_num=1,
        read_ele_num=1,
        read_out_contact=[{"x_span": 0, "y_span": 0, "name": "top"}],
        irradiation_model=None,
        det_model="planar",
        voltage=200.0,
        has_avalanche=False,
        max_drift_time_ns=0.002,
        det_name="planar",
    )
    current = CalCurrent(device, _PlanarField(), [100.0], [[50.0, 50.0, 25.0, 1.0e-9]], diffusion=False)
    assert np.isfinite(current.charge[0])
    assert current.charge[0] != 0.0
    assert np.all(np.diff(current.electron_system.paths[0][:, 3]) > 0.0)
    assert np.all(np.diff(current.hole_system.paths[0][:, 3]) > 0.0)

    # Tiny delta_t below ULP of start time stops cleanly without appending a zero-dt step
    stalled_path, stalled_reason = drift(
        50.0, 50.0, 25.0, 1.0, -100.0, _device(), _Field(), _mobility, 1.0e-18, 1.0e-9, diffusion=False
    )
    assert stalled_reason == "time_out"
    assert len(stalled_path) == 1


@pytest.mark.parametrize("bad_dt", [0.0, -1.0e-12, float("nan"), float("inf"), False])
def test_non_positive_or_non_finite_delta_t_is_rejected(bad_dt) -> None:
    with pytest.raises(ValueError, match="delta_t"):
        drift(50.0, 50.0, 25.0, 0.0, -100.0, _device(), _Field(), _mobility, bad_dt, MAX_TIME, diffusion=False)
    cluster = Cluster.starting(50.0, 50.0, 25.0, 0.0, -100.0)
    with pytest.raises(ValueError, match="delta_t"):
        advance(cluster, _device(), _Field(), _mobility, bad_dt, MAX_TIME, diffusion=False)


def test_spread_over_bins_rejects_non_increasing_step_times() -> None:
    bins = np.zeros(5, dtype=np.float64)
    with pytest.raises(ValueError, match="strictly greater"):
        spread_over_bins(bins, 1.0, 1.0e-9, 1.0e-9, 0.0, 5.0e-12)
    with pytest.raises(ValueError, match="strictly greater"):
        spread_over_bins(bins, 1.0, 2.0e-9, 1.0e-9, 0.0, 5.0e-12)


def test_electron_drifts_against_the_field_and_stops_where_it_is_low() -> None:
    # 100 um/ns from z = 25 um: 15 um to the field-free layer below 10 um
    path, reason = drift(
        50.0, 50.0, 25.0, 0.0, -100.0, _device(), _Field(), _mobility, 3.0e-11, MAX_TIME, diffusion=False
    )

    assert reason == "low_field"
    assert _um_ps(path[1]) == pytest.approx([50.0, 50.0, 22.0, 30.0])
    assert _um_ps(path[-1]) == pytest.approx([50.0, 50.0, 7.0, 180.0])


def test_diffusion_spreads_a_carrier_by_2_d_t_on_each_axis() -> None:
    # D = mobility kT/e = 1000 * 0.025852 cm^2/s; over 100 steps of 1 ps
    # the variance on x is 2 D t = 5.1704e-9 cm^2 = 0.51704 um^2
    seeding.seed_generators(3)
    ends = []
    for _ in range(600):
        path, _ = drift(50.0, 50.0, 30.0, 0.0, 1.0, _device(), _Field(), _mobility, 1.0e-12, MAX_TIME)
        ends.append(path[100])

    x = np.array(ends)[:, 0]
    assert np.array(ends)[:, 3] * 1.0e12 == pytest.approx(100.0)
    assert x.mean() == pytest.approx(50.0, abs=0.1)
    assert x.var() == pytest.approx(0.51704, rel=0.15)


def test_drift_without_diffusion_does_not_ask_the_random_stream(monkeypatch) -> None:
    def no_stream(name):
        raise AssertionError("the random stream was asked")

    monkeypatch.setattr(drift_module, "stream", no_stream)

    path, _ = drift(
        50.0, 50.0, 25.0, 0.0, 100.0, _device(), _Field(), _mobility, 3.0e-11, MAX_TIME, diffusion=False
    )

    assert set(path[:, 0]) == {50.0}


class _Layer(_Field):
    """Below z = 10 um the field is 100 V/cm, and the device conducts there or not."""

    def __init__(self, conducts):
        self.conducts = conducts

    def get_e_field(self, x, y, z):
        return (0.0, 0.0, FIELD if z >= 10.0 else 100.0)

    def get_conductive(self, x, y, z):
        return self.conducts and z < 10.0


def test_electron_is_collected_where_the_device_conducts() -> None:
    path, reason = drift(
        50.0, 50.0, 25.0, 0.0, -100.0, _device(), _Layer(True), _mobility, 3.0e-11, MAX_TIME,
        diffusion=False,
    )

    assert reason == "collected"
    assert _um_ps(path[-1]) == pytest.approx([50.0, 50.0, 7.0, 180.0])


def test_electron_drifts_on_through_a_low_field_where_the_device_does_not_conduct() -> None:
    # 100 V/cm moves it 1 um/ns
    path, reason = drift(
        50.0, 50.0, 25.0, 0.0, -100.0, _device(), _Layer(False), _mobility, 3.0e-11, MAX_TIME,
        diffusion=False,
    )

    assert reason == "left_device"
    assert _um_ps(path[-1]) == pytest.approx([50.0, 50.0, 0.0, 7180.0])


def test_a_pair_collected_between_two_electrodes_induces_its_charge_on_each() -> None:
    # hole from z = 25 to the electrode at 50 um, electron to the low field below 10 um
    hole, _ = drift(
        50.0, 50.0, 25.0, 0.0, 100.0, _device(), _Field(), _mobility, 3.0e-11, MAX_TIME, diffusion=False
    )
    electron, _ = drift(
        50.0, 50.0, 25.0, 0.0, -100.0, _device(), _Field(), _mobility, 3.0e-11, MAX_TIME, diffusion=False
    )
    e0 = 1.602176634e-19  # the charges are compared in units of it

    on_front = induced_charges(hole, 100.0, _Field(), 0) / e0
    assert on_front[0] == pytest.approx(100.0 * -3.0 / 50.0)
    assert on_front.sum() == pytest.approx(100.0 * -0.5)
    assert induced_charges(hole, 100.0, _Field(), 1).sum() / e0 == pytest.approx(100.0 * 0.5)
    # the electron stops at z = 7 um, where the weighting potential is 0.86
    assert induced_charges(electron, -100.0, _Field(), 0).sum() / e0 == pytest.approx(
        -100.0 * (0.86 - 0.5)
    )


class _Hole(_Field):
    """One component of the field has no finite value below z = 20 um, as the
    two-dimensional interpolation gives at points of a coarse mesh."""

    def __init__(self, axis, value):
        self.axis, self.value = axis, value

    def get_e_field(self, x, y, z):
        field = [0.0, 0.0, FIELD]
        if z < 20.0:
            field[self.axis] = self.value
        return tuple(field)


@pytest.mark.parametrize("axis", [0, 1, 2])
@pytest.mark.parametrize("value", [float("nan"), float("inf"), -float("inf")])
def test_drift_stops_with_an_error_naming_the_place_where_the_field_is_not_finite(axis, value) -> None:
    with pytest.raises(ValueError, match=r"x, y, z = 50.0000, 50.0000, 19.0000 um"):
        drift(
            50.0, 50.0, 25.0, 0.0, -100.0, _device(), _Hole(axis, value), _mobility, 3.0e-11, MAX_TIME,
            diffusion=False,
        )


class _Strips(_Field):
    """Strips 30 um apart along x; the field holds the one centred at x = 50 um.

    Its weighting potential falls linearly in depth under the strip, 20 um
    wide, and is zero beside it.
    """

    def get_w_p(self, x, y, z, electrode, offset=(0.0, 0.0)):
        return 1.0 - z / 50.0 if abs(x - offset[0] - 50.0) < 10.0 else 0.0


def test_a_hole_under_the_next_strip_induces_on_that_strip_not_on_the_one_of_the_field() -> None:
    hole, _ = drift(
        80.0, 50.0, 25.0, 0.0, 100.0, _device(), _Strips(), _mobility, 3.0e-11, MAX_TIME, diffusion=False
    )
    e0 = 1.602176634e-19  # the charges are compared in units of it

    assert induced_charges(hole, 100.0, _Strips(), 0).sum() / e0 == pytest.approx(0.0)
    assert induced_charges(hole, 100.0, _Strips(), 0, offset=(30.0, 0.0)).sum() / e0 == (
        pytest.approx(100.0 * -0.5)
    )
    assert induced_charges(hole, 100.0, _Strips(), 0, offset=(-30.0, 0.0)).sum() / e0 == (
        pytest.approx(0.0)
    )


class _Irradiated(_Field):
    """Holes are trapped at 2e9 /s, electrons at 5e9 /s."""

    def get_trap_h(self, x, y, z):
        return 2.0e9

    def get_trap_e(self, x, y, z):
        return 5.0e9


def test_trapping_leaves_the_exponential_of_rate_times_time() -> None:
    # steps of 30 ps: exact step-average is N_start * (-expm1(-x) / x) and end-of-step is N0 exp(-rate * t)
    hole, _ = drift(
        50.0, 50.0, 25.0, 1.0e-9, 100.0, _device(), _Field(), _mobility, 3.0e-11, MAX_TIME, diffusion=False
    )
    electron, _ = drift(
        50.0, 50.0, 25.0, 1.0e-9, -100.0, _device(), _Field(), _mobility, 3.0e-11, MAX_TIME, diffusion=False
    )

    holes, holes_end = surviving_and_ends(hole, 100.0, _Irradiated())
    electrons, electrons_end = surviving_and_ends(electron, -100.0, _Irradiated())

    def avg_factor(x):
        return -np.expm1(-x) / x

    assert len(holes) == len(hole) - 1
    assert np.array_equal(holes, surviving(hole, 100.0, _Irradiated()))
    assert holes[0] == pytest.approx(100.0 * avg_factor(2.0e9 * 30.0e-12))
    assert holes[5] == pytest.approx(100.0 * np.exp(-2.0e9 * 150.0e-12) * avg_factor(2.0e9 * 30.0e-12))
    assert electrons[5] == pytest.approx(-100.0 * np.exp(-5.0e9 * 150.0e-12) * avg_factor(5.0e9 * 30.0e-12))
    # the last step of the hole ends on the surface after 10 of the 30 ps (t = 250 ps)
    assert holes[-1] == pytest.approx(100.0 * np.exp(-2.0e9 * 240.0e-12) * avg_factor(2.0e9 * 10.0e-12))
    assert holes_end[-1] == pytest.approx(100.0 * np.exp(-2.0e9 * 250.0e-12))
    assert electrons_end[-1] == pytest.approx(-100.0 * np.exp(-5.0e9 * 180.0e-12))


@pytest.mark.parametrize(
    ("z_start", "length", "field_z", "carriers", "dt", "expected_z"),
    [
        # IEEE-754: z_start + move * (-z_start / move) == -1.7347e-18 < 0 without clamping
        (0.01401, 300.0, 200.0 / 0.03, -1.0, 5.0e-12, 0.0),
        # IEEE-754: z_start + move * ((length - z_start) / move) == 50.0 + 7.1e-15 > 50 without clamping
        (3.2306199973832217, 50.0, 9017.896200161813, 1.0, 1.0e-9, 50.0),
    ],
)
def test_face_clipping_keeps_endpoints_within_device_bounds(
    z_start: float,
    length: float,
    field_z: float,
    carriers: float,
    dt: float,
    expected_z: float,
) -> None:
    class _UniformField:
        def get_e_field(self, x, y, z):
            return (0.0, 0.0, field_z)

        def get_doping(self, x, y, z):
            return 0.0

        def get_conductive(self, x, y, z):
            return False

    device = SimpleNamespace(l_x=100.0, l_y=100.0, l_z=length, temperature=300.0)
    cluster = Cluster.starting(50.0, 50.0, z_start, 0.0, carriers)
    advance(cluster, device, _UniformField(), _mobility, dt, MAX_TIME, diffusion=False)

    assert cluster.reason == "left_device"
    assert 0.0 <= cluster.position[2] <= length
    assert cluster.position[2] == expected_z
    assert cluster.path[-1][2] == expected_z


def test_one_dimensional_drift_to_boundary_conserves_induced_charge(
    tmp_path: Path,
) -> None:
    thickness_um = 300.0
    z_cm = np.linspace(0.0, thickness_um * 1e-4, 61)
    potential = 200.0 * (1.0 - z_cm / (thickness_um * 1e-4))
    weighting = 1.0 - z_cm / (thickness_um * 1e-4)
    zero = np.zeros_like(z_cm)
    assets = {
        "Potential_200V.pkl": potential,
        "NetDoping_0V.pkl": zero,
        "TrappingRate_p_200V.pkl": zero,
        "TrappingRate_n_200V.pkl": zero,
        "weightingfield/top/Potential_200V.pkl": weighting,
        "Conductive_200V.pkl": zero,
    }
    for rel, values in assets.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(
            pickle.dumps(
                {
                    "points": z_cm.tolist(),
                    "values": values.tolist(),
                    "metadata": {"dimension": 1, "voltage": 200},
                }
            )
        )
    (tmp_path / "node.json").write_text(json.dumps({"axes": ["z"]}))

    field = DevsimField(
        "synthetic-1d",
        200,
        [{"name": "top"}],
        bounds={"z": (0.0, thickness_um)},
        field_directory=tmp_path,
    )
    device = SimpleNamespace(l_x=100.0, l_y=100.0, l_z=thickness_um, temperature=300.0)
    pairs = 413919.0  # ~66.317 fC, same order as 5.42 MeV alpha in diamond

    e_path, e_reason = drift(
        50.0, 50.0, 0.01401, 0.0, -pairs, device, field, _mobility, 5.0e-12, MAX_TIME, diffusion=False
    )
    h_path, h_reason = drift(
        50.0, 50.0, 0.01401, 0.0, pairs, device, field, _mobility, 5.0e-12, MAX_TIME, diffusion=False
    )

    assert e_reason == "left_device"
    assert h_reason == "left_device"
    assert e_path[-1, 2] == 0.0
    assert h_path[-1, 2] == thickness_um

    q_total = float(
        induced_charges(e_path, -pairs, field, 0).sum()
        + induced_charges(h_path, pairs, field, 0).sum()
    )
    assert q_total == pytest.approx(-pairs * e0, rel=1e-12, abs=0)

    # Even if a caller passes a path whose endpoint rounds slightly below 0,
    # get_w_p clamps to the mesh boundary and still conserves the induced charge.
    subzero_path = np.array(
        [[50.0, 50.0, 300.0, 0.0], [50.0, 50.0, -3.47e-18, 1.0e-9]]
    )
    q_subzero = float(induced_charges(subzero_path, -pairs, field, 0).sum())
    assert q_subzero == pytest.approx(-pairs * e0, rel=1e-12, abs=0)

