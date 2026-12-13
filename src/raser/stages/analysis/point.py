"""The results of one point of an experiment, from the reconstruction of its jobs."""

import json
from pathlib import Path

import h5py

from raser.core.analysis.resolution import TooFewValues

from . import plots
from . import strip_position
from . import waveform_distributions
from .collection import efficiency_spread
from .collection import energy_resolution
from .collection import event_charges
from .collection import event_efficiencies
from .files import positions
from .signals import energy_spread
from .signals import event_energies
from .timing import event_times
from .timing import point_tables
from .timing import table_setting
from .timing import time_widths


def _point_result(jobs, position, events_path, pictures):
    """The result of one position of a point and what it has no result of for
    too few events.

    jobs        : (experiment folder, slice -> node) pairs, as lifecycle hands
                  them out
    position    : the position whose slices current.<position> and
                  reconstruction.<position> are read; None for a chain of one
    events_path : the file the events of the selected events go to
    pictures    : the folder of the plots

    Returns (result, missing): the content of result.json for this position,
    and the list of what it has no result of. A fit that fails with enough
    events is an error.
    """
    tables = point_tables(jobs, position)
    no_drift: list[int] = []
    efficiencies = event_efficiencies(tables, position, no_drift)
    result = {}
    if tables:
        threshold, amplitude_threshold, fractions, edge = table_setting(tables[0][3])
        result["reconstruction"] = {
            "threshold": threshold, "amplitude_threshold": amplitude_threshold, "fractions": list(fractions), "edge": list(edge),
        }
    missing = []
    try:
        result["collection"] = efficiency_spread(efficiencies)
    except TooFewValues as too_few:
        result["collection"] = {"events": len(efficiencies), "error": str(too_few)}
        missing.append(f"no efficiency: {too_few}")
    else:
        plots.draw_efficiencies(efficiencies, pictures)
    if no_drift:
        result["collection"]["left_out"] = len(no_drift)
    charges = event_charges(tables, position)
    result["energy_resolution"] = {"charge": energy_resolution(charges)}
    result["deposited_energy"] = energy_spread(event_energies(jobs))
    if not sum(len(table) for *_, table in tables):
        result["timing"] = {"events": 0, "selected": 0, "error": "the jobs recorded no event"}
        missing.append("no time resolution: the jobs recorded no event")
        return result, missing

    count, polarity, times = event_times(tables)
    with h5py.File(events_path, "w") as file:
        for name, values in times.items():
            file[name] = values.astype("int64") if name in ("job", "event") else values
    result["timing"] = {"events": count, "selected": len(times["truth"]), "polarity": polarity}
    result["energy_resolution"]["amplitude"] = energy_resolution(times["amplitude"])
    plots.draw_amplitudes(times["amplitude"], tables[0][3].amplitude_threshold, count, pictures)
    try:
        widths = time_widths(times)
    except TooFewValues as too_few:
        result["timing"]["error"] = str(too_few)
        missing.append(f"no time resolution: {too_few}")
    else:
        result["timing"]["times"] = widths
        plots.draw_differences(times, widths, pictures)
        plots.draw_fractions(widths, pictures)
    waveform_distributions.write_waveform_distributions(result, jobs, position, tables, charges, times, pictures)
    strip_position.write_strip_position(result, tables, pictures, position)
    return result, missing


def write_point(jobs, folder):
    """Write the results of a point into `folder`: result.json, the events and
    the plots.

    jobs : (experiment folder, slice -> node) pairs, as lifecycle hands them out.

    A point of a chain of one position writes result.json, events.h5 and the
    plots, in plots/ there.

    A point of several positions writes one result per position into
    result.json, {"positions": {position: result}}, each with the keys below;
    the events of position `p` go to events.<p>.h5 and its plots to plots/<p>/.

    result.json:
        reconstruction  threshold and amplitude_threshold [mV], fractions
                    and edge the tables of the jobs were made with; not
                    there when the jobs recorded no event
        collection  what `efficiency_spread` gives for the events of the
                    point that put a pair into the drift; the efficiency is
                    of the currents and does not see the reconstruction. With
                    fewer than 2 such events, `events` and `error` in place
                    of the rest. `left_out` the number of events whose pairs
                    all lie where the device conducts, which have no
                    efficiency, present when there are any
        energy_resolution  `charge` and `amplitude`, each what
                    `mad_core_resolution` gives (`events`, `mean`, `sigma`,
                    `resolution`, `median`, `mad_sigma`, `core_events`,
                    `core_mean`, `core_sigma`, `core_resolution`), or `events`
                    and `error` in place of it; `charge` [C] is the collected
                    charge of all events, `amplitude` [V] that of the
                    selected events; `amplitude` is not there when the jobs
                    recorded no event
        deposited_energy  events, mean and std [MeV] of the energy the
                    recorded events deposited in the sensitive layers, or
                    `events` and `error` in place of the last two for fewer
                    than 2 events
        timing      events, selected, polarity, times (as `point_resolution`
                    gives them [s]), and `binned_times` (binned Gaussian fits);
                    or `error` in place of `times` when the selected events give
                    no width, and of `polarity` too when the point has no event
        landau      Landau fits (`charge`, `area`, `amplitude`, `ToT`) from
                    `WaveformStatistics.amplitude_fit`, or `events` and `error`
        clusters    cluster-size histogram summary from `WaveformStatistics`
                    when the table has more than one electrode
        spatial_resolution  strip centroid distribution, Gaussian residual fit,
                    and eta-corrected residual fit per weight (`amplitude`,
                    `area`, `ToT`) for multi-strip signal tables

    events.h5: one dataset per quantity of `event_times`, one value per
    selected event; the times are in s, the voltages in V.

    Returns what the point has no result of for too few events, or None; of
    several positions, each item is prefixed with the position. A fit that
    fails with enough events is an error.
    """
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    found = positions(jobs)
    if not found:
        result, missing = _point_result(jobs, None, folder / "events.h5", folder / "plots")
        (folder / "result.json").write_text(json.dumps(result, indent=2) + "\n")
        return "; ".join(missing) or None
    results, missing = {}, []
    for position in found:
        result, absent = _point_result(
            jobs, position, folder / f"events.{position}.h5", folder / "plots" / position
        )
        results[position] = result
        missing += [f"{position}: {reason}" for reason in absent]
    (folder / "result.json").write_text(json.dumps({"positions": results}, indent=2) + "\n")
    return "; ".join(missing) or None
