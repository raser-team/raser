"""The deposited energy and the induced current of the events of a point."""

import numpy as np

from raser.core.current.currents import read_sparse_currents
from raser.core.deposit.deposits import read_deposits


def event_energies(deposit_paths, position=None):
    """Deposited energy of every recorded event of a point [MeV]: the sum of
    the energies of its deposits. The deposits file holds only what lies in
    the sensitive layers; with `position`, only the deposits whose `detector`
    is `position` are summed, and an event without a deposit there is left
    out.

    deposit_paths : iterable of paths to deposit.h5 files
    position      : detector name of one position of a chain of several;
                    None sums all detectors of each recorded event together
    """
    energies = []
    for path in deposit_paths:
        for event in read_deposits(str(path)).events:
            if position is None:
                energies.append(sum(event.e))
                continue
            selected = [
                energy
                for detector, energy in zip(event.detector, event.e, strict=True)
                if detector == position
            ]
            if selected:
                energies.append(sum(selected))
    return np.array(energies, dtype="float64")


def energy_spread(energies):
    """Number of energies, their mean and their standard deviation [MeV], or
    `events` and `error` in place of the last two for fewer than 2 events."""
    count = len(energies)
    if count < 2:
        return {"events": count, "error": f"{count} events in the point, a mean and a spread need at least 2"}
    return {"events": count, "mean": float(np.mean(energies)), "std": float(np.std(energies, ddof=1))}


def mean_current(current_paths):
    """The induced current of the recorded events of a point, averaged over
    the events, as (bin centres [s], current [A], number of events), or None
    when the jobs recorded no event.

    The current of an event is the sum over its stored electrodes (those
    not stored carry none), on the time axis
    of the primary. The bins of an event start at its own `t0`: each is shared
    between the two bins of the common axis that it overlaps, in proportion to
    the overlap, so that the charge of the event is kept. Where an event has
    no bin its current is zero, and every recorded event counts in the mean.

    current_paths : iterable of paths to current.h5 files (None entries skipped)
    """
    records, step = [], None
    for path in current_paths:
        if path is None:
            continue
        currents = read_sparse_currents(path)
        if step is not None and currents.dt != step:
            raise ValueError(f"{path}: time bins of {currents.dt} s, those of the other jobs are {step} s wide")
        step = currents.dt
        for event in currents.events:
            current = event.current
            if current.shape[1] == 1:
                # one bin: sum the full electrode column, as the dense reading does,
                # so that the pairwise sum of NumPy rounds the same way
                current = np.zeros((currents.n_electrodes, 1))
                current[event.index] = event.current
            records.append((event.t0, current.sum(axis=0)))
    if not records or step is None:
        return None
    start = min(t0 for t0, _ in records)
    # offsets that are whole bins up to rounding stay whole bins
    places = [round((t0 - start) / step, 9) for t0, _ in records]
    total = np.zeros(max(int(np.ceil(place)) + len(current) for place, (_, current) in zip(places, records)))
    for place, (_, current) in zip(places, records):
        first = int(np.floor(place))
        later = place - first
        total[first : first + len(current)] += (1.0 - later) * current
        if later:
            total[first + 1 : first + 1 + len(current)] += later * current
    return start + (np.arange(len(total)) + 0.5) * step, total / len(records), len(records)
