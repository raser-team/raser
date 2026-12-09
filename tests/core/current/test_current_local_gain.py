"""Gain along the drift paths, in fields of more than one dimension."""

import math
from types import SimpleNamespace

import pytest

from raser.core import seeding
from raser.core.current import cal_current
from raser.core.current.cal_current import CalCurrent
from raser.core.current.drift import max_drift_time_of
from raser.core.field.gradient import OutOfMeshError
from raser.core.model.material import Material

FIELD = 2.2e5  # V/cm along z, above the threshold of the van Overstraeten - de Man model


class _Field:
    """A uniform field stored in x and z, so that the gain is taken along the paths."""

    axes = ("x", "z")
    cells_either_side = 0

    def get_e_field_cached(self, x, y, z):
        return (0.0, 0.0, FIELD)

    def get_doping_cached(self, x, y, z):
        return 0.0

    def get_conductive(self, x, y, z):
        return False

    def get_w_p(self, x, y, z, electrode):
        return 1.0 - z / 50.0

    def check_breakdown(self, my_d):
        return 0.0


def _device(**changes):
    device = dict(
        dimension=2, is_plugin=lambda: False, material="Si", mobility_model=None, temperature=300.0,
        l_x=100.0, l_y=100.0, l_z=50.0, p_x=100.0, p_y=100.0, x_ele_num=1, y_ele_num=1,
        read_ele_num=1, read_out_contact=[{"x_span": 0, "y_span": 0, "name": "top"}],
        irradiation_model=None, det_model="planar", voltage=200.0, has_avalanche=True,
        avalanche_model="vanOverstraeten", det_name="uniform",
    )
    device.update(changes)
    return SimpleNamespace(**device)


STARTS = [[50.0, 50.0, z, 0.0] for z in (10.0, 25.0, 40.0)]
PAIRS = [100.0, 100.0, 100.0]


def test_a_gain_that_needs_more_clusters_than_allowed_stops_with_an_error() -> None:
    with pytest.raises(ValueError, match="gain_max_carriers = 1"):
        CalCurrent(_device(gain_max_carriers=1), _Field(), PAIRS, STARTS, diffusion=False)


def test_pairs_too_few_to_emit_on_the_way_are_emitted_at_the_end_of_the_path() -> None:
    # with a threshold no segment reaches, every gain pair is still made: each
    # electron multiplies over the depth z it drifts, each hole over 50 um - z
    alpha = Material("Si", avalanche_model="vanOverstraeten").cal_coefficient
    expected = sum(
        pairs * math.expm1(alpha(FIELD, -1, 300.0) * z * 1e-4)
        + pairs * math.expm1(alpha(FIELD, 1, 300.0) * (50.0 - z) * 1e-4)
        for pairs, (_, _, z, _) in zip(PAIRS, STARTS)
    )

    current = CalCurrent(_device(gain_pair_threshold=1e30), _Field(), PAIRS, STARTS, diffusion=False)

    assert sum(current.gain_current.hole_system.carriers) == pytest.approx(expected, rel=1e-6)
    assert len(current.gain_current.hole_system.carriers) == 6
    # each path's pairs start at their pair-weighted middle: growing as
    # exp(alpha s) over the length L a cluster drifts, s from its start,
    # they start L exp(alpha L) / (exp(alpha L) - 1) - 1 / alpha from it
    def middle(alpha, length):
        return length * math.exp(alpha * length) / math.expm1(alpha * length) - 1.0 / alpha

    electron = alpha(FIELD, -1, 300.0) * 1e-4  # /um
    hole = alpha(FIELD, 1, 300.0) * 1e-4
    places = sorted(
        [z - middle(electron, z) for _, _, z, _ in STARTS] + [z + middle(hole, 50.0 - z) for _, _, z, _ in STARTS]
    )
    births = sorted(float(path[0][2]) for path in current.gain_current.hole_system.paths)
    assert births == pytest.approx(places, abs=0.3)


class _ThinLayer(_Field):
    """Gain only between z = 10 and 11 um: an electron from the top face multiplies once."""

    def get_e_field_cached(self, x, y, z):
        return (0.0, 0.0, 3e5 if 10.0 < z < 11.0 else 5e4)


def test_a_gain_that_needs_more_slices_than_places_left_stops_with_an_error() -> None:
    # one emission of four slices, with one place left: not one cluster in their stead
    with pytest.raises(ValueError, match="gain_max_carriers = 1"):
        CalCurrent(
            _device(gain_max_carriers=1, local_gain_emit_slices=4), _ThinLayer(),
            [100.0], [[50.0, 50.0, 50.0, 0.0]], diffusion=False,
        )


def test_a_gain_that_needs_exactly_the_allowed_clusters_is_made_whole(monkeypatch) -> None:
    # steps of 20 ps carry the electron through the 1 um layer in one step:
    # one emission of four slices
    monkeypatch.setitem(cal_current.delta_t, 2, 20e-12)
    current = CalCurrent(
        _device(gain_max_carriers=4, local_gain_emit_slices=4), _ThinLayer(),
        [100.0], [[50.0, 50.0, 50.0, 0.0]], diffusion=False,
    )

    births = sorted(float(path[0][2]) for path in current.gain_current.hole_system.paths)
    assert len(births) == 4
    assert births[-1] - births[0] > 0.5


class _TwoLayers(_Field):
    """Gain between z = 30 and 32 um and between 10 and 12 um, little elsewhere."""

    def get_e_field_cached(self, x, y, z):
        return (0.0, 0.0, FIELD if 10.0 < z < 12.0 or 30.0 < z < 32.0 else 5e4)


def test_gain_pairs_too_few_to_emit_start_in_the_layer_they_grew_in() -> None:
    # an electron from the top face multiplies in both layers, each time by
    # fewer pairs than the threshold: each layer's pairs start in that layer
    current = CalCurrent(
        _device(gain_pair_threshold=1e30), _TwoLayers(), [1.0], [[50.0, 50.0, 50.0, 0.0]], diffusion=False
    )

    gain = current.gain_current.hole_system
    births = sorted((float(path[0][2]), charge) for charge, path in zip(gain.carriers, gain.paths))
    assert len(births) == 2
    assert 9.0 < births[0][0] < 12.5 and 29.0 < births[1][0] < 32.5


class _Trapping(_Field):
    """Electrons and holes trapped at 2e9 /s everywhere."""

    def get_trap_e_cached(self, x, y, z):
        return 2.0e9

    def get_trap_h_cached(self, x, y, z):
        return 2.0e9


def test_the_gain_along_a_path_multiplies_only_the_carriers_not_yet_trapped():
    # an electron cluster from z = 40 um to the face at 0, at the speed v of
    # its path: dN = N (alpha dz - r dt), so it makes N0 alpha / k (exp(k z) - 1)
    # gain pairs, k = alpha - r / v; holes from the top face make none
    alpha = Material("Si", avalanche_model="vanOverstraeten").cal_coefficient(FIELD, -1, 300.0) * 1e-4  # /um
    current = CalCurrent(
        _device(irradiation_model="constant", gain_pair_threshold=1e30), _Trapping(),
        [100.0], [[50.0, 50.0, 40.0, 0.0]], diffusion=False,
    )

    electron = current.electron_system.paths[0]
    speed = 40.0 / electron[-1][3]  # um/s
    k = alpha - 2.0e9 / speed
    made = sum(
        carriers for carriers, path in zip(current.gain_current.hole_system.carriers, current.gain_current.hole_system.paths)
        if path[0][2] < 39.0
    )
    assert made == pytest.approx(100.0 * alpha / k * math.expm1(k * 40.0), rel=0.02)
    assert made < 0.9 * 100.0 * math.expm1(alpha * 40.0)


def test_the_gain_pairs_are_trapped_as_they_drift_from_where_they_start():
    current = CalCurrent(
        _device(irradiation_model="constant"), _Trapping(), [100.0], [[50.0, 50.0, 40.0, 0.0]], diffusion=False,
    )

    gain = current.gain_current.hole_system
    longest = max(range(len(gain.paths)), key=lambda k: gain.paths[k][-1][3] - gain.paths[k][0][3])
    duration = gain.paths[longest][-1][3] - gain.paths[longest][0][3]
    assert gain.remaining[longest][-1] / gain.carriers[longest] == pytest.approx(math.exp(-2.0e9 * duration), rel=0.02)


def test_local_avalanche_with_diffusion_is_consistent_across_time_steps(monkeypatch) -> None:
    # uniform high field over fixed max_drift_time = 2 ps: integrating along deterministic
    # drift distance alpha |v_drift| dt gives the same total gain across time steps with or
    # without diffusion, down to d / sigma ~ 0.25 (dt = 1.5 fs)
    material = Material("Si", avalanche_model="vanOverstraeten")
    duration = 2.0e-12
    expected = sum(
        100.0
        * math.expm1(
            material.cal_coefficient(FIELD, charge, 300.0)
            * material.cal_mobility(300.0, 0.0, charge, FIELD)
            * FIELD
            * duration
        )
        for charge in (-1, 1)
    )

    for dt in (5.0e-12, 0.2e-12, 0.025e-12, 0.0015e-12):
        monkeypatch.setitem(cal_current.delta_t, 2, dt)
        for diffusion in (False, True):
            seeding.seed_generators(7)
            current = CalCurrent(
                _device(max_drift_time_ns=duration * 1e9, gain_pair_threshold=1e30),
                _Field(),
                [100.0],
                [[50.0, 50.0, 25.0, 0.0]],
                diffusion=diffusion,
            )
            made = sum(current.gain_current.hole_system.carriers)
            assert made == pytest.approx(expected, rel=1e-9, abs=0.0)


def test_device_mobility_model_applies_to_drift_timeout_and_local_avalanche() -> None:
    class _DopedField(_Field):
        def get_doping_cached(self, x, y, z):
            return -1.0e17

    duration = 1.0e-12
    sel_mat = Material("Si", mobility_model="Selberherr", avalanche_model="vanOverstraeten")
    reg_mat = Material("Si", mobility_model="Reggiani", avalanche_model="vanOverstraeten")

    def expected_gain(mat: Material) -> float:
        return sum(
            100.0
            * math.expm1(
                mat.cal_coefficient(FIELD, charge, 300.0)
                * mat.cal_mobility(300.0, -1.0e17, charge, FIELD)
                * FIELD
                * duration
            )
            for charge in (-1, 1)
        )

    cur_default = CalCurrent(
        _device(max_drift_time_ns=duration * 1e9, gain_pair_threshold=1e30),
        _DopedField(),
        [100.0],
        [[50.0, 50.0, 25.0, 0.0]],
        diffusion=False,
    )
    cur_reg = CalCurrent(
        _device(mobility_model="Reggiani", max_drift_time_ns=duration * 1e9, gain_pair_threshold=1e30),
        _DopedField(),
        [100.0],
        [[50.0, 50.0, 25.0, 0.0]],
        diffusion=False,
    )

    assert sum(cur_default.gain_current.hole_system.carriers) == pytest.approx(expected_gain(sel_mat), rel=1e-9, abs=0.0)
    assert sum(cur_reg.gain_current.hole_system.carriers) == pytest.approx(expected_gain(reg_mat), rel=1e-9, abs=0.0)
    assert sum(cur_reg.gain_current.hole_system.carriers) != pytest.approx(
        sum(cur_default.gain_current.hole_system.carriers), rel=1e-3
    )

    # Drift displacement also follows Reggiani mobility
    expected_e_dz = reg_mat.cal_mobility(300.0, -1.0e17, -1, FIELD) * FIELD * duration * 1.0e4
    assert 25.0 - cur_reg.electron_system.paths[0][-1][2] == pytest.approx(expected_e_dz, rel=1e-9, abs=0.0)

    # Estimated max_drift_time (without max_drift_time_ns) also uses Reggiani mobility
    reg_dev = _device(mobility_model="Reggiani", has_avalanche=False)
    cur_est = CalCurrent(reg_dev, _DopedField(), [100.0], [[50.0, 50.0, 25.0, 0.0]], diffusion=False)
    expected_est = max_drift_time_of(reg_dev, _DopedField(), reg_mat.cal_mobility)
    sel_est = max_drift_time_of(_device(has_avalanche=False), _DopedField(), sel_mat.cal_mobility)
    assert cur_est.max_drift_time == pytest.approx(expected_est, rel=1e-12, abs=0.0)
    assert cur_est.max_drift_time != pytest.approx(sel_est, rel=1e-3)


def test_local_avalanche_raises_on_invalid_doping_field_or_mobility() -> None:
    class _NanSecondSampleDoping(_Field):
        def get_doping_cached(self, x, y, z):
            if abs(z - 25.0) > 0.05:
                return float("nan")
            return 0.0

    dev = _device(
        max_drift_time_ns=0.001,
        gain_pair_threshold=1e30,
        local_gain_integration_steps=2,
    )
    with pytest.raises(ValueError, match=r"doping at x, y, z = 50\.0000, 50\.0000, .* um"):
        CalCurrent(dev, _NanSecondSampleDoping(), [100.0], [[50.0, 50.0, 25.0, 0.0]], diffusion=False)

    class _NanSampleField(_Field):
        def get_e_field_cached(self, x, y, z):
            if abs(z - 25.0) > 0.05:
                return (0.0, 0.0, float("nan"))
            return (0.0, 0.0, FIELD)

    with pytest.raises(ValueError, match=r"field at x, y, z = 50\.0000, 50\.0000, .* um"):
        CalCurrent(dev, _NanSampleField(), [100.0], [[50.0, 50.0, 25.0, 0.0]], diffusion=False)

    class _ZeroMobilityMaterial(Material):
        def cal_mobility(self, temperature, input_doping, charge, electric_field):
            return 0.0

    # Inject a non-positive mobility during local gain only (after drift succeeds)
    cur = CalCurrent(_device(max_drift_time_ns=0.001, has_avalanche=False), _Field(), [100.0], [[50.0, 50.0, 25.0, 0.0]], diffusion=False)
    gain = object.__new__(cal_current.CalCurrentGain)
    orig = cal_current._material_of
    try:
        cal_current._material_of = lambda my_d, *, avalanche_model=None: _ZeroMobilityMaterial(
            my_d.material, avalanche_model=avalanche_model
        )
        with pytest.raises(ValueError, match=r"mobility at x, y, z = 50\.0000, 50\.0000, .* um"):
            gain._build_local_gain_carriers(dev, _Field(), cur, [], [])
    finally:
        cal_current._material_of = orig


def test_local_gain_skips_only_samples_outside_the_mesh() -> None:
    dev = _device(max_drift_time_ns=0.001, gain_pair_threshold=1e30, local_gain_integration_steps=2)
    cur = CalCurrent(
        _device(max_drift_time_ns=0.001, has_avalanche=False),
        _Field(),
        [100.0],
        [[50.0, 50.0, 25.0, 0.0]],
        diffusion=False,
    )
    gain = object.__new__(cal_current.CalCurrentGain)

    class _InvalidPotential(_Field):
        def get_e_field_cached(self, x, y, z):
            raise ValueError("invalid potential on mesh")

    # a sample inside the mesh that cannot be read is an error, never a silent short integral
    with pytest.raises(
        ValueError,
        match=r"field at x, y, z = 50\.0000, 50\.0000, .* um could not be read: invalid potential on mesh",
    ):
        gain._build_local_gain_carriers(dev, _InvalidPotential(), cur, [], [])

    class _OutsideTheMesh(_Field):
        def get_e_field_cached(self, x, y, z):
            raise OutOfMeshError("{} is outside the mesh".format(z))

    starts: list = []
    pairs: list = []
    gain._build_local_gain_carriers(dev, _OutsideTheMesh(), cur, starts, pairs)
    assert starts == [] and pairs == []
