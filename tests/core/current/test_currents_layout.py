import h5py
import numpy as np
import pytest

from raser.core.current.currents import EventCurrents, append_currents, read_currents

ELECTRODES = ["left", "右", "quiet"]
DT = 5e-12


def write_legacy_currents(path, electrodes, dt, records: list[EventCurrents]) -> None:
    """Construct a resizable legacy file independently of the current writer."""
    indices = [np.flatnonzero(record.current.any(axis=1)) for record in records]
    columns: dict[str, list[int] | list[float] | np.ndarray] = {
        "event": [record.event for record in records],
        "t0": [record.t0 for record in records],
        "count": [record.current.shape[1] for record in records],
        "pairs": [record.pairs for record in records],
        "stored": [len(index) for index in indices],
        "index": np.concatenate(indices),
        "current": np.concatenate(
            [
                record.current[index].ravel()
                for record, index in zip(records, indices, strict=True)
            ]
        ),
    }
    for name in (
        "sensitive_pairs",
        "carriers_without_field",
        "carriers_low_field",
        "carriers_born",
    ):
        values = [getattr(record, name) for record in records]
        if any(value is not None for value in values):
            columns[name] = np.asarray(values, dtype=np.float64)
    with h5py.File(path, "w") as file:
        file.attrs.create("electrodes", electrodes, dtype=h5py.string_dtype())
        file.attrs["dt"] = dt
        for name, column in columns.items():
            file.create_dataset(name, data=column, maxshape=(None,))
        file.create_dataset(
            "charge",
            data=np.stack([record.charge for record in records]),
            maxshape=(None, len(electrodes)),
            compression="gzip",
        )


@pytest.fixture
def sparse_path(tmp_path):
    path = tmp_path / "sparse.h5"
    with h5py.File(path, "w") as file:
        file.attrs["dt"] = DT
        file.attrs["n_electrodes"] = np.uint32(3)
        file.create_dataset("electrodes", data=ELECTRODES, dtype=h5py.string_dtype())
        file["event"] = [17, 23, 24]
        file["t0"] = [0.0, 1e-9, 2e-9]
        file["count"] = np.array([2, 1, 0], dtype="int16")
        file["pairs"] = [25.0, 10.0, 0.0]
        file["stored"] = np.array([1, 2, 0], dtype="uint8")
        file["index"] = np.array([1, 0, 2], dtype="uint32")
        file["current"] = [2e-6, 4e-6, -1e-6, 0.0]
        file["charge"] = [3e-17, -5e-18, 7e-18]
        file["sensitive_pairs"] = [21.0, 9.0, 0.0]
        file["carriers_without_field"] = [0.0, 1.0, 0.0]
        file["carriers_low_field"] = [np.nan, 2.0, 0.0]
        file["carriers_born"] = [np.nan, 18.0, 0.0]
    return path


def test_legacy_and_sparse_layouts_restore_the_same_electrodes(tmp_path, sparse_path):
    legacy = tmp_path / "legacy.h5"
    records = [
        EventCurrents(
            17,
            0.0,
            np.array([[0.0, 0.0], [2e-6, 4e-6], [0.0, 0.0]]),
            np.array([0.0, 3e-17, 0.0]),
            25.0,
            21.0,
            0.0,
        ),
        EventCurrents(
            23,
            1e-9,
            np.array([[-1e-6], [0.0], [0.0]]),
            np.array([-5e-18, 0.0, 7e-18]),
            10.0,
            9.0,
            1.0,
            2.0,
            18.0,
        ),
        EventCurrents(24, 2e-9, np.zeros((3, 0)), np.zeros(3), 0.0, 0.0, 0.0),
    ]
    write_legacy_currents(legacy, ELECTRODES, DT, records[:1])
    for record in records[1:]:
        append_currents(legacy, ELECTRODES, DT, record)
    with h5py.File(legacy, "r") as file:
        assert file.attrs["electrodes"].tolist() == ELECTRODES
        assert "electrodes" not in file
        assert file["charge"].shape == (3, 3)
        assert file["index"][()].tolist() == [1, 0]
        assert "carriers_low_field" in file and "carriers_born" in file

    for path in (legacy, sparse_path):
        read = read_currents(path)
        assert read.electrodes == ELECTRODES
        assert read.dt == DT
        for actual, expected in zip(read.events, records, strict=True):
            np.testing.assert_array_equal(actual.current, expected.current)
            np.testing.assert_array_equal(actual.charge, expected.charge)
            assert actual.event == expected.event
            assert actual.t0 == expected.t0
            assert actual.pairs == expected.pairs
            assert actual.sensitive_pairs == expected.sensitive_pairs
            assert actual.carriers_without_field == expected.carriers_without_field

    assert [
        (r.carriers_low_field, r.carriers_born) for r in read_currents(legacy).events
    ] == [
        (None, None),
        (2.0, 18.0),
        (None, None),
    ]
    assert [
        (r.carriers_low_field, r.carriers_born)
        for r in read_currents(sparse_path).events
    ] == [
        (None, None),
        (2.0, 18.0),
        (0.0, 0.0),
    ]


@pytest.mark.parametrize(
    ("indices", "error"),
    [
        ([0.75, 0.0, 2.0], "integer dtype"),
        ([1.0, 0.0, 2.0], "integer dtype"),
        ([True, False, True], "integer dtype"),
        ([-1, 0, 2], r"event 17.*strictly ascending"),
        ([3, 0, 2], r"event 17.*strictly ascending"),
        (np.array([2**64 - 1, 0, 2], dtype="uint64"), r"event 17.*strictly ascending"),
        ([1, 0, 0], r"event 23.*strictly ascending"),
        ([1, 2, 0], r"event 23.*strictly ascending"),
    ],
)
def test_read_rejects_invalid_index(sparse_path, indices, error):
    with h5py.File(sparse_path, "r+") as file:
        del file["index"]
        file["index"] = indices
    with pytest.raises(ValueError, match=error) as caught:
        read_currents(sparse_path)
    assert str(sparse_path) in str(caught.value)
    assert "'index'" in str(caught.value)


@pytest.mark.parametrize(
    ("field", "values", "error"),
    [
        ("count", [2.75, 1.0, 0.0], "must have integer dtype"),
        ("count", [True, True, False], "must have integer dtype"),
        ("count", [-2, 1, 0], r"must be in \[0,"),
        ("count", np.array([2, 1, 2**64 - 1], dtype="uint64"), r"must be in \[0,"),
        ("stored", [1.0, 2.0, 0.0], "must have integer dtype"),
        ("stored", [True, True, False], "must have integer dtype"),
        ("stored", [1, -2, 0], r"must be in \[0,"),
        ("stored", [1, 4, 0], r"must be in \[0,"),
        ("index", [1, 0], r"has shape .* expected"),
        ("charge", [3e-17], r"has shape .* expected"),
        ("charge", np.zeros((3, 2)), r"has shape .* expected"),
        ("current", [2e-6, 4e-6, -1e-6], r"has shape .* expected"),
        ("current", [[2e-6, 4e-6, -1e-6, 0.0]], r"has shape .* expected"),
        ("pairs", [25.0, 10.0], r"has shape .* expected"),
        ("carriers_low_field", [np.nan, 2.0], r"has shape .* expected"),
    ],
)
def test_read_rejects_invalid_layout_column(sparse_path, field, values, error):
    with h5py.File(sparse_path, "r+") as file:
        del file[field]
        file[field] = values
    with pytest.raises(ValueError, match=rf"'{field}' {error}") as caught:
        read_currents(sparse_path)
    assert str(sparse_path) in str(caught.value)


@pytest.mark.parametrize("count", [3.0, True, -1, 4, [3]])
def test_read_rejects_invalid_electrode_count(sparse_path, count):
    with h5py.File(sparse_path, "r+") as file:
        file.attrs["n_electrodes"] = count
    with pytest.raises(ValueError, match="'n_electrodes'") as caught:
        read_currents(sparse_path)
    assert str(sparse_path) in str(caught.value)
