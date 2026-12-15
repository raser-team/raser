"""Energy deposits of a batch of events, and their file.

The file is HDF5. The deposits of all recorded events lie one after
another; ``count`` cuts them into events.

Datasets, one value per recorded event:
    event     Geant4 event number
    event_seed  seed of the event (event_seed(seed, event), or a plain replay
              seed), where seeded
    count     number of deposits of the event
Optional primary truth: primary_count per recorded event cuts the flat
world direction columns primary_dx, primary_dy, primary_dz and optional
primary_track_id independently of the step counts.
Datasets, one value per deposit:
    detector  name of the detector the deposit lies in
    x, y, z   position in the coordinates of that detector [um]: the middle
              of the step that made the deposit
    x_start, y_start, z_start
              where that step starts [um]; it ends at 2 * (x, y, z) - start.
              A writer that does not know them leaves them out.
    t_fwhm    FWHM [s] of the Gaussian spread of the times, around t, at which
              the pairs of the deposit are made; without it they are made at t
    track_id  Geant4 track ID of the step (optional; populated for Geant4)
    parent_id Geant4 parent track ID of the step (optional; 0 for primaries)
    pdg       PDG particle code of the step (optional; populated for Geant4)
    t         time since the primary was generated [s]
    e         deposited energy [MeV]; of a laser, the pairs times the pair
              energy of the material, not the energy of the absorbed light
    pairs     electron-hole pairs the deposit created

Attributes of the file: seed, the seed of the job the event seeds are
derived from, where the job is seeded; generated_events, the events the
source generated;
recorded_events, those of them the file holds; generated_fraction, the part
of what the source emits that was generated, such as the directions within
the cone of a radioactive source (1 for a beam or a toy MIP, which emit
nothing else), or emission_probability for collimated replay; dropped_primaries, the primary particles the observers
dropped; vetoed_events, the events the observers vetoed; require, the logic
expression over the slots that an event
satisfies to be recorded; coincidence_window_ns, its window in time [ns],
where there is one; and edep_min.<slot>, edep_max.<slot> [MeV], the window
of the energy deposited in the slot, where it has that bound. The share of
the generated events that was recorded is not generated_fraction but
recorded_events / generated_events; the events recorded per emission of the source are recorded_events / generated_events
* the corresponding fraction or emission probability.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
import os
import shutil
import tempfile
from typing import Any, Literal

import h5py
import numpy as np

from raser.supports.seeding import MAX_INT64, as_positive_seed

from .recording import slot_hits

_NUMBERS = ("x", "y", "z", "t", "e")
_STARTS = ("x_start", "y_start", "z_start")
_TRACK_FIELDS = ("track_id", "parent_id", "pdg")
_DIRECTIONS = ("primary_dx", "primary_dy", "primary_dz")
_PRIMARY_FIELDS = ("primary_count", *_DIRECTIONS, "primary_track_id")
PrimarySchema = Literal["directions", "tracked"]
# the columns every deposit has a finite value in
_FINITE = (*_NUMBERS, "pairs")


# NumPy counts its time spans as integers: they are no number of a column
_NOT_NUMBERS = (bool, np.bool_, np.timedelta64, np.datetime64)


def _is_non_bool_int(value: Any) -> bool:
    return not isinstance(value, _NOT_NUMBERS) and isinstance(value, (int, np.integer))


def real_value(value: Any) -> float:
    """`value` as a float64 when it is one real integer or floating number.
    Booleans, complex numbers, NumPy times, strings, None, sequences, and
    numbers beyond the range of a float64 raise ValueError."""
    if isinstance(value, _NOT_NUMBERS) or not isinstance(
        value, (int, float, np.integer, np.floating)
    ):
        raise ValueError(f"{value!r} is not a real integer or floating number")
    try:
        number = float(value)
    except OverflowError as error:
        raise ValueError(f"{value!r} is beyond the range of a float64") from error
    if math.isinf(number) and not np.isinf(value):
        raise ValueError(f"{value!r} is beyond the range of a float64")
    return number


def _is_real_number(value: Any) -> bool:
    try:
        real_value(value)
    except ValueError:
        return False
    return True


def _is_finite_number(value: Any) -> bool:
    return _is_real_number(value) and math.isfinite(real_value(value))


def primary_direction(direction) -> tuple[float, float, float] | None:
    """Check a world unit vector. Only a triple of NaNs means directionless."""
    try:
        x, y, z = (real_value(value) for value in direction)
    except (TypeError, ValueError) as error:
        raise ValueError("primary direction requires three real components") from error
    if math.isnan(x) and math.isnan(y) and math.isnan(z):
        return None
    if not math.isclose(math.hypot(x, y, z), 1.0, rel_tol=0, abs_tol=1e-9):
        raise ValueError("primary direction must be a finite unit vector or three NaNs")
    return x, y, z


@dataclass
class EventDeposits:
    event: int
    detector: list[str]
    x: list[float]
    y: list[float]
    z: list[float]
    t: list[float]
    e: list[float]
    # electron-hole pairs of every deposit; None until the ionization is drawn
    pairs: list[float] | None = None
    # where the step of every deposit starts [um]; None when it is not known
    x_start: list[float] | None = None
    y_start: list[float] | None = None
    z_start: list[float] | None = None
    # FWHM [s] of the times around t at which the pairs are made; None: at t
    t_fwhm: list[float] | None = None
    # the seed the deposits of this event were drawn from; None when unseeded
    event_seed: int | None = None
    # Geant4 track ID, parent track ID, and PDG particle code of every step
    track_id: list[int] | None = None
    parent_id: list[int] | None = None
    pdg: list[int] | None = None
    # All primaries launched in this event, including those without a step.
    primary_count: int | None = None
    primary_dx: list[float] | None = None
    primary_dy: list[float] | None = None
    primary_dz: list[float] | None = None
    primary_track_id: list[int] | None = None

    def __post_init__(self) -> None:
        self.check_primaries()

    def check_primaries(self) -> PrimarySchema | None:
        count = self.primary_count
        if count is None:
            if any(getattr(self, name) is not None for name in _PRIMARY_FIELDS[1:]):
                raise ValueError("primary columns require primary_count")
            return None
        if not _is_non_bool_int(count) or not 0 <= count <= MAX_INT64:
            raise ValueError("primary_count must be a nonnegative int64")
        ids = self.primary_track_id
        dx, dy, dz = self.primary_dx, self.primary_dy, self.primary_dz
        if dx is None or dy is None or dz is None:
            raise ValueError("primary_count requires primary_dx, primary_dy and primary_dz")
        for name, column in zip(_DIRECTIONS, (dx, dy, dz)):
            if not isinstance(column, (list, tuple)) or len(column) != count:
                raise ValueError(f"{name} must have primary_count entries")
        for direction in zip(dx, dy, dz, strict=True):
            primary_direction(direction)
        if ids is None:
            return "directions"
        if not isinstance(ids, (list, tuple)) or len(ids) != count:
            raise ValueError("primary_track_id must have primary_count entries")
        if any(not _is_non_bool_int(i) or not 0 < i <= MAX_INT64 for i in ids) or len(set(ids)) != count:
            raise ValueError("primary_track_id must hold distinct positive int64 IDs per event")
        return "tracked"


@dataclass
class Deposits:
    generated_events: int
    # slot -> (edep_min, edep_max) [MeV] of the energy deposited in the slot;
    # None: that side is not checked
    windows: dict[str, tuple[float | None, float | None]]
    # logic expression over the slots, and its window in time [ns]; None: any time
    require: str
    coincidence_window_ns: float | None
    events: list[EventDeposits]
    # the part of what the source emits that was generated
    generated_fraction: float | None = 1.0
    # the seed of the job, which the event seeds are derived from; None when
    # unseeded or replayed from a plain event_seed
    seed: int | None = None
    # primary particles dropped by the observers' primary methods
    dropped_primaries: int = 0
    # events vetoed by the observers' event methods
    vetoed_events: int = 0
    emission_probability: float | None = None
    # Inferred from nonempty batches. Explicit for zero recorded events.
    primary_schema: PrimarySchema | None = None

    def __post_init__(self) -> None:
        normalization(vars(self))
        self.primary_schema = self.check_primaries()

    def check_primaries(self) -> PrimarySchema | None:
        if self.primary_schema not in (None, "directions", "tracked"):
            raise ValueError("unknown primary_schema")
        schemas = {record.check_primaries() for record in self.events}
        if self.primary_schema is not None:
            schemas.add(self.primary_schema)
        if len(schemas) > 1:
            raise ValueError("inconsistent primary columns across events")
        return schemas.pop() if schemas else None


def normalization(values) -> tuple[str, float]:
    """Exactly one dimensionless factor per deposit job, in memory or on disk."""
    given = [
        key
        for key in ("generated_fraction", "emission_probability")
        if values.get(key) is not None
    ]
    if len(given) != 1:
        raise ValueError(
            "expected exactly one of generated_fraction and emission_probability"
        )
    key = given[0]
    factor = real_value(values[key])
    if key == "emission_probability" and not 0 < factor <= 1:
        raise ValueError("emission_probability must be a finite probability in (0, 1]")
    if not 0 <= factor <= 1:
        raise ValueError(f"{key} must be a finite probability in [0, 1]")
    return key, factor


def hits_slot(deposits: Deposits, record: EventDeposits, slot: str) -> bool:
    """Whether the event `record` of `deposits` hits `slot`: the energy it
    deposits there [MeV] is above 0 and inside the window of the slot, as the
    deposit slice judged it when it recorded the event."""
    energy = sum(e for name, e in zip(record.detector, record.e, strict=True) if name == slot)
    window = deposits.windows.get(slot, (None, None))
    return slot in slot_hits({slot: window}, {slot: energy}, {slot: 0.0})


def drifted(deposits: Deposits, slot: str) -> list[EventDeposits]:
    """The events of `deposits` whose deposits in `slot` the current slice
    drifts: those with a deposit step there and, when the slot has an energy
    window, only those that hit it (`hits_slot`)."""
    return [
        record
        for record in deposits.events
        if slot in record.detector
        and (slot not in deposits.windows or hits_slot(deposits, record, slot))
    ]


def deposits_of_steps(
    detector: str,
    event_numbers,
    positions,
    energies,
    times,
    starts=None,
    track_ids=None,
    parent_ids=None,
    pdgs=None,
) -> list[EventDeposits]:
    """Deposits of one detector from the steps recorded event by event.

    positions[i][k] is the (x, y, z) [um] of step k of event i in the
    coordinates of the detector, energies[i][k] its energy [MeV] and
    times[i][k] its time [s], and starts[i][k], if given, where the step
    starts. track_ids, parent_ids, and pdgs, if given, carry per-step track
    identifiers. Steps that deposit no energy are left out, and so are events
    left without a deposit.
    """
    events = []
    if starts is None:
        starts = [None] * len(positions)
    if track_ids is None:
        track_ids = [None] * len(positions)
    if parent_ids is None:
        parent_ids = [None] * len(positions)
    if pdgs is None:
        pdgs = [None] * len(positions)
    for (
        number,
        event_positions,
        event_energies,
        event_times,
        event_starts,
        event_track_ids,
        event_parent_ids,
        event_pdgs,
    ) in zip(
        event_numbers,
        positions,
        energies,
        times,
        starts,
        track_ids,
        parent_ids,
        pdgs,
        strict=True,
    ):
        for name, column in zip(_TRACK_FIELDS, (event_track_ids, event_parent_ids, event_pdgs)):
            if column is not None:
                if len(column) != len(event_energies):
                    raise ValueError(f"event {number} has inconsistent length for {name}")
                if any(not _is_non_bool_int(value) for value in column):
                    raise ValueError(f"event {number} has non-integer values in {name}")
        if any(not _is_finite_number(energy) for energy in event_energies):
            raise ValueError(f"event {number} has non-finite deposited energy in e")
        kept = [k for k, energy in enumerate(event_energies) if energy > 0]
        if not kept:
            continue
        x_start = None if event_starts is None else [float(event_starts[k][0]) for k in kept]
        y_start = None if event_starts is None else [float(event_starts[k][1]) for k in kept]
        z_start = None if event_starts is None else [float(event_starts[k][2]) for k in kept]
        track_id = None if event_track_ids is None else [int(event_track_ids[k]) for k in kept]
        parent_id = None if event_parent_ids is None else [int(event_parent_ids[k]) for k in kept]
        pdg = None if event_pdgs is None else [int(event_pdgs[k]) for k in kept]
        events.append(
            EventDeposits(
                int(number),
                [detector] * len(kept),
                [float(event_positions[k][0]) for k in kept],
                [float(event_positions[k][1]) for k in kept],
                [float(event_positions[k][2]) for k in kept],
                [float(event_times[k]) for k in kept],
                [float(event_energies[k]) for k in kept],
                x_start=x_start,
                y_start=y_start,
                z_start=z_start,
                track_id=track_id,
                parent_id=parent_id,
                pdg=pdg,
            )
        )
    return events


def joined(per_detector: list[list[EventDeposits]]) -> list[EventDeposits]:
    """The events of several detectors as one list: an event that more than
    one detector has takes the deposits of the detectors one after another,
    in the order of `per_detector`. The events are in the order of their
    numbers."""
    by_number: dict[int, EventDeposits] = {}
    for events in per_detector:
        for event in events:
            if event.event not in by_number:
                by_number[event.event] = event
                continue
            into = by_number[event.event]
            if into.check_primaries() != event.check_primaries() or any(
                not np.array_equal(getattr(into, name), getattr(event, name), equal_nan=True)
                for name in _PRIMARY_FIELDS if getattr(into, name) is not None
            ):
                raise ValueError(f"event {event.event} has conflicting primary columns")
            for name in ("detector", *_NUMBERS):
                getattr(into, name).extend(getattr(event, name))
            for name in (*_STARTS, *_TRACK_FIELDS):
                into_col = getattr(into, name)
                ev_col = getattr(event, name)
                if (into_col is None) != (ev_col is None):
                    raise ValueError(
                        f"event {event.event} has inconsistent optional column {name}"
                    )
                if into_col is not None:
                    into_col.extend(ev_col)
            if into.event_seed != event.event_seed:
                raise ValueError(
                    f"event {event.event} has conflicting event_seed values: "
                    f"{into.event_seed!r} and {event.event_seed!r}"
                )
    return [by_number[number] for number in sorted(by_number)]


def check_event(record: EventDeposits) -> None:
    """Raise ValueError unless the event holds one value of every column it
    has for each of its deposits: pairs are drawn, x, y, z, t, e and pairs
    are finite numbers and pairs not negative, detector names are strings,
    starts and time spreads are numbers and track identifiers integers."""
    if not _is_non_bool_int(record.event) or not -MAX_INT64 - 1 <= record.event <= MAX_INT64:
        raise ValueError(f"event number {record.event!r} is not one int64 integer")
    if record.pairs is None:
        raise ValueError(
            f"event {record.event} has no electron-hole pairs: its ionization was not drawn"
        )
    optional_float = [name for name in (*_STARTS, "t_fwhm") if getattr(record, name) is not None]
    optional_int = [name for name in _TRACK_FIELDS if getattr(record, name) is not None]
    for name in ("detector", *_NUMBERS, "pairs", *optional_float, *optional_int):
        if len(getattr(record, name)) != len(record.e):
            raise ValueError(
                f"event {record.event} has {len(record.e)} deposits and "
                f"{len(getattr(record, name))} values of {name}"
            )
    for name in _FINITE:
        if any(not _is_finite_number(value) for value in getattr(record, name)):
            raise ValueError(f"event {record.event} has non-finite values in {name}")
    if any(value < 0 for value in record.pairs):
        raise ValueError(f"event {record.event} has negative pairs")
    if any(not isinstance(name, str) for name in record.detector):
        raise ValueError(f"event {record.event} has detector names that are not strings")
    for name in record.detector:
        try:
            name.encode("utf-8")
        except UnicodeEncodeError as error:
            raise ValueError(f"event {record.event} has a detector name {name!r} that is not UTF-8") from error
        if "\x00" in name:
            raise ValueError(f"event {record.event} has a detector name {name!r} holding a NUL")
    for name in optional_float:
        if any(not _is_real_number(value) for value in getattr(record, name)):
            raise ValueError(f"event {record.event} has values of {name} that are not real numbers")
    for name in optional_int:
        if any(not _is_non_bool_int(value) for value in getattr(record, name)):
            raise ValueError(f"event {record.event} has non-integer values in {name}")


def write_deposits(path: str, deposits: Deposits) -> None:
    """Write `deposits` to the file at `path`, replacing it. The events are
    checked first: a column that does not hold one value for each deposit of
    its event, an event without pairs, a value of x, y, z, t, e or pairs that
    is not a finite number, negative pairs, a detector name that is not a
    string, a start or time spread that is not a number, and starts, time
    spreads, or track identifiers that some events have and others lack are
    errors, and the file is left as it was. The file is written beside
    `path` and replaces it only once written whole, so it is also left as it
    was when writing fails."""
    events = deposits.events
    schema = deposits.check_primaries()
    optional_float = [
        name
        for name in (*_STARTS, "t_fwhm")
        if events and all(getattr(record, name) is not None for record in events)
    ]
    optional_int = [
        name
        for name in _TRACK_FIELDS
        if events and all(getattr(record, name) is not None for record in events)
    ]
    for name in (*_STARTS, "t_fwhm", *_TRACK_FIELDS):
        given = [getattr(record, name) is not None for record in events]
        if any(given) and not all(given):
            raise ValueError(f"some events have {name} and some do not")
    seeds = [record.event_seed is not None for record in events]
    if any(seeds) and not all(seeds):
        raise ValueError("some events have event_seed and some do not")
    file_seed = None if deposits.seed is None else as_positive_seed(deposits.seed, max_value=MAX_INT64)
    event_seeds = (
        [as_positive_seed(record.event_seed, max_value=MAX_INT64) for record in events]
        if events and all(seeds)
        else None
    )
    if events and file_seed is not None and event_seeds is None:
        raise ValueError("deposits.seed is set, so every event must carry an event_seed")
    for record in events:
        check_event(record)
    if schema == "tracked":
        optional_int.append("primary_track_id")
    if schema is not None:
        optional_float.extend(_DIRECTIONS)
    track_arrays = {
        name: np.array(
            [int(value) for record in events for value in getattr(record, name)],
            dtype="int64",
        )
        for name in optional_int
    }
    number_arrays = {
        name: np.array(
            [real_value(value) for record in events for value in getattr(record, name)],
            dtype="float64",
        )
        for name in (*_NUMBERS, "pairs", *optional_float)
    }
    # written beside the file and moved over it whole: a failure while
    # writing leaves the file that was there as it was
    folder = tempfile.mkdtemp(dir=os.path.dirname(os.path.abspath(path)), prefix=f".{os.path.basename(path)}.")
    try:
        written = os.path.join(folder, os.path.basename(path))
        with h5py.File(written, "w") as file:
            file.attrs["generated_events"] = deposits.generated_events
            file.attrs["recorded_events"] = len(events)
            key, factor = normalization(vars(deposits))
            file.attrs[key] = factor
            file.attrs["dropped_primaries"] = deposits.dropped_primaries
            file.attrs["vetoed_events"] = deposits.vetoed_events
            file.attrs["require"] = deposits.require
            if deposits.coincidence_window_ns is not None:
                file.attrs["coincidence_window_ns"] = deposits.coincidence_window_ns
            for slot, bounds in deposits.windows.items():
                for name, bound in zip(("edep_min", "edep_max"), bounds):
                    if bound is not None:
                        file.attrs[f"{name}.{slot}"] = bound
            if file_seed is not None:
                file.attrs["seed"] = np.int64(file_seed)
            file["event"] = np.array([record.event for record in events], dtype="int64")
            if event_seeds is not None:
                file["event_seed"] = np.array(event_seeds, dtype="int64")
            file["count"] = np.array([len(record.e) for record in events], dtype="int64")
            if schema is not None:
                file["primary_count"] = np.array([r.primary_count for r in events], dtype="int64")
            file.create_dataset(
                "detector",
                data=[name for record in events for name in record.detector],
                dtype=h5py.string_dtype(),
            )
            for name, array in number_arrays.items():
                file[name] = array
            for name in optional_int:
                file[name] = track_arrays[name]
        os.replace(written, path)
    finally:
        shutil.rmtree(folder)


def _read_primaries(file, size: int) -> tuple[PrimarySchema | None, dict]:
    """Check stored types and lengths before slicing the primary columns."""
    if not any(name in file for name in _PRIMARY_FIELDS):
        return None, {}
    if file.attrs.get("recorded_events") != size:
        raise ValueError("primary_count requires one entry per recorded event")
    schema: PrimarySchema = "tracked" if "primary_track_id" in file else "directions"
    columns = {}
    length = size
    for name in _PRIMARY_FIELDS:
        if name == "primary_track_id" and schema == "directions":
            continue
        data = file.get(name)
        dtype = np.dtype("float64" if name in _DIRECTIONS else "int64")
        if (
            not isinstance(data, h5py.Dataset)
            or data.shape != (length,)
            or data.dtype.newbyteorder("=") != dtype
            or data.dtype.metadata
        ):
            raise ValueError(f"{name} must be a ({length},) {dtype} dataset")
        columns[name] = data[()]
        if name == "primary_count":
            if (columns[name] < 0).any():
                raise ValueError("primary_count must be nonnegative")
            length = sum(map(int, columns[name]))
    return schema, columns


def read_deposits(path: str) -> Deposits:
    """The deposits of the file at `path`. The counts must be one nonnegative
    integer for each event and every step column as long as their sum; x, y,
    z, t, e and pairs must be finite integer or floating numbers and pairs
    not negative, or ValueError is raised."""
    with h5py.File(str(path), "r") as file:
        generated_events = int(file.attrs["generated_events"])
        attribute, factor = normalization(file.attrs)
        dropped_primaries = int(file.attrs["dropped_primaries"])
        vetoed_events = int(file.attrs["vetoed_events"])
        require = str(file.attrs["require"])
        window = file.attrs.get("coincidence_window_ns")
        coincidence_window_ns = None if window is None else float(window)
        windows: dict[str, list[float | None]] = {}
        for key in file.attrs:
            name, _, slot = key.partition(".")
            if name in ("edep_min", "edep_max"):
                windows.setdefault(slot, [None, None])[name == "edep_max"] = float(file.attrs[key])
        seed = int(file.attrs["seed"]) if "seed" in file.attrs else None
        # the stored shapes and types are checked before reading: a
        # variable-length or array element would read back as a column of its own
        stored_numbers, stored_counts = file["event"], file["count"]
        if (
            stored_numbers.ndim != 1
            or stored_numbers.dtype.kind not in "iu"
            or stored_counts.shape != stored_numbers.shape
            or stored_counts.dtype.kind not in "iu"
            or (stored_counts[()] < 0).any()
        ):
            raise ValueError(
                "count must hold one nonnegative integer for each event, not a "
                f"{stored_counts.shape} dataset of {stored_counts.dtype} for a "
                f"{stored_numbers.shape} dataset of {stored_numbers.dtype} events"
            )
        numbers, counts = stored_numbers[()], stored_counts[()]
        schema, primaries = _read_primaries(file, len(numbers))
        # summed as Python integers: an int64 sum can wrap around to the column length
        total_steps = sum(int(count) for count in counts)
        for name in ("detector", *_FINITE, *_STARTS, "t_fwhm", *_TRACK_FIELDS):
            if name in file and file[name].shape != (total_steps,):
                raise ValueError(f"{name} shape does not match total step count {total_steps}")
        if "event_seed" in file and (
            file["event_seed"].shape != stored_numbers.shape or file["event_seed"].dtype.kind not in "iu"
        ):
            raise ValueError(
                "event_seed must hold one integer for each event, not a "
                f"{file['event_seed'].shape} dataset of {file['event_seed'].dtype}"
            )
        for name in (*_FINITE, *(name for name in (*_STARTS, "t_fwhm") if name in file)):
            if file[name].ndim != 1 or file[name].dtype.kind not in "iuf":
                raise ValueError(f"{name} must hold real numbers, not {file[name].dtype}")
        for name in _TRACK_FIELDS:
            if name in file and (file[name].ndim != 1 or file[name].dtype.kind not in "iu"):
                raise ValueError(f"{name} must hold integers, not {file[name].dtype}")
        event_seeds = file["event_seed"][()] if "event_seed" in file else [None] * len(numbers)
        detector = file["detector"].asstr()[()]
        columns = {name: file[name][()] for name in _FINITE}
        for name in _FINITE:
            if not np.isfinite(columns[name]).all():
                raise ValueError(f"{name} holds non-finite values")
        if (columns["pairs"] < 0).any():
            raise ValueError("pairs holds negative values")
        optional = {
            name: file[name][()]
            for name in (*_STARTS, "t_fwhm", *_TRACK_FIELDS)
            if name in file
        }
    events = []
    first = 0
    offset = 0
    for index, (number, count, one_seed) in enumerate(zip(numbers, counts, event_seeds, strict=True)):
        primary = {}
        if schema is not None:
            n = int(primaries["primary_count"][index])
            primary = {
                name: column[offset : offset + n].tolist()
                for name, column in primaries.items()
                if name != "primary_count"
            }
            primary["primary_count"] = n
            offset += n
        last = first + int(count)
        events.append(
            EventDeposits(
                int(number),
                detector[first:last].tolist(),
                columns["x"][first:last].tolist(),
                columns["y"][first:last].tolist(),
                columns["z"][first:last].tolist(),
                columns["t"][first:last].tolist(),
                columns["e"][first:last].tolist(),
                columns["pairs"][first:last].tolist(),
                x_start=optional["x_start"][first:last].tolist() if "x_start" in optional else None,
                y_start=optional["y_start"][first:last].tolist() if "y_start" in optional else None,
                z_start=optional["z_start"][first:last].tolist() if "z_start" in optional else None,
                t_fwhm=optional["t_fwhm"][first:last].tolist() if "t_fwhm" in optional else None,
                track_id=optional["track_id"][first:last].tolist() if "track_id" in optional else None,
                parent_id=optional["parent_id"][first:last].tolist() if "parent_id" in optional else None,
                pdg=optional["pdg"][first:last].tolist() if "pdg" in optional else None,
                event_seed=None if one_seed is None else int(one_seed),
                **primary,
            )
        )
        first = last
    return Deposits(
        generated_events,
        {slot: (bounds[0], bounds[1]) for slot, bounds in windows.items()},
        require,
        coincidence_window_ns,
        events,
        factor if attribute == "generated_fraction" else None,
        seed,
        dropped_primaries,
        vetoed_events,
        factor if attribute == "emission_probability" else None,
        primary_schema=schema,
    )
