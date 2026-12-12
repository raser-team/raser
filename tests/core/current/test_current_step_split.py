"""The pairs of a particle's step, split where the step crosses the edge of a conducting region."""

import sys
from pathlib import Path

import numpy as np
import pytest

from raser.core.current.cal_current import (
    CalCurrent,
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
        device, field, [100.0], positions, diffusion=False, build_histograms=False
    )
    split = CalCurrent(
        device, field, [100.0], positions, diffusion=False, build_histograms=False,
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
        device, field, [100.0], positions, diffusion=False, build_histograms=False
    )
    split = CalCurrent(
        device, field, [100.0], positions, diffusion=False, build_histograms=False,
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
        device, field, [100.0], positions, diffusion=False, build_histograms=False,
        step_starts=[(X_UM, Y_UM, 15.0)],
    )
    parts = split_at_conductor_edges(
        (X_UM, Y_UM, 15.0), (X_UM, Y_UM, 10.0), 100.0, field.get_conductive
    )
    depleted, = [part for part in parts if not field.get_conductive(*part[:3])]
    part_x, part_y, part_z, part_pairs = depleted
    part = CalCurrent(
        device, field, [part_pairs], [(part_x, part_y, part_z, 0.0)],
        diffusion=False, build_histograms=False,
    )
    whole = CalCurrent(
        device, field, [100.0], [(part_x, part_y, part_z, 0.0)],
        diffusion=False, build_histograms=False,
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
        diffusion=False, build_histograms=False, step_starts=[(X_UM, Y_UM, 15.0)],
    )

    assert [path[0, 3] for path in current.electron_system.paths] == [step_time, step_time]
    assert [path[0, 3] for path in current.hole_system.paths] == [step_time, step_time]


def test_a_step_inside_the_depleted_region_is_unchanged_bit_for_bit() -> None:
    device = _device(1, 1, y_span=0)
    field = _ConductiveBelow(9.5)
    positions = [(X_UM, Y_UM, 16.0, 2e-12)]

    before = CalCurrent(device, field, [80.0], positions, diffusion=False, build_histograms=False)
    after = CalCurrent(
        device, field, [80.0], positions, diffusion=False, build_histograms=False,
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

    before = CalCurrent(device, field, [80.0], positions, diffusion=False, build_histograms=False)
    after = CalCurrent(
        device, field, [80.0], positions, diffusion=False, build_histograms=False,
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
            diffusion=False, build_histograms=False, step_starts=[(X_UM, Y_UM, 70.0)],
        )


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
