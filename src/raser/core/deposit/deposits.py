"""Energy deposits of a batch of events, and their file.

The file is HDF5. The deposits of all recorded events lie one after
another; ``count`` cuts them into events.

Datasets, one value per recorded event:
    event     Geant4 event number
    event_seed  seed of the event (event_seed(seed, event), or a plain replay
              seed), where seeded
    count     number of deposits of the event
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
nothing else); dropped_primaries, the primary particles the observers
dropped; vetoed_events, the events the observers vetoed; require, the logic
expression over the slots that an event
satisfies to be recorded; coincidence_window_ns, its window in time [ns],
where there is one; and edep_min.<slot>, edep_max.<slot> [MeV], the window
of the energy deposited in the slot, where it has that bound. The share of
the generated events that was recorded is not generated_fraction but
recorded_events / generated_events; the events recorded per emission of the source are recorded_events / generated_events
* generated_fraction.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any

import h5py
import numpy as np

from raser.core.seeding import MAX_INT64, as_positive_seed

_NUMBERS = ("x", "y", "z", "t", "e")
_STARTS = ("x_start", "y_start", "z_start")
_TRACK_FIELDS = ("track_id", "parent_id", "pdg")


def _is_non_bool_int(value: Any) -> bool:
    return not isinstance(value, (bool, np.bool_)) and isinstance(
        value, (int, np.integer)
    )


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


@dataclass(frozen=True)
class TrackEnergySummary:
    track_id: int
    parent_id: int
    pdg: int
    steps: int
    e_dep_MeV: float
    pairs: float | None = None


@dataclass(frozen=True)
class EventEnergyClosure:
    event: int
    tracks: tuple[TrackEnergySummary, ...]
    particle_edep: dict[int, float]
    track_count: int
    step_count: int
    event_edep_MeV: float
    track_sum_MeV: float
    step_sum_MeV: float
    closure_error_MeV: float
    step_closure_error_MeV: float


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
    generated_fraction: float = 1.0
    # the seed of the job, which the event seeds are derived from; None when
    # unseeded or replayed from a plain event_seed
    seed: int | None = None
    # primary particles dropped by the observers' primary methods
    dropped_primaries: int = 0
    # events vetoed by the observers' event methods
    vetoed_events: int = 0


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


def write_deposits(path: str, deposits: Deposits) -> None:
    """Write `deposits` to the file at `path`, replacing it. The events are
    checked first: a column that does not hold one value for each deposit of
    its event, an event without pairs, and starts, time spreads, or track
    identifiers that some events have and others lack are errors, and the file
    is left as it was."""
    events = deposits.events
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
        if record.pairs is None:
            raise ValueError(
                f"event {record.event} has no electron-hole pairs: "
                "only deposits whose ionization was drawn are written"
            )
        for name in ("detector", *_NUMBERS, "pairs", *optional_float, *optional_int):
            if len(getattr(record, name)) != len(record.e):
                raise ValueError(
                    f"event {record.event} has {len(record.e)} deposits and "
                    f"{len(getattr(record, name))} values of {name}"
                )
        for name in optional_int:
            if any(not _is_non_bool_int(value) for value in getattr(record, name)):
                raise ValueError(
                    f"event {record.event} has non-integer values in {name}"
                )
    track_arrays = {
        name: np.array(
            [int(value) for record in events for value in getattr(record, name)],
            dtype="int64",
        )
        for name in optional_int
    }
    with h5py.File(str(path), "w") as file:
        file.attrs["generated_events"] = deposits.generated_events
        file.attrs["recorded_events"] = len(events)
        file.attrs["generated_fraction"] = deposits.generated_fraction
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
        file.create_dataset(
            "detector",
            data=[name for record in events for name in record.detector],
            dtype=h5py.string_dtype(),
        )
        for name in (*_NUMBERS, "pairs", *optional_float):
            file[name] = np.array(
                [value for record in events for value in getattr(record, name)],
                dtype="float64",
            )
        for name in optional_int:
            file[name] = track_arrays[name]


def read_deposits(path: str) -> Deposits:
    with h5py.File(str(path), "r") as file:
        generated_events = int(file.attrs["generated_events"])
        generated_fraction = float(file.attrs["generated_fraction"])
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
        numbers = file["event"][()]
        counts = file["count"][()]
        total_steps = sum(int(count) for count in counts)
        for name in _TRACK_FIELDS:
            if name in file and file[name].shape != (total_steps,):
                raise ValueError(f"{name} shape does not match total step count {total_steps}")
        event_seeds = file["event_seed"][()] if "event_seed" in file else [None] * len(numbers)
        detector = file["detector"].asstr()[()]
        columns = {name: file[name][()] for name in (*_NUMBERS, "pairs")}
        optional = {
            name: file[name][()]
            for name in (*_STARTS, "t_fwhm", *_TRACK_FIELDS)
            if name in file
        }
    events = []
    first = 0
    for number, count, one_seed in zip(numbers, counts, event_seeds, strict=True):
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
            )
        )
        first = last
    return Deposits(
        generated_events,
        {slot: (bounds[0], bounds[1]) for slot, bounds in windows.items()},
        require,
        coincidence_window_ns,
        events,
        generated_fraction,
        seed,
        dropped_primaries,
        vetoed_events,
    )


def track_energy_summary(event: EventDeposits) -> tuple[TrackEnergySummary, ...]:
    """Aggregate per-step deposited energy [MeV] and pairs by Geant4 track_id."""
    if event.track_id is None or event.parent_id is None or event.pdg is None:
        raise ValueError(
            f"event {event.event} has no track_id/parent_id/pdg track metadata"
        )
    step_count = len(event.e)
    for name in ("detector", *_NUMBERS, "pairs", *_STARTS, "t_fwhm", *_TRACK_FIELDS):
        column = getattr(event, name)
        if column is not None and len(column) != step_count:
            raise ValueError(
                f"event {event.event} has {step_count} deposits and "
                f"{len(column)} values of {name}"
            )
    grouped_meta: dict[int, tuple[int, int]] = {}
    grouped_energies: dict[int, list[float]] = {}
    grouped_pairs: dict[int, list[float]] = {}
    for index, (raw_tid, raw_pid, raw_pdg, raw_e) in enumerate(
        zip(event.track_id, event.parent_id, event.pdg, event.e, strict=True)
    ):
        if not (
            _is_non_bool_int(raw_tid)
            and _is_non_bool_int(raw_pid)
            and _is_non_bool_int(raw_pdg)
        ):
            raise ValueError(f"event {event.event} has non-integer track metadata")
        tid, pid, pdg = int(raw_tid), int(raw_pid), int(raw_pdg)
        meta = grouped_meta.get(tid)
        if meta is None:
            grouped_meta[tid] = (pid, pdg)
            grouped_energies[tid] = []
            grouped_pairs[tid] = []
        elif meta != (pid, pdg):
            raise ValueError(
                f"event {event.event} track {tid} has conflicting parent_id/pdg: "
                f"{meta} vs {(pid, pdg)}"
            )
        grouped_energies[tid].append(float(raw_e))
        if event.pairs is not None:
            grouped_pairs[tid].append(float(event.pairs[index]))
    return tuple(
        TrackEnergySummary(
            track_id=tid,
            parent_id=grouped_meta[tid][0],
            pdg=grouped_meta[tid][1],
            steps=len(grouped_energies[tid]),
            e_dep_MeV=math.fsum(grouped_energies[tid]),
            pairs=None if event.pairs is None else math.fsum(grouped_pairs[tid]),
        )
        for tid in sorted(grouped_meta)
    )


def event_energy_closure(
    event: EventDeposits,
    event_edep_MeV: float | None = None,
) -> EventEnergyClosure:
    """Summarize per-track energy deposition and verify closure against event energy."""
    tracks = track_energy_summary(event)
    step_sum = math.fsum(float(energy) for energy in event.e)
    track_sum = math.fsum(track.e_dep_MeV for track in tracks)
    if event_edep_MeV is None:
        reference = step_sum
    else:
        if isinstance(event_edep_MeV, (bool, np.bool_)):
            raise ValueError(
                f"event_edep_MeV must be a finite non-negative number, not {event_edep_MeV!r}"
            )
        reference = float(event_edep_MeV)
        if not math.isfinite(reference) or reference < 0:
            raise ValueError(
                f"event_edep_MeV must be a finite non-negative number, not {event_edep_MeV!r}"
            )
    return EventEnergyClosure(
        event=event.event,
        tracks=tracks,
        particle_edep={track.track_id: track.e_dep_MeV for track in tracks},
        track_count=len(tracks),
        step_count=len(event.e),
        event_edep_MeV=reference,
        track_sum_MeV=track_sum,
        step_sum_MeV=step_sum,
        closure_error_MeV=abs(reference - track_sum),
        step_closure_error_MeV=abs(reference - step_sum),
    )


def deposits_energy_closure(deposits: Deposits) -> list[EventEnergyClosure]:
    """Compute per-event track-level energy closure across all recorded events."""
    return [event_energy_closure(event) for event in deposits.events]
