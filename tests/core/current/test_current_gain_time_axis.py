"""The gain current is binned on the time axis of the current it multiplies."""

import math
from types import SimpleNamespace

import numpy as np

import pytest

from raser.core import seeding
from raser.core.current.cal_current import CalCurrent, CalCurrentGain
from raser.core.current.drift import Drifted
from raser.core.model.material import Material

GAIN = 3.0


class _UniformField:
    """10 kV/cm along z; weighting potential falls linearly from z = 0."""

    cells_either_side = 0

    axes = ("z",)

    def get_e_field_cached(self, x, y, z):
        return (0.0, 0.0, 1.0e4)

    def get_doping_cached(self, x, y, z):
        return 0.0

    def get_conductive(self, x, y, z):
        return False

    def get_w_p(self, x, y, z, electrode):
        return 1.0 - z / 50.0

    def get_cache_stats(self):
        return {"hits": 0, "misses": 0, "errors": 0, "fallbacks": 0, "hit_rate": 0.0}

    def planar_gain(self, my_d):
        return GAIN

    def planar_gain_at(self, my_d, z):
        return GAIN

    def planar_gain_depth(self, my_d):
        return 1.0

    def planar_gain_carrier(self, my_d):
        return -1


def _lgad():
    return SimpleNamespace(
        dimension=1,
        is_plugin=lambda: False,
        material="Si",
        mobility_model=None,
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
        has_avalanche=True,
    )


def _charge(histogram):
    return histogram.Integral() * histogram.GetBinWidth(1)


def test_gain_current_adds_to_a_current_whose_deposits_are_spread_in_time():
    # two deposits a few ps apart, as a laser pulse or a particle track gives
    current = CalCurrent(
        _lgad(),
        _UniformField(),
        [100.0, 100.0],
        [[50.0, 50.0, 25.0, 0.0], [50.0, 50.0, 25.0, 3.3e-12]],
    )

    total = current.sum_cu[0]
    gain = current.gain_current
    assert total.GetNbinsX() == current.n_bin
    assert total.GetXaxis().GetXmin() == pytest.approx(current.t_start)
    assert total.GetXaxis().GetXmax() == pytest.approx(current.t_end)
    assert _charge(total) == pytest.approx(
        _charge(current.positive_cu[0])
        + _charge(current.negative_cu[0])
        + _charge(gain.positive_cu[0])
        + _charge(gain.negative_cu[0]),
        rel=1e-6,
        abs=0.0,
    )
    assert _charge(gain.positive_cu[0]) != 0.0


def _last_stop(current):
    """When the last cluster of a current stopped, the gain clusters included."""
    systems = [current.electron_system, current.hole_system]
    if hasattr(current, "gain_current"):
        systems += [current.gain_current.electron_system, current.gain_current.hole_system]
    return max(path[-1][3] for system in systems if system is not None for path in system.paths)


def test_bins_are_as_wide_as_the_written_bin_width_when_deposits_are_spread_in_time():
    # 3.3 ps apart: the window opens at the first deposit and ends within one
    # bin after the last stop, in whole bins of 5 ps, not spread over them
    current = CalCurrent(
        _lgad(),
        _UniformField(),
        [100.0, 100.0],
        [[50.0, 50.0, 25.0, 0.0], [50.0, 50.0, 25.0, 3.3e-12]],
    )

    stop = _last_stop(current)
    assert current.t_bin == 5e-12
    assert current.t_start == 0.0
    assert (current.t_end - current.t_start) / current.n_bin == pytest.approx(5e-12, rel=1e-12, abs=0)
    assert 0.0 <= current.t_end - stop < current.t_bin


def test_the_window_reaches_the_last_stop_when_a_deposit_is_a_hair_later_than_the_first():
    # 2 attoseconds apart: the fewest whole bins that reach the last stop is
    # one more than the quotient rounded down gives where that falls short
    current = CalCurrent(
        SimpleNamespace(**{**vars(_lgad()), "has_avalanche": False}),
        _UniformField(),
        [100.0, 100.0],
        [[50.0, 50.0, 25.0, 0.0], [50.0, 50.0, 25.0, 2e-18]],
    )

    stop = _last_stop(current)
    assert current.t_end >= stop
    assert current.t_end - current.t_bin < stop


class _ConductingBelow10um(_UniformField):
    def get_conductive(self, x, y, z):
        return z < 10.0


def test_sensitive_pairs_leave_out_the_pairs_born_where_the_device_conducts():
    # 100 pairs at z = 5 um, in the conducting layer, stop where they are born;
    # 40 at 25 um and 60 at 40 um drift; 7 above the device are not drifted at all
    current = CalCurrent(
        SimpleNamespace(**{**vars(_lgad()), "has_avalanche": False}),
        _ConductingBelow10um(),
        [100.0, 40.0, 60.0, 7.0],
        [[50.0, 50.0, 5.0, 0.0], [50.0, 50.0, 25.0, 0.0], [50.0, 50.0, 40.0, 0.0], [50.0, 50.0, 60.0, 0.0]],
    )

    assert current.pairs == 207.0
    assert current.sensitive_pairs == 100.0


class _Trapping(_UniformField):
    """Electrons and holes trapped at 2e9 /s everywhere."""

    def get_trap_e_cached(self, x, y, z):
        return 2.0e9

    def get_trap_h_cached(self, x, y, z):
        return 2.0e9


def _crossing_time(path, depth):
    """When a path, falling or rising, passes the depth, by linear interpolation."""
    z, t = path[:, 2], path[:, 3]
    k = int(np.flatnonzero((z[:-1] - depth) * (z[1:] - depth) <= 0)[0])
    return t[k] + (depth - z[k]) / (z[k + 1] - z[k]) * (t[k + 1] - t[k])


def test_the_planar_gain_multiplies_the_electrons_left_when_they_cross_the_gain_depth():
    # electrons from z = 25 um pass the gain depth, 1 um, at t; of 100,
    # 100 exp(-2e9 t) are left to multiply by GAIN
    current = CalCurrent(
        SimpleNamespace(**{**vars(_lgad()), "irradiation_model": "constant"}),
        _Trapping(),
        [100.0],
        [[50.0, 50.0, 25.0, 0.0]],
        diffusion=False,
    )

    crossing = _crossing_time(current.electron_system.paths[0], 1.0)
    made = sum(current.gain_current.hole_system.carriers)
    assert made == pytest.approx(GAIN * 100.0 * math.exp(-2.0e9 * crossing), rel=1e-6)
    assert made < 0.8 * GAIN * 100.0


def test_stochastic_planar_gain_uses_the_sampled_weight_of_the_crossing_step():
    seeding.seed_generators(17)
    device = SimpleNamespace(
        **{**vars(_lgad()), "enable_trapping": True, "trapping_model": {"mode": "stochastic"}}
    )
    current = CalCurrent(device, _Trapping(), [100.0], [[50.0, 50.0, 25.0, 0.0]], diffusion=False)

    electrons = current.electron_system
    z = electrons.paths[0][:, 2] - 1.0
    crossing_step = np.flatnonzero(z[:-1] * z[1:] <= 0)[0]
    arriving = abs(electrons.remaining[0][crossing_step])
    assert 0.0 < arriving < 100.0
    assert current.gain_current.hole_system.carriers == [GAIN * arriving]


class _HolesMultiplyAt49um(_Trapping):
    """Holes, trapped at 8e9 /s and not electrons' 2e9 /s, multiply at 49 um."""

    def get_trap_h_cached(self, x, y, z):
        return 8.0e9

    def planar_gain_depth(self, my_d):
        return 49.0

    def planar_gain_carrier(self, my_d):
        return 1


def test_the_planar_gain_takes_the_trapping_of_the_carrier_that_multiplies():
    current = CalCurrent(
        SimpleNamespace(**{**vars(_lgad()), "irradiation_model": "constant"}),
        _HolesMultiplyAt49um(),
        [100.0],
        [[50.0, 50.0, 25.0, 0.0]],
        diffusion=False,
    )

    crossing = _crossing_time(current.hole_system.paths[0], 49.0)
    made = sum(current.gain_current.hole_system.carriers)
    assert made == pytest.approx(GAIN * 100.0 * math.exp(-8.0e9 * crossing), rel=1e-6)


class _NoFieldAtAll(_UniformField):
    def get_e_field_cached(self, x, y, z):
        raise ValueError("outside the mesh")


def test_a_cluster_that_never_moved_makes_no_gain():
    # no field anywhere: the device file gives the longest drift
    current = CalCurrent(
        SimpleNamespace(**{**vars(_lgad()), "max_drift_time_ns": 100.0}),
        _NoFieldAtAll(), [100.0], [[50.0, 50.0, 25.0, 0.0]], diffusion=False,
    )

    assert current.gain_current.hole_system is None


class _NoFieldBelow10um(_UniformField):
    def get_e_field_cached(self, x, y, z):
        if z < 10.0:
            raise ValueError("outside the mesh")
        return (0.0, 0.0, 1.0e4)


def test_clusters_that_find_no_field_are_counted_with_where_the_first_stopped():
    # the electrons of 100 pairs at 25 um drift down to 10 um, where the field
    # has no value; the holes leave by the top face
    current = CalCurrent(
        SimpleNamespace(**{**vars(_lgad()), "has_avalanche": False}),
        _NoFieldBelow10um(),
        [100.0],
        [[50.0, 50.0, 25.0, 0.0]],
        diffusion=False,
        keep_drift_paths=False,
    )

    assert current.ends == {"no_field": [1, 100.0], "left_device": [1, 100.0]}
    x, y, z = current.without_field
    assert (x, y) == (50.0, 50.0) and 9.0 < z < 10.0


def test_untrapped_carriers_are_kept_only_where_carriers_are_trapped_and_while_the_paths_are():
    device = SimpleNamespace(**{**vars(_lgad()), "has_avalanche": False})
    untrapped = CalCurrent(device, _UniformField(), [100.0], [[50.0, 50.0, 25.0, 0.0]], diffusion=False)
    trapped = SimpleNamespace(**{**vars(device), "irradiation_model": "constant"})
    dropped = CalCurrent(trapped, _Trapping(), [100.0], [[50.0, 50.0, 25.0, 0.0]], diffusion=False, keep_drift_paths=False)

    assert untrapped.electron_system.remaining == [None]
    assert dropped.electron_system.remaining == [] and dropped.electron_system.paths == []


def test_count_ends_answers_after_the_paths_are_released():
    # the stop tallies keep carriers, reasons and end_remaining: dropping the
    # per-step arrays frees memory without changing what count_ends answers
    device = SimpleNamespace(**{**vars(_lgad()), "has_avalanche": False})
    kept = CalCurrent(device, _UniformField(), [100.0], [[50.0, 50.0, 25.0, 0.0]], diffusion=False)
    dropped = CalCurrent(
        device, _UniformField(), [100.0], [[50.0, 50.0, 25.0, 0.0]], diffusion=False, keep_drift_paths=False
    )

    assert dropped.ends == kept.ends == {"left_device": [2, 200.0]}
    assert dropped.count_ends() == kept.count_ends() == {"left_device": [2, 200.0]}


def test_count_ends_answers_after_trapped_paths_are_released():
    # the end-of-step counts survive the release, so the tallied carriers are
    # the ones at the stop, not the initial counts
    device = SimpleNamespace(**{**vars(_lgad()), "has_avalanche": False, "irradiation_model": "constant"})
    kept = CalCurrent(device, _Trapping(), [100.0], [[50.0, 50.0, 25.0, 0.0]], diffusion=False)
    dropped = CalCurrent(
        device, _Trapping(), [100.0], [[50.0, 50.0, 25.0, 0.0]], diffusion=False, keep_drift_paths=False
    )

    assert dropped.count_ends() == kept.count_ends()
    assert dropped.count_ends()["left_device"][1] < 200.0


class _TrappedNoFieldBelow10um(_Trapping):
    def get_e_field_cached(self, x, y, z):
        if z < 10.0:
            raise ValueError("outside the mesh")
        return (0.0, 0.0, 1.0e4)


def test_the_carriers_that_find_no_field_are_counted_as_they_are_when_they_stop():
    # of 100 electrons, 100 exp(-2e9 t) are left when they reach 10 um at t
    current = CalCurrent(
        SimpleNamespace(**{**vars(_lgad()), "has_avalanche": False, "irradiation_model": "constant"}),
        _TrappedNoFieldBelow10um(),
        [100.0],
        [[50.0, 50.0, 25.0, 0.0]],
        diffusion=False,
    )

    electron = current.electron_system
    stop = electron.paths[0][-1][3]
    assert current.carriers_without_field == pytest.approx(100.0 * math.exp(-2.0e9 * stop), rel=1e-12)
    assert current.carriers_without_field == current.ends["no_field"][1]
    assert current.carriers_without_field < 95.0


def test_planar_gain_does_not_emit_when_neither_carrier_reaches_the_gain_depth():
    gain = object.__new__(CalCurrentGain)
    device = _lgad()
    field = _UniformField()

    # electron drifts 3 -> 4 um away from z_g = 1 um and hole 3 -> 2 um: neither reaches 1 um
    electron = Drifted(
        [-100.0],
        [np.array([[50.0, 50.0, 3.0, 0.0], [50.0, 50.0, 4.0, 5.0e-12]])],
        ["time_out"],
        [None],
    )
    hole = Drifted(
        [100.0],
        [np.array([[50.0, 50.0, 3.0, 0.0], [50.0, 50.0, 2.0, 5.0e-12]])],
        ["time_out"],
        [None],
    )
    for companion in (hole, None):
        starts: list[tuple[float, float, float, float]] = []
        pairs: list[float] = []
        gain._build_planar_gain_carriers(
            device, field, SimpleNamespace(electron_system=electron, hole_system=companion), starts, pairs
        )
        assert starts == []
        assert pairs == []

    # end-to-end: electron stops at 10 um before reaching z_g = 1 um, hole moves to 50 um
    current = CalCurrent(device, _NoFieldBelow10um(), [100.0], [[50.0, 50.0, 25.0, 0.0]], diffusion=False)
    assert current.gain_current.hole_system is None
    assert current.gain_current.electron_system is None


def test_planar_gain_emits_at_the_interpolated_crossing_position_and_time():
    gain = object.__new__(CalCurrentGain)
    device = _lgad()
    field = _UniformField()

    # exact node crossing: z = 2 -> 1 -> 0 um at t = 0, 5, 10 ps; must emit at t = 5 ps, not 10 ps
    electron = Drifted(
        [-100.0],
        [np.array([[50.0, 50.0, 2.0, 0.0], [52.0, 51.0, 1.0, 5.0e-12], [54.0, 52.0, 0.0, 10.0e-12]])],
        ["left_device"],
        [None],
    )
    hole = Drifted(
        [100.0],
        [np.array([[50.0, 50.0, 2.0, 0.0], [50.0, 50.0, 3.0, 5.0e-12]])],
        ["time_out"],
        [None],
    )
    starts: list[tuple[float, float, float, float]] = []
    pairs: list[float] = []
    gain._build_planar_gain_carriers(
        device, field, SimpleNamespace(electron_system=electron, hole_system=hole), starts, pairs
    )
    assert len(starts) == 1
    assert starts[0] == pytest.approx((52.0, 51.0, 1.0, 5.0e-12), rel=1e-12, abs=0.0)
    assert pairs == pytest.approx([GAIN * 100.0], rel=1e-12, abs=0.0)

    # mid-step linear interpolation: z = 2 -> 0.5 um in 6 ps crosses z_g = 1 um at fraction 2/3 (t = 4 ps)
    mid_electron = Drifted(
        [-100.0],
        [np.array([[50.0, 40.0, 2.0, 0.0], [53.0, 46.0, 0.5, 6.0e-12]])],
        ["time_out"],
        [None],
    )
    starts, pairs = [], []
    gain._build_planar_gain_carriers(
        device, field, SimpleNamespace(electron_system=mid_electron, hole_system=None), starts, pairs
    )
    assert len(starts) == 1
    assert starts[0] == pytest.approx((52.0, 44.0, 1.0, 4.0e-12), rel=1e-12, abs=0.0)

    # end-to-end: gain cluster starts at electron crossing time, strictly before electron exits z = 0
    current = CalCurrent(device, field, [100.0], [[50.0, 50.0, 25.0, 0.0]], diffusion=False)
    crossing = _crossing_time(current.electron_system.paths[0], 1.0)
    electron_end = current.electron_system.paths[0][-1][3]
    gain_birth = current.gain_current.hole_system.paths[0][0]
    assert gain_birth[2] == pytest.approx(1.0, abs=0.0)
    assert gain_birth[3] == pytest.approx(crossing, rel=1e-12, abs=0.0)
    assert gain_birth[3] < electron_end


def test_planar_gain_front_of_gain_layer_emits_once_when_companion_carrier_crosses():
    # born at z = 0.5 um (in front of z_g = 1 um): electrons exit z = 0 without crossing,
    # while companion holes cross z_g = 1 um and trigger gain at their crossing time
    current = CalCurrent(
        SimpleNamespace(**{**vars(_lgad()), "irradiation_model": "constant"}),
        _Trapping(),
        [100.0],
        [[50.0, 50.0, 0.5, 0.0]],
        diffusion=False,
    )
    hole_crossing = _crossing_time(current.hole_system.paths[0], 1.0)
    gain_holes = current.gain_current.hole_system
    assert len(gain_holes.carriers) == 1
    assert gain_holes.paths[0][0][2] == pytest.approx(1.0, abs=0.0)
    assert gain_holes.paths[0][0][3] == pytest.approx(hole_crossing, rel=1e-12, abs=0.0)
    assert gain_holes.carriers[0] == pytest.approx(GAIN * 100.0 * math.exp(-2.0e9 * hole_crossing), rel=1e-6)

    # born exactly on z = z_g = 1.0 um: both carriers touch z_g at t = 0, must emit once, not twice
    on_layer = CalCurrent(_lgad(), _UniformField(), [100.0], [[50.0, 50.0, 1.0, 0.0]], diffusion=False)
    assert len(on_layer.gain_current.hole_system.carriers) == 1
    assert on_layer.gain_current.hole_system.paths[0][0][3] == pytest.approx(0.0, abs=0.0)
    assert on_layer.gain_current.hole_system.carriers[0] == pytest.approx(GAIN * 100.0, rel=1e-12)


def test_planar_gain_ignores_touch_rebound_and_selects_earliest_crossing_polarity():
    gain = object.__new__(CalCurrentGain)
    device = _lgad()
    field = _UniformField()

    # Touch-and-rebound (2 -> 1 -> 2 um and 2 -> 1 -> 1 -> 2 um) must not emit
    for z_pts in ([2.0, 1.0, 2.0], [2.0, 1.0, 1.0, 2.0], [2.0, 1.0]):
        path = np.array([[50.0, 50.0, z, idx * 2.0e-12] for idx, z in enumerate(z_pts)])
        electron = Drifted([-100.0], [path], ["time_out"], [None])
        starts: list[tuple[float, float, float, float]] = []
        pairs: list[float] = []
        gain._build_planar_gain_carriers(
            device, field, SimpleNamespace(electron_system=electron, hole_system=None), starts, pairs
        )
        assert starts == []
        assert pairs == []

    # Rebound at t = 2 ps followed by true crossing on step 2 (2 -> 0 between 4 and 8 ps -> t = 6 ps)
    rebound_then_cross = Drifted(
        [-100.0],
        [
            np.array([
                [50.0, 50.0, 2.0, 0.0],
                [50.0, 50.0, 1.0, 2.0e-12],
                [50.0, 50.0, 2.0, 4.0e-12],
                [50.0, 50.0, 0.0, 8.0e-12],
            ])
        ],
        ["left_device"],
        [None],
    )
    starts, pairs = [], []
    gain._build_planar_gain_carriers(
        device, field, SimpleNamespace(electron_system=rebound_then_cross, hole_system=None), starts, pairs
    )
    assert len(starts) == 1
    assert starts[0] == pytest.approx((50.0, 50.0, 1.0, 6.0e-12), rel=1e-12, abs=0.0)
    assert pairs == pytest.approx([GAIN * 100.0], rel=1e-12, abs=0.0)

    # Preferred polarity (electron) crosses at 6 ps while companion (hole) crosses earlier at 2 ps:
    # earliest valid crossing must win and emit once at t = 2 ps.
    late_electron = Drifted(
        [-100.0],
        [np.array([[50.0, 50.0, 2.0, 0.0], [50.0, 50.0, 0.0, 12.0e-12]])],
        ["left_device"],
        [None],
    )
    early_hole = Drifted(
        [100.0],
        [np.array([[48.0, 49.0, 0.0, 0.0], [52.0, 51.0, 2.0, 4.0e-12]])],
        ["time_out"],
        [None],
    )
    starts, pairs = [], []
    gain._build_planar_gain_carriers(
        device, field, SimpleNamespace(electron_system=late_electron, hole_system=early_hole), starts, pairs
    )
    assert len(starts) == 1
    assert starts[0] == pytest.approx((50.0, 50.0, 1.0, 2.0e-12), rel=1e-12, abs=0.0)
    assert pairs == pytest.approx([GAIN * 100.0], rel=1e-12, abs=0.0)


class _StrongTrapping(_UniformField):
    """Trap rate so high that a carrier is guaranteed trapped within a 2 ps step."""

    def __init__(self, rate: float = 1.0e16, gain: float = GAIN):
        self.rate = rate
        self.gain = gain

    def get_trap_e_cached(self, x, y, z):
        return self.rate

    def get_trap_h_cached(self, x, y, z):
        return self.rate

    def planar_gain(self, my_d):
        return self.gain

    def planar_gain_at(self, my_d, z):
        return self.gain


def test_stochastic_planar_gain_uses_realised_mobile_count_at_crossing_and_skips_zero():
    dev = SimpleNamespace(
        **{
            **vars(_lgad()),
            "enable_trapping": True,
            "trapping_model": {"mode": "stochastic"},
        }
    )

    # Single electron trapped in step 0, born on z_gain = 1 um: before[0] = 1 -> emits 3.0 pairs, not 1.5
    seeding.seed_generators(7)
    born_on_plane = CalCurrent(dev, _StrongTrapping(), [1.0], [[50.0, 50.0, 1.0, 0.0]], diffusion=False)
    assert born_on_plane.gain_current.hole_system is not None
    assert born_on_plane.gain_current.hole_system.carriers == pytest.approx([GAIN], rel=1e-12, abs=0.0)

    # Single electron arriving at z_gain = 1 um at the exact end of step 0 and crossing into z < 1 in step 1:
    # mobile at end of step 0 is 0 -> zero gain cluster skipped (hole_system is None), not 1.5 pairs.
    mu_e = Material("Si").cal_mobility(300.0, 0.0, -1.0, 1.0e4)
    step_dz = mu_e * 1.0e4 * 2.0e-12 * 1.0e4
    seeding.seed_generators(7)
    arrives_at_step_end = CalCurrent(
        dev, _StrongTrapping(), [1.0], [[50.0, 50.0, 1.0 + step_dz, 0.0]], diffusion=False
    )
    assert arrives_at_step_end.gain_current.hole_system is None
    assert arrives_at_step_end.gain_current.electron_system is None

    # Zero gain factor also skips spawning zero-charge gain clusters
    zero_gain = CalCurrent(_lgad(), _StrongTrapping(rate=0.0, gain=0.0), [100.0], [[50.0, 50.0, 25.0, 0.0]], diffusion=False)
    assert zero_gain.gain_current.hole_system is None
    assert zero_gain.gain_current.electron_system is None
