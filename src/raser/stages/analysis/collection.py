"""Charge collection efficiency of one point of an experiment."""

import numpy as np

from raser.core.current.currents import read_currents
from raser.core.analysis.collection import collection_efficiency
from raser.core.analysis.resolution import NoSpread, TooFewValues, mad_core_resolution

from .files import job_file
from .files import slice_name


def _job_events(tables, position=None):
    """The events of the currents of each job of `tables`, and the event
    numbers of its reconstruction table: those the trigger recorded, all of
    them among the currents. `position` names the slice current.<position>;
    None is a chain of one."""
    name = slice_name("current", position)
    for _, experiment, nodes, table in tables:
        path = job_file(experiment, nodes, name)
        events = read_currents(path).events
        numbers, rows = {event.event for event in events}, {int(number) for number in table.columns["event"]}
        if rows - numbers:
            raise ValueError(f"{path}: events {sorted(rows - numbers)} are in the reconstruction of the job, not in its currents")
        yield path, events, rows


def _drifted_pairs(event, path):
    """The pairs of `event` that entered the drift, `sensitive_pairs` of its
    currents in `path`; every writer of currents writes it, and a file without
    it, or with a value that is not a number of pairs, is an error."""
    pairs = event.sensitive_pairs
    if pairs is None or pairs < 0:
        raise ValueError(f"{path}: event {event.event}: sensitive_pairs is {pairs}, not the number of pairs that entered the drift")
    return pairs


def event_efficiencies(tables, position=None, no_drift=None):
    """Efficiency of every event of the currents of a point that put a pair into
    the drift, recorded by the trigger or not, over those pairs.

    tables   : what `point_tables` gives
    position : the position of a chain of several; None for a chain of one
    no_drift : a list that takes the event numbers of the events whose pairs
               all lie where the device conducts: no pair enters the drift, no
               charge can be induced, and the event has no efficiency
    """
    efficiencies = []
    for path, events, _ in _job_events(tables, position):
        drifted = [_drifted_pairs(event, path) for event in events]
        kept = [(event, pairs) for event, pairs in zip(events, drifted) if pairs > 0]
        if no_drift is not None:
            no_drift.extend(
                event.event for event, pairs in zip(events, drifted) if pairs <= 0
            )
        efficiencies.append(
            collection_efficiency(
                [event.charge for event, _ in kept], [pairs for _, pairs in kept]
            )
        )
    return np.concatenate(efficiencies) if efficiencies else np.empty(0)


def event_charges(tables, position=None):
    """Collected charge of every event of a point the trigger recorded [C]:
    the absolute value of the net charge of all read-out electrodes together,
    as in the efficiency.

    tables   : what `point_tables` gives
    position : the position of a chain of several; None for a chain of one
    """
    charges = [
        np.abs([np.sum(event.charge) for event in events if event.event in rows])
        for _, events, rows in _job_events(tables, position)
    ]
    return np.concatenate(charges) if charges else np.empty(0)


def efficiency_spread(efficiencies):
    """Number of efficiencies, their mean, its standard error and their
    standard deviation."""
    count = len(efficiencies)
    if count < 2:
        raise TooFewValues(f"{count} events in the point, a mean and a spread need at least 2")
    spread = float(np.std(efficiencies, ddof=1))
    return {
        "events": count,
        "mean": float(np.mean(efficiencies)),
        "mean_error": spread / np.sqrt(count),
        "spread": spread,
    }


def energy_resolution(values):
    """What `mad_core_resolution` gives for the values of a quantity of the
    events of a point, or `events` and `error` in place of it when the values
    give no width."""
    try:
        return mad_core_resolution(values)
    except (TooFewValues, NoSpread) as no_width:
        return {"events": len(values), "error": str(no_width)}
