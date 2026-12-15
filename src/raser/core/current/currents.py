"""Induced currents of a batch of events, and their file.

The HDF5 file grows event by event. In new files the writer stores waveforms
only for electrodes with nonzero current or net charge. In either layout,
``stored`` cuts ``index`` into events, and ``current`` holds ``count`` bins for
each stored electrode.

Attributes of the file:
    electrodes  names of the electrodes (a dataset in the sparse layout)
    dt          width of a time bin [s]
    seed        the seed of the job the event seeds are derived from; only in
                files written from a seeded job
    n_electrodes  number of electrode names, optional when reading
Datasets, one row per event:
    event       Geant4 event number
    event_seed  seed of the event, event_seed(seed, event); only with seed
    t0          left edge of the first time bin of the event [s]
    count       number of time bins of the event
    pairs       electron-hole pairs the event gave to the current, before gain
    sensitive_pairs  of those, the pairs born where the device does not
                conduct, which the drift moves; only in files written from
                a drift in a solved field
    carriers_without_field  carriers, without sign and not yet trapped,
                of the clusters that stopped where the field has no value:
                the current they would have induced further on is missing;
                0 for a whole event; only in files written from a drift
    carriers_low_field  carriers remaining when their cluster stopped in
                low field, optional when reading
    carriers_born  primary and avalanche carriers born in non-conductive
                regions, optional when reading
    charge      signed net charge of each electrode [C] in the 2D layout
    stored      number of electrodes of the event that are stored
Dataset, one value per stored electrode:
    index       its place among the electrodes, from 0, ascending within an event
    charge      signed net charge [C] in the 1D layout, aligned with index
Dataset, one value per time bin of a stored electrode:
    current     mean current of the electrode in the bin [A]
"""

from __future__ import annotations

import math
from collections.abc import Iterator, Sequence
from dataclasses import dataclass

import h5py
import numpy as np

from raser.supports.seeding import MAX_INT64, as_positive_seed
from raser.supports.seeding import event_seed as seed_of_event


@dataclass
class EventCurrents:
    event: int
    t0: float
    current: np.ndarray  # (electrodes, bins) [A]
    charge: np.ndarray  # (electrodes,) [C]
    pairs: float  # electron-hole pairs before gain
    # of those, the pairs born where the device does not conduct; None where
    # the currents do not come from a drift in a solved field
    sensitive_pairs: float | None = None
    # carriers of the clusters that stopped where the field has no value,
    # as they were when they stopped; None as sensitive_pairs
    carriers_without_field: float | None = None
    carriers_low_field: float | None = None
    carriers_born: float | None = None
    # the seed the currents of this event were drawn from; None when the job
    # was not seeded
    event_seed: int | None = None


@dataclass
class SparseEventCurrents:
    event: int
    t0: float
    count: int
    index: np.ndarray  # (stored,) int64, strictly ascending
    current: np.ndarray  # (stored, count) [A]
    charge: np.ndarray  # (stored,) [C]
    pairs: float
    sensitive_pairs: float | None = None
    carriers_without_field: float | None = None
    carriers_low_field: float | None = None
    carriers_born: float | None = None
    event_seed: int | None = None


@dataclass
class SparseEventCharges:
    event: int
    index: np.ndarray  # (stored,) int64, strictly ascending
    charge: np.ndarray  # (stored,) [C]
    pairs: float
    sensitive_pairs: float | None = None
    carriers_without_field: float | None = None
    carriers_low_field: float | None = None
    carriers_born: float | None = None


# the numbers of an event that only a drift in a solved field gives
_OF_A_DRIFT = ("sensitive_pairs", "carriers_without_field")
_OPTIONAL_DRIFT = ("carriers_low_field", "carriers_born")


@dataclass
class Currents:
    electrodes: list[str]
    dt: float
    events: list[EventCurrents]
    # the seed of the job, which the event seeds are derived from; None when
    # the file was not written from a seeded job
    seed: int | None = None


@dataclass
class SparseCurrents:
    electrodes: list[str]
    n_electrodes: int
    dt: float
    events: list[SparseEventCurrents]
    seed: int | None = None


@dataclass
class SparseCharges:
    electrodes: list[str]
    n_electrodes: int
    dt: float
    events: list[SparseEventCharges]


class CurrentsWriter:
    """Append dense or sparse events with one open file and one header check."""

    def __init__(
        self, path, electrodes: Sequence[str], dt: float, *, seed: int | None = None
    ) -> None:
        self._path = str(path)
        self._dt = _validate_dt(self._path, dt)
        # the seed of the job: a seeded file keeps it as the attribute `seed`
        # and the seed of every event in the dataset `event_seed`
        self._seed = None if seed is None else as_positive_seed(seed, max_value=MAX_INT64)
        if isinstance(electrodes, (str, bytes)):
            raise ValueError(
                f"{self._path}: 'electrodes' must be a sequence of names, not a string"
            )
        names = tuple(electrodes)
        if any(not isinstance(name, str) for name in names):
            raise ValueError(f"{self._path}: 'electrodes' must contain only strings")
        self._electrodes = names
        self._file: h5py.File | None = None
        self._closed = False

    def __enter__(self) -> CurrentsWriter:
        self._check_open()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def close(self) -> None:
        if self._file is not None:
            self._file.close()
            self._file = None
        self._closed = True

    def _check_open(self) -> None:
        if self._closed:
            raise ValueError(f"{self._path}: writer is closed")

    def _open(self) -> h5py.File:
        self._check_open()
        n_electrodes = len(self._electrodes)
        file = h5py.File(self._path, "a")
        try:
            if len(file) == 0 and len(file.attrs) == 0:
                file.create_dataset(
                    "electrodes", data=self._electrodes, dtype=h5py.string_dtype()
                )
                file.attrs["n_electrodes"] = n_electrodes
                file.attrs["dt"] = self._dt
                if self._seed is not None:
                    file.attrs["seed"] = np.int64(self._seed)
                    file.create_dataset(
                        "event_seed", shape=(0,), maxshape=(None,), dtype="int64"
                    )
                for name, kind in (
                    ("event", "int64"),
                    ("t0", "float64"),
                    ("count", "int64"),
                    ("pairs", "float64"),
                    ("stored", "int64"),
                    ("index", "int64"),
                    ("current", "float64"),
                    ("charge", "float64"),
                ):
                    file.create_dataset(
                        name,
                        shape=(0,),
                        maxshape=(None,),
                        dtype=kind,
                        compression="gzip" if name in ("current", "charge") else None,
                    )
            else:
                if tuple(_read_electrodes(file)) != self._electrodes:
                    raise ValueError(
                        f"{self._path} holds currents of electrodes different from the supplied names or order"
                    )
                file_dt = _read_dt(file)
                if file_dt != self._dt:
                    raise ValueError(
                        f"{self._path}: 'dt' is {file_dt} s, expected {self._dt} s"
                    )
                numbers, _, _, _, stored, indices, _, _ = _validate_waveform_layout(
                    file, n_electrodes
                )
                for _ in _iter_event_indices(
                    file, n_electrodes, numbers, stored, indices
                ):
                    pass
                for name in (*_OF_A_DRIFT, *_OPTIONAL_DRIFT):
                    if name in file:
                        _column(file, name, len(numbers))
                file_seed, _ = _read_seeds(file, numbers)
                if (file_seed is None) != (self._seed is None):
                    raise ValueError(
                        f"{self._path} {'does not hold' if file_seed is None else 'holds'} "
                        f"seed, the writer {'has it' if file_seed is None else 'has none'}"
                    )
                if file_seed is not None and file_seed != self._seed:
                    raise ValueError(
                        f"{self._path} holds currents with seed {file_seed}, not {self._seed}"
                    )
        except BaseException:
            file.close()
            raise
        self._file = file
        return file

    def create(self) -> None:
        """Write the file with its electrodes and dt, and no event yet."""
        if self._file is None:
            self._open()

    def append(self, record: EventCurrents) -> None:
        """Append a record with one input row per electrode."""
        self._check_open()
        n_electrodes = len(self._electrodes)
        current = np.asarray(record.current, dtype="float64")
        charge = np.asarray(record.charge, dtype="float64")
        if current.ndim != 2 or current.shape[0] != n_electrodes:
            raise ValueError(
                f"current has shape {current.shape}, expected ({n_electrodes}, bins)"
            )
        if charge.shape != (n_electrodes,):
            raise ValueError(
                f"charge has shape {charge.shape}, expected ({n_electrodes},)"
            )
        index = np.flatnonzero(current.any(axis=1) | (charge != 0))
        self.append_sparse(
            SparseEventCurrents(
                record.event,
                record.t0,
                current.shape[1],
                index,
                current[index],
                charge[index],
                record.pairs,
                record.sensitive_pairs,
                record.carriers_without_field,
                record.carriers_low_field,
                record.carriers_born,
                record.event_seed,
            )
        )

    def append_sparse(self, record: SparseEventCurrents) -> None:
        """Append a record whose input rows follow strictly ascending indices."""
        self._check_open()
        n_electrodes = len(self._electrodes)
        event = int(record.event)
        raw_count = np.asarray(record.count)
        max_bins = _max_bins(n_electrodes)
        if (
            raw_count.ndim != 0
            or raw_count.dtype.kind not in "iu"
            or not 0 <= int(raw_count) <= max_bins
        ):
            raise ValueError(
                f"{self._path}: event {event}: 'count' must be an integer in [0, {max_bins}]"
            )
        count = int(raw_count)
        event_seed = (
            None
            if record.event_seed is None
            else as_positive_seed(record.event_seed, max_value=MAX_INT64)
        )
        if (self._seed is None) != (event_seed is None):
            raise ValueError(
                "seed and record.event_seed must be given together or both omitted"
            )
        if self._seed is not None and event_seed != seed_of_event(self._seed, event):
            raise ValueError(
                f"{self._path}: event {event} has event_seed {event_seed}, "
                f"not event_seed({self._seed}, {event})"
            )
        index = record.index
        _validate_event_index(self._path, event, index, n_electrodes)
        current = np.asarray(record.current, dtype="float64")
        charge = np.asarray(record.charge, dtype="float64")
        for name, values, shape in (
            ("current", current, (len(index), count)),
            ("charge", charge, (len(index),)),
        ):
            if values.shape != shape:
                raise ValueError(f"{name} has shape {values.shape}, expected {shape}")
            if not np.isfinite(values).all():
                raise ValueError(
                    f"{self._path}: event {event}: {name} contains non-finite values"
                )

        rows: dict[str, np.ndarray] = {
            "event": np.array([event], dtype="int64"),
            "t0": np.array([float(record.t0)]),
            "count": np.array([count], dtype="int64"),
            "pairs": np.array([float(record.pairs)]),
        }
        if event_seed is not None:
            rows["event_seed"] = np.array([event_seed], dtype="int64")
        drift: dict[str, float] = {}
        for name in (*_OF_A_DRIFT, *_OPTIONAL_DRIFT):
            value = getattr(record, name)
            if value is not None:
                drift[name] = float(value)
                if not math.isfinite(drift[name]):
                    raise ValueError(
                        f"{self._path}: event {event}: '{name}' must be finite"
                    )

        file = self._file if self._file is not None else self._open()
        n_events = file["event"].shape[0]
        for name in _OF_A_DRIFT:
            if n_events and (name in file) != (name in drift):
                state = "holds" if name in file else "does not hold"
                raise ValueError(
                    f"{self._path} {state} {name}, incompatible with event {event}"
                )

        active = current.any(axis=1)
        if file["charge"].ndim == 2:
            # Keep the legacy dense charge row and waveform-only index.
            dense_charge = np.zeros((1, n_electrodes))
            dense_charge[0, index] = charge
            rows["charge"] = dense_charge
        else:
            active |= charge != 0
            rows["charge"] = charge[active]
        rows["stored"] = np.array([np.count_nonzero(active)], dtype="int64")
        rows["index"] = index[active].astype(np.int64, copy=False)
        rows["current"] = current[active].ravel()
        for name in (*_OF_A_DRIFT, *_OPTIONAL_DRIFT):
            if name in file or name in drift:
                rows[name] = np.array([drift.get(name, np.nan)])

        _append_rows(file, rows, n_events)


def _append_rows(file: h5py.File, rows: dict[str, np.ndarray], n_events: int) -> None:
    # Check capacity and integer narrowing before changing any column.
    for name, values in rows.items():
        if name not in file or len(values) == 0:
            continue
        dataset = file[name]
        limit = dataset.maxshape[0]
        if dataset.chunks is None or (
            limit is not None and dataset.shape[0] + len(values) > limit
        ):
            raise ValueError(f"{file.filename}: '{name}' cannot be extended")
        if values.dtype.kind == "i":
            bounds = np.iinfo(dataset.dtype)
            if values.min() < bounds.min or values.max() > bounds.max:
                raise ValueError(
                    f"{file.filename}: '{name}' values do not fit {dataset.dtype}"
                )
        elif not np.can_cast(values.dtype, dataset.dtype, casting="safe"):
            raise ValueError(f"{file.filename}: '{name}' cannot store float64 values")

    resized: list[tuple[h5py.Dataset, int]] = []
    created: list[str] = []
    try:
        for name, values in rows.items():
            if len(values) == 0:
                continue
            if name not in file:
                file.create_dataset(
                    name,
                    shape=(n_events,),
                    maxshape=(None,),
                    dtype="float64",
                    fillvalue=np.nan,
                )
                created.append(name)
            dataset = file[name]
            first = dataset.shape[0]
            dataset.resize(first + len(values), axis=0)
            resized.append((dataset, first))
            dataset[first:] = values
    except BaseException:
        for dataset, first in reversed(resized):
            dataset.resize(first, axis=0)
        for name in created:
            del file[name]
        raise


def append_currents(
    path,
    electrodes: list[str],
    dt: float,
    record: EventCurrents,
    *,
    seed: int | None = None,
) -> None:
    """Append one dense event, creating a sparse file on the first append.

    `seed` is the seed of the job, written once as the file attribute `seed`;
    every event adds its own `record.event_seed` to the dataset `event_seed`.
    A file holds them for every event or for none: mixing the two is an error.
    """
    with CurrentsWriter(path, electrodes, dt, seed=seed) as writer:
        writer.append(record)


def append_sparse_currents(
    path,
    electrodes: Sequence[str],
    dt: float,
    record: SparseEventCurrents,
    *,
    seed: int | None = None,
) -> None:
    """Append one sparse event, creating a sparse file on the first append."""
    with CurrentsWriter(path, electrodes, dt, seed=seed) as writer:
        writer.append_sparse(record)


def _dataset(file: h5py.File, name: str) -> h5py.Dataset:
    dataset = file.get(name)
    if not isinstance(dataset, h5py.Dataset):
        raise ValueError(f"{file.filename}: {name!r} must be a dataset")
    return dataset


def _column(
    file: h5py.File, name: str, length: int | None = None, *, integer: bool = False
) -> h5py.Dataset:
    dataset = _dataset(file, name)
    if dataset.ndim != 1 or (length is not None and dataset.shape != (length,)):
        expected = "1D" if length is None else f"({length},)"
        raise ValueError(
            f"{file.filename}: {name!r} has shape {dataset.shape}, expected {expected}"
        )
    if integer and dataset.dtype.kind not in "iu":
        raise ValueError(
            f"{file.filename}: {name!r} must have integer dtype, got {dataset.dtype}"
        )
    return dataset


def _electrode_header(
    file: h5py.File,
) -> tuple[h5py.Dataset | None, np.ndarray | None, int]:
    legacy = None
    if "electrodes" in file.attrs:
        legacy = np.asarray(file.attrs["electrodes"])
        if legacy.ndim != 1:
            raise ValueError(f"{file.filename}: 'electrodes' attribute must be 1D")
    dataset = None
    if "electrodes" in file:
        dataset = _column(file, "electrodes", None if legacy is None else len(legacy))
        if h5py.check_string_dtype(dataset.dtype) is None:
            raise ValueError(
                f"{file.filename}: 'electrodes' dataset must contain strings"
            )
        n_electrodes = int(dataset.shape[0])
    elif legacy is not None:
        n_electrodes = len(legacy)
    else:
        raise ValueError(f"{file.filename}: missing 'electrodes' dataset or attribute")
    if "n_electrodes" in file.attrs:
        count = np.asarray(file.attrs["n_electrodes"])
        if count.ndim != 0 or count.dtype.kind not in "iu":
            raise ValueError(
                f"{file.filename}: 'n_electrodes' must be a scalar integer"
            )
        if int(count) != n_electrodes:
            raise ValueError(
                f"{file.filename}: 'n_electrodes' is {count}, expected {n_electrodes} electrode names"
            )
    return dataset, legacy, n_electrodes


def _read_electrodes(file: h5py.File) -> list[str]:
    dataset, legacy, _ = _electrode_header(file)
    try:
        if dataset is not None:
            names = dataset.asstr(encoding="utf-8")[()].tolist()
        else:
            assert legacy is not None
            if not all(isinstance(name, (str, bytes)) for name in legacy):
                raise ValueError(
                    f"{file.filename}: 'electrodes' attribute must contain strings"
                )
            names = [
                name.decode("utf-8") if isinstance(name, bytes) else name
                for name in legacy
            ]
    except UnicodeError as error:
        raise ValueError(
            f"{file.filename}: 'electrodes' must contain UTF-8 strings"
        ) from error
    return names


def _max_bins(n_electrodes: int) -> int:
    # A dense float64 waveform must fit within NumPy's addressable size.
    return np.iinfo(np.intp).max // (
        np.dtype("float64").itemsize * max(1, n_electrodes)
    )


def _validate_waveform_layout(file: h5py.File, n_electrodes: int):
    numbers = _column(file, "event", integer=True)[()]
    n_events = len(numbers)
    starts = _column(file, "t0", n_events)[()]
    counts = _column(file, "count", n_events, integer=True)[()]
    pairs = _column(file, "pairs", n_events)[()]
    stored = _column(file, "stored", n_events, integer=True)[()]
    max_bins = _max_bins(n_electrodes)
    if np.any(counts < 0) or np.any(counts > max_bins):
        raise ValueError(f"{file.filename}: 'count' must be in [0, {max_bins}]")
    if np.any(stored < 0) or np.any(stored > n_electrodes):
        raise ValueError(f"{file.filename}: 'stored' must be in [0, {n_electrodes}]")
    # Use Python integers so corrupt lengths cannot wrap at 64 bits.
    total_stored = sum(map(int, stored))
    total_values = sum(
        int(rows) * int(bins) for rows, bins in zip(stored, counts, strict=True)
    )
    index = _column(file, "index", total_stored, integer=True)
    current = _column(file, "current", total_values)
    charge = _dataset(file, "charge")
    if charge.shape not in ((total_stored,), (n_events, n_electrodes)):
        raise ValueError(
            f"{file.filename}: 'charge' has shape {charge.shape}, "
            f"expected ({total_stored},) or ({n_events}, {n_electrodes})"
        )
    return numbers, starts, counts, pairs, stored, index, current, charge


def _validate_event_index(
    path: str, event: int, index: np.ndarray, n_electrodes: int
) -> None:
    if (
        not isinstance(index, np.ndarray)
        or index.ndim != 1
        or index.dtype.kind not in "iu"
    ):
        raise ValueError(
            f"{path}: event {event}: 'index' must have 1D shape and integer dtype"
        )
    if (
        np.any(index < 0)
        or np.any(index >= n_electrodes)
        or np.any(index[1:] <= index[:-1])
    ):
        raise ValueError(
            f"{path}: event {event}: 'index' must be strictly ascending "
            f"in [0, {n_electrodes})"
        )


def _optional_float(value) -> float | None:
    value = float(value)
    return None if math.isnan(value) else value


def _read_seeds(
    file: h5py.File, numbers: np.ndarray
) -> tuple[int | None, list[int | None]]:
    """The job seed and the seed of every event; None where the job was not
    seeded. The seed of each row is event_seed(seed, event) of its event."""
    if ("seed" in file.attrs) != ("event_seed" in file):
        raise ValueError(
            f"{file.filename}: the 'seed' attribute and the 'event_seed' dataset "
            "must be present together"
        )
    if "seed" not in file.attrs:
        return None, [None] * len(numbers)
    try:
        seed = as_positive_seed(file.attrs["seed"], max_value=MAX_INT64)
    except ValueError as error:
        raise ValueError(f"{file.filename}: 'seed' attribute: {error}") from error
    seeds: list[int | None] = [
        int(one) for one in _column(file, "event_seed", len(numbers), integer=True)[()]
    ]
    for number, one in zip(numbers.tolist(), seeds, strict=True):
        if one != seed_of_event(seed, number):
            raise ValueError(
                f"{file.filename}: event {number} has event_seed {one}, "
                f"not event_seed({seed}, {number})"
            )
    return seed, seeds


def _read_dt(file: h5py.File) -> float:
    if "dt" not in file.attrs:
        raise ValueError(f"{file.filename}: missing 'dt' attribute")
    return _validate_dt(file.filename, file.attrs["dt"])


def _validate_dt(path: str, value) -> float:
    raw = np.asarray(value)
    if raw.ndim != 0 or raw.dtype.kind not in "iuf":
        raise ValueError(f"{path}: 'dt' must be a positive finite scalar, got {raw!r}")
    dt = float(raw)
    if not math.isfinite(dt) or dt <= 0.0:
        raise ValueError(f"{path}: 'dt' must be a positive finite scalar, got {dt}")
    return dt


def read_currents_dt(path) -> float:
    """Read only the time-bin width dt [s] of a currents file."""
    with h5py.File(str(path), "r") as file:
        return _read_dt(file)


def _read_drift_columns(file: h5py.File, n_events: int) -> list[np.ndarray]:
    missing_drift = np.full(n_events, np.nan)
    return [
        _column(file, name, n_events)[()] if name in file else missing_drift
        for name in (*_OF_A_DRIFT, *_OPTIONAL_DRIFT)
    ]


def _iter_event_indices(
    file: h5py.File,
    n_electrodes: int,
    numbers: np.ndarray,
    stored: np.ndarray,
    index_ds: h5py.Dataset,
) -> Iterator[tuple[int, int, slice, np.ndarray]]:
    first = 0
    for row, (number, n_stored) in enumerate(zip(numbers, stored, strict=True)):
        event = int(number)
        last = first + int(n_stored)
        selection = slice(first, last)
        index = index_ds[selection]
        _validate_event_index(file.filename, event, index, n_electrodes)
        yield row, event, selection, index.astype(np.int64, copy=False)
        first = last


def read_sparse_currents(path) -> SparseCurrents:
    """Read event waveforms and charges aligned to stored or charged electrodes."""
    with h5py.File(str(path), "r") as file:
        electrodes = _read_electrodes(file)
        n_electrodes = len(electrodes)
        dt = _read_dt(file)
        numbers, starts, counts, pairs, stored, index_ds, current_ds, charge_ds = (
            _validate_waveform_layout(file, n_electrodes)
        )
        drift = _read_drift_columns(file, len(numbers))
        seed, event_seeds = _read_seeds(file, numbers)
        events = []
        first_value = 0
        for row, event, selection, index in _iter_event_indices(
            file, n_electrodes, numbers, stored, index_ds
        ):
            count = int(counts[row])
            last_value = first_value + len(index) * count
            current = np.asarray(current_ds[first_value:last_value], dtype=np.float64)
            current = current.reshape(len(index), count)
            first_value = last_value
            if charge_ds.ndim == 1:
                charge = np.asarray(charge_ds[selection], dtype=np.float64)
            else:
                row_charge = np.asarray(charge_ds[row], dtype=np.float64)
                charged = np.flatnonzero(row_charge)
                all_indices = np.union1d(index, charged)
                if len(all_indices) > len(index):
                    expanded = np.zeros((len(all_indices), count), dtype=np.float64)
                    expanded[np.searchsorted(all_indices, index)] = current
                    index, current = all_indices, expanded
                charge = row_charge[index]
            sensitive, without_field, low_field, born = (
                _optional_float(column[row]) for column in drift
            )
            events.append(
                SparseEventCurrents(
                    event,
                    float(starts[row]),
                    count,
                    index,
                    current,
                    charge,
                    float(pairs[row]),
                    sensitive,
                    without_field,
                    low_field,
                    born,
                    event_seeds[row],
                )
            )
    return SparseCurrents(electrodes, n_electrodes, dt, events, seed)


def _iter_sparse_charges_from_file(
    file: h5py.File, n_electrodes: int
) -> Iterator[SparseEventCharges]:
    numbers, _, _, pairs, stored, index_ds, _, charge_ds = _validate_waveform_layout(
        file, n_electrodes
    )
    drift = _read_drift_columns(file, len(numbers))
    _read_seeds(file, numbers)
    for row, event, selection, index in _iter_event_indices(
        file, n_electrodes, numbers, stored, index_ds
    ):
        if charge_ds.ndim == 1:
            charge = np.asarray(charge_ds[selection], dtype=np.float64)
        else:
            row_charge = np.asarray(charge_ds[row], dtype=np.float64)
            index = np.flatnonzero(row_charge).astype(np.int64, copy=False)
            charge = row_charge[index]
        yield SparseEventCharges(
            event,
            index,
            charge,
            float(pairs[row]),
            *(_optional_float(column[row]) for column in drift),
        )


def iter_sparse_charges(path) -> Iterator[SparseEventCharges]:
    """Yield each event's net charges without decoding electrode names."""
    with h5py.File(str(path), "r") as file:
        _, _, n_electrodes = _electrode_header(file)
        _read_dt(file)
        yield from _iter_sparse_charges_from_file(file, n_electrodes)


def read_sparse_charges(path, *, include_electrodes: bool = True) -> SparseCharges:
    """Read each event's net charges, with optional electrode names."""
    with h5py.File(str(path), "r") as file:
        if include_electrodes:
            electrodes = _read_electrodes(file)
            n_electrodes = len(electrodes)
        else:
            _, _, n_electrodes = _electrode_header(file)
            electrodes = []
        dt = _read_dt(file)
        events = list(_iter_sparse_charges_from_file(file, n_electrodes))
    return SparseCharges(electrodes, n_electrodes, dt, events)


def read_currents(path) -> Currents:
    """Read either layout and restore full-electrode waveforms and charges."""
    with h5py.File(str(path), "r") as file:
        electrodes = _read_electrodes(file)
        n_electrodes = len(electrodes)
        dt = _read_dt(file)
        numbers, starts, counts, pairs, stored, index_ds, current_ds, charge_ds = (
            _validate_waveform_layout(file, n_electrodes)
        )
        drift_columns = _read_drift_columns(file, len(numbers))
        seed, event_seeds = _read_seeds(file, numbers)
        index = index_ds[()]
        values = current_ds[()]
        sparse_charge = charge_ds[()] if charge_ds.ndim == 1 else None
        events = []
        first_electrode = 0
        first_value = 0
        for row, (number, start, count, n_pairs, n_stored) in enumerate(
            zip(numbers, starts, counts, pairs, stored, strict=True)
        ):
            event = int(number)
            bins = int(count)
            rows = int(n_stored)
            last_electrode = first_electrode + rows
            last_value = first_value + rows * bins
            event_index = index[first_electrode:last_electrode]
            _validate_event_index(file.filename, event, event_index, n_electrodes)
            current = np.zeros((n_electrodes, bins))
            current[event_index] = values[first_value:last_value].reshape(rows, bins)
            if sparse_charge is None:
                charge = charge_ds[row]
            else:
                charge = np.zeros(n_electrodes)
                charge[event_index] = sparse_charge[first_electrode:last_electrode]
            sensitive, without_field, low_field, born = (
                _optional_float(column[row]) for column in drift_columns
            )
            events.append(
                EventCurrents(
                    event,
                    float(start),
                    current,
                    charge,
                    float(n_pairs),
                    sensitive,
                    without_field,
                    low_field,
                    born,
                    event_seeds[row],
                )
            )
            first_electrode, first_value = last_electrode, last_value
    return Currents(electrodes, dt, events, seed)
