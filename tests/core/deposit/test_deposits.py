from dataclasses import replace

import h5py
import numpy as np
import pytest

from raser.core.deposit.deposits import Deposits
from raser.core.deposit.deposits import EventDeposits
from raser.core.deposit.deposits import deposits_of_steps
from raser.core.deposit.deposits import drifted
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
    with pytest.raises(ValueError, match="non-finite values in e"):
        write_deposits(path, Deposits(1, {}, "any", None, [replace(good, e=[bad])]))
    assert path.read_bytes() == original


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
def test_deposits_of_steps_rejects_nonfinite_energy(bad) -> None:
    with pytest.raises(ValueError, match="non-finite deposited energy"):
        deposits_of_steps("Device", [1], [[(0.0, 0.0, 0.0)]], [[bad]], [[0.0]])


def _two_deposits():
    # one event, two in-sensor deposits of 40 and 60 pairs
    return EventDeposits(
        3, ["Device", "Device"], [10.0, 20.0], [10.0, 20.0], [5.0, 6.0],
        [0.0, 0.0], [0.1, 0.2], [40.0, 60.0],
    )


@pytest.mark.parametrize(
    ("field", "value", "error"),
    [
        ("x", float("nan"), "non-finite values in x"),
        ("z", float("inf"), "non-finite values in z"),
        ("t", float("nan"), "non-finite values in t"),
        ("pairs", float("nan"), "non-finite values in pairs"),
        ("pairs", -1.0, "negative pairs"),
    ],
)
def test_write_rejects_nonfinite_steps_and_negative_pairs(tmp_path, field, value, error):
    path = tmp_path / "deposit.h5"
    good = _two_deposits()
    write_deposits(path, Deposits(1, {}, "any", None, [good]))
    original = path.read_bytes()
    column = list(getattr(good, field))
    column[1] = value
    with pytest.raises(ValueError, match=error):
        write_deposits(path, Deposits(1, {}, "any", None, [replace(good, **{field: column})]))
    assert path.read_bytes() == original


@pytest.mark.parametrize("field", ["detector", "x", "y", "z", "t", "e", "pairs"])
def test_read_rejects_a_step_column_cut_short(tmp_path, field):
    # a cut column would leave a deposit out of the drift but in the total
    path = tmp_path / "deposit.h5"
    write_deposits(path, Deposits(1, {}, "any", None, [_two_deposits()]))
    with h5py.File(path, "a") as file:
        kept = file[field][:1]
        del file[field]
        file[field] = kept
    with pytest.raises(ValueError, match=f"{field} shape does not match total step count 2"):
        read_deposits(path)


@pytest.mark.parametrize(
    ("field", "value", "error"),
    [
        ("x", np.nan, "x holds non-finite values"),
        ("y", np.inf, "y holds non-finite values"),
        ("e", np.nan, "e holds non-finite values"),
        ("pairs", np.nan, "pairs holds non-finite values"),
        ("pairs", -60.0, "pairs holds negative values"),
    ],
)
def test_read_rejects_nonfinite_steps_and_negative_pairs(tmp_path, field, value, error):
    path = tmp_path / "deposit.h5"
    write_deposits(path, Deposits(1, {}, "any", None, [_two_deposits()]))
    with h5py.File(path, "a") as file:
        file[field][1] = value
    with pytest.raises(ValueError, match=error):
        read_deposits(path)


@pytest.mark.parametrize(
    ("field", "value", "error"),
    [
        ("pairs", True, "non-finite values in pairs"),
        ("x", [10.0], "non-finite values in x"),
        ("detector", ["Device"], "detector names that are not strings"),
        ("x_start", [1.0], "values of x_start that are not real numbers"),
        ("t_fwhm", [2e-10], "values of t_fwhm that are not real numbers"),
        ("t_fwhm", True, "values of t_fwhm that are not real numbers"),
    ],
)
def test_write_rejects_a_step_that_is_not_one_value(tmp_path, field, value, error):
    # a nested value would be written as a (2, 1) column the reader rejects
    path = tmp_path / "deposit.h5"
    good = replace(_two_deposits(), x_start=[9.0, 19.0], t_fwhm=[1e-10, 1e-10])
    write_deposits(path, Deposits(1, {}, "any", None, [good]))
    original = path.read_bytes()
    column = list(getattr(good, field))
    column[1] = value
    with pytest.raises(ValueError, match=error):
        write_deposits(path, Deposits(1, {}, "any", None, [replace(good, **{field: column})]))
    assert path.read_bytes() == original


@pytest.mark.parametrize(
    ("field", "value", "error"),
    [
        # NumPy counts a time span as an integer: 100 ps would be read back as 100 s
        ("t_fwhm", [np.timedelta64(100, "ps")] * 2, "t_fwhm that are not real numbers"),
        ("x_start", [np.timedelta64("NaT")] * 2, "x_start that are not real numbers"),
        ("x", [np.timedelta64(10, "s")] * 2, "non-finite values in x"),
        ("t_fwhm", [1e-10, 10**330], "t_fwhm that are not real numbers"),
        ("track_id", [1, np.timedelta64(2, "ns")], "non-integer values in track_id"),
        ("detector", ["Device", "Device\x00"], "holding a NUL"),
        ("detector", ["Device", "Device\ud800"], "not UTF-8"),
        ("event", np.array([0]), "not one int64 integer"),
        ("event", 2**63, "not one int64 integer"),
        ("event", np.timedelta64(3, "s"), "not one int64 integer"),
    ],
)
def test_write_rejects_values_the_file_cannot_hold_and_keeps_the_old_file(tmp_path, field, value, error):
    path = tmp_path / "deposit.h5"
    good = replace(_two_deposits(), x_start=[9.0, 19.0], t_fwhm=[1e-10, 1e-10], track_id=[1, 2])
    write_deposits(path, Deposits(1, {}, "any", None, [good]))
    original = path.read_bytes()
    with pytest.raises(ValueError, match=error):
        write_deposits(path, Deposits(1, {}, "any", None, [replace(good, **{field: value})]))
    assert path.read_bytes() == original
    assert read_deposits(path).events[0].t_fwhm == [1e-10, 1e-10]


def test_a_write_that_fails_part_way_keeps_the_old_file_and_no_partial_one(tmp_path, monkeypatch):
    path = tmp_path / "deposit.h5"
    write_deposits(path, Deposits(1, {}, "any", None, [_two_deposits()]))
    original = path.read_bytes()

    def fail(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(h5py.Group, "create_dataset", fail)
    with pytest.raises(OSError, match="disk full"):
        write_deposits(path, Deposits(2, {}, "any", None, [replace(_two_deposits(), pairs=[1.0, 2.0])]))
    assert path.read_bytes() == original
    assert [entry.name for entry in tmp_path.iterdir()] == ["deposit.h5"]


def _rebuilt(path, name, dtype, shape, value):
    with h5py.File(path, "a") as file:
        del file[name]
        file.create_dataset(name, shape=shape, dtype=dtype)[()] = value


@pytest.mark.parametrize("name", ["count", "event"])
def test_read_rejects_a_scalar_variable_length_event_column(tmp_path, name):
    # one stored element of [4, 0] reads back as the two counts of two events
    path = tmp_path / "deposit.h5"
    events = [replace(_two_deposits(), event=n) for n in range(2)]
    write_deposits(path, Deposits(2, {}, "any", None, events))
    _rebuilt(path, name, h5py.vlen_dtype(np.dtype("int64")), (), np.array([4, 0], dtype="int64"))
    with pytest.raises(ValueError, match="count must hold one nonnegative integer for each event"):
        read_deposits(path)


@pytest.mark.parametrize("name", ["pairs", "x"])
def test_read_rejects_a_step_column_of_arrays(tmp_path, name):
    # two stored elements of two numbers each read back as a (2, 2) column
    path = tmp_path / "deposit.h5"
    write_deposits(path, Deposits(1, {}, "any", None, [_two_deposits()]))
    _rebuilt(path, name, np.dtype((np.float64, (2,))), (2,), np.array([[40.0, 41.0], [60.0, 61.0]]))
    with pytest.raises(ValueError, match=f"{name} must hold real numbers"):
        read_deposits(path)


@pytest.mark.parametrize(
    ("field", "values"),
    [
        ("pairs", np.array([True, False])),
        ("pairs", np.array([40 + 0j, 60 + 1j])),
        ("x", np.array([b"10", b"20"])),
        ("e", np.array([True, True])),
    ],
)
def test_read_rejects_step_columns_that_are_not_real_numbers(tmp_path, field, values):
    path = tmp_path / "deposit.h5"
    write_deposits(path, Deposits(1, {}, "any", None, [_two_deposits()]))
    with h5py.File(path, "a") as file:
        del file[field]
        file[field] = values
    with pytest.raises(ValueError, match=f"{field} must hold real numbers"):
        read_deposits(path)


@pytest.mark.parametrize(
    "counts",
    [
        np.array([-1], dtype=np.int64),
        np.array([2.0]),
        np.array([True]),
        np.array([[2]], dtype=np.int64),
        np.array(2, dtype=np.int64),
        np.array([], dtype=np.int64),
        np.array([1, 1], dtype=np.int64),
    ],
    ids=["negative", "float", "bool", "2d", "scalar", "empty", "longer"],
)
def test_read_requires_one_nonnegative_integer_count_per_event(tmp_path, counts):
    path = tmp_path / "deposit.h5"
    write_deposits(path, Deposits(1, {}, "any", None, [_two_deposits()]))
    with h5py.File(path, "a") as file:
        del file["count"]
        file["count"] = counts
    with pytest.raises(ValueError, match="count must hold one nonnegative integer for each event"):
        read_deposits(path)


def test_read_sums_counts_without_int64_wraparound(tmp_path):
    # 2**63-1 + 2**63-1 + 8 wraps to 6 in int64: the six steps of three
    # two-step events would then pass the shape checks and be split wrongly
    path = tmp_path / "deposit.h5"
    events = [replace(_two_deposits(), event=n, track_id=[1, 2]) for n in range(3)]
    write_deposits(path, Deposits(3, {}, "any", None, events))
    with h5py.File(path, "a") as file:
        file["count"][:] = [2**63 - 1, 2**63 - 1, 8]
    with pytest.raises(ValueError, match="shape does not match total step count 18446744073709551622"):
        read_deposits(path)


def test_read_keeps_events_without_steps(tmp_path):
    path = tmp_path / "deposit.h5"
    empty = EventDeposits(5, [], [], [], [], [], [], [])
    write_deposits(path, Deposits(3, {}, "any", None, [empty, _two_deposits(), empty]))
    events = read_deposits(path).events
    assert [(event.event, event.pairs) for event in events] == [(5, []), (3, [40.0, 60.0]), (5, [])]
    write_deposits(path, Deposits(3, {}, "any", None, []))
    assert read_deposits(path).events == []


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


def test_drifted_events_are_those_with_a_step_in_the_slot_and_inside_its_window() -> None:
    def event(number, energies):
        return EventDeposits(
            number, list(energies), [0.0] * len(energies), [0.0] * len(energies), [1.0] * len(energies),
            [0.0] * len(energies), list(energies.values()), [10.0] * len(energies),
        )

    events = [event(0, {"ref": 0.2, "dut": 0.01}), event(1, {"ref": 0.0}), event(2, {"dut": 0.3})]
    # no window: every event with a step in the slot, also one of zero energy
    assert [record.event for record in drifted(Deposits(3, {}, "any", None, events), "ref")] == [0, 1]
    # a window: the energy in the slot is above 0 and inside it
    windowed = Deposits(3, {"ref": (None, None), "dut": (0.05, None)}, "any", None, events)
    assert [record.event for record in drifted(windowed, "ref")] == [0]
    assert [record.event for record in drifted(windowed, "dut")] == [2]


_BAD_COLUMNS = {
    "scalar variable-length": lambda dtype, n: (h5py.vlen_dtype(dtype), (), np.arange(n, dtype=dtype)),
    "variable-length": lambda dtype, n: (h5py.vlen_dtype(dtype), (n,), [np.arange(2, dtype=dtype)] * n),
    "arrays": lambda dtype, n: (np.dtype((dtype, (2,))), (n,), np.ones((n, 2), dtype=dtype)),
    "bool": lambda dtype, n: (np.dtype(bool), (n,), np.ones(n, dtype=bool)),
    "complex": lambda dtype, n: (np.dtype(complex), (n,), np.ones(n, dtype=complex)),
    "bytes": lambda dtype, n: (np.dtype("S2"), (n,), np.array([b"10"] * n)),
}


@pytest.mark.parametrize("kind", list(_BAD_COLUMNS))
@pytest.mark.parametrize(
    ("name", "dtype"),
    [
        ("event_seed", np.int64),
        ("x_start", np.float64),
        ("y_start", np.float64),
        ("z_start", np.float64),
        ("t_fwhm", np.float64),
        ("track_id", np.int64),
        ("parent_id", np.int64),
        ("pdg", np.int64),
    ],
)
def test_read_rejects_an_optional_column_not_of_one_number_per_row_before_reading_it(
    tmp_path, monkeypatch, name, dtype, kind
):
    # a variable-length or array element would read back as several numbers in one row
    path = tmp_path / "deposit.h5"
    good = replace(
        _two_deposits(), x_start=[9.0, 19.0], y_start=[9.0, 19.0], z_start=[4.0, 5.0],
        t_fwhm=[1e-10, 1e-10], track_id=[1, 2], parent_id=[0, 1], pdg=[11, 11], event_seed=71,
    )
    write_deposits(path, Deposits(1, {}, "any", None, [good]))
    assert read_deposits(path).events[0] == good
    stored, shape, value = _BAD_COLUMNS[kind](np.dtype(dtype), 1 if name == "event_seed" else 2)
    _rebuilt(path, name, stored, shape, value)
    read = []
    getitem = h5py.Dataset.__getitem__

    def recorded(self, *args, **kwargs):
        read.append(self.name)
        return getitem(self, *args, **kwargs)

    monkeypatch.setattr(h5py.Dataset, "__getitem__", recorded)
    with pytest.raises(ValueError, match=name):
        read_deposits(path)
    assert f"/{name}" not in read


@pytest.mark.parametrize(
    "fraction,probability",
    [
        (None, None),
        (1.0, 0.1),
        (None, 0.0),
        (None, -0.0),
        (None, np.inf),
        (None, np.nan),
        (np.inf, None),
        (None, 1.01),
        (-0.01, None),
        (None, -1.0),
        (True, None),
        (None, [0.5]),
    ],
)
def test_exclusive_source_normalization(tmp_path, fraction, probability):
    path = tmp_path / "deposit.h5"
    direct = Deposits(3, {}, "any", None, [])
    replay = replace(direct, generated_fraction=None, emission_probability=0.025)
    for obj, key in [(direct, "generated_fraction"), (replay, "emission_probability")]:
        write_deposits(path, obj)
        assert read_deposits(path) == obj
        with h5py.File(path) as file:
            assert set(file.attrs) & {"generated_fraction", "emission_probability"} == {
                key
            }
    with pytest.raises(ValueError):
        replace(direct, generated_fraction=fraction, emission_probability=probability)
    direct.generated_fraction = fraction
    direct.emission_probability = probability
    with pytest.raises(ValueError):
        write_deposits(path, direct)
    assert read_deposits(path) == replay
    with h5py.File(path, "r+") as file:
        del file.attrs["emission_probability"]
        if fraction is not None:
            file.attrs["generated_fraction"] = fraction
        if probability is not None:
            file.attrs["emission_probability"] = probability
    with pytest.raises(ValueError):
        read_deposits(path)


def test_unit_emission_probability(tmp_path):
    replay = Deposits(1, {}, "any", None, [], generated_fraction=None, emission_probability=1.0)
    path = tmp_path / "deposit.h5"
    write_deposits(path, replay)
    assert read_deposits(path) == replay
