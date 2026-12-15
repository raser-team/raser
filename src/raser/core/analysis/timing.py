"""Times of the events of one point of an experiment."""

from dataclasses import dataclass

import h5py
import numpy as np

from raser.core.deposit.deposits import Deposits
from raser.core.deposit.deposits import hits_slot
from raser.core.deposit.deposits import read_deposits
from raser.core.reconstruction.event_table import EDGE_SIGN
from raser.core.reconstruction.event_table import constant_fractions
from raser.core.reconstruction.event_table import read_event_table

from .resolution import core_width


def table_setting(table):
    """Thresholds [mV], fractions and edge of a table, as one hashable value."""
    return (
        round(table.threshold / 1.0e-3, 9),
        round(table.amplitude_threshold / 1.0e-3, 9),
        table.fractions,
        tuple(table.edges),
    )


def read_signal_table(path, source=None):
    """Read one signal-waveform reconstruction table from `path`."""
    label = str(path) if source is None else source
    table = read_event_table(path)
    if table.hits != "signal":
        raise ValueError(f"{label}: hits = {table.hits!r}; waveform timing requires hits = 'signal'")
    return table


def check_table_settings(entries) -> tuple[str, ...]:
    """Validate that all `(source, table)` entries share thresholds, fractions
    and valid per-electrode pulse edges."""
    settings = set()
    edge_settings = set()
    for source, table in entries:
        setting = table_setting(table)
        settings.add(setting[:3])
        if table.edges or len(table):
            if len(table.edges) != len(table.electrodes) or any(edge not in EDGE_SIGN for edge in table.edges):
                raise ValueError(f"{source}: expected one valid edge per electrode")
            edge_settings.add(setting[3])
    if len(settings) > 1 or len(edge_settings) > 1:
        details = sorted({table_setting(table) for _, table in entries})
        raise ValueError(f"the jobs of the point were reconstructed with different settings: {details}")
    return next(iter(edge_settings), ())


def load_tables(entries):
    """Read signal-waveform reconstruction tables for `(source, path)` pairs
    (skipping `None` paths) and check that their settings match."""
    loaded = []
    for source, path in entries:
        if path is None:
            continue
        loaded.append((source, read_signal_table(path, source)))
    check_table_settings(loaded)
    return loaded


def hit_times(deposits: Deposits, position):
    """Event -> the earliest step of positive energy [s] at the position,
    in any detector for None; NaN for an event that has none there, B. An
    energy outside the window of the slot still makes the event S.

    deposits : the deposits of one job, as `read_deposits` gives them
    """
    return {
        event.event: min(
            (t for name, t, e in zip(event.detector, event.t, event.e) if position in (None, name) and e > 0),
            default=np.nan,
        )
        for event in deposits.events
    }


@dataclass(frozen=True)
class DepositSummary:
    """What the analysis of a point takes of the deposit.h5 of one job, read
    once and without its steps.

    path     : the deposit.h5
    energies : position -> deposited energy [MeV] of every event that hit it
               (sum of all detectors for None; only that detector's steps for a
               named position, omitting events without a step there)
    earliest : position -> what `hit_times` gives there
    missed   : position (not None) -> the events that do not hit it, as
               `hits_slot` judges them
    """

    path: str
    energies: dict[str | None, list[float]]
    earliest: dict[str | None, dict[int, float]]
    missed: dict[str, set[int]]


def _position_energies(deposits: Deposits, position: str | None) -> list[float]:
    if position is None:
        return [sum(event.e) for event in deposits.events]
    energies = []
    for event in deposits.events:
        selected = [
            energy
            for detector, energy in zip(event.detector, event.e, strict=True)
            if detector == position
        ]
        if selected:
            energies.append(sum(selected))
    return energies


def summarize_deposits(deposit_path, positions) -> DepositSummary:
    """The `DepositSummary` of the deposit.h5 `deposit_path` at `positions`
    (None: a chain of one, any detector)."""
    deposits = read_deposits(str(deposit_path))
    return DepositSummary(
        str(deposit_path),
        {position: _position_energies(deposits, position) for position in positions},
        {position: hit_times(deposits, position) for position in positions},
        {
            position: {event.event for event in deposits.events if not hits_slot(deposits, event, position)}
            for position in positions
            if position is not None
        },
    )


def noise_only(digitizer_path):
    """An event can have a hit but no drifting carriers, hence only noise.

    digitizer_path : the digitizer file of a position of one job
    """
    with h5py.File(digitizer_path, "r") as file:
        stored = file["stored"][()]
        flags = np.split(file["noise_only"][()], np.cumsum(stored)[:-1])
        return {int(e): bool(len(f) and np.all(f)) for e, f in zip(file["event"][()], flags)}


def _selected_seeds(table, source) -> tuple[np.ndarray, np.ndarray]:
    rows = table.columns
    events = rows["event"]
    chosen = rows["selected"]
    if "clusters" in rows:
        clusters = rows["clusters"]
        if np.any(clusters > 1):
            raise ValueError(f"{source}: events {events[clusters > 1].tolist()} have more than one cluster")
        chosen = clusters == 1
    indices = np.flatnonzero(chosen)

    if "cluster_seed" in rows:
        seed = rows["cluster_seed"]
        if seed.shape != events.shape or not np.issubdtype(seed.dtype, np.integer):
            raise ValueError(f"{source}: cluster_seed must contain one integer per event")
        invalid = (seed < -1) | (seed >= len(table.electrodes)) | (chosen & (seed == -1))
        if np.any(invalid):
            raise ValueError(f"{source}: events {events[invalid].tolist()} have invalid cluster_seed")
        return indices, seed[indices]

    if not indices.size:
        return indices, indices
    amplitudes = rows["amplitude"][indices]
    missing = np.isnan(amplitudes).all(axis=1)
    if np.any(missing):
        raise ValueError(f"{source}: events {events[indices[missing]].tolist()} have all-NaN amplitudes")
    return indices, np.nanargmax(amplitudes, axis=1)


def event_times(entries, position=None, digitizer_paths=None):
    """Times and amplitude of the selected events of a point.

    entries  : sequence of `(place, source, summary, table)` tuples, summary
               a function of no argument that gives the `DepositSummary` of
               the job at `position`; called only for a table with rows,
               after its CFD is checked
    position : the position of a chain of several the tables are of; None
               for a chain of one
    digitizer_paths : of a position of several, the digitizer file of the
               position of each entry, in the order of `entries`

    Every waveform was taken without its baseline and with its pulse turned
    positive; the thresholds and the amplitude are above the baseline.
    All waveform quantities come from the cluster seed. Legacy tables
    without cluster_seed use the largest-amplitude electrode instead.

    Returns the number of events, the sign of the pulses (+1 or -1, or None
    without a common edge and timed events) and, for the selected events,
    one array per quantity:
        job         place of the job of the event in `jobs`
        event       Geant4 number of the event in its job
        ToA         time of arrival [s]
        ToT         time over threshold [s]
        amplitude   [V]
        baseline    mean of the samples before the pulse [V]
        noise       their standard deviation [V]
        truth       time of the earliest deposit of the event in the detector of
                    the position, in any detector for a chain of one [s]
        CoG         centre of gravity in time of the part above the threshold [s]
        CFD10 ... CFD90   constant-fraction time at 10 % ... 90 % of the amplitude [s], named by `cfd_labels`
        noise_only  of a position of several only: whether the digitizer filled
                    the window there with noise only, even for hits with no drift
    """
    if not entries:
        raise ValueError("the jobs recorded no event")
    edges = check_table_settings([(source, table) for _, source, _, table in entries])
    _, labels = constant_fractions(entries[0][3].fractions)
    waveform_names = ("ToA", "ToT", "amplitude", "baseline", "noise", "CoG")
    columns: dict[str, list[np.ndarray]] = {
        name: [] for name in ("job", "event", "truth", *waveform_names, *labels)
    }
    if position is not None:
        columns["noise_only"] = []
    used_edges: set[str] = set()
    for index, (place, source, summary, table) in enumerate(entries):
        rows = table.columns
        cfd = rows.get("CFD")
        expected_shape = (len(table), len(table.electrodes), len(labels))
        if cfd is None or cfd.shape != expected_shape:
            actual_shape = "missing" if cfd is None else cfd.shape
            raise ValueError(f"{source}: CFD has shape {actual_shape}, expected {expected_shape}")
        chosen, seed = _selected_seeds(table, source)
        used_edges.update(table.edges[k] for k in np.unique(seed))
        earliest = {}
        if len(table):
            deposits = summary()
            earliest = deposits.earliest[position]
            for number in rows["event"]:
                if number not in earliest:
                    raise ValueError(f"{deposits.path}: event {number} is not among the deposits of the job")
        events = rows["event"][chosen]
        columns["job"].append(np.full(len(chosen), float(place)))
        columns["event"].append(events.astype("float64"))
        truth = np.array([earliest[number] for number in events], dtype="float64")
        if position is not None:
            flags = noise_only(digitizer_paths[index])
            columns["noise_only"].append(np.array([flags[number] for number in events], dtype=bool))
        columns["truth"].append(truth)
        for name in waveform_names:
            columns[name].append(rows[name][chosen, seed])
        for k, label in enumerate(labels):
            columns[label].append(cfd[chosen, seed, k])
    if len(used_edges) > 1:
        raise ValueError(f"selected cluster seeds have mixed pulse edges: {sorted(used_edges)}")
    pulse_edges = used_edges or set(edges)
    polarity = EDGE_SIGN[next(iter(pulse_edges))] if len(pulse_edges) == 1 else None
    count = sum(len(table) for *_, table in entries)
    return count, polarity, {name: np.concatenate(values) for name, values in columns.items()}


def time_widths(times):
    """For ToA, CoG, CFD10 ... CFD90 of `event_times` what `core_width` gives
    for time - truth [s], and `missing`: the events that have no such time."""
    widths = {}
    for name in ["ToA", "CoG"] + [name for name in times if name.startswith("CFD")]:
        difference = times[name] - times["truth"]
        found = ~np.isnan(difference)
        widths[name] = {**core_width(difference[found]), "missing": int(np.sum(~found))}
    return widths


def point_resolution(entries):
    """Time resolution of one point: for every time of `event_times`, the
    width of the core of time - truth over the events above the amplitude
    threshold.

    entries : sequence of `(place, source, summary, table)` tuples, summary
              as `event_times` takes it, of the job at None

    Returns a dict:
        events    number of events
        selected  number of them above the amplitude threshold
        polarity  sign of the pulses, +1 or -1, or None if unavailable
        times     what `time_widths` gives for the selected events
    """
    count, polarity, times = event_times(entries)
    return {
        "events": count,
        "selected": len(times["truth"]),
        "polarity": polarity,
        "times": time_widths(times),
    }
