"""Charge collection efficiency and collected charge statistics of events."""

import numpy as np

from raser.core.current.currents import read_sparse_charges
from raser.core.model.constants import ELEMENTARY_CHARGE_C

from .resolution import NoSpread
from .resolution import TooFewValues
from .resolution import mad_core_resolution

ELEMENTARY_CHARGE = ELEMENTARY_CHARGE_C  # C


def collection_efficiency(charge, pairs):
    """Net charge of all read-out electrodes together over the charge of the
    pairs of the event, without sign: the carrier the electrodes collect does
    not matter.

    charge : (events, electrodes) or (events,), finite signed net charge [C]
             per electrode or already summed over electrodes
    pairs  : (events,), finite positive electron-hole pairs before gain

    Returns (events,). Gain makes it larger than 1.
    """
    charge = np.asarray(charge, dtype="float64")
    pairs = np.asarray(pairs, dtype="float64")
    if charge.ndim not in (1, 2) or pairs.shape != charge.shape[:1]:
        raise ValueError(
            f"charge has shape {charge.shape} and pairs {pairs.shape}, "
            "expected charge (events, electrodes) or (events,), and pairs (events,)"
        )
    if not np.all(np.isfinite(charge)) or not np.all(np.isfinite(pairs)):
        raise ValueError("charge and pairs must be finite")
    if np.any(pairs <= 0):
        raise ValueError(f"events {np.flatnonzero(pairs <= 0).tolist()} have no pairs")
    net_charge = charge.sum(axis=1) if charge.ndim == 2 else charge
    return np.abs(net_charge) / (pairs * ELEMENTARY_CHARGE)


def _net_charge(event, electrodes):
    """The signed net charge [C] of all electrodes of the sparse `event`,
    summed over every electrode as the full charge vector would be, so the
    sum is that of the vector bit for bit."""
    charge = np.zeros(electrodes)
    charge[event.index] = event.charge
    return float(np.sum(charge))

def event_collection(job_tables, no_drift=None, missed=None):
    """The efficiency and the collected charge of the events of a point, in
    one read of the net charges of each currents file.

    The efficiency is that of every event of the currents that put a pair
    into the drift, recorded by the trigger or not, over those pairs. The
    collected charge [C] is that of every event the trigger recorded: the
    absolute value of the net charge of all read-out electrodes together,
    as in the efficiency. The events of the reconstruction table of a job,
    those the trigger recorded, must all be among its currents.

    job_tables : iterable of (current_path, EventTable or None) pairs; the
                 table is None for a job whose trigger recorded no event
    no_drift   : a list that takes the event numbers of the events whose pairs
                 all lie where the device conducts: no pair enters the drift, no
                 charge can be induced, and the event has no efficiency
    missed     : of a position of a chain of several, the events of each job,
                 in the order of `job_tables`, without a deposit inside the
                 energy window of the slot: they have no current record and
                 are left out of the reconstruction table; None for a chain
                 of one

    Returns (efficiencies, charges), each (events,).
    """
    efficiencies, charges = [], []
    for place, (path, table) in enumerate(job_tables):
        currents = read_sparse_charges(path)
        rows = set() if table is None else {int(number) for number in table.columns["event"]}
        if missed is not None and rows:
            rows -= missed[place]
        numbers = {event.event for event in currents.events}
        if rows - numbers:
            raise ValueError(
                f"{path}: events {sorted(rows - numbers)} are in the reconstruction of the job, not in its currents"
            )
        net = [_net_charge(event, currents.n_electrodes) for event in currents.events]
        drifted = [_drifted_pairs(event, path) for event in currents.events]
        if no_drift is not None:
            no_drift.extend(
                event.event for event, pairs in zip(currents.events, drifted) if pairs <= 0
            )
        kept = [(charge, pairs) for charge, pairs in zip(net, drifted) if pairs > 0]
        efficiencies.append(
            collection_efficiency([charge for charge, _ in kept], [pairs for _, pairs in kept])
        )
        charges.append(
            np.abs([charge for event, charge in zip(currents.events, net) if event.event in rows])
        )
    return (
        np.concatenate(efficiencies) if efficiencies else np.empty(0),
        np.concatenate(charges) if charges else np.empty(0),
    )


def _drifted_pairs(event, path):
    """The pairs of `event` that entered the drift, `sensitive_pairs` of its
    currents in `path`; every writer of currents writes it, and a file without
    it, or with a value that is not a number of pairs, is an error."""
    pairs = event.sensitive_pairs
    if pairs is None or pairs < 0:
        raise ValueError(
            f"{path}: event {event.event}: sensitive_pairs is {pairs}, not the number of pairs that entered the drift"
        )
    return pairs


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
