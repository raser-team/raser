"""The reconstruction slice of a job: every event of its readout as one row.

Slice:        reconstruction, writes reconstruction.h5; with several
              positions reconstruction.<position> for each position
Needs:        where its hits come from, `hits`:
              "signal"   trigger (the events recorded) and digitizer (their
                         digitized waveforms), trigger.<position> and
                         digitizer.<position> with positions
              "charge"   current, current.<position> with positions
              "deposit"  deposit
Options:      (from the reconstruction section of config.json)
              hits                 an experiment that declares it: "deposit",
                                   "charge" or "signal"; <position>.hits, null
                                   or one of the three, for one position
              charge_threshold_fC  "charge": net charge a pixel reaches to fire [fC]
              seed_charge_threshold_fC
                                   "charge": net charge the seed pixel of a
                                   cluster reaches [fC], not below the one above
              threshold            of the times and the area [mV]
              amplitude_threshold  of the selected events [mV]
              fractions            of the constant-fraction times
              edge                 the edge of the pulses the thresholds are set on,
                                   as on a scope, rising or falling; not given, for
                                   each electrode the edge the readout wrote its
                                   pulses with; given, each electrode whose pulse
                                   goes the other way is told
Component files: none
Random numbers:  none
The content of the file is in raser.core.reconstruction.event_table.
"""

import os

import numpy as np

from raser.core.deposit.deposits import read_deposits
from raser.core.device import build_device as bdv
from raser.core.current.currents import read_currents
from raser.core.digitizer.digital_waveforms import read_digitized, trace_volts
from raser.core.readout.waveforms import EventWaveforms
from raser.core.readout.waveforms import Waveforms
from raser.core.reconstruction.event_table import chosen_edges
from raser.core.reconstruction.event_table import empty_signal_event_table
from raser.core.reconstruction.event_table import event_table
from raser.core.reconstruction.event_table import write_event_table
from raser.core.reconstruction.pixel_clusters import draw_hitmap
from raser.core.reconstruction.pixel_clusters import fired_from_table
from raser.core.reconstruction.pixel_clusters import pixel_cluster_columns
from raser.core.reconstruction.pixel_clusters import pixel_origin
from raser.core.reconstruction.pixel_clusters import table_from_charges
from raser.core.reconstruction.pixel_clusters import table_from_deposits
from raser.core.trigger.job import read_triggered
from raser.lifecycle.experiment import ONE
from raser.stages.files import output
from raser.stages.files import plots

MILLIVOLT = 1.0e-3  # V
FEMTOCOULOMB = 1.0e-15  # C


def recorded_waveforms(digitizer_path, trigger_path):
    """The digitized waveforms of the events the trigger recorded, their
    voltages [V], decoded for a real digitizer or read directly for an ideal one.
    The k-th sample of an electrode, from 0, is at its t0 + k sampling_period [s].
    A digitizer file without events is a ValueError."""
    recorded = set(read_triggered(trigger_path).event.tolist())
    try:
        digitized = read_digitized(digitizer_path)
    except FileNotFoundError as error:
        if recorded:
            raise ValueError(f"{digitizer_path}: triggered events {sorted(recorded)} have no digitized waveforms") from error
        raise
    if not digitized.events:
        raise ValueError(f"{digitizer_path} holds no event")
    missing = recorded.difference(record.event for record in digitized.events)
    empty = set()
    for record in digitized.events:
        if record.event not in recorded:
            continue
        samples = record.voltage if digitized.ideal else record.code
        if samples is None or not samples.size:
            empty.add(record.event)
    if missing or empty:
        raise ValueError(f"{digitizer_path}: triggered events {sorted(missing | empty)} have no digitized waveforms")
    period = digitized.sampling_period
    events = [
        EventWaveforms(
            record.event,
            # the times of a row are those of the middles of its bins
            record.t0 - 0.5 * period,
            trace_volts(digitized, record),
            list(record.electrodes),
        )
        for record in digitized.events
        if record.event in recorded
    ]
    return Waveforms(list(digitized.electrodes), period, events, list(digitized.pulse_edge), digitized.pre_window)


def tabulate(waveforms, source, path, threshold, amplitude_threshold, fractions, edge, *, device=None, pixels=False):
    """Write the table of the events of `waveforms`, read from `source`, into `path`.
    With `pixels`, the device is a pixel device whose hits an experiment
    declared: the fired pixels are joined into clusters on the 2D array, as
    the other two sources of hits join them, and an event is selected when
    it has a cluster.

    threshold, amplitude_threshold : [mV]
    edge : "rising", "falling" or None, as `chosen_edges` takes it; each
        electrode whose pulse goes the other way than a given edge is told

    A pulse that is above the threshold at the start or at the end of the
    record has no ToT: the number of such events of each electrode is printed.
    """
    edges, notes = chosen_edges(edge, waveforms.pulse_edge, waveforms.electrodes)
    for note in notes:
        print(f"{source}: {note}")
    threshold *= MILLIVOLT
    amplitude_threshold *= MILLIVOLT
    if waveforms.events:
        table = event_table(waveforms, threshold, amplitude_threshold, fractions, edges, source=source)
    else:
        table = empty_signal_event_table(
            threshold=threshold, amplitude_threshold=amplitude_threshold, fractions=fractions,
            electrodes=waveforms.electrodes, edges=edges,
        )
    if device is not None and "resistive_layer" not in device.device_dict:
        if device.is_strip:
            first_x = (device.l_x - device.x_ele_num * device.p_x) / 2
            table.columns["cluster_x"] = first_x + (table.columns["cluster_center"] + 0.5) * device.p_x
            table.columns["cluster_y"] = np.full(len(table), np.nan)
        elif device.electrodes == "pad":
            selected = table.columns["selected"]
            table.columns["cluster_x"] = np.where(selected, device.l_x / 2, np.nan)
            table.columns["cluster_y"] = np.where(selected, device.l_y / 2, np.nan)
        elif pixels and device.is_pixel:
            fired, weight, seed_threshold = fired_from_table(table, device.x_ele_num, device.y_ele_num)
            first_x, first_y = pixel_origin(device)
            clusters = pixel_cluster_columns(
                fired, weight, seed_threshold, device.p_x, device.p_y, first_x, first_y
            )
            table.columns.update(clusters)
            table.columns["selected"] = clusters["clusters"] > 0
    write_event_table(path, table)
    for k, name in enumerate(table.electrodes):
        above = table.columns["above"][:, k]
        missing = int(np.sum(above & np.isnan(table.columns["ToT"][:, k])))
        if missing:
            print(
                f"{source}: electrode {name}: {missing} of {int(np.sum(above))} events "
                "above threshold have no ToT: the pulse is above threshold at the "
                "start or the end of the record"
            )
    return table


def reconstruct(digitizer_path, trigger_path, path, threshold, amplitude_threshold, fractions, edge, *, device=None, pixels=False):
    """Write the table of the events of one job the trigger recorded into
    `path`, as `tabulate` does of their digitized waveforms.
    A trigger that recorded none of the events leaves an empty table and a note."""
    waveforms = recorded_waveforms(digitizer_path, trigger_path)
    if not waveforms.events:
        seen = read_triggered(trigger_path).events_seen
        print(f"{trigger_path}: the trigger recorded 0 of {seen} events: the event table is empty")
    return tabulate(
        waveforms, digitizer_path, path, threshold, amplitude_threshold, fractions, edge, device=device, pixels=pixels
    )


def _draw_pixel_hitmap(table, device, kwargs, name, position) -> None:
    """Draw `hitmap` (or `hitmap_<position>`) when a pixel table has one-cluster hits."""
    if (
        device is None
        or not device.is_pixel
        or "resistive_layer" in device.device_dict
        or "clusters" not in table.columns
    ):
        return
    one = (
        (table.columns["clusters"] == 1)
        & np.isfinite(table.columns["cluster_x"])
        & np.isfinite(table.columns["cluster_y"])
    )
    if not np.any(one):
        return
    draw_hitmap(table, device, plots(kwargs, name), position)


def run(kwargs, position=None, slot=ONE, hits=None, *, detector=None):
    """The slice of one job: reconstruction.h5, from where its hits come from.

    `hits` is what the chain chose for this position: None for an experiment
    that declares no hits, whose table is that of the waveforms as always,
    or "signal", "charge" or "deposit".

    "signal": the table of trigger.h5 and digitizer.h5; with a position, of
    trigger.<position> and digitizer.<position>, and a position that left no
    trigger file leaves no file and {"events": 0} with its mark. Of a pixel
    device, its fired pixels are joined into clusters on the 2D array.

    "charge": the pixels of current.h5 whose net charge reaches
    charge_threshold_fC, joined as `table_from_charges` joins them; a
    position that left no current file leaves no file and {"events": 0}.

    "deposit": no waveform is read: the table is the pixels that the
    deposits of `detector` (defaulting to `position` when given, else `slot`)
    lie in, as `table_from_deposits` finds them."""
    name = "reconstruction" if position is None else f"reconstruction.{position}"
    suffix = "" if position is None else f".{position}"
    settings = (kwargs.get("_files") or {}).get("device")
    device = bdv.Detector(kwargs["det_name"], settings) if settings is not None else None
    if hits not in (None, "signal", "charge", "deposit"):
        raise ValueError(f"hits = {hits!r}: one of deposit, charge, signal")
    if hits == "deposit":
        deposits = read_deposits(output(kwargs, "deposit"))
        label = detector if detector is not None else (position if position is not None else slot)
        table = table_from_deposits(deposits, label, device)
        write_event_table(output(kwargs, name), table)
        _draw_pixel_hitmap(table, device, kwargs, name, position)
        return None
    if hits == "charge":
        currents = output(kwargs, f"current{suffix}")
        if (position is not None or (detector is not None and detector != ONE)) and not os.path.exists(currents):
            return {"events": 0}
        table = table_from_charges(
            read_currents(currents),
            device,
            float(kwargs["charge_threshold_fC"]) * FEMTOCOULOMB,
            float(kwargs["seed_charge_threshold_fC"]) * FEMTOCOULOMB,
        )
        write_event_table(output(kwargs, name), table)
        _draw_pixel_hitmap(table, device, kwargs, name, position)
        return None
    if position is not None and not os.path.exists(output(kwargs, f"trigger{suffix}")):
        return {"events": 0}
    table = reconstruct(
        output(kwargs, f"digitizer{suffix}"),
        output(kwargs, f"trigger{suffix}"),
        output(kwargs, name),
        float(kwargs["threshold"]),
        float(kwargs["amplitude_threshold"]),
        tuple(float(part) for part in kwargs["fractions"]),
        kwargs.get("edge"),
        device=device,
        pixels=hits == "signal" and device is not None and "resistive_layer" not in device.device_dict,
    )
    _draw_pixel_hitmap(table, device, kwargs, name, position)
    return None
