"""Times of the events of one point of an experiment."""

import numpy as np

from raser.core.analysis.resolution import core_width
from raser.core.deposit.deposits import read_deposits
from raser.core.reconstruction.event_table import EDGE_SIGN
from raser.core.reconstruction.event_table import constant_fractions
from raser.core.reconstruction.event_table import read_event_table

from .files import job_file
from .files import slice_file
from .files import slice_name


def point_tables(jobs, position=None):
    """The reconstruction tables of the finished jobs of a point that
    recorded events, as (place of the job in `jobs`, experiment folder, its nodes,
    table). The tables of a point were made with the same thresholds,
    fractions and edge.

    jobs     : (experiment folder, slice -> node) pairs, as lifecycle hands them out
    position : the position of a chain of several, whose slice is
               reconstruction.<position>; None for a chain of one
    """
    tables = []
    name = slice_name("reconstruction", position)
    for place, (experiment, nodes) in enumerate(jobs):
        path = job_file(experiment, nodes, name)
        if path is None:
            continue
        table = read_event_table(path)
        if table.hits != "signal":
            raise ValueError(f"job {place} in {experiment}: hits = {table.hits!r}; waveform timing requires hits = 'signal'")
        tables.append((place, experiment, nodes, table))
    _check_table_settings(tables)
    return tables


def table_setting(table):
    """Thresholds [mV], fractions and edge of a table, as one hashable value."""
    return (round(table.threshold / 1.0e-3, 9), round(table.amplitude_threshold / 1.0e-3, 9), table.fractions, tuple(table.edges))


def _check_table_settings(tables) -> tuple[str, ...]:
    settings = set()
    edge_settings = set()
    for place, experiment, _, table in tables:
        setting = table_setting(table)
        settings.add(setting[:3])
        if table.edges or len(table):
            if len(table.edges) != len(table.electrodes) or any(edge not in EDGE_SIGN for edge in table.edges):
                raise ValueError(f"job {place} in {experiment}: expected one valid edge per electrode")
            edge_settings.add(setting[3])
    if len(settings) > 1 or len(edge_settings) > 1:
        details = sorted({table_setting(table) for *_, table in tables})
        raise ValueError(f"the jobs of the point were reconstructed with different settings: {details}")
    return next(iter(edge_settings), ())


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


def event_times(tables):
    """Times and amplitude of the selected events of a point.

    tables : what `point_tables` gives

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
        truth       time of the earliest deposit of the event [s]
        CoG         centre of gravity in time of the part above the threshold [s]
        CFD10 ... CFD90   constant-fraction time at 10 % ... 90 % of the amplitude [s], named by `cfd_labels`
    """
    if not tables:
        raise ValueError("the jobs recorded no event")
    edges = _check_table_settings(tables)
    _, labels = constant_fractions(tables[0][3].fractions)
    waveform_names = ("ToA", "ToT", "amplitude", "baseline", "noise", "CoG")
    columns: dict[str, list[np.ndarray]] = {
        name: [] for name in ("job", "event", "truth", *waveform_names, *labels)
    }
    used_edges: set[str] = set()
    for place, experiment, nodes, table in tables:
        source = f"job {place} in {experiment}"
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
            deposits = slice_file(experiment, nodes, "deposit")
            earliest = {event.event: min(event.t) for event in read_deposits(str(deposits)).events}
            for number in rows["event"]:
                if number not in earliest:
                    raise ValueError(f"{deposits}: event {number} is not among the deposits of the job")
        events = rows["event"][chosen]
        columns["job"].append(np.full(len(chosen), float(place)))
        columns["event"].append(events.astype("float64"))
        columns["truth"].append(np.array([earliest[number] for number in events], dtype="float64"))
        for name in waveform_names:
            columns[name].append(rows[name][chosen, seed])
        for k, label in enumerate(labels):
            columns[label].append(cfd[chosen, seed, k])
    if len(used_edges) > 1:
        raise ValueError(f"selected cluster seeds have mixed pulse edges: {sorted(used_edges)}")
    pulse_edges = used_edges or set(edges)
    polarity = EDGE_SIGN[next(iter(pulse_edges))] if len(pulse_edges) == 1 else None
    count = sum(len(table) for *_, table in tables)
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


def point_resolution(jobs):
    """Time resolution of one point: for every time of `event_times`, the
    width of the core of time - truth over the events above the amplitude
    threshold.

    Returns a dict:
        events    number of events
        selected  number of them above the amplitude threshold
        polarity  sign of the pulses, +1 or -1, or None if unavailable
        times     what `time_widths` gives for the selected events
    """
    count, polarity, times = event_times(point_tables(jobs))
    return {
        "events": count,
        "selected": len(times["truth"]),
        "polarity": polarity,
        "times": time_widths(times),
    }
