from dataclasses import replace

import h5py
import numpy as np
import pytest

from raser.core.deposit.deposits import Deposits
from raser.core.deposit.deposits import EventDeposits
from raser.core.deposit.deposits import deposits_of_steps
from raser.core.deposit.deposits import joined
from raser.core.deposit.deposits import hits_slot
from raser.core.deposit.deposits import read_deposits
from raser.core.deposit.deposits import write_deposits


def test_deposits_file_returns_each_event_with_its_own_deposits(tmp_path) -> None:
    deposits = Deposits(
        generated_events=5,
        windows={"ref": (0.05, None), "dut": (None, 0.2)},
        require="ref AND dut",
        coincidence_window_ns=0.5,
        events=[
            EventDeposits(
                event=1,
                detector=["Device", "Device", "Device"],
                x=[500.0, 500.5, 501.0],
                y=[400.0, 400.0, 400.25],
                z=[300.0, 150.0, 0.0],
                t=[2.35e-12, 2.85e-12, 3.36e-12],
                e=[0.03, 0.04, 0.02],
                pairs=[8300.0, 11100.0, 5600.0],
                x_start=[500.0, 500.25, 500.75],
                y_start=[400.0, 400.0, 400.0],
                z_start=[301.0, 151.0, 1.0],
            ),
            EventDeposits(
                event=4,
                detector=["Device"],
                x=[10.0],
                y=[20.0],
                z=[30.0],
                t=[1.0e-12],
                e=[0.06],
                pairs=[16700.0],
                x_start=[9.0],
                y_start=[20.0],
                z_start=[30.0],
            ),
        ],
        generated_fraction=0.017,
    )
    path = tmp_path / "deposits.h5"

    write_deposits(path, deposits)

    assert read_deposits(path) == deposits

    # where the steps start is kept for every event or for none, and a bad
    # record leaves the file that was there as it was
    kept = path.read_bytes()
    deposits.events[1].x_start = None
    with pytest.raises(ValueError, match="x_start"):
        write_deposits(path, deposits)
    assert path.read_bytes() == kept
    # a column with a value too few for its event
    deposits.events[1].x_start = [9.0]
    deposits.events[0].t_fwhm, deposits.events[1].t_fwhm = [1e-12, 2e-12], [3e-12]
    with pytest.raises(ValueError, match="2 values of t_fwhm"):
        write_deposits(path, deposits)
    assert path.read_bytes() == kept


def test_deposits_of_steps_drop_steps_and_events_without_energy() -> None:
    deposits = deposits_of_steps(
        "Device",
        event_numbers=[0, 1, 2],
        positions=[
            [[1.0, 2.0, 30.0], [1.5, 2.5, 20.0], [2.0, 3.0, 10.0]],
            [[0, 0, 0]],
            [[7.0, 8.0, 9.0], [7.5, 8.5, 4.0]],
        ],
        energies=[[0.02, 0.0, 0.03], [0], [0.0, 0.01]],
        times=[[1.0e-12, 1.1e-12, 1.2e-12], [0], [2.0e-12, 2.1e-12]],
    )

    assert deposits == [
        EventDeposits(
            event=0,
            detector=["Device", "Device"],
            x=[1.0, 2.0],
            y=[2.0, 3.0],
            z=[30.0, 10.0],
            t=[1.0e-12, 1.2e-12],
            e=[0.02, 0.03],
        ),
        EventDeposits(
            event=2,
            detector=["Device"],
            x=[7.5],
            y=[8.5],
            z=[4.0],
            t=[2.1e-12],
            e=[0.01],
        ),
    ]


def test_joined_events_put_the_slots_one_after_another_in_the_order_given() -> None:
    def steps(slot, numbers, energy):
        return deposits_of_steps(
            slot,
            numbers,
            [[[1.0, 2.0, 3.0]] for _ in numbers],
            [[energy] for _ in numbers],
            [[1.0e-12] for _ in numbers],
        )

    events = joined([steps("dut", [3, 5], 0.02), steps("ref", [1, 3], 0.01)])

    assert [event.event for event in events] == [1, 3, 5]
    assert events[1].detector == ["dut", "ref"]
    assert events[1].e == [0.02, 0.01]
    assert events[0].detector == ["ref"] and events[2].detector == ["dut"]


def test_deposits_file_round_trips_track_metadata_and_rejects_mismatches(tmp_path) -> None:
    import h5py
    import numpy as np

    events = joined(
        [
            deposits_of_steps(
                "ref",
                [1, 2],
                [[[1.0, 2.0, 3.0], [1.5, 2.5, 4.0]], [[2.0, 3.0, 5.0]]],
                [[0.02, 0.0], [0.05]],
                [[1.0e-12, 2.0e-12], [3.0e-12]],
                track_ids=[[1, 1], [1]],
                parent_ids=[[0, 0], [0]],
                pdgs=[[11, 11], [1000020040]],
            ),
            deposits_of_steps(
                "dut",
                [1],
                [[[3.0, 4.0, 5.0]]],
                [[0.03]],
                [[4.0e-12]],
                track_ids=[[2]],
                parent_ids=[[1]],
                pdgs=[[11]],
            ),
        ]
    )
    events[0].pairs = [5500.0, 8300.0]
    events[1].pairs = [3800.0]
    deposits = Deposits(2, {"ref": (0.01, None), "dut": (None, 0.2)}, "any", None, events)
    path = tmp_path / "tracks.h5"

    write_deposits(path, deposits)
    assert read_deposits(path) == deposits
    with h5py.File(path, "r") as file:
        for name in ("track_id", "parent_id", "pdg"):
            assert file[name].dtype == np.dtype("int64")

    kept = path.read_bytes()
    deposits.events[1].track_id = None
    with pytest.raises(ValueError, match="track_id"):
        write_deposits(path, deposits)
    assert path.read_bytes() == kept

    deposits.events[1].track_id = [True]  # type: ignore[list-item]
    with pytest.raises(ValueError, match="track_id"):
        write_deposits(path, deposits)
    assert path.read_bytes() == kept


@pytest.mark.parametrize("name", ["track_ids", "parent_ids", "pdgs"])
@pytest.mark.parametrize("values", [[1, 2], [], [1.9], [True]])
@pytest.mark.parametrize("energy", [0.0, 0.1])
def test_track_columns_are_checked_before_filtering(name, values, energy):
    columns = {"track_ids": [[1]], "parent_ids": [[0]], "pdgs": [[11]]}
    columns[name] = [values]
    with pytest.raises(ValueError):
        deposits_of_steps("Device", [1], [[(0, 0, 0)]], [[energy]], [[0]], **columns)


def _track_event():
    return EventDeposits(
        1,
        ["Device"],
        [0.0],
        [0.0],
        [0.0],
        [0.0],
        [0.1],
        [1.0],
        track_id=[1],
        parent_id=[0],
        pdg=[11],
    )


@pytest.mark.parametrize("field", ["track_id", "parent_id", "pdg"])
@pytest.mark.parametrize("shape", [(0,), (2,), (1, 1)])
def test_read_rejects_misaligned_track_datasets(tmp_path, field, shape):
    path = tmp_path / "deposit.h5"
    write_deposits(path, Deposits(1, {}, "any", None, [_track_event()]))
    with h5py.File(path, "a") as file:
        del file[field]
        file[field] = np.zeros(shape, dtype=np.int64)
    with pytest.raises(ValueError, match=field):
        read_deposits(path)


@pytest.mark.parametrize("field", ["track_id", "parent_id", "pdg"])
@pytest.mark.parametrize("value", [-(2**63) - 1, 2**63])
def test_out_of_range_track_values_preserve_existing_file(tmp_path, field, value):
    path = tmp_path / "deposit.h5"
    event = _track_event()
    write_deposits(path, Deposits(1, {}, "any", None, [event]))
    original = path.read_bytes()
    with pytest.raises((ValueError, OverflowError)):
        write_deposits(
            path, Deposits(1, {}, "any", None, [replace(event, **{field: [value]})])
        )
    assert path.read_bytes() == original


def test_event_seed_retains_its_position():
    event = EventDeposits(1, [], [], [], [], [], [], None, None, None, None, None, 111)
    assert event.event_seed == 111
    assert event.track_id is None


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
def test_write_deposits_rejects_nonfinite_energy_and_preserves_existing_file(
    tmp_path, bad
) -> None:
    path = tmp_path / "deposit.h5"
    good = _track_event()
    write_deposits(path, Deposits(1, {}, "any", None, [good]))
    original = path.read_bytes()
    with pytest.raises(ValueError, match="non-finite deposited energy"):
        write_deposits(path, Deposits(1, {}, "any", None, [replace(good, e=[bad])]))
    assert path.read_bytes() == original


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
def test_deposits_of_steps_rejects_nonfinite_energy(bad) -> None:
    with pytest.raises(ValueError, match="non-finite deposited energy"):
        deposits_of_steps("Device", [1], [[(0.0, 0.0, 0.0)]], [[bad]], [[0.0]])


def test_slot_hits_follow_the_window_saved_in_the_file(tmp_path):
    event = EventDeposits(
        7, ["ref", "dut"], [0.0, 0.0], [0.0, 0.0], [1.0, 1.0],
        [0.0, 1e-9], [0.2, 0.01], [100.0, 10.0],
    )
    path = tmp_path / "deposit.h5"
    write_deposits(str(path), Deposits(5, {"dut": (0.05, None)}, "any", None, [event]))
    found = read_deposits(str(path))
    assert hits_slot(found, found.events[0], "ref")
    assert not hits_slot(found, found.events[0], "dut")
