import h5py
import numpy as np
import pytest

from raser.core.current.currents import (
    EventCurrents,
    SparseCharges,
    SparseCurrents,
    iter_sparse_charges,
    read_currents,
    read_currents_dt,
    read_sparse_charges,
    read_sparse_currents,
)

from raser.supports.seeding import event_seed as _event_seed

from test_currents_layout import write_legacy_currents

DT = 5e-12
DRIFT_FIELDS = (
    "sensitive_pairs",
    "carriers_without_field",
    "carriers_low_field",
    "carriers_born",
)


def _write_currents(path, layout, n_electrodes=4, bins=3):
    electrodes = [f"电极-{i}" for i in range(n_electrodes)]
    current = np.zeros((n_electrodes, bins))
    current[0, :2] = [2e-6, -4e-6]
    current[-1, :2] = [-2e-6, 2e-6]
    charge = np.zeros(n_electrodes)
    charge[:2] = [3e-17, -7e-18]
    records = [
        EventCurrents(17, -1e-9, current, charge, 25.0, 22.0, 2.0),
        EventCurrents(
            23, 0.0, np.zeros((n_electrodes, 1)), np.zeros(n_electrodes), 0, 0, 0
        ),
        EventCurrents(42, 2e-9, -current[:, :2], -charge, 15.0, 13.0, 0.0),
    ]
    write_legacy_currents(path, electrodes, DT, records)
    with h5py.File(path, "r+") as file:
        file["carriers_born"] = [45.0, 0.0, np.nan]
        if layout == "sparse":
            del file.attrs["electrodes"]
            file.attrs["n_electrodes"] = np.uint32(n_electrodes)
            file.create_dataset(
                "electrodes", data=electrodes, dtype=h5py.string_dtype()
            )
            active = [0, 1, n_electrodes - 1]
            for name in ("charge", "index", "stored", "current"):
                del file[name]
            file["stored"] = [3, 0, 3]
            file["index"] = np.asarray(active * 2, dtype=np.uint32)
            file["current"] = np.concatenate(
                [records[i].current[active].ravel() for i in (0, 2)]
            )
            file["charge"] = np.concatenate([records[i].charge[active] for i in (0, 2)])
    return records


@pytest.fixture(params=["legacy", "sparse"])
def current_file(tmp_path, request):
    path = tmp_path / "current.h5"
    records = _write_currents(path, request.param)
    return path, request.param, records


def test_sparse_currents_and_charges_match_dense_values(current_file):
    path, layout, records = current_file
    dense = read_currents(path)
    sparse = read_sparse_currents(path)
    charges = read_sparse_charges(path)
    streamed = list(iter_sparse_charges(path))
    assert isinstance(sparse, SparseCurrents)
    assert isinstance(charges, SparseCharges)
    assert sparse.electrodes == charges.electrodes == dense.electrodes
    assert sparse.n_electrodes == charges.n_electrodes == 4
    assert read_currents_dt(path) == sparse.dt == charges.dt == dense.dt == DT

    for expected, full, wave, charge, stream in zip(
        records, dense.events, sparse.events, charges.events, streamed, strict=True
    ):
        assert (
            expected.event == full.event == wave.event == charge.event == stream.event
        )
        assert expected.t0 == full.t0 == wave.t0
        assert (
            expected.pairs == full.pairs == wave.pairs == charge.pairs == stream.pairs
        )
        assert wave.count == full.current.shape[1]
        assert wave.index.dtype == charge.index.dtype == stream.index.dtype == np.int64
        active = [0, 1, 3] if expected.pairs else []
        charge_indices = [0, 1] if layout == "legacy" and expected.pairs else active
        assert wave.index.tolist() == active
        assert charge.index.tolist() == stream.index.tolist() == charge_indices
        np.testing.assert_array_equal(wave.current, full.current[wave.index])
        np.testing.assert_array_equal(wave.charge, full.charge[wave.index])
        np.testing.assert_array_equal(charge.charge, full.charge[charge.index])
        np.testing.assert_array_equal(stream.charge, charge.charge)
        np.testing.assert_array_equal(full.current, expected.current)
        np.testing.assert_array_equal(full.charge, expected.charge)
        for name in DRIFT_FIELDS:
            value = getattr(full, name)
            assert (
                getattr(wave, name)
                == getattr(charge, name)
                == getattr(stream, name)
                == value
            )

    assert sparse.events[1].current.shape == (0, 1)
    assert sparse.events[1].charge.shape == charges.events[1].charge.shape == (0,)
    assert [event.carriers_born for event in sparse.events] == [45.0, 0.0, None]


@pytest.mark.parametrize("layout", ["legacy", "sparse"])
def test_large_electrode_table_reads_only_active_waveforms(
    tmp_path, monkeypatch, layout
):
    path = tmp_path / "current.h5"
    n_electrodes = 1201
    _write_currents(path, layout, n_electrodes, bins=64)
    original_zeros = np.zeros
    original_getitem = h5py.Dataset.__getitem__
    payload_reads = []

    def forbid_dense_waveform(shape, *args, **kwargs):
        assert shape not in ((n_electrodes, 64), (n_electrodes, 1), (n_electrodes, 2))
        return original_zeros(shape, *args, **kwargs)

    def inspect_read(dataset, key):
        if dataset.name in ("/electrodes", "/current"):
            payload_reads.append(dataset.name)
        if dataset.name == "/charge" and dataset.ndim == 2:
            assert isinstance(key, int)
        return original_getitem(dataset, key)

    monkeypatch.setattr(np, "zeros", forbid_dense_waveform)
    monkeypatch.setattr(h5py.Dataset, "__getitem__", inspect_read)
    waves = read_sparse_currents(path)
    assert waves.events[0].current.shape == (3, 64)
    assert waves.events[0].index.tolist() == [0, 1, n_electrodes - 1]
    payload_reads.clear()

    charges = read_sparse_charges(path, include_electrodes=False)
    streamed = list(iter_sparse_charges(path))
    assert payload_reads == []
    assert charges.n_electrodes == n_electrodes
    assert charges.electrodes == []
    active = [0, 1] if layout == "legacy" else [0, 1, n_electrodes - 1]
    assert charges.events[0].index.tolist() == streamed[0].index.tolist() == active


@pytest.mark.parametrize(
    ("bad", "message"),
    [
        (0.75, "integer dtype"),
        (True, "integer dtype"),
        (-1, "strictly ascending"),
        (4, "strictly ascending"),
        ("duplicate", "strictly ascending"),
        ("uint64-overflow", "strictly ascending"),
    ],
)
def test_sparse_readers_reject_invalid_indices(current_file, bad, message):
    path, _, _ = current_file
    with h5py.File(path, "r+") as file:
        valid = file["index"][()].tolist()
        del file["index"]
        invalid: np.ndarray
        if bad == "duplicate":
            invalid = np.asarray([valid[1], *valid[1:]])
        elif bad == "uint64-overflow":
            invalid = np.asarray([2**64 - 1, *valid[1:]], dtype=np.uint64)
        elif isinstance(bad, bool):
            invalid = np.full(len(valid), bad)
        else:
            invalid = np.asarray([bad, *valid[1:]])
        file["index"] = invalid
    for read in (
        read_sparse_currents,
        read_sparse_charges,
        lambda p: list(iter_sparse_charges(p)),
    ):
        with pytest.raises(ValueError, match=rf"'index'.*{message}") as caught:
            read(path)
        assert str(path) in str(caught.value)


def test_sparse_readers_check_the_waveform_layout(current_file):
    path, _, _ = current_file
    with h5py.File(path, "r+") as file:
        del file["current"]
        file["current"] = [0.0]
    for read in (
        read_sparse_currents,
        read_sparse_charges,
        lambda p: list(iter_sparse_charges(p)),
    ):
        with pytest.raises(ValueError, match="'current' has shape"):
            read(path)


@pytest.mark.parametrize(
    ("seed", "event_seed", "message"),
    [
        (None, None, None),
        (7, np.array([_event_seed(7, ev) for ev in (17, 23, 42)], dtype=np.int64), None),
        (7, None, "must be present together"),
        (None, np.array([1, 2, 3], dtype=np.int64), "must be present together"),
        (7, np.array([1, 2], dtype=np.int64), r"'event_seed' has shape \(2,\), expected \(3,\)"),
        (7, np.array([1.0, 2.0, 3.0]), "'event_seed' must have integer dtype"),
    ],
    ids=["unseeded", "seeded", "seed-only", "event-seed-only", "short", "float"],
)
def test_sparse_charges_check_the_seed_layout_as_the_dense_reader(current_file, seed, event_seed, message):
    path, _, _ = current_file
    with h5py.File(path, "r+") as file:
        if seed is not None:
            file.attrs["seed"] = seed
        if event_seed is not None:
            file["event_seed"] = event_seed
    if message is None:
        for include_electrodes in (True, False):
            charges = read_sparse_charges(path, include_electrodes=include_electrodes)
            assert [event.event for event in charges.events] == [17, 23, 42]
        assert read_currents(path).seed == seed
        return
    for read in (read_currents, read_sparse_charges, lambda path: read_sparse_charges(path, include_electrodes=False)):
        with pytest.raises(ValueError, match=message):
            read(path)


def test_read_currents_dt_only_opens_an_attribute_only_file(tmp_path):
    path = tmp_path / "current.h5"
    with h5py.File(path, "w") as file:
        file.attrs["dt"] = DT
    original = path.read_bytes()
    assert read_currents_dt(path).hex() == DT.hex()
    assert path.read_bytes() == original

    with h5py.File(path, "r+") as file:
        del file.attrs["dt"]
    with pytest.raises(ValueError, match="missing 'dt' attribute"):
        read_currents_dt(path)


BAD_DT_VALUES = [
    pytest.param(np.nan, id="nan"),
    pytest.param(np.inf, id="plus-inf"),
    pytest.param(-np.inf, id="minus-inf"),
    pytest.param(0.0, id="zero"),
    pytest.param(-5e-12, id="negative"),
    pytest.param(True, id="bool"),
    pytest.param(np.bool_(True), id="np-bool"),
    pytest.param("5e-12", id="numeric-string"),
    pytest.param("abc", id="string"),
    pytest.param(np.array([5e-12]), id="single-element-array"),
    pytest.param(np.array([5e-12, 1e-12]), id="multi-element-array"),
]


@pytest.mark.parametrize("bad", BAD_DT_VALUES)
def test_sparse_readers_reject_invalid_dt(current_file, bad):
    path, _, _ = current_file
    with h5py.File(path, "r+") as file:
        file.attrs["dt"] = bad
    for read in (
        read_currents_dt,
        read_sparse_currents,
        read_sparse_charges,
        lambda p: list(iter_sparse_charges(p)),
    ):
        with pytest.raises(ValueError, match="'dt'") as caught:
            read(path)
        assert str(path) in str(caught.value)


def test_sparse_readers_reject_missing_dt(current_file):
    path, _, _ = current_file
    with h5py.File(path, "r+") as file:
        del file.attrs["dt"]
    for read in (
        read_currents_dt,
        read_sparse_currents,
        read_sparse_charges,
        lambda p: list(iter_sparse_charges(p)),
    ):
        with pytest.raises(ValueError, match="missing 'dt' attribute") as caught:
            read(path)
        assert str(path) in str(caught.value)
