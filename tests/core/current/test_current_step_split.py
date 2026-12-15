"""The pairs of a particle's step, split where the step crosses the edge of a conducting region."""

import sys
from pathlib import Path

import numpy as np
import pytest

from raser.core.current.cal_current import (
    CalCurrent,
    edge_tolerance,
    split_at_conductor_edges,
    write_induced_currents,
)
from raser.core.current.currents import read_sparse_currents
from raser.core.deposit.deposits import Deposits, EventDeposits, write_deposits

sys.path.insert(0, str(Path(__file__).parent))
from test_cal_current_sparse import _device, _PixelField  # noqa: E402

X_UM = 22.5
Y_UM = 32.5


def _layer(low, high):
    """The device conducts between z = low and high um."""
    return lambda x, y, z: low <= z < high


class _ConductiveBelow(_PixelField):
    """A field whose device conducts below `top` um, as a collected carrier leaves it."""

    def __init__(self, top):
        self.top = top

    def get_conductive(self, x, y, z):
        return z < self.top


def test_a_step_that_crosses_no_edge_keeps_its_middle_and_its_pairs() -> None:
    parts = split_at_conductor_edges((5.0, 5.0, 10.0), (5.0, 5.0, 11.0), 80.0, _layer(0.0, 1.0))

    assert parts == [(5.0, 5.0, 11.0, 80.0)]


def test_a_step_zero_um_long_is_one_part_and_divides_by_nothing() -> None:
    # a point deposit, or a point source: start and middle coincide
    parts = split_at_conductor_edges((5.0, 5.0, 10.0), (5.0, 5.0, 10.0), 80.0, _layer(0.0, 1.0))

    assert parts == [(5.0, 5.0, 10.0, 80.0)]


def test_a_step_into_a_conducting_layer_gives_each_side_its_share_of_the_pairs() -> None:
    # from z = 2 to 0 um across the edge at 1 um: half the length on each side
    parts = split_at_conductor_edges((5.0, 5.0, 2.0), (5.0, 5.0, 1.0), 80.0, _layer(0.0, 1.0))

    assert len(parts) == 2
    assert parts[0] == pytest.approx((5.0, 5.0, 1.5, 40.0), abs=0.01)
    assert parts[1] == pytest.approx((5.0, 5.0, 0.5, 40.0), abs=0.01)


def test_a_step_through_a_layer_thinner_than_itself_is_split_on_both_edges() -> None:
    # both ends outside the layer at 1.0 - 1.3 um; 2 um long: 0.5, 0.3 and 1.2 um
    parts = split_at_conductor_edges((5.0, 5.0, 0.5), (5.0, 5.0, 1.5), 100.0, _layer(1.0, 1.3))

    assert len(parts) == 3
    assert [part[3] for part in parts] == pytest.approx([25.0, 15.0, 60.0], abs=0.01)
    assert [part[2] for part in parts] == pytest.approx([0.75, 1.15, 1.9], abs=0.01)


def test_a_slanted_step_is_split_along_its_length() -> None:
    # from (0, 0, 2) to (3, 0, -2): 5 um long, crossing z = 1 a quarter of the way
    parts = split_at_conductor_edges((0.0, 0.0, 2.0), (1.5, 0.0, 0.0), 40.0, _layer(-5.0, 1.0))

    assert len(parts) == 2
    assert parts[0] == pytest.approx((0.375, 0.0, 1.5, 10.0), abs=0.01)
    assert parts[1] == pytest.approx((1.875, 0.0, -0.5, 30.0), abs=0.01)


def test_a_step_whose_middle_conducts_keeps_the_pairs_beyond_the_edge() -> None:
    # from z = 15 to 5 um, middle 10 um: conducting below 10.5 um, so the middle
    # alone would drop all 100 pairs; the 4.5 um above the edge carry 45
    device = _device(1, 1, y_span=0)
    field = _ConductiveBelow(10.5)
    positions = [(X_UM, Y_UM, 10.0, 0.0)]

    unsplit = CalCurrent(
        device, field, [100.0], positions, diffusion=False
    )
    split = CalCurrent(
        device, field, [100.0], positions, diffusion=False,
        step_starts=[(X_UM, Y_UM, 15.0)],
    )

    assert unsplit.sensitive_pairs == 0.0
    assert unsplit.pairs == 100.0
    assert split.pairs == 100.0
    assert split.sensitive_pairs == pytest.approx(45.0, abs=1e-2)


def test_a_step_whose_middle_is_depleted_does_not_count_its_conducting_part() -> None:
    # from z = 5 to 15 um, middle 10 um: conducting below 9.5 um, so the middle
    # alone would count all 100 pairs; only the 5.5 um above the edge are sensitive
    device = _device(1, 1, y_span=0)
    field = _ConductiveBelow(9.5)
    positions = [(X_UM, Y_UM, 10.0, 0.0)]

    unsplit = CalCurrent(
        device, field, [100.0], positions, diffusion=False
    )
    split = CalCurrent(
        device, field, [100.0], positions, diffusion=False,
        step_starts=[(X_UM, Y_UM, 5.0)],
    )

    assert unsplit.sensitive_pairs == 100.0
    assert split.pairs == 100.0
    assert split.sensitive_pairs == pytest.approx(55.0, abs=1e-2)


def test_a_split_step_induces_the_charge_of_its_depleted_part() -> None:
    # the 45 pairs born between z = 15 and 10.5 um drift from the middle of
    # that part, at 12.75 um; 45 pairs induce 45/100 of what 100 there do
    device = _device(1, 1, y_span=0)
    field = _ConductiveBelow(10.5)
    positions = [(X_UM, Y_UM, 10.0, 0.0)]

    split = CalCurrent(
        device, field, [100.0], positions, diffusion=False,
        step_starts=[(X_UM, Y_UM, 15.0)],
    )
    parts = split_at_conductor_edges(
        (X_UM, Y_UM, 15.0), (X_UM, Y_UM, 10.0), 100.0, field.get_conductive
    )
    depleted, = [part for part in parts if not field.get_conductive(*part[:3])]
    part_x, part_y, part_z, part_pairs = depleted
    part = CalCurrent(
        device, field, [part_pairs], [(part_x, part_y, part_z, 0.0)],
        diffusion=False,
    )
    whole = CalCurrent(
        device, field, [100.0], [(part_x, part_y, part_z, 0.0)],
        diffusion=False,
    )

    assert part_z == pytest.approx(12.75, abs=0.01)
    assert part_pairs == pytest.approx(45.0, abs=1e-2)
    assert split.sensitive_pairs == pytest.approx(45.0, abs=1e-2)
    np.testing.assert_array_equal(split.sparse_charge, part.sparse_charge)
    np.testing.assert_allclose(
        split.sparse_charge.sum(), part_pairs / 100.0 * whole.sparse_charge.sum(), rtol=1e-12, atol=0
    )


def test_split_parts_keep_the_time_of_their_step() -> None:
    device = _device(1, 1, y_span=0)
    step_time = 3.5e-12
    current = CalCurrent(
        device, _ConductiveBelow(10.5), [100.0], [(X_UM, Y_UM, 10.0, step_time)],
        diffusion=False, step_starts=[(X_UM, Y_UM, 15.0)],
    )

    assert [path[0, 3] for path in current.electron_system.paths] == [step_time, step_time]
    assert [path[0, 3] for path in current.hole_system.paths] == [step_time, step_time]


def test_a_step_inside_the_depleted_region_is_unchanged_bit_for_bit() -> None:
    device = _device(1, 1, y_span=0)
    field = _ConductiveBelow(9.5)
    positions = [(X_UM, Y_UM, 16.0, 2e-12)]

    before = CalCurrent(device, field, [80.0], positions, diffusion=False)
    after = CalCurrent(
        device, field, [80.0], positions, diffusion=False,
        step_starts=[(X_UM, Y_UM, 20.0)],
    )

    assert before.sensitive_pairs == after.sensitive_pairs == 80.0
    assert before.t_start == after.t_start
    assert before.n_bin == after.n_bin
    np.testing.assert_array_equal(after.sparse_index, before.sparse_index)
    np.testing.assert_array_equal(after.sparse_current, before.sparse_current)
    np.testing.assert_array_equal(after.sparse_charge, before.sparse_charge)


def test_a_zero_length_step_gives_the_same_clusters_with_or_without_its_start() -> None:
    device = _device(1, 1, y_span=0)
    field = _ConductiveBelow(9.5)
    positions = [(X_UM, Y_UM, 10.0, 0.0)]

    before = CalCurrent(device, field, [80.0], positions, diffusion=False)
    after = CalCurrent(
        device, field, [80.0], positions, diffusion=False,
        step_starts=[(X_UM, Y_UM, 10.0)],
    )

    assert before.sensitive_pairs == after.sensitive_pairs == 80.0
    np.testing.assert_array_equal(after.sparse_current, before.sparse_current)
    np.testing.assert_array_equal(after.sparse_charge, before.sparse_charge)


def test_step_starts_shorter_than_the_track_positions_are_refused() -> None:
    device = _device(1, 1)
    with pytest.raises(ValueError, match="step starts for 2 track positions"):
        CalCurrent(
            device, _PixelField(), [50.0, 50.0],
            [(X_UM, Y_UM, 50.0, 0.0), (X_UM, Y_UM, 60.0, 0.0)],
            diffusion=False, step_starts=[(X_UM, Y_UM, 70.0)],
        )


@pytest.mark.parametrize(
    ("pairs", "positions"),
    [
        ([40.0, 60.0], [(X_UM, Y_UM, 50.0, 0.0)]),
        ([40.0], [(X_UM, Y_UM, 50.0, 0.0), (X_UM, Y_UM, 60.0, 0.0)]),
    ],
)
def test_pairs_and_track_positions_of_different_lengths_are_refused(pairs, positions) -> None:
    # a shorter list would drift fewer deposits than the total counts
    with pytest.raises(ValueError, match="zip"):
        CalCurrent(_device(1, 1), _PixelField(), pairs, positions, diffusion=False)


@pytest.mark.parametrize("missing", ["x_start", "y_start", "z_start"])
def test_a_partial_set_of_step_starts_is_refused_naming_the_missing_column(tmp_path, missing) -> None:
    device = _device(1, 1, y_span=0)
    columns = {"x_start": [X_UM], "y_start": [Y_UM], "z_start": [15.0]}
    columns.pop(missing)
    record = EventDeposits(
        event=3, detector=["d"], x=[X_UM], y=[Y_UM], z=[10.0], t=[0.0], e=[0.01],
        pairs=[100.0], **columns,
    )
    write_deposits(str(tmp_path / "deposit.h5"), Deposits(1, {}, "any", None, [record]))

    with pytest.raises(ValueError, match=f"not {missing}"):
        write_induced_currents(
            str(tmp_path / "deposit.h5"), str(tmp_path / "current.h5"), device, _ConductiveBelow(10.5)
        )


def test_an_event_without_any_step_starts_keeps_its_middle_decision(tmp_path) -> None:
    device = _device(1, 1, y_span=0)
    record = EventDeposits(
        event=3, detector=["d"], x=[X_UM], y=[Y_UM], z=[10.0], t=[0.0], e=[0.01], pairs=[100.0],
    )
    write_deposits(str(tmp_path / "deposit.h5"), Deposits(1, {}, "any", None, [record]))

    write_induced_currents(
        str(tmp_path / "deposit.h5"), str(tmp_path / "current.h5"), device, _ConductiveBelow(10.5)
    )

    written = read_sparse_currents(str(tmp_path / "current.h5")).events[0]
    assert written.sensitive_pairs == 0.0


def test_written_currents_keep_the_step_time_and_filter_each_part_on_its_own(tmp_path) -> None:
    # z 15 -> 5 um and x 30 -> 50 um through the conductor edge at 10.5 um:
    # the 45 pairs of the first part drift from (34.5, 32.5, 12.75), inside
    # the only electrode's projection; the second part is at x = 44.5, outside
    # it. The step was made at 3.5 ps after the event start.
    device = _device(1, 1, y_span=0)
    record = EventDeposits(
        event=3, detector=["d"], x=[40.0], y=[Y_UM], z=[10.0], t=[3.5e-12], e=[0.01],
        pairs=[100.0], x_start=[30.0], y_start=[Y_UM], z_start=[15.0],
    )
    write_deposits(str(tmp_path / "deposit.h5"), Deposits(1, {}, "any", None, [record]))

    write_induced_currents(
        str(tmp_path / "deposit.h5"), str(tmp_path / "current.h5"), device, _ConductiveBelow(10.5)
    )

    written = read_sparse_currents(str(tmp_path / "current.h5")).events[0]
    assert written.t0 == pytest.approx(3.5e-12, rel=1e-12, abs=0)
    assert written.pairs == 100.0
    assert written.sensitive_pairs == pytest.approx(45.0, abs=1e-2)
    assert np.any(written.charge)


def test_written_currents_split_the_steps_of_a_deposit_file(tmp_path) -> None:
    device = _device(1, 1, y_span=0)
    field = _ConductiveBelow(10.5)
    record = EventDeposits(
        event=3, detector=["d"], x=[X_UM], y=[Y_UM], z=[10.0], t=[0.0], e=[0.01],
        pairs=[100.0], x_start=[X_UM], y_start=[Y_UM], z_start=[15.0],
    )
    write_deposits(str(tmp_path / "deposit.h5"), Deposits(1, {}, "any", None, [record]))

    write_induced_currents(
        str(tmp_path / "deposit.h5"), str(tmp_path / "current.h5"), device, field
    )

    written = read_sparse_currents(str(tmp_path / "current.h5")).events[0]
    assert written.pairs == 100.0
    assert written.sensitive_pairs == pytest.approx(45.0, abs=1e-2)
    assert np.any(written.charge)


def _two_steps(**changes):
    # two depleted steps of 40 and 60 pairs over the only electrode
    columns = dict(
        event=3, detector=["d", "d"], x=[X_UM, X_UM], y=[Y_UM, Y_UM], z=[15.0, 20.0],
        t=[0.0, 0.0], e=[0.01, 0.01], pairs=[40.0, 60.0],
    )
    columns.update(changes)
    return EventDeposits(**columns)


@pytest.mark.parametrize("detector", [None, "d"])
@pytest.mark.parametrize(
    ("changes", "error"),
    [
        ({"x": [X_UM, float("nan")]}, "non-finite values in x"),
        ({"t": [0.0, float("inf")]}, "non-finite values in t"),
        ({"pairs": [40.0, -60.0]}, "negative pairs"),
        ({"pairs": [40.0, 60.0, 70.0]}, "2 deposits and 3 values of pairs"),
        ({"detector": ["d"]}, "2 deposits and 1 values of detector"),
    ],
)
def test_given_events_are_checked_whole_before_a_detector_picks_their_steps(
    tmp_path, detector, changes, error
) -> None:
    # a NaN step fails every geometry test and a picked subset hides a
    # column of the wrong length: either would leave pairs out unnoticed
    currents = tmp_path / "current.h5"
    with pytest.raises(ValueError, match=error):
        write_induced_currents(
            None, str(currents), _device(1, 1, y_span=0), _ConductiveBelow(-1.0),
            detector=detector, events=[_two_steps(**changes)], seed=7,
        )
    assert not currents.exists()


@pytest.mark.parametrize(
    ("pairs", "positions", "error"),
    [
        ([40.0, 60.0], [(X_UM, Y_UM, 15.0, 0.0), (float("nan"), Y_UM, 20.0, 0.0)], "not at a finite"),
        ([40.0, 60.0], [(X_UM, Y_UM, 15.0, 0.0), (X_UM, Y_UM, 20.0, float("nan"))], "not at a finite"),
        ([40.0, float("nan")], [(X_UM, Y_UM, 15.0, 0.0), (X_UM, Y_UM, 20.0, 0.0)], "pairs must be finite"),
        ([40.0, -60.0], [(X_UM, Y_UM, 15.0, 0.0), (X_UM, Y_UM, 20.0, 0.0)], "pairs must be finite"),
        ([40.0, True], [(X_UM, Y_UM, 15.0, 0.0), (X_UM, Y_UM, 20.0, 0.0)], "pairs must be finite"),
        # float() would keep 60 and drop the NaN imaginary part
        (
            [40.0, np.complex128(complex(60.0, float("nan")))],
            [(X_UM, Y_UM, 15.0, 0.0), (X_UM, Y_UM, 20.0, 0.0)],
            "pairs must be finite",
        ),
        ([40.0, np.timedelta64(60, "ns")], [(X_UM, Y_UM, 15.0, 0.0), (X_UM, Y_UM, 20.0, 0.0)], "pairs must be finite"),
        ([40.0, 60.0], [(X_UM, Y_UM, 15.0, 0.0), (None, Y_UM, 20.0, 0.0)], "not at a finite"),
        ([40.0, 60.0], [(X_UM, Y_UM, 15.0, 0.0), (X_UM, Y_UM, 20.0)], "not at a finite"),
    ],
)
def test_a_cluster_not_at_a_finite_place_or_without_finite_pairs_is_refused(pairs, positions, error) -> None:
    with pytest.raises(ValueError, match=error):
        CalCurrent(
            _device(1, 1, y_span=0), _ConductiveBelow(-1.0), pairs, positions,
            diffusion=False,
        )


@pytest.mark.parametrize("detector", [None, "d"])
def test_a_finite_step_outside_the_device_counts_its_pairs_but_does_not_drift(tmp_path, detector) -> None:
    device = _device(1, 1, y_span=0)
    currents = tmp_path / "current.h5"
    write_induced_currents(
        None, str(currents), device, _ConductiveBelow(-1.0),
        detector=detector, events=[_two_steps(x=[X_UM, device.l_x + 0.001])], seed=7,
    )

    written = read_sparse_currents(str(currents)).events[0]
    assert written.pairs == 100.0
    assert written.sensitive_pairs == 40.0


@pytest.mark.parametrize("kind", [np.uint16, np.uint64, np.int32])
def test_given_integer_pairs_induce_the_charge_of_the_same_pairs_as_floats(tmp_path, kind) -> None:
    # the electrons take -n_pairs: an unsigned count would wrap around to a huge one
    device, field = _device(1, 1, y_span=0), _ConductiveBelow(-1.0)
    written = {}
    for name, pairs in (("float", [40.0, 60.0]), ("given", [kind(40), kind(60)])):
        currents = tmp_path / f"{name}.h5"
        write_induced_currents(None, str(currents), device, field, events=[_two_steps(pairs=pairs)], seed=7)
        written[name] = read_sparse_currents(str(currents)).events[0]
    deposit = tmp_path / "deposit.h5"
    write_deposits(deposit, Deposits(1, {}, "any", None, [_two_steps(pairs=[kind(40), kind(60)])]))
    write_induced_currents(str(deposit), str(tmp_path / "file.h5"), device, field, seed=7)
    written["file"] = read_sparse_currents(str(tmp_path / "file.h5")).events[0]

    for event in written.values():
        assert (event.pairs, event.sensitive_pairs) == (100.0, 100.0)
        np.testing.assert_array_equal(event.charge, written["float"].charge)
        np.testing.assert_array_equal(event.current, written["float"].current)
    # 100 pairs induce at most 100 elementary charges
    assert 0 < abs(written["float"].charge.sum()) <= 100 * 1.602176634e-19 * (1 + 1e-12)


@pytest.mark.parametrize("detector", [None, "d"])
def test_given_events_as_an_iterator_write_what_the_same_list_writes(tmp_path, detector) -> None:
    device, field = _device(1, 1, y_span=0), _ConductiveBelow(-1.0)
    events = [_two_steps(event=0), _two_steps(event=1, pairs=[10.0, 20.0])]
    written = {}
    for make in (list, iter):
        currents = tmp_path / f"{make.__name__}.h5"
        write_induced_currents(None, str(currents), device, field, detector=detector, events=make(events), seed=7)
        written[make] = [
            (event.event, event.pairs, event.charge.tolist()) for event in read_sparse_currents(str(currents)).events
        ]
    assert [(event, pairs) for event, pairs, _ in written[list]] == [(0, 100.0), (1, 30.0)]
    assert written[iter] == written[list]


def test_an_empty_iterator_of_given_events_writes_nothing(tmp_path) -> None:
    currents = tmp_path / "current.h5"
    with pytest.raises(ValueError, match="holds no event"):
        write_induced_currents(
            None, str(currents), _device(1, 1, y_span=0), _ConductiveBelow(-1.0), events=iter([]), seed=7
        )
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    ("start", "middle"),
    [(np.float16(10.5078125), 10.5), (np.float32(10.501953125), 10.4999999)],
)
def test_a_start_of_lower_precision_splits_its_step_as_the_same_start_in_float64(tmp_path, start, middle) -> None:
    # the step runs from `start` to 2 middle - start across the conductor edge
    # at 10.5 um; split in float64, the part above the edge holds its share of
    # the 100 pairs to the halving tolerance, whether the start comes as given,
    # read back from a file, or as a Python float
    device, field = _device(1, 1, y_span=0), _ConductiveBelow(10.5)

    def event(z_start):
        return EventDeposits(
            3, ["d"], [X_UM], [Y_UM], [np.float64(middle)], [0.0], [0.00036], [np.uint64(100)],
            x_start=[X_UM], y_start=[Y_UM], z_start=[z_start],
        )

    deposit = tmp_path / "deposit.h5"
    write_deposits(deposit, Deposits(1, {}, "any", None, [event(start)]))
    written = {}
    for name, source, events in (
        ("given", None, [event(start)]),
        ("file", str(deposit), None),
        ("float", None, [event(float(start))]),
    ):
        currents = tmp_path / f"{name}.h5"
        write_induced_currents(source, str(currents), device, field, events=events, seed=7)
        written[name] = read_sparse_currents(str(currents)).events[0]

    length = 2 * (float(start) - middle)
    expected = 100 * (float(start) - 10.5) / length
    for current in written.values():
        assert current.pairs == 100.0
        assert current.sensitive_pairs == written["float"].sensitive_pairs
        assert float(current.charge.sum()) == float(written["float"].charge.sum())
        np.testing.assert_array_equal(current.current, written["float"].current)
        np.testing.assert_array_equal(current.charge, written["float"].charge)
    assert abs(written["float"].sensitive_pairs - expected) <= 100 * edge_tolerance / length
    # the electrons collected induce a negative charge of at most the sensitive pairs
    assert -written["float"].sensitive_pairs * 1.602176634e-19 * (1 + 1e-12) <= float(
        written["float"].charge.sum()
    ) < 0


@pytest.mark.parametrize(
    "start",
    [
        (X_UM, Y_UM, float("nan")),
        (X_UM, Y_UM, float("inf")),
        (X_UM, True, 15.0),
        (X_UM, Y_UM, 15.0 + 0j),
        (X_UM, None, 15.0),
        (X_UM, Y_UM, np.timedelta64(15, "ps")),
        (X_UM, Y_UM, np.array([15.0])),
        (X_UM, Y_UM),
        (X_UM, Y_UM, 15.0, 0.0),
        15.0,
    ],
)
def test_a_given_step_start_not_at_a_finite_x_y_z_is_refused(start) -> None:
    with pytest.raises(ValueError, match="step 0 does not start at a finite"):
        CalCurrent(
            _device(1, 1, y_span=0), _ConductiveBelow(10.5), [100.0], [(X_UM, Y_UM, 10.0, 0.0)],
            diffusion=False, step_starts=[start],
        )
