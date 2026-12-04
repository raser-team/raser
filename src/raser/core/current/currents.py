"""Induced currents of a batch of events, and their file.

The file is HDF5 and grows event by event. Of an event only the electrodes
whose current is not zero throughout are stored: ``stored`` cuts ``index``
into events, and every stored electrode has the ``count`` bins of its event
in ``current``, one stored electrode after another.

Attributes of the file:
    electrodes  names of the electrodes, in the order of the columns
    dt          width of a time bin [s]
    seed        the seed of the job the event seeds are derived from; only in
                files written from a seeded job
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
    charge      signed net charge of each electrode [C]
    stored      number of electrodes of the event that are stored
Dataset, one value per stored electrode:
    index       its place among the electrodes, from 0
Dataset, one value per time bin of a stored electrode:
    current     mean current of the electrode in the bin [A]
"""

from __future__ import annotations

import os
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
    # the seed the currents of this event were drawn from; None when the job
    # was not seeded
    event_seed: int | None = None


# the numbers of an event that only a drift in a solved field gives
_OF_A_DRIFT = ("sensitive_pairs", "carriers_without_field")


@dataclass
class Currents:
    electrodes: list[str]
    dt: float
    events: list[EventCurrents]
    # the seed of the job, which the event seeds are derived from; None when
    # the file was not written from a seeded job
    seed: int | None = None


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
        raise ValueError(f"charge has shape {charge.shape}, expected ({len(electrodes)},)")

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
                "current", shape=(0,), maxshape=(None,), dtype="float64", compression="gzip"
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


def read_currents(path) -> Currents:
    with h5py.File(str(path), "r") as file:
        electrodes = file.attrs["electrodes"].tolist()
        dt = float(file.attrs["dt"])
        numbers = file["event"][()]
        starts = file["t0"][()]
        counts = file["count"][()]
        pairs = file["pairs"][()]
        charges = file["charge"][()]
        stored = file["stored"][()]
        index = file["index"][()]
        values = file["current"][()]
        sensitive, without_field = (
            file[name][()] if name in file else [None] * len(numbers) for name in _OF_A_DRIFT
        )
        seed = int(file.attrs["seed"]) if "seed" in file.attrs else None
        event_seeds = (
            file["event_seed"][()] if "event_seed" in file else [None] * len(numbers)
        )
    events = []
    first_electrode = 0
    first_value = 0
    for number, start, count, charge, n_pairs, n_stored, n_sensitive, n_without_field, one_seed in zip(
        numbers, starts, counts, charges, pairs, stored, sensitive, without_field, event_seeds,
        strict=True,
    ):
        last_electrode = first_electrode + int(n_stored)
        last_value = first_value + int(n_stored) * int(count)
        current = np.zeros((len(electrodes), int(count)))
        current[index[first_electrode:last_electrode]] = values[first_value:last_value].reshape(
            int(n_stored), int(count)
        )
        events.append(
            EventCurrents(
                int(number), float(start), current, charge, float(n_pairs),
                None if n_sensitive is None else float(n_sensitive),
                None if n_without_field is None else float(n_without_field),
                None if one_seed is None else int(one_seed),
            )
        )
        first_electrode, first_value = last_electrode, last_value
    return Currents(electrodes, dt, events, seed)
