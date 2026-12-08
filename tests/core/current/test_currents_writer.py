import tracemalloc
from pathlib import Path

import h5py
import numpy as np
import pytest

from raser.core.current import currents
from raser.core.current.currents import (
    CurrentsWriter,
    EventCurrents,
    SparseEventCurrents,
    append_currents,
    append_sparse_currents,
    iter_sparse_charges,
    read_currents,
    read_sparse_charges,
    read_sparse_currents,
)

from test_currents_layout import write_legacy_currents

ELECTRODES = ["left", "右", "quiet"]
DT = 5e-12


def test_batch_writes_charge_only_current_only_and_all_zero_events(tmp_path: Path):
    path = tmp_path / "batch.h5"
    dense = EventCurrents(
        11,
        -DT,
        np.array([[2e-6, -2e-6], [0.0, 0.0], [0.0, 0.0]]),
        np.array([0.0, -3e-17, 0.0]),
        12.0,
    )
    zero = SparseEventCurrents(
        12, DT, 4, np.array([2]), np.zeros((1, 4)), np.zeros(1), 0.0
    )
    with CurrentsWriter(path, ELECTRODES, DT) as writer:
        writer.append(dense)
        writer.append_sparse(zero)

    with h5py.File(path) as file:
        assert file["electrodes"].asstr()[:].tolist() == ELECTRODES
        assert file.attrs["n_electrodes"] == 3
        assert file["index"][:].tolist() == [0, 1]
        assert file["stored"][:].tolist() == [2, 0]
        assert file["count"][:].tolist() == [2, 4]
        np.testing.assert_array_equal(file["charge"][:], [0.0, -3e-17])
        np.testing.assert_array_equal(file["current"][:], dense.current[:2].ravel())

    first, second = read_currents(path).events
    np.testing.assert_array_equal(first.current, dense.current)
    np.testing.assert_array_equal(first.charge, dense.charge)
    np.testing.assert_array_equal(second.current, np.zeros((3, 4)))
    np.testing.assert_array_equal(second.charge, np.zeros(3))
    empty = read_sparse_currents(path).events[1]
    assert empty.event == 12 and empty.current.shape == (0, 4)
    assert empty.index.shape == empty.charge.shape == (0,)


@pytest.mark.parametrize("layout", ["legacy", "sparse"])
@pytest.mark.parametrize("first_has_optional", [False, True])
def test_append_preserves_layout_and_backfills_optional_drift(
    tmp_path: Path, layout, first_has_optional
):
    path = tmp_path / "mixed.h5"
    records = [
        EventCurrents(
            number,
            DT * number,
            np.array([[1e-6], [0.0], [0.0]]),
            np.array([3e-17, -4e-17, 0.0]),
            9.0,
            7.0,
            1.0,
            *((2.0, 18.0) if has_optional else (None, None)),
        )
        for number, has_optional in enumerate(
            (first_has_optional, not first_has_optional)
        )
    ]
    if layout == "legacy":
        write_legacy_currents(path, ELECTRODES, DT, records[:1])
    else:
        append_currents(path, ELECTRODES, DT, records[0])
    append_currents(path, ELECTRODES, DT, records[1])

    with h5py.File(path) as file:
        assert file["charge"].ndim == (2 if layout == "legacy" else 1)
        assert ("electrodes" in file.attrs) == (layout == "legacy")
        assert ("electrodes" in file) == (layout == "sparse")
        for name in ("carriers_low_field", "carriers_born"):
            expected = [
                np.nan if (value := getattr(record, name)) is None else value
                for record in records
            ]
            np.testing.assert_array_equal(file[name][:], expected)

    dense = read_currents(path).events
    sparse = read_sparse_currents(path).events
    charge = read_sparse_charges(path).events
    streamed = iter_sparse_charges(path)
    for original, full, wave, charges, stream in zip(
        records, dense, sparse, charge, streamed, strict=True
    ):
        assert (
            original.event == full.event == wave.event == charges.event == stream.event
        )
        assert original.t0 == full.t0 == wave.t0
        np.testing.assert_array_equal(full.current, original.current)
        np.testing.assert_array_equal(full.charge, original.charge)
        assert wave.index.tolist() == charges.index.tolist() == [0, 1]
        np.testing.assert_array_equal(wave.current, original.current[:2])
        np.testing.assert_array_equal(wave.charge, original.charge[:2])
        np.testing.assert_array_equal(charges.charge, original.charge[:2])
        np.testing.assert_array_equal(stream.charge, charges.charge)
        for name in (
            "pairs",
            "sensitive_pairs",
            "carriers_without_field",
            "carriers_low_field",
            "carriers_born",
        ):
            assert all(
                getattr(read, name) == getattr(original, name)
                for read in (full, wave, charges, stream)
            )


def test_existing_electrode_header_is_decoded_once_per_writer(tmp_path, monkeypatch):
    path = tmp_path / "large.h5"
    electrodes = [f"p{i}" for i in range(10000)]
    record = SparseEventCurrents(
        0, 0.0, 2, np.array([9999]), np.array([[1e-6, 2e-6]]), np.array([2e-17]), 4.0
    )
    append_sparse_currents(path, electrodes, DT, record)
    calls = []
    decode = currents._read_electrodes

    def count_decode(file):
        calls.append(file.filename)
        return decode(file)

    monkeypatch.setattr(currents, "_read_electrodes", count_decode)
    with CurrentsWriter(path, electrodes, DT) as writer:
        for event in (1, 2, 3):
            record.event = event
            writer.append_sparse(record)
    assert calls == [str(path)]
    result = read_sparse_charges(path, include_electrodes=False)
    assert result.n_electrodes == 10000
    assert [event.event for event in result.events] == [0, 1, 2, 3]


@pytest.mark.parametrize(
    ("electrodes", "dt", "message"),
    [
        (ELECTRODES[::-1], DT, "electrodes"),
        (ELECTRODES[:2], DT, "electrodes"),
        (ELECTRODES, 2 * DT, "'dt'"),
    ],
)
@pytest.mark.parametrize("layout", ["legacy", "sparse"])
def test_append_rejects_header_mismatch(tmp_path, layout, electrodes, dt, message):
    path = tmp_path / "header.h5"
    record = EventCurrents(0, 0.0, np.ones((3, 1)), np.zeros(3), 7.0)
    if layout == "legacy":
        write_legacy_currents(path, ELECTRODES, DT, [record])
    else:
        append_currents(path, ELECTRODES, DT, record)
    with pytest.raises(ValueError, match=message):
        with CurrentsWriter(path, electrodes, dt) as writer:
            writer.append_sparse(
                SparseEventCurrents(
                    1, DT, 1, np.array([0]), record.current[:1], record.charge[:1], 7.0
                )
            )
    assert [event.event for event in read_currents(path).events] == [0]


@pytest.mark.parametrize(
    "index",
    [
        np.array([0.0]),
        np.array([0.75]),
        np.array([True]),
        np.array([-1]),
        np.array([3]),
        np.array([0, 0]),
        np.array([1, 0]),
        np.array([2**64 - 1], dtype=np.uint64),
        np.array([], dtype=float),
    ],
)
def test_invalid_sparse_indices_are_rejected_before_filtering(tmp_path, index):
    path = tmp_path / "bad-index.h5"
    event = SparseEventCurrents(
        0, 0.0, 1, index, np.zeros((len(index), 1)), np.zeros(len(index)), 0.0
    )
    with pytest.raises(ValueError, match="'index'"):
        append_sparse_currents(path, ELECTRODES, DT, event)
    assert not path.exists()


@pytest.mark.parametrize(
    "bad_dt",
    [
        np.nan,
        np.inf,
        -np.inf,
        0.0,
        -DT,
        True,
        np.bool_(True),
        "5e-12",
        "abc",
        np.array([DT]),
        np.array([DT, DT]),
        complex(DT),
        np.timedelta64(1, "s"),
    ],
)
def test_invalid_write_dt_leaves_no_file(tmp_path, bad_dt):
    path = tmp_path / "bad-dt.h5"
    record = EventCurrents(0, 0.0, np.zeros((3, 1)), np.zeros(3), 0.0)
    with pytest.raises(ValueError, match="'dt'"):
        append_currents(path, ELECTRODES, bad_dt, record)
    assert not path.exists()


def test_append_refuses_bad_existing_index(tmp_path):
    path = tmp_path / "corrupt.h5"
    record = EventCurrents(0, 0.0, np.ones((3, 1)), np.zeros(3), 7.0)
    append_currents(path, ELECTRODES, DT, record)
    with h5py.File(path, "r+") as file:
        file["index"][1] = 0
    with pytest.raises(ValueError, match="'index' must be strictly ascending"):
        append_currents(path, ELECTRODES, DT, record)
    with h5py.File(path) as file:
        assert file["event"].shape == (1,)


def test_append_rolls_back_columns_after_write_error(tmp_path, monkeypatch):
    path = tmp_path / "retry.h5"
    record = EventCurrents(0, 0.0, np.ones((3, 1)), np.zeros(3), 7.0)
    append_currents(path, ELECTRODES, DT, record)
    record.event = 1
    record.carriers_born = 12.0
    write = h5py.Dataset.__setitem__

    def fail_on_current(dataset, key, value):
        if dataset.name == "/current":
            raise OSError("injected HDF5 write failure")
        write(dataset, key, value)

    with CurrentsWriter(path, ELECTRODES, DT) as writer:
        with monkeypatch.context() as patch:
            patch.setattr(h5py.Dataset, "__setitem__", fail_on_current)
            with pytest.raises(OSError, match="injected HDF5 write failure"):
                writer.append(record)
        assert [event.event for event in read_currents(path).events] == [0]
        writer.append(record)
    assert [event.event for event in read_currents(path).events] == [0, 1]
    assert [event.carriers_born for event in read_currents(path).events] == [None, 12.0]


def _assert_closed_error(path: Path, call) -> None:
    with pytest.raises(ValueError) as info:
        call()
    assert str(path) in str(info.value)
    assert "writer is closed" in str(info.value)


def test_writer_rejects_writes_after_context_exit(tmp_path):
    path = tmp_path / "closed.h5"
    dense = EventCurrents(0, 0.0, np.ones((3, 2)), np.zeros(3), 7.0)
    sparse = SparseEventCurrents(
        1, 0.0, 2, np.array([0]), np.ones((1, 2)), np.zeros(1), 7.0
    )
    with CurrentsWriter(path, ELECTRODES, DT) as writer:
        writer.append(dense)
    before = path.read_bytes()
    _assert_closed_error(path, lambda: writer.append(dense))
    _assert_closed_error(path, lambda: writer.append_sparse(sparse))
    assert path.read_bytes() == before
    assert writer._file is None


def test_writer_closed_before_first_write_rejects_without_creating_file(tmp_path):
    path = tmp_path / "early.h5"
    writer = CurrentsWriter(path, ELECTRODES, DT)
    writer.close()
    _assert_closed_error(
        path,
        lambda: writer.append(EventCurrents(0, 0.0, np.ones((3, 1)), np.zeros(3), 0.0)),
    )
    _assert_closed_error(
        path,
        lambda: writer.append_sparse(
            SparseEventCurrents(
                0, 0.0, 1, np.array([0]), np.ones((1, 1)), np.zeros(1), 0.0
            )
        ),
    )
    assert not path.exists()


def test_writer_rejects_reentry_after_close_and_repeated_close(tmp_path):
    path = tmp_path / "reenter.h5"
    writer = CurrentsWriter(path, ELECTRODES, DT)
    with writer:
        pass
    writer.close()
    writer.close()
    assert writer._file is None
    with pytest.raises(ValueError) as info:
        with writer:
            pass
    assert str(path) in str(info.value)
    assert "writer is closed" in str(info.value)


def test_writer_closes_handle_after_exception_in_context(tmp_path):
    path = tmp_path / "exception.h5"
    writer = CurrentsWriter(path, ELECTRODES, DT)
    opened: list[h5py.File] = []
    with pytest.raises(RuntimeError, match="boom"):
        with writer:
            writer.append(EventCurrents(0, 0.0, np.ones((3, 1)), np.zeros(3), 0.0))
            assert writer._file is not None
            opened.append(writer._file)
            raise RuntimeError("boom")
    assert opened[0].id.valid == 0
    assert writer._file is None


@pytest.mark.parametrize("electrodes", ["pad0", b"pad0", [123, 456], ["left", 1]])
def test_writer_rejects_bad_electrodes_before_opening(tmp_path, electrodes):
    path = tmp_path / "bad-electrodes.h5"
    with pytest.raises(ValueError, match="'electrodes'"):
        CurrentsWriter(path, electrodes, DT)
    assert not path.exists()


@pytest.mark.parametrize("electrodes", ["pad0", [123, 456]])
def test_append_currents_rejects_bad_electrodes_before_opening(tmp_path, electrodes):
    path = tmp_path / "bad-electrodes.h5"
    record = EventCurrents(0, 0.0, np.ones((3, 1)), np.zeros(3), 0.0)
    with pytest.raises(ValueError, match="'electrodes'"):
        append_currents(path, electrodes, DT, record)
    assert not path.exists()


def test_large_sparse_batch_uses_less_storage_and_array_memory(tmp_path):
    n_electrodes, bins, n_events = 2000, 200, 10
    electrodes = [f"p{i}" for i in range(n_electrodes)]
    index = np.array([0, 113, n_electrodes - 1])
    wave = np.arange(3 * bins, dtype=float).reshape(3, bins) * 1e-9
    charge = np.array([1e-15, 0.0, -1e-16])
    sparse_path = tmp_path / "sparse.h5"
    dense_path = tmp_path / "full.h5"
    tracemalloc.start()
    try:
        with CurrentsWriter(sparse_path, electrodes, DT) as writer:
            for event in range(n_events):
                writer.append_sparse(
                    SparseEventCurrents(event, 0.0, bins, index, wave, charge, 7.0)
                )
        _, sparse_peak = tracemalloc.get_traced_memory()
        tracemalloc.reset_peak()
        with h5py.File(dense_path, "w") as file:
            file.create_dataset(
                "electrodes", data=electrodes, dtype=h5py.string_dtype()
            )
            dense_wave = file.create_dataset("current", (n_events, n_electrodes, bins))
            dense_charge = file.create_dataset("charge", (n_events, n_electrodes))
            full_wave = np.zeros((n_electrodes, bins))
            full_wave[index] = wave
            full_charge = np.zeros(n_electrodes)
            full_charge[index] = charge
            for event in range(n_events):
                dense_wave[event] = full_wave
                dense_charge[event] = full_charge
        _, dense_peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert sparse_peak * 5 < dense_peak
    assert sparse_path.stat().st_size * 5 < dense_path.stat().st_size
    assert len(read_sparse_charges(sparse_path).events) == n_events
