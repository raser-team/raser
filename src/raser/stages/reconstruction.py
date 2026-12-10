"""The reconstruction slice of a job: every event of its readout as one row.

Slice:        reconstruction, writes reconstruction.h5; with several
              positions reconstruction.<position> for each trigger.<position>
Needs:        trigger (the events recorded) and digitizer (their digitized
              waveforms), trigger.<position> and digitizer.<position> with positions
Options:      (from the reconstruction section of config.json)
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
from raser.core.digitizer.digital_waveforms import read_digitized, trace_volts
from raser.core.readout.waveforms import EventWaveforms
from raser.core.readout.waveforms import Waveforms
from raser.core.reconstruction.event_table import chosen_edges
from raser.core.reconstruction.event_table import empty_signal_event_table
from raser.core.reconstruction.event_table import event_table
from raser.core.reconstruction.event_table import write_event_table
from raser.core.reconstruction.pixel_clusters import table_from_deposits
from raser.core.trigger.job import read_triggered
from raser.lifecycle.experiment import ONE
from raser.stages.files import output

MILLIVOLT = 1.0e-3  # V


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


def tabulate(waveforms, source, path, threshold, amplitude_threshold, fractions, edge, *, device=None):
    """Write the table of the events of `waveforms`, read from `source`, into `path`.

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


def reconstruct(digitizer_path, trigger_path, path, threshold, amplitude_threshold, fractions, edge, *, device=None):
    """Write the table of the events of one job the trigger recorded into
    `path`, as `tabulate` does of their digitized waveforms.
    A trigger that recorded none of the events leaves an empty table and a note."""
    waveforms = recorded_waveforms(digitizer_path, trigger_path)
    if not waveforms.events:
        seen = read_triggered(trigger_path).events_seen
        print(f"{trigger_path}: the trigger recorded 0 of {seen} events: the event table is empty")
    return tabulate(waveforms, digitizer_path, path, threshold, amplitude_threshold, fractions, edge, device=device)


def run(kwargs, position=None, slot=ONE):
    """The slice of one job: reconstruction.h5 from trigger.h5 and digitizer.h5.

    With a position, the slice reconstruction.<position> on the files of
    trigger.<position> and digitizer.<position>; a position that left no
    trigger file leaves no file and {"events": 0} with its mark.

    With `hits` "deposit", no waveform is read: the table is the pixels of
    the slot `slot` that the deposits lie in, as `table_from_deposits`
    finds them, written to reconstruction.h5 as the table of the waveforms
    would be."""
    name = "reconstruction" if position is None else f"reconstruction.{position}"
    if kwargs.get("hits") == "deposit":
        deposit_device = bdv.Detector(kwargs["det_name"], kwargs["_files"]["device"])
        write_event_table(
            output(kwargs, name),
            table_from_deposits(read_deposits(output(kwargs, "deposit")), slot, deposit_device),
        )
        return None
    suffix = "" if position is None else f".{position}"
    if position is not None and not os.path.exists(output(kwargs, f"trigger{suffix}")):
        return {"events": 0}
    settings = (kwargs.get("_files") or {}).get("device")
    device = bdv.Detector(kwargs["det_name"], settings) if settings is not None else None
    reconstruct(
        output(kwargs, f"digitizer{suffix}"),
        output(kwargs, f"trigger{suffix}"),
        output(kwargs, name),
        float(kwargs["threshold"]),
        float(kwargs["amplitude_threshold"]),
        tuple(float(part) for part in kwargs["fractions"]),
        kwargs.get("edge"),
        device=device,
    )
    return None
