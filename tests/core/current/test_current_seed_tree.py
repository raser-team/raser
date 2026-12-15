"""An event draws its currents from its own seed, and keeps that seed in the file."""

from __future__ import annotations

from types import SimpleNamespace

import h5py
import numpy as np
import pytest

from raser.supports import seeding
from raser.core.current import cal_current as cal_current_module
from raser.core.current import drift as drift_module
from raser.core.current import trapping as trapping_module
from raser.core.current.cal_current import CalCurrent
from raser.core.current.cal_current import write_induced_currents
from raser.core.current.cal_current import write_laser_currents
from raser.core.current.currents import CurrentsWriter
from raser.core.current.currents import EventCurrents
from raser.core.current.currents import SparseEventCurrents
from raser.core.current.currents import append_currents
from raser.core.current.currents import append_sparse_currents
from raser.core.current.currents import iter_sparse_charges
from raser.core.current.currents import read_currents
from raser.core.current.currents import read_sparse_charges
from raser.core.current.currents import read_sparse_currents
from raser.core.current.diffusion import collect_by_diffusion
from raser.core.deposit.deposits import Deposits
from raser.core.deposit.deposits import EventDeposits
from raser.core.deposit.deposits import write_deposits
from raser.core.device.geometry import Placement
from raser.supports.seeding import MAX_INT64
from raser.supports.seeding import event_seed
from raser.stages import current as current_stage


@pytest.fixture(autouse=True)
def _reset_seeding(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(seeding, "_job_seed", None)
    seeding._streams.clear()
    trapping_module._cells.clear()


class _Field:
    """10 kV/cm along z, trapping everywhere, and planar gain at 1 um."""

    cells_either_side = 0
    placement = Placement(("z",))
    axes: tuple[str, ...] = ("z",)

    def get_e_field(self, x, y, z):
        return (0.0, 0.0, 1.0e4)

    def get_doping(self, x, y, z):
        return 0.0

    def get_conductive(self, x, y, z):
        return False

    def get_w_p(self, x, y, z, electrode):
        return 1.0 - z / 50.0

    def get_trap_e(self, x, y, z):
        return 1.0e9

    def get_trap_h(self, x, y, z):
        return 1.2e9

    def planar_gain(self, my_d):
        return 2.0

    def planar_gain_at(self, my_d, z):
        return 2.0

    def planar_gain_depth(self, my_d):
        return 1.0

    def planar_gain_carrier(self, my_d):
        return -1


SPATIAL = {
    "mode": "stochastic",
    "spatial_variation": {
        "enabled": True,
        "seed": 5,
        "cell_size_um": 25.0,
        "lognormal_sigma": 0.3,
        "interface": {"enabled": False},
    },
}


def _device(**keys):
    return SimpleNamespace(**{
        "dimension": 1,
        "is_plugin": lambda: False,
        "material": "Si",
        "mobility_model": "Selberherr",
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
        "irradiation_model": "Perugia",
        "trapping_model": {"mode": "stochastic"},
        "det_model": "planar",
        "voltage": 200.0,
        "has_avalanche": True,
        **keys,
    })


POSITIONS = [[50.0, 50.0, 25.0, 0.0]]
PAIRS = [120.0]


def _event(number):
    return EventDeposits(
        number,
        ["Device"],
        [50.0],
        [50.0],
        [25.0],
        [number * 1.0e-12],
        [120.0 * 3.6e-6],
        pairs=list(PAIRS),
    )


def _currents(tmp_path, tag, events, seed=17, device=None, field=None):
    deposits_path = tmp_path / f"{tag}-deposit.h5"
    currents_path = tmp_path / f"{tag}-current.h5"
    write_deposits(deposits_path, Deposits(len(events), {}, "all", None, list(events)))
    write_induced_currents(
        deposits_path, currents_path, device or _device(), field or _Field(), seed=seed
    )
    return read_currents(currents_path)


def _by_event(currents):
    return {record.event: record for record in currents.events}


def test_an_event_keeps_its_currents_whatever_else_is_recorded(tmp_path) -> None:
    everything = [_event(0), _event(3), _event(7)]
    full = _by_event(_currents(tmp_path, "full", everything))
    runs = (
        _by_event(_currents(tmp_path, "without", [record for record in everything if record.event != 0])),
        _by_event(_currents(tmp_path, "reversed", list(reversed(everything)))),
        _by_event(_currents(tmp_path, "only", [everything[1]])),
    )

    for one in runs:
        assert one[3].event_seed == full[3].event_seed
        assert one[3].t0 == full[3].t0
        np.testing.assert_array_equal(one[3].current, full[3].current)
        np.testing.assert_array_equal(one[3].charge, full[3].charge)


def _paths(system):
    return [(path.copy(), None if remaining is None else remaining.copy()) for path, remaining in
            zip(system.paths, system.remaining, strict=True)]


def _same(system_a, system_b) -> bool:
    return all(
        np.array_equal(path_a, path_b)
        and ((remaining_a is None and remaining_b is None)
             or (remaining_a is not None and remaining_b is not None
                 and np.array_equal(remaining_a, remaining_b)))
        for (path_a, remaining_a), (path_b, remaining_b) in zip(
            _paths(system_a), _paths(system_b), strict=True
        )
    )


def test_trapping_does_not_move_the_drift_paths() -> None:
    seed = event_seed(17, 3)
    trapped = CalCurrent(_device(), _Field(), PAIRS, POSITIONS, seed=seed)
    free = CalCurrent(_device(irradiation_model=None), _Field(), PAIRS, POSITIONS, seed=seed)

    assert trapped.electron_system.remaining[0] is not None
    assert free.electron_system.remaining == [None]
    for carrier in ("electron_system", "hole_system"):
        assert np.array_equal(
            getattr(trapped, carrier).paths[0], getattr(free, carrier).paths[0]
        )


def test_the_gain_does_not_change_the_native_drift_or_survivors() -> None:
    seed = event_seed(17, 3)
    multiplying = CalCurrent(_device(), _Field(), PAIRS, POSITIONS, seed=seed)
    plain = CalCurrent(_device(has_avalanche=False), _Field(), PAIRS, POSITIONS, seed=seed)

    assert hasattr(multiplying, "gain_current")
    assert not hasattr(plain, "gain_current")
    for carrier in ("electron_system", "hole_system"):
        assert _same(getattr(multiplying, carrier), getattr(plain, carrier))


def test_electron_trapping_scale_does_not_change_the_hole_drift_or_trapping() -> None:
    seed = event_seed(17, 3)
    plain = CalCurrent(_device(), _Field(), PAIRS, POSITIONS, seed=seed)
    scaled = CalCurrent(
        _device(
            trapping_model={
                "mode": "stochastic",
                "trapping_rate_scale": {"electron": 5.0, "hole": 1.0},
            }
        ),
        _Field(), PAIRS, POSITIONS, seed=seed,
    )

    assert np.array_equal(plain.hole_system.paths[0], scaled.hole_system.paths[0])
    np.testing.assert_array_equal(
        plain.hole_system.remaining[0], scaled.hole_system.remaining[0]
    )
    assert not np.array_equal(
        plain.electron_system.remaining[0], scaled.electron_system.remaining[0]
    )


def test_the_file_keeps_the_plain_event_seeds_and_one_event_repeats(tmp_path) -> None:
    events = [_event(0), _event(3), _event(7)]
    deposits_path = tmp_path / "deposit.h5"
    currents_path = tmp_path / "current.h5"
    write_deposits(deposits_path, Deposits(3, {}, "all", None, events))
    write_induced_currents(deposits_path, currents_path, _device(), _Field(), seed=21)

    with h5py.File(currents_path, "r") as file:
        assert int(file.attrs["seed"]) == 21
        assert isinstance(file.attrs["seed"], np.integer)
        assert file["event_seed"].dtype == np.dtype("int64")
        assert file["event_seed"][()].tolist() == [event_seed(21, n) for n in (0, 3, 7)]
        position = [n for n in file["event"][()].tolist()].index(3)
        ev_seed = int(file["event_seed"][position])
        row = read_currents(currents_path).events[position]

    assert ev_seed == event_seed(21, 3)
    assert seeding.current_seed() is None
    # the advanced user passes the plain seed of the event: no job seed is set
    event_positions = [[50.0, 50.0, 25.0, 3.0e-12]]
    direct = CalCurrent(_device(), _Field(), PAIRS, event_positions, seed=ev_seed)

    np.testing.assert_array_equal(direct.current, row.current)
    np.testing.assert_array_equal(direct.charge, row.charge)
    assert direct.t_start == row.t0


def test_one_event_with_spatial_variation_repeats_from_the_plain_seeds(tmp_path) -> None:
    device = _device(trapping_model=SPATIAL)
    deposits_path = tmp_path / "deposit.h5"
    currents_path = tmp_path / "current.h5"
    write_deposits(deposits_path, Deposits(1, {}, "all", None, [_event(3)]))
    write_induced_currents(deposits_path, currents_path, device, _Field(), seed=21)

    with h5py.File(currents_path, "r") as file:
        slice_seed = int(file.attrs["seed"])
        ev_seed = int(file["event_seed"][0])
        row = read_currents(currents_path).events[0]

    assert seeding.current_seed() is None
    # the cells belong to the job, not to the event: the job seed is passed too
    event_positions = [[50.0, 50.0, 25.0, 3.0e-12]]
    direct = CalCurrent(device, _Field(), PAIRS, event_positions, seed=ev_seed, spatial_seed=slice_seed)

    np.testing.assert_array_equal(direct.current, row.current)
    np.testing.assert_array_equal(direct.charge, row.charge)
    assert direct.t_start == row.t0


def _pixels():
    return SimpleNamespace(
        is_pixel=True, det_name="pixels", material="Si", mobility_model="Selberherr", temperature=300.0,
        doping={"Donors": 0.0, "Acceptors": 1.0e13},
        l_x=50.0, l_y=50.0, l_z=10.0, p_x=25.0, p_y=25.0, x_ele_num=2, y_ele_num=2,
        e_width_x=10.0, e_width_y=10.0,
    )


def test_pure_diffusion_of_one_event_repeats_from_its_event_seed() -> None:
    positions = [[20.0 + k, 12.5 + 0.5 * k, 5.0, 0.0] for k in range(8)]
    pairs = [20.0] * len(positions)
    slice_seed = 19
    third, fourth = event_seed(slice_seed, 3), event_seed(slice_seed, 4)

    def collect(seed):
        return collect_by_diffusion(_pixels(), pairs, positions, 4.0e-9, 5.0e-11, seed=seed)

    first = collect(third)
    other = collect(fourth)
    again = collect(third)

    assert first[0] == again[0]
    np.testing.assert_array_equal(first[1], again[1])
    np.testing.assert_array_equal(first[2], again[2])
    # the event seed, not the job seed, decides the walk: another event walks
    # another way
    assert third != fourth
    assert not np.array_equal(first[1], other[1])
    assert not np.array_equal(first[2], other[2])


def test_a_file_without_seeds_still_reads_and_mixed_seeds_are_refused(tmp_path) -> None:
    plain = tmp_path / "plain.h5"
    append_currents(plain, ["a"], 5.0e-12, EventCurrents(1, 0.0, np.ones((1, 2)), np.zeros(1), 10.0))
    read = read_currents(plain)
    assert read.seed is None and read.events[0].event_seed is None

    seeded = tmp_path / "seeded.h5"
    append_currents(
        seeded, ["a"], 5.0e-12,
        EventCurrents(1, 0.0, np.ones((1, 2)), np.zeros(1), 10.0, event_seed=event_seed(5, 1)),
        seed=5,
    )
    read = read_currents(seeded)
    assert read.seed == 5 and read.events[0].event_seed == event_seed(5, 1)

    with pytest.raises(ValueError, match="holds currents with seed"):
        append_currents(
            seeded, ["a"], 5.0e-12,
            EventCurrents(3, 0.0, np.ones((1, 2)), np.zeros(1), 10.0, event_seed=event_seed(6, 3)),
            seed=6,
        )
    with pytest.raises(ValueError, match="together or both omitted"):
        append_currents(
            seeded, ["a"], 5.0e-12,
            EventCurrents(5, 0.0, np.ones((1, 2)), np.zeros(1), 10.0, event_seed=event_seed(5, 5)),
        )
    with pytest.raises(ValueError, match="together or both omitted"):
        append_currents(
            plain, ["a"], 5.0e-12,
            EventCurrents(3, 0.0, np.ones((1, 2)), np.zeros(1), 10.0),
            seed=5,
        )
    with pytest.raises(ValueError, match="together or both omitted"):
        append_currents(
            seeded, ["a"], 5.0e-12,
            EventCurrents(7, 0.0, np.ones((1, 2)), np.zeros(1), 10.0),
            seed=5,
        )
    with pytest.raises(ValueError, match="does not hold seed"):
        append_currents(
            plain, ["a"], 5.0e-12,
            EventCurrents(3, 0.0, np.ones((1, 2)), np.zeros(1), 10.0, event_seed=event_seed(5, 3)),
            seed=5,
        )
    with pytest.raises(ValueError, match="holds seed"):
        append_currents(
            seeded, ["a"], 5.0e-12,
            EventCurrents(5, 0.0, np.ones((1, 2)), np.zeros(1), 10.0),
        )
    with pytest.raises(ValueError, match="at most"):
        append_currents(
            tmp_path / "huge.h5", ["a"], 5.0e-12,
            EventCurrents(1, 0.0, np.ones((1, 2)), np.zeros(1), 10.0, event_seed=1),
            seed=2**63,
        )
    assert not (tmp_path / "huge.h5").exists()


class _LocalGainField(_Field):
    """2D high-field region so gain_algorithm selects local_path."""

    axes = ("x", "z")

    def get_e_field(self, x, y, z):
        return (0.0, 0.0, 3.0e5 if z < 10.0 else 2.0e4)

    def field_segments(self, start, end):
        """The parts of the step on either side of z = 10 um, each with its field."""
        dz = end[2] - start[2]
        cut = (10.0 - start[2]) / dz if dz else None
        cuts = [0.0, *([cut] if cut is not None and 0.0 < cut < 1.0 else []), 1.0]
        for first, last in zip(cuts, cuts[1:]):
            middle = [a + (first + last) / 2 * (b - a) for a, b in zip(start, end)]
            field = self.get_e_field(*middle)
            yield first, last, field, field

    def check_breakdown(self, my_d):
        return 0.0


def test_local_path_gain_keeps_native_drift_untouched_and_repeats() -> None:
    seed = event_seed(41, 6)
    dev_gain = _device(
        dimension=2,
        avalanche_model="vanOverstraeten",
        gain_pair_threshold=0.05,
        local_gain_emit_slices=1,
        local_gain_integration_steps=2,
    )
    dev_plain = _device(dimension=2, has_avalanche=False)
    field = _LocalGainField()

    first = CalCurrent(dev_gain, field, PAIRS, POSITIONS, seed=seed)
    again = CalCurrent(dev_gain, field, PAIRS, POSITIONS, seed=seed)
    plain = CalCurrent(dev_plain, field, PAIRS, POSITIONS, seed=seed)

    assert hasattr(first, "gain_current")
    np.testing.assert_array_equal(first.current, again.current)
    np.testing.assert_array_equal(first.charge, again.charge)
    for carrier in ("electron_system", "hole_system"):
        assert _same(getattr(first, carrier), getattr(plain, carrier))


def test_cal_current_without_diffusion_does_not_ask_a_generator(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*args, **kwargs):
        raise AssertionError("diffusion=False without stochastic trapping must not draw")

    monkeypatch.setattr(cal_current_module, "generator_for_seed", refuse)
    monkeypatch.setattr(drift_module, "stream", refuse)

    current = CalCurrent(
        _device(irradiation_model=None, has_avalanche=False),
        _Field(),
        PAIRS,
        POSITIONS,
        diffusion=False,
        seed=event_seed(23, 2),
    )
    assert current.charge[0] != 0.0


@pytest.mark.parametrize("keep_drift_paths", [True, False])
def test_zero_pairs_start_no_cluster_and_leave_the_seeded_replay_of_the_others(keep_drift_paths) -> None:
    device = _device(has_avalanche=False)
    seed = event_seed(29, 3)
    zero_first = [[30.0, 50.0, 10.0, 0.0], *POSITIONS]
    mixed = CalCurrent(
        device, _Field(), [0.0, *PAIRS], zero_first, keep_drift_paths=keep_drift_paths, seed=seed
    )
    alone = CalCurrent(device, _Field(), PAIRS, POSITIONS, keep_drift_paths=keep_drift_paths, seed=seed)

    assert mixed.pairs == alone.pairs == 120.0
    assert mixed.t_start == alone.t_start
    for system in (mixed.electron_system, mixed.hole_system):
        assert [abs(carriers) for carriers in system.carriers] == [120.0]
    assert mixed.ends == alone.ends
    assert sum(clusters for clusters, _ in mixed.ends.values()) == 2
    np.testing.assert_array_equal(mixed.sparse_current, alone.sparse_current)
    np.testing.assert_array_equal(mixed.sparse_charge, alone.sparse_charge)


@pytest.mark.parametrize("keep_drift_paths", [True, False])
def test_an_event_of_zero_pairs_drifts_nothing_but_keeps_its_time(keep_drift_paths) -> None:
    current = CalCurrent(
        _device(has_avalanche=False), _Field(), [0.0, 0.0],
        [[30.0, 50.0, 10.0, 2e-9], [60.0, 50.0, 20.0, 3e-9]],
        keep_drift_paths=keep_drift_paths, seed=event_seed(29, 4),
    )

    assert current.electron_system is None and current.hole_system is None
    assert current.ends == {}
    assert current.pairs == current.sensitive_pairs == 0.0
    assert current.t_start == 2e-9
    assert current.n_bin == 1
    assert current.sparse_index.size == 0 and current.sparse_charge.size == 0


def test_write_laser_currents_keeps_plain_seeds_and_repeats(tmp_path) -> None:
    laser = SimpleNamespace(
        ionized_pairs=[120.0],
        track_position=[[50.0, 50.0, 25.0, 0.0]],
        temporal_FWHM=50.0e-12,
        timePulse=lambda t: np.exp(-0.5 * (t / (50.0e-12 / 2.35482)) ** 2)
        / ((50.0e-12 / 2.35482) * np.sqrt(2 * np.pi)),
    )
    dev = _device(has_avalanche=False)
    first_path = tmp_path / "laser1.h5"
    second_path = tmp_path / "laser2.h5"

    write_laser_currents(first_path, dev, _Field(), laser, seed=55)
    write_laser_currents(second_path, dev, _Field(), laser, seed=55)

    first = read_currents(first_path)
    second = read_currents(second_path)
    assert first.seed == 55
    assert first.events[0].event_seed == event_seed(55, 0)
    np.testing.assert_array_equal(first.events[0].current, second.events[0].current)


def test_spatial_variation_falls_back_to_event_seed_and_does_not_leak_across_jobs() -> None:
    device = _device(trapping_model=SPATIAL, has_avalanche=False)
    assert seeding.current_seed() is None
    ev_seed = event_seed(61, 4)

    a = CalCurrent(device, _Field(), PAIRS, POSITIONS, seed=ev_seed)
    b = CalCurrent(device, _Field(), PAIRS, POSITIONS, seed=ev_seed)
    other_job = CalCurrent(device, _Field(), PAIRS, POSITIONS, seed=ev_seed, spatial_seed=62)

    assert a.spatial_seed == ev_seed
    np.testing.assert_array_equal(a.current, b.current)
    assert not np.array_equal(a.current, other_job.current)

    # explicit seed must stay immune to a residual process-global job seed
    seeding.seed_generators(31)
    after_31 = CalCurrent(device, _Field(), PAIRS, POSITIONS, seed=ev_seed)
    seeding.seed_generators(91)
    after_91 = CalCurrent(device, _Field(), PAIRS, POSITIONS, seed=ev_seed)

    assert after_31.spatial_seed == ev_seed
    assert after_91.spatial_seed == ev_seed
    np.testing.assert_array_equal(after_31.current, a.current)
    np.testing.assert_array_equal(after_91.current, a.current)
    np.testing.assert_array_equal(after_31.charge, after_91.charge)


def test_out_of_range_seed_does_not_clobber_existing_current_file(tmp_path) -> None:
    deposits_path = tmp_path / "deposit.h5"
    currents_path = tmp_path / "current.h5"
    write_deposits(deposits_path, Deposits(1, {}, "all", None, [_event(3)]))
    write_induced_currents(deposits_path, currents_path, _device(has_avalanche=False), _Field(), seed=17)
    before = currents_path.read_bytes()

    with pytest.raises(ValueError, match="at most"):
        write_induced_currents(
            deposits_path, currents_path, _device(has_avalanche=False), _Field(), seed=2**63
        )
    assert currents_path.exists()
    assert currents_path.read_bytes() == before

    laser = SimpleNamespace(
        ionized_pairs=[120.0],
        track_position=[[50.0, 50.0, 25.0, 0.0]],
        temporal_FWHM=50.0e-12,
        timePulse=lambda t: np.exp(-0.5 * (t / (50.0e-12 / 2.35482)) ** 2)
        / ((50.0e-12 / 2.35482) * np.sqrt(2 * np.pi)),
    )
    with pytest.raises(ValueError, match="at most"):
        write_laser_currents(currents_path, _device(has_avalanche=False), _Field(), laser, seed=2**63)
    assert currents_path.exists()
    assert currents_path.read_bytes() == before


def test_current_stage_forwards_seed_to_write_induced_currents(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    node = tmp_path / "node"
    node.mkdir()
    write_deposits(node / "deposit.h5", Deposits(1, {}, "all", None, [_event(0)]))
    kwargs = {
        "job_index": 0,
        "_node_paths": {"deposit": str(node), "current": str(node)},
        "det_name": "D",
        "_files": {"device": {}},
        "plots": 0,
        "seed": 77,
    }
    seen: list[object] = []
    monkeypatch.setattr(current_stage, "signal_device", lambda files, name: object())
    monkeypatch.setattr(current_stage, "solved", lambda my_d, kw: None)
    monkeypatch.setattr(
        current_stage,
        "write_induced_currents",
        lambda *args, **options: seen.append(options.get("seed")),
    )

    current_stage.currents(kwargs)
    assert seen == [77]


def _seeded(event, charge, seed=123, label=None):
    """One electrode, one bin; `label` relabels the row and keeps its seed."""
    return EventCurrents(
        event if label is None else label,
        0.0,
        np.full((1, 1), charge / 1.0e-10),
        np.array([charge]),
        1.0,
        event_seed=event_seed(seed, event),
    )


def _rows(path) -> int:
    with h5py.File(path, "r") as file:
        return int(file["event"].shape[0])


def test_a_relabelled_seeded_row_is_refused_before_it_is_written(tmp_path) -> None:
    good = tmp_path / "good.h5"
    for event in (0, 1):
        append_currents(
            good, ["a"], 1.0e-10, _seeded(event, (event + 1) * 1.0e-16), seed=123
        )
    wrong = _seeded(1, 2.0e-16, label=2)
    with pytest.raises(ValueError, match=r"not event_seed\(123, 2\)"):
        append_currents(good, ["a"], 1.0e-10, wrong, seed=123)
    sparse = SparseEventCurrents(
        2,
        0.0,
        1,
        np.array([0]),
        wrong.current,
        wrong.charge,
        1.0,
        event_seed=event_seed(123, 1),
    )
    with pytest.raises(ValueError, match=r"not event_seed\(123, 2\)"):
        append_sparse_currents(good, ["a"], 1.0e-10, sparse, seed=123)
    assert _rows(good) == 2

    # one writer, both rows relabelled: neither reaches the file, none is created
    fresh = tmp_path / "fresh.h5"
    with CurrentsWriter(fresh, ["a"], 1.0e-10, seed=123) as writer:
        for event, label in ((0, 1), (1, 0)):
            with pytest.raises(ValueError, match="has event_seed"):
                writer.append(_seeded(event, 1.0e-16, label=label))
    assert not fresh.exists()

    # whole rows in reverse order keep their seeds and are kept
    reverse = tmp_path / "reverse.h5"
    for event in (1, 0, 2):
        append_currents(
            reverse, ["a"], 1.0e-10, _seeded(event, (event + 1) * 1.0e-16), seed=123
        )
    charges = [
        (one.event, float(one.charge[0])) for one in read_sparse_charges(reverse).events
    ]
    assert charges == pytest.approx([(1, 2.0e-16), (0, 1.0e-16), (2, 3.0e-16)])


def test_net_charges_of_relabelled_seeded_rows_are_refused(tmp_path) -> None:
    path = tmp_path / "relabelled.h5"
    for event in (0, 1):
        append_currents(
            path, ["a"], 1.0e-10, _seeded(event, (event + 1) * 1.0e-16), seed=123
        )
    with h5py.File(path, "a") as file:
        file["event"][...] = [1, 0]
    with pytest.raises(
        ValueError, match=r"event 1 has event_seed .* not event_seed\(123, 1\)"
    ):
        read_sparse_charges(path)
    charges = iter_sparse_charges(path)
    with pytest.raises(ValueError, match=r"not event_seed\(123, 1\)"):
        next(charges)
    # the rows already in the file are checked before a correct row is appended
    with pytest.raises(ValueError, match=r"not event_seed\(123, 1\)"):
        append_currents(path, ["a"], 1.0e-10, _seeded(2, 3.0e-16), seed=123)
    with pytest.raises(ValueError, match=r"not event_seed\(123, 1\)"):
        read_currents(path)
    assert _rows(path) == 2



@pytest.mark.parametrize(
    "written",
    [7.875, "7", True, 0, -1, MAX_INT64 + 1, [7]],
    ids=["float", "string", "bool", "zero", "negative", "above_int64", "array"],
)
def test_a_seed_attribute_that_is_not_a_positive_int64_is_refused(
    tmp_path, written
) -> None:
    """A seed attribute that is not a positive integer up to 2**63 - 1 is not
    truncated to one: every reader refuses it, and no append touches the file."""
    path = tmp_path / "current.h5"
    with CurrentsWriter(path, ["a"], 1.0e-10, seed=7) as writer:
        for event in (0, 1, 2):
            writer.append(_seeded(event, (event + 1) * 1.0e-16, seed=7))
    with h5py.File(path, "a") as file:
        file.attrs["seed"] = written
    before = path.read_bytes()

    refused = r"current\.h5: 'seed' attribute: seed must be"
    for read in (read_currents, read_sparse_currents, read_sparse_charges):
        with pytest.raises(ValueError, match=refused):
            read(path)
    with pytest.raises(ValueError, match=refused):
        next(iter_sparse_charges(path))

    late = _seeded(99, 1.0e-16, seed=7)
    sparse = SparseEventCurrents(
        99,
        0.0,
        1,
        np.array([0]),
        late.current,
        late.charge,
        1.0,
        event_seed=late.event_seed,
    )
    with pytest.raises(ValueError, match=refused):
        append_currents(path, ["a"], 1.0e-10, late, seed=7)
    with pytest.raises(ValueError, match=refused):
        append_sparse_currents(path, ["a"], 1.0e-10, sparse, seed=7)
    with CurrentsWriter(path, ["a"], 1.0e-10, seed=7) as writer:
        with pytest.raises(ValueError, match=refused):
            writer.append(late)
    assert path.read_bytes() == before
    assert _rows(path) == 3
