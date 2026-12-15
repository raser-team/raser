"""Trapping and finite lifetime of the carriers of a cluster."""

import math
from types import SimpleNamespace

import numpy as np
import pytest

from raser.supports import seeding
from raser.core.device.build_device import Detector, device_json
from raser.core.current.cal_current import CalCurrent
from raser.core.current.drift import surviving
from raser.core.current.trapping import (
    Trapping,
    spatial_factor,
    stochastic_survivors,
    survivors_and_ends,
    survivors_at,
)
from raser.core.device.geometry import Placement

STEPS = 50
STEP = 1.0e-10  # s


class _Rates:
    """Electrons and holes trapped at `rate` [1/s] everywhere."""

    def __init__(self, rate):
        self.rate = rate

    def get_trap_e(self, x, y, z):
        return self.rate

    def get_trap_h(self, x, y, z):
        return self.rate


def _path(steps=STEPS, step=STEP):
    """A path of `steps` steps of `step` [s], 1 um long each, along z."""
    z = np.arange(steps + 1, dtype=float)
    return np.column_stack([np.full(steps + 1, 50.0), np.full(steps + 1, 50.0), z, np.arange(steps + 1) * step])


def _device(**keys):
    return SimpleNamespace(**{"irradiation_model": None, "l_z": 50.0, **keys})


def _step_average(carriers, decay):
    cumulative = np.cumsum(decay)
    before = np.concatenate([[0.0], cumulative[:-1]])
    factor = np.where(decay == 0.0, 1.0, -np.expm1(-decay) / np.where(decay == 0.0, 1.0, decay))
    return carriers * np.exp(-before) * factor


def test_without_the_new_keys_the_carriers_are_trapped_as_before() -> None:
    path = _path()
    rates = np.linspace(1.0e8, 5.0e9, STEPS)

    class _Varying:
        def get_trap_h(self, x, y, z):
            return rates[int(z)]

        get_trap_e = get_trap_h

    decay = rates * np.diff(path[:, 3])
    expected = _step_average(100.0, decay)

    settings = Trapping.from_device(_device(irradiation_model="Perugia"))

    assert settings.active
    assert np.array_equal(surviving(path, 100.0, _Varying(), settings), expected)
    assert np.array_equal(surviving(path, 100.0, _Varying()), expected)
    assert not Trapping.from_device(_device()).active


def test_trapping_follows_the_switch_and_not_the_name_of_the_irradiation_model() -> None:
    path = _path()
    field = _Rates(2.0e9)

    off = Trapping.from_device(_device(irradiation_model="Perugia", enable_trapping=False))
    on = Trapping.from_device(_device(enable_trapping=True))

    assert not off.active
    assert surviving(path, 100.0, field, off) == pytest.approx(100.0, abs=0.0)
    step_decay = 2.0e9 * STEP
    avg, end = survivors_and_ends(path, 100.0, field, on)
    assert avg[-1] == pytest.approx(
        100.0 * math.exp(-2.0e9 * (STEPS - 1) * STEP) * (-math.expm1(-step_decay) / step_decay),
        rel=1e-12,
        abs=0.0,
    )
    assert end[-1] == pytest.approx(100.0 * math.exp(-2.0e9 * STEPS * STEP), rel=1e-12, abs=0.0)


def test_a_cluster_with_a_lifetime_and_no_trapping_decays_as_exp_of_time_over_lifetime() -> None:
    path = _path()
    tau = {"electron_lifetime": 3.0e-9, "hole_lifetime": 8.0e-9}
    settings = Trapping.from_device(_device(enable_trapping=True, enable_lifetime_decay=True, **tau))

    holes, holes_end = survivors_and_ends(path, 100.0, _Rates(0.0), settings)
    electrons, electrons_end = survivors_and_ends(path, -100.0, _Rates(0.0), settings)

    assert holes == pytest.approx(_step_average(100.0, np.full(STEPS, STEP / 8.0e-9)), rel=1e-12, abs=0.0)
    assert electrons == pytest.approx(_step_average(-100.0, np.full(STEPS, STEP / 3.0e-9)), rel=1e-12, abs=0.0)
    ends = (np.arange(STEPS) + 1) * STEP
    assert holes_end == pytest.approx(100.0 * np.exp(-ends / 8.0e-9), rel=1e-12, abs=0.0)
    assert electrons_end == pytest.approx(-100.0 * np.exp(-ends / 3.0e-9), rel=1e-12, abs=0.0)


def test_a_lifetime_without_the_switch_is_not_applied_and_the_switch_needs_both_lifetimes() -> None:
    off = Trapping.from_device(_device(enable_trapping=False, electron_lifetime=1.0e-9, hole_lifetime=1.0e-9))
    assert not off.active

    with pytest.raises(ValueError, match="hole_lifetime"):
        Trapping.from_device(_device(enable_lifetime_decay=True, electron_lifetime=1.0e-9))
    with pytest.raises(ValueError, match="above 0"):
        Trapping.from_device(
            _device(enable_lifetime_decay=True, electron_lifetime=0.0, hole_lifetime=1.0e-9)
        )


def test_twice_the_trapping_rate_scale_doubles_the_exponent() -> None:
    path = _path()
    field = _Rates(1.0e9)

    def exponent(scale):
        settings = Trapping.from_device(
            _device(enable_trapping=True, trapping_model={"trapping_rate_scale": scale})
        )
        return -np.log(survivors_and_ends(path, 100.0, field, settings)[1][-1] / 100.0)

    base = exponent({"electron": 1, "hole": 1})
    assert base == pytest.approx(1.0e9 * STEPS * STEP, rel=1e-12, abs=0.0)
    assert exponent({"electron": 1, "hole": 2}) == pytest.approx(2.0 * base, rel=1e-12, abs=0.0)
    # the scale of the electrons is not that of the holes
    settings = Trapping.from_device(
        _device(enable_trapping=True, trapping_model={"trapping_rate_scale": {"electron": 3}})
    )
    assert -np.log(-survivors_and_ends(path, -100.0, field, settings)[1][-1] / 100.0) == pytest.approx(
        3.0 * base, rel=1e-12, abs=0.0
    )
    assert -np.log(survivors_and_ends(path, 100.0, field, settings)[1][-1] / 100.0) == pytest.approx(
        base, rel=1e-12, abs=0.0
    )


def _stochastic(**model):
    return Trapping.from_device(_device(enable_trapping=True, trapping_model={"mode": "stochastic", **model}))


def _mean_fraction(settings, clusters, carriers, rate, path):
    """The last step's share of the carriers left, over `clusters` clusters, and its standard error."""
    left = sum(stochastic_survivors(path, carriers, _Rates(rate), settings)[-1] for _ in range(clusters))
    total = clusters * carriers
    fraction = left / total
    return fraction, math.sqrt(fraction * (1 - fraction) / total)


def test_the_mean_of_the_stochastic_survivors_is_the_deterministic_number() -> None:
    seeding.seed_generators(7)
    path = _path()
    rate = 2.0e8  # trap hazard 1.0 over the path
    expected = surviving(path, 1000.0, _Rates(rate), Trapping())[-1] / 1000.0

    fraction, error = _mean_fraction(_stochastic(), 400, 1000.0, rate, path)

    assert abs(fraction - expected) < 3 * error
    # a rate off by 2 % is outside 3 sigma, so the comparison can tell
    assert abs(fraction - expected * math.exp(-0.02)) > 3 * error


def test_the_stochastic_survivors_follow_the_seed() -> None:
    path = _path()
    settings = _stochastic()

    def draw(seed):
        seeding.seed_generators(seed)
        return stochastic_survivors(path, 500.0, _Rates(2.0e8), settings)

    first = draw(11)
    assert np.array_equal(first, draw(11))
    assert not np.array_equal(first, draw(12))
    # carriers of whole charge are lost whole: 500 carriers of charge 1
    seeding.seed_generators(11)
    assert np.all(first * 2 == np.round(first * 2))


def test_stochastic_lifetime_decay_matches_exp_over_tau() -> None:
    seeding.seed_generators(5)
    path = _path(steps=400)
    settings = Trapping.from_device(
        _device(
            enable_trapping=True,
            enable_lifetime_decay=True,
            electron_lifetime=1.0e-8,
            hole_lifetime=1.0e-8,
            trapping_model={"mode": "stochastic"},
        )
    )

    fraction, error = _mean_fraction(settings, 20, 1000.0, 0.0, path)

    # exp(-t / tau) with t = 40 ns and tau = 10 ns
    assert fraction == pytest.approx(math.exp(-4.0), abs=4 * error + 1.0e-3)


def test_unknown_keys_and_modes_are_refused() -> None:
    with pytest.raises(ValueError, match="mode"):
        Trapping.from_device(_device(trapping_model={"mode": "mean"}))
    with pytest.raises(ValueError, match="random_seed"):
        Trapping.from_device(_device(trapping_model={"random_seed": 1}))
    with pytest.raises(ValueError, match="electron_release_time"):
        Trapping.from_device(_device(trapping_model={"mode": "stochastic", "electron_release_time": 1.0e-9}))
    with pytest.raises(ValueError, match="hole_release_time"):
        Trapping.from_device(_device(trapping_model={"mode": "stochastic", "hole_release_time": 1.0e-9}))
    with pytest.raises(ValueError, match="cell_size_um"):
        Trapping.from_device(
            _device(trapping_model={"spatial_variation": {"enabled": True, "seed": 1, "lognormal_sigma": 0.2}})
        )
    with pytest.raises(ValueError, match=r"HPK-Si-PiN.*trapping_model.*coment"):
        Trapping.from_device(_device(det_name="HPK-Si-PiN", trapping_model={"enabled": True, "coment": "note"}))

    plain = Trapping.from_device(_device(enable_trapping=True, trapping_model={"enabled": True, "spatial_variation": SPATIAL}))
    commented_spatial = {
        "enabled": True,
        "seed": 5,
        "cell_size_um": 10.0,
        "lognormal_sigma": 0.2,
        "comment": "spatial note",
        "interface": {
            "enabled": True,
            "depth_um": 4.0,
            "profile_um": 1.0,
            "comment": "interface note",
            "factor": {"electron": 2.0, "hole": 3.0, "comment": "factor note"},
        },
    }
    commented = Trapping.from_device(
        Detector(
            "HPK-Si-PiN",
            dict(
                device_json("HPK-Si-PiN"),
                enable_trapping=True,
                trapping_model={
                    "enabled": True,
                    "comment": "note",
                    "trapping_rate_scale": {"electron": 1.0, "comment": "scale note"},
                    "spatial_variation": commented_spatial,
                },
            ),
        )
    )
    assert commented == plain


SPATIAL = {
    "enabled": True,
    "seed": 5,
    "cell_size_um": 10.0,
    "lognormal_sigma": 0.2,
    "interface": {
        "enabled": True,
        "depth_um": 4.0,
        "profile_um": 1.0,
        "factor": {"electron": 2.0, "hole": 3.0},
    },
}


def _spatial(**changes):
    block = {**SPATIAL, **changes}
    return Trapping.from_device(
        _device(enable_trapping=True, trapping_model={"spatial_variation": block})
    ).spatial


def test_the_interface_raises_the_rate_at_the_contacts_by_its_factor_and_the_bulk_not() -> None:
    spatial = _spatial(lognormal_sigma=0.0)

    assert spatial_factor(spatial, "electron", 10.0, 10.0, 0.0) == pytest.approx(2.0, rel=1e-12, abs=0.0)
    assert spatial_factor(spatial, "hole", 10.0, 10.0, 50.0) == pytest.approx(3.0, rel=1e-12, abs=0.0)
    assert spatial_factor(spatial, "hole", 10.0, 10.0, 1.0) == pytest.approx(
        1.0 + 2.0 * math.exp(-1.0), rel=1e-12, abs=0.0
    )
    assert spatial_factor(spatial, "electron", 10.0, 10.0, 4.1) == 1.0
    assert spatial_factor(spatial, "electron", 10.0, 10.0, 25.0) == 1.0


def test_the_cells_vary_with_mean_one_and_a_cell_keeps_its_value() -> None:
    seeding.seed_generators(9)
    spatial = _spatial(interface={"enabled": False})
    cells = [(10.0 * i + 1.0, 10.0 * j + 1.0, 10.0 * k + 1.0) for i in range(12) for j in range(12) for k in range(12)]

    values = np.array([spatial_factor(spatial, "hole", *cell) for cell in cells])

    sigma = 0.2
    assert values.mean() == pytest.approx(1.0, abs=4 * math.sqrt((math.exp(sigma**2) - 1) / len(cells)))
    assert np.log(values).std() == pytest.approx(sigma, rel=0.05)
    # the same cell, from another point of it and after others were asked for
    assert spatial_factor(spatial, "hole", 1.0, 1.0, 1.0) == values[0]
    assert spatial_factor(spatial, "hole", 9.0, 5.0, 8.0) == values[0]
    assert spatial_factor(spatial, "electron", 1.0, 1.0, 1.0) == values[0]
    assert len(set(values)) == len(cells)


def test_the_cells_follow_the_job_seed_and_the_seed_of_the_key() -> None:
    def factor(job, key):
        seeding.seed_generators(job)
        return spatial_factor(_spatial(seed=key, interface={"enabled": False}), "hole", 1.0, 1.0, 1.0)

    assert factor(1, 5) == factor(1, 5)
    assert factor(1, 5) != factor(2, 5)
    assert factor(1, 5) != factor(1, 6)


def test_the_cells_do_not_depend_on_which_is_asked_first() -> None:
    spatial = _spatial(interface={"enabled": False})
    seeding.seed_generators(4)
    a_then_b = (spatial_factor(spatial, "hole", 1.0, 1.0, 1.0), spatial_factor(spatial, "hole", 30.0, 1.0, 1.0))
    seeding.seed_generators(4)
    b_then_a = (spatial_factor(spatial, "hole", 30.0, 1.0, 1.0), spatial_factor(spatial, "hole", 1.0, 1.0, 1.0))

    assert a_then_b == b_then_a[::-1]


class _UniformField:
    """10 kV/cm along z, trapped at `rate`; weighting potential falls linearly from z = 0."""

    cells_either_side = 0
    placement = Placement(("z",))
    axes = ("z",)

    def __init__(self, rate):
        self.rate = rate

    def get_e_field(self, x, y, z):
        return (0.0, 0.0, 1.0e4)

    def get_doping(self, x, y, z):
        return 0.0

    def get_conductive(self, x, y, z):
        return False

    def get_w_p(self, x, y, z, electrode):
        return 1.0 - z / 50.0

    def get_trap_e(self, x, y, z):
        return self.rate

    get_trap_h = get_trap_e


def _detector(**keys):
    return SimpleNamespace(**{
        "dimension": 1,
        "is_plugin": lambda: False,
        "material": "Si",
        "mobility_model": None,
        "temperature": 300.0,
        "l_x": 100.0,
        "l_y": 100.0,
        "l_z": 50.0,
        "p_x": 100.0,
        "p_y": 100.0,
        "x_ele_num": 1,
        "y_ele_num": 1,
        "read_ele_num": 1,
        "read_out_contact": [{"x_span": 0, "y_span": 0, "name": "top"}],
        "irradiation_model": None,
        "det_model": "planar",
        "voltage": 200.0,
        "has_avalanche": False,
        **keys,
    })


def _charge(my_d, rate=2.0e9):
    current = CalCurrent(my_d, _UniformField(rate), [100.0], [[50.0, 50.0, 25.0, 0.0]], diffusion=False)
    return current.charge[0]


def test_the_induced_charge_follows_the_trapping_switch_through_the_current() -> None:
    free = _charge(_detector())
    trapped = _charge(_detector(enable_trapping=True))

    assert _charge(_detector(irradiation_model="Perugia", enable_trapping=False)) == free
    assert _charge(_detector(irradiation_model="Perugia")) == trapped
    assert abs(trapped) < 0.8 * abs(free)
    seeding.seed_generators(2)
    stochastic = _charge(_detector(enable_trapping=True, trapping_model={"mode": "stochastic"}))
    assert 0.0 < abs(stochastic) < abs(free)


def test_deterministic_step_average_and_end_survival_are_exact_at_large_decay() -> None:
    # single step with x = Gamma * dt = 2: exact step average is (-expm1(-2))/2 = 0.432332...,
    # exact end-of-step survival is exp(-2) = 0.135335..., whereas midpoint exp(-1) = 0.367879...
    path = _path(steps=1, step=1.0e-12)
    avg, end = survivors_and_ends(path, 100.0, _Rates(2.0e12), Trapping())
    assert avg[0] == pytest.approx(100.0 * (-math.expm1(-2.0) / 2.0), rel=1e-12, abs=0.0)
    assert end[0] == pytest.approx(100.0 * math.exp(-2.0), rel=1e-12, abs=0.0)

    # x = 0 and tiny x stay finite and continuous
    avg0, end0 = survivors_and_ends(path, 100.0, _Rates(0.0), Trapping())
    assert avg0[0] == pytest.approx(100.0, abs=0.0)
    assert end0[0] == pytest.approx(100.0, abs=0.0)
    tiny = 1.0e-14
    avg_tiny, end_tiny = survivors_and_ends(path, 100.0, _Rates(tiny / 1.0e-12), Trapping())
    assert avg_tiny[0] == pytest.approx(100.0 * (1.0 - 0.5 * tiny), rel=1e-12, abs=0.0)
    assert end_tiny[0] == pytest.approx(100.0 * math.exp(-tiny), rel=1e-12, abs=0.0)

    # end-to-end: 1D single step with Gamma = 1e12 /s -> x = 2 on the step;
    # count_ends reports end-of-step survival 100 * exp(-Gamma * t_stop), not midpoint
    rate = 1.0e12
    current = CalCurrent(
        _detector(enable_trapping=True, max_drift_time_ns=0.0019),
        _UniformField(rate),
        [100.0],
        [[50.0, 50.0, 25.0, 0.0]],
        diffusion=False,
    )
    e_stop = current.electron_system.paths[0][-1][3]
    h_stop = current.hole_system.paths[0][-1][3]
    expected_end = 100.0 * math.exp(-rate * e_stop) + 100.0 * math.exp(-rate * h_stop)
    assert current.ends["time_out"][1] == pytest.approx(expected_end, rel=1e-12, abs=0.0)
    # on a linear weighting potential, total induced charge equals the exact exponential integral
    e0 = 1.602176634e-19
    e_dz = current.electron_system.paths[0][-1][2] - 25.0
    h_dz = current.hole_system.paths[0][-1][2] - 25.0
    expected_charge = e0 * (
        -100.0 * (-math.expm1(-rate * e_stop) / (rate * e_stop)) * (-e_dz / 50.0)
        + 100.0 * (-math.expm1(-rate * h_stop) / (rate * h_stop)) * (-h_dz / 50.0)
    )
    assert current.charge[0] == pytest.approx(expected_charge, rel=1e-12, abs=0.0)


def test_stochastic_end_count_uses_mobile_carriers_at_step_end_not_step_average() -> None:
    # single step with x = 2: mobile at step end has expectation exp(-2) ~ 0.1353,
    # whereas step average (before + mobile) / 2 has expectation (1 + exp(-2)) / 2 ~ 0.5677
    path = _path(steps=1, step=1.0e-12)
    settings = _stochastic()
    seeding.seed_generators(17)
    avg, end = survivors_and_ends(path, 1000.0, _Rates(2.0e12), settings)
    assert avg[0] == pytest.approx(0.5 * (1000.0 + end[0]), abs=0.0)
    assert end[0] < 0.4 * avg[0]

    # over many realisations the mean of end matches exp(-2)
    seeding.seed_generators(19)
    clusters = 200
    mean_end = sum(survivors_and_ends(path, 1000.0, _Rates(2.0e12), settings)[1][0] for _ in range(clusters)) / (
        clusters * 1000.0
    )
    expected = math.exp(-2.0)
    error = math.sqrt(expected * (1.0 - expected) / (clusters * 1000.0))
    assert abs(mean_end - expected) < 4 * error

    # end-to-end: single step in CalCurrent, count_ends uses mobile at step end, not step average
    seeding.seed_generators(17)
    current = CalCurrent(
        _detector(enable_trapping=True, max_drift_time_ns=0.0019, trapping_model={"mode": "stochastic"}),
        _UniformField(1.0e12),
        [1000.0],
        [[50.0, 50.0, 25.0, 0.0]],
        diffusion=False,
    )
    assert len(current.electron_system.paths[0]) == 2
    assert len(current.hole_system.paths[0]) == 2
    e_avg = abs(current.electron_system.remaining[0][-1])
    h_avg = abs(current.hole_system.remaining[0][-1])
    expected_end = (2.0 * e_avg - 1000.0) + (2.0 * h_avg - 1000.0)
    assert current.ends["time_out"][1] == pytest.approx(expected_end, rel=1e-12, abs=0.0)
    assert current.ends["time_out"][1] < 0.4 * (e_avg + h_avg)


@pytest.mark.parametrize("mode", ["deterministic", "stochastic"])
@pytest.mark.parametrize("bad_rate", [-1.0e12, -1.0e15, float("nan"), float("inf"), -float("inf")])
def test_trapping_rejects_negative_or_non_finite_rates_in_both_modes(mode: str, bad_rate: float) -> None:
    path = _path(steps=1, step=1.0e-12)
    settings = Trapping(mode=mode)
    with pytest.raises(ValueError, match="trapping rates"):
        survivors_and_ends(path, -100.0, _Rates(bad_rate), settings)
    if mode == "deterministic":
        with pytest.raises(ValueError, match="trapping rates"):
            survivors_at(path, -100.0, _Rates(bad_rate), settings, 0, 0.5)


@pytest.mark.parametrize("mode", ["deterministic", "stochastic"])
def test_trapping_rejects_decreasing_or_non_finite_timestamps_in_both_modes(mode: str) -> None:
    reversed_path = np.array([[50.0, 50.0, 25.0, 1.0e-12], [50.0, 50.0, 24.0, 0.0]])
    nan_path = np.array([[50.0, 50.0, 25.0, 0.0], [50.0, 50.0, 24.0, float("nan")]])
    settings = Trapping(mode=mode)
    with pytest.raises(ValueError, match="timestamps"):
        survivors_and_ends(reversed_path, -100.0, _Rates(1.0e12), settings)
    with pytest.raises(ValueError, match="timestamps"):
        survivors_and_ends(nan_path, -100.0, _Rates(1.0e12), settings)
    if mode == "deterministic":
        with pytest.raises(ValueError, match="timestamps"):
            survivors_at(reversed_path, -100.0, _Rates(1.0e12), settings, 0, 0.5)


def test_lifetime_decay_only_tallies_end_of_step_surviving_count() -> None:
    tau_e = 1.0e-12
    tau_h = 2.0e-12
    current = CalCurrent(
        _detector(
            enable_trapping=False,
            enable_lifetime_decay=True,
            electron_lifetime=tau_e,
            hole_lifetime=tau_h,
            max_drift_time_ns=0.0019,
        ),
        _UniformField(0.0),
        [100.0],
        [[50.0, 50.0, 25.0, 0.0]],
        diffusion=False,
    )
    e_stop = current.electron_system.paths[0][-1][3]
    h_stop = current.hole_system.paths[0][-1][3]
    expected = 100.0 * math.exp(-e_stop / tau_e) + 100.0 * math.exp(-h_stop / tau_h)
    assert current.ends["time_out"][1] == pytest.approx(expected, rel=1e-12, abs=0.0)


@pytest.mark.parametrize("mode", ["deterministic", "stochastic"])
def test_a_zero_trapping_scale_does_not_hide_a_negative_raw_rate(mode: str) -> None:
    path = _path(steps=1, step=1.0e-12)
    settings = Trapping(mode=mode, scale={"electron": 0.0, "hole": 0.0})
    with pytest.raises(ValueError, match="trapping rates"):
        survivors_and_ends(path, -100.0, _Rates(-1.0e12), settings)

    with pytest.raises(ValueError, match="trapping rate scale"):
        survivors_and_ends(path, -100.0, _Rates(1.0e12), Trapping(scale={"electron": -1.0, "hole": 1.0}))
    with pytest.raises(ValueError, match="trapping rate scale"):
        survivors_and_ends(path, -100.0, _Rates(1.0e12), Trapping(scale={"electron": float("nan"), "hole": 1.0}))


@pytest.mark.parametrize("mode", ["deterministic", "stochastic"])
def test_a_zero_dimensional_array_rate_is_one_number(mode: str) -> None:
    # an interpolator called at one point gives array(1e12), not 1e12
    path = _path(steps=1, step=1.0e-12)
    rates = _ArrayRates(np.array(1.0e12))

    average, end = survivors_and_ends(path, -100.0, rates, Trapping(mode=mode))

    assert np.all(np.isfinite(average)) and np.all(np.isfinite(end))
    if mode == "deterministic":
        assert end[-1] == pytest.approx(-100.0 * math.exp(-1.0), rel=1e-12, abs=0.0)


class _ArrayRates:
    """Electrons at `electron`, holes at `hole`, each as the read returns it."""

    def __init__(self, electron, hole=None):
        self.electron = electron
        self.hole = electron if hole is None else hole

    def get_trap_e(self, x, y, z):
        return self.electron

    def get_trap_h(self, x, y, z):
        return self.hole


def test_both_carriers_read_as_zero_dimensional_arrays_pass_the_validation() -> None:
    path = _path(steps=1, step=1.0e-12)
    rates = _ArrayRates(np.array(1.0e12), np.array(2.0e12))

    _, electrons = survivors_and_ends(path, -100.0, rates, Trapping())
    _, holes = survivors_and_ends(path, 100.0, rates, Trapping())

    assert electrons[-1] == pytest.approx(-100.0 * math.exp(-1.0), rel=1e-12, abs=0.0)
    assert holes[-1] == pytest.approx(100.0 * math.exp(-2.0), rel=1e-12, abs=0.0)


@pytest.mark.parametrize(
    "bad",
    [
        np.array(True),
        np.timedelta64(4, "ns"),
        np.datetime64("2026-12-09"),
        np.array(1.0e12 + 0.0j),
        np.array([1.0e12]),
        np.array([[1.0e12]]),
        np.array(float("nan")),
        np.array(float("inf")),
        np.array(-1.0),
    ],
)
def test_a_rate_that_is_not_one_finite_non_negative_number_is_still_refused(bad) -> None:
    path = _path(steps=1, step=1.0e-12)
    with pytest.raises(ValueError, match="trapping rates"):
        survivors_and_ends(path, -100.0, _ArrayRates(bad), Trapping())


def test_retired_release_keys_are_refused_in_trapping_model_without_carriers() -> None:
    # the trapping settings are read before the empty-event early return
    for model in ({"electron_release_time": 1.0e-9}, {"hole_release_time": 1.0e-9}):
        key = next(iter(model))
        with pytest.raises(ValueError, match=key):
            CalCurrent(_detector(trapping_model=model), _UniformField(1.0e12), [], [])


def test_a_retired_fourth_positional_argument_is_refused_instead_of_taken_as_the_scale() -> None:
    with pytest.raises(TypeError):
        Trapping(True, None, "stochastic", {"electron": 1.0e-9, "hole": 1.0e-9})

    settings = Trapping(True, None, "stochastic", scale={"electron": 1.0e-9, "hole": 1.0e-9})
    assert settings.scale == {"electron": 1.0e-9, "hole": 1.0e-9}
    assert settings.spatial is None
