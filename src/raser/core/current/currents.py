"""Induced currents of a batch of events, and their file.

The HDF5 file grows event by event. The writer stores waveforms only for
electrodes with nonzero current. In either layout, ``stored`` cuts ``index``
into events, and ``current`` holds ``count`` bins for each stored electrode.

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
import os
from collections.abc import Iterator
from dataclasses import dataclass

import h5py
import numpy as np

from raser.core.seeding import MAX_INT64, as_positive_seed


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


def append_currents(
    path, electrodes: list[str], dt: float, record: EventCurrents, *, seed: int | None = None
) -> None:
    """Add one event to the file, which is created with the first event.

    `seed` is the seed of the job, written once as the file attribute `seed`;
    every event adds its own `record.event_seed` to the dataset `event_seed`.
    A file holds them for every event or for none: mixing the two is an error.
    """
    current = np.asarray(record.current, dtype="float64")
    charge = np.asarray(record.charge, dtype="float64")
    if current.ndim != 2 or current.shape[0] != len(electrodes):
        raise ValueError(
            f"current has shape {current.shape}, expected ({len(electrodes)}, bins)"
        )
    if charge.shape != (len(electrodes),):
        raise ValueError(
            f"charge has shape {charge.shape}, expected ({len(electrodes)},)"
        )

    new = not os.path.exists(path)
    seed = None if seed is None else as_positive_seed(seed, max_value=MAX_INT64)
    event_seed = None if record.event_seed is None else as_positive_seed(record.event_seed, max_value=MAX_INT64)
    if (seed is None) != (event_seed is None):
        raise ValueError("seed and record.event_seed must be given together or both omitted")
    with h5py.File(str(path), "a") as file:
        for name in _OF_A_DRIFT:
            value = getattr(record, name)
            if new and value is not None:
                file.create_dataset(name, shape=(0,), maxshape=(None,), dtype="float64")
            if (name in file) != (value is not None):
                raise ValueError(
                    f"{path} {'holds' if name in file else 'does not hold'} {name}, "
                    f"the event {record.event} {'has none' if value is None else 'has it'}"
                )
        if new and seed is not None:
            file.attrs["seed"] = np.int64(seed)
        if ("seed" in file.attrs) != (seed is not None):
            raise ValueError(
                f"{path} {'holds' if 'seed' in file.attrs else 'does not hold'} seed, "
                f"the event {record.event} {'has none' if seed is None else 'has it'}"
            )
        if seed is not None and int(file.attrs["seed"]) != seed:
            raise ValueError(
                f"{path} holds currents with seed {int(file.attrs['seed'])}, not {seed}"
            )
        if new and event_seed is not None:
            file.create_dataset("event_seed", shape=(0,), maxshape=(None,), dtype="int64")
        if ("event_seed" in file) != (event_seed is not None):
            raise ValueError(
                f"{path} {'holds' if 'event_seed' in file else 'does not hold'} event_seed, "
                f"the event {record.event} {'has none' if event_seed is None else 'has it'}"
            )
        if new:
            file.attrs.create("electrodes", list(electrodes), dtype=h5py.string_dtype())
            file.attrs["dt"] = float(dt)
            for name, kind in (
                ("event", "int64"),
                ("t0", "float64"),
                ("count", "int64"),
                ("pairs", "float64"),
                ("stored", "int64"),
                ("index", "int64"),
            ):
                file.create_dataset(name, shape=(0,), maxshape=(None,), dtype=kind)
            file.create_dataset(
                "charge",
                shape=(0, len(electrodes)),
                maxshape=(None, len(electrodes)),
                dtype="float64",
                compression="gzip",
            )
            file.create_dataset(
                "current",
                shape=(0,),
                maxshape=(None,),
                dtype="float64",
                compression="gzip",
            )
        else:
            in_file = file.attrs["electrodes"].tolist()
            if in_file != list(electrodes) or float(file.attrs["dt"]) != float(dt):
                raise ValueError(
                    f"{path} holds currents of electrodes {in_file} with dt "
                    f"{float(file.attrs['dt'])} s, not of {list(electrodes)} with dt {dt} s"
                )
        stored = np.flatnonzero(current.any(axis=1))
        rows: dict[str, list[int] | list[float] | np.ndarray] = {
            "event": [int(record.event)],
            "t0": [float(record.t0)],
            "count": [current.shape[1]],
            "pairs": [float(record.pairs)],
            "charge": charge[None, :],
            "stored": [len(stored)],
            "index": stored,
            "current": current[stored].ravel(),
        }
        for name in _OF_A_DRIFT:
            if getattr(record, name) is not None:
                rows[name] = [float(getattr(record, name))]
        if event_seed is not None:
            rows["event_seed"] = [event_seed]
        for name, values in rows.items():
            dataset = file[name]
            first = dataset.shape[0]
            dataset.resize(first + len(values), axis=0)
            dataset[first:] = values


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


def _validate_waveform_layout(file: h5py.File, n_electrodes: int):
    numbers = _column(file, "event", integer=True)[()]
    n_events = len(numbers)
    starts = _column(file, "t0", n_events)[()]
    counts = _column(file, "count", n_events, integer=True)[()]
    pairs = _column(file, "pairs", n_events)[()]
    stored = _column(file, "stored", n_events, integer=True)[()]
    # A dense float64 waveform must fit within NumPy's addressable size.
    max_bins = np.iinfo(np.intp).max // (
        np.dtype("float64").itemsize * max(1, n_electrodes)
    )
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
    file: h5py.File, event: int, index: np.ndarray, n_electrodes: int
) -> None:
    if (
        np.any(index < 0)
        or np.any(index >= n_electrodes)
        or np.any(index[1:] <= index[:-1])
    ):
        raise ValueError(
            f"{file.filename}: event {event}: 'index' must be strictly ascending "
            f"in [0, {n_electrodes})"
        )


def _optional_float(value) -> float | None:
    value = float(value)
    return None if math.isnan(value) else value


def _read_seeds(file: h5py.File, n_events: int) -> tuple[int | None, list[int | None]]:
    """The job seed and the seed of every event; None where the job was not seeded."""
    if ("seed" in file.attrs) != ("event_seed" in file):
        raise ValueError(
            f"{file.filename}: the 'seed' attribute and the 'event_seed' dataset "
            "must be present together"
        )
    if "seed" not in file.attrs:
        return None, [None] * n_events
    seeds = _column(file, "event_seed", n_events, integer=True)[()]
    return int(file.attrs["seed"]), [int(one) for one in seeds]
def _read_dt(file: h5py.File) -> float:
    if "dt" not in file.attrs:
        raise ValueError(f"{file.filename}: missing 'dt' attribute")
    raw = np.asarray(file.attrs["dt"])
    if raw.ndim != 0 or raw.dtype.kind not in "iuf":
        raise ValueError(
            f"{file.filename}: 'dt' must be a positive finite scalar, got {raw!r}"
        )
    dt = float(raw)
    if not math.isfinite(dt) or dt <= 0.0:
        raise ValueError(
            f"{file.filename}: 'dt' must be a positive finite scalar, got {dt}"
        )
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
        _validate_event_index(file, event, index, n_electrodes)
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
        seed, event_seeds = _read_seeds(file, len(numbers))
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
            events.append(
                SparseEventCurrents(
                    event,
                    float(starts[row]),
                    count,
                    index,
                    current,
                    charge,
                    float(pairs[row]),
                    *(_optional_float(column[row]) for column in drift),
                    event_seed=event_seeds[row],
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
        seed, event_seeds = _read_seeds(file, len(numbers))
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
            _validate_event_index(file, event, event_index, n_electrodes)
            current = np.zeros((n_electrodes, bins))
            current[event_index] = values[first_value:last_value].reshape(rows, bins)
            if sparse_charge is None:
                charge = charge_ds[row]
            else:
                charge = np.zeros(n_electrodes)
                charge[event_index] = sparse_charge[first_electrode:last_electrode]
            events.append(
                EventCurrents(
                    event,
                    float(start),
                    current,
                    charge,
                    float(n_pairs),
                    *(_optional_float(column[row]) for column in drift_columns),
                    event_seed=event_seeds[row],
                )
            )
            first_electrode, first_value = last_electrode, last_value
    return Currents(electrodes, dt, events, seed)
