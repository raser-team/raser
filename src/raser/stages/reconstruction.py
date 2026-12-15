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
from raser.core.digitizer.digital_waveforms import read_digitized
from raser.core.trigger.job import read_triggered
from raser.core.reconstruction.event_table import reconstruct
from raser.core.reconstruction.event_table import write_event_table
from raser.core.reconstruction.pixel_clusters import draw_hitmap
from raser.core.reconstruction.pixel_clusters import table_from_charges
from raser.core.reconstruction.pixel_clusters import table_from_deposits
from raser.lifecycle.experiment import ONE
from raser.stages.files import output
from raser.stages.files import plots
from raser.stages.files import trigger_output

FEMTOCOULOMB = 1.0e-15  # C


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


def _position_option(kwargs, position, key) -> float:
    """The reconstruction threshold `key` [mV] of `position`, preferring
    reconstruction.<position>.<key> when given and not None."""
    if position is not None:
        own = kwargs.get(f"reconstruction.{position}.{key}")
        if own is not None:
            return float(own)
    shared = kwargs.get(f"reconstruction.{key}")
    return float(kwargs[key] if shared is None else shared)


def _has_input(kwargs, suffix, trigger_path):
    """Whether the trigger of a position recorded an event or its digitizer
    file holds one: a position with neither has nothing to reconstruct; one
    that recorded events missing from the digitizer file is still refused
    by `recorded_waveforms`."""
    if read_triggered(trigger_path).event.size:
        return True
    digitizer = output(kwargs, f"digitizer{suffix}")
    return os.path.exists(digitizer) and bool(read_digitized(digitizer, f"digitizer{suffix}").events)


def run(kwargs, position=None, slot=ONE, hits=None, *, detector=None):
    """The slice of one job: reconstruction.h5, from where its hits come from.

    `hits` is what the chain chose for this position: None for an experiment
    that declares no hits, whose table is that of the waveforms as always,
    or "signal", "charge" or "deposit".

    "signal": the table of trigger.h5 and digitizer.h5; with a position, of
    trigger.<position> and digitizer.<position>, and a position that left no
    trigger file, or whose trigger recorded no event of a digitizer file it
    lacks or that holds no event, leaves no file and {"events": 0} with its
    mark. Of a pixel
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
    trigger_path = trigger_output(kwargs, position)
    if position is not None and not os.path.exists(trigger_path):
        return {"events": 0}
    if position is not None and not _has_input(kwargs, suffix, trigger_path):
        return {"events": 0}
    table = reconstruct(
        output(kwargs, f"digitizer{suffix}"),
        trigger_path,
        output(kwargs, name),
        _position_option(kwargs, position, "threshold"),
        _position_option(kwargs, position, "amplitude_threshold"),
        tuple(float(part) for part in kwargs["fractions"]),
        kwargs.get("edge"),
        device=device,
        pixels=hits == "signal" and device is not None and "resistive_layer" not in device.device_dict,
        slot=f"digitizer{suffix}",
    )
    _draw_pixel_hitmap(table, device, kwargs, name, position)
    return None
