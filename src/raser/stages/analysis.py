"""The analysis, the last stage of the chain: the results of the points of an
experiment, from what its jobs left in their nodes."""

from __future__ import annotations

import json
import math
from functools import partial
from pathlib import Path
from typing import IO
from typing import Any
from typing import cast

import h5py
import numpy as np

from raser.core.analysis import plots
from raser.core.analysis.across_points import write_points
from raser.core.analysis.across_points import write_signals
from raser.core.analysis.collection import efficiency_spread
from raser.core.analysis.collection import energy_resolution
from raser.core.analysis.collection import event_collection
from raser.core.analysis.drift_losses import losses_by_depth
from raser.core.analysis.drift_losses import merged_losses
from raser.core.analysis.pairs import code_level
from raser.core.analysis.pairs import event_rate
from raser.core.analysis.pairs import false_hit_probability
from raser.core.analysis.pairs import pair_timing as _core_pair_timing
from raser.core.analysis.pixel_position import write_pixel_position as _core_write_pixel_position
from raser.core.analysis.resolution import TooFewValues
from raser.core.analysis.signals import energy_spread
from raser.core.analysis.strip_position import write_strip_position as _core_write_strip_position
from raser.core.analysis.timing import check_table_settings
from raser.core.analysis.timing import event_times as _core_event_times
from raser.core.analysis.timing import point_resolution as _core_point_resolution
from raser.core.analysis.timing import read_signal_table
from raser.core.analysis.timing import summarize_deposits
from raser.core.analysis.timing import table_setting
from raser.core.analysis.timing import time_widths
from raser.core.analysis.waveform_distributions import write_waveform_distributions as _core_write_waveform_distributions
from raser.core.current.drift_steps import drift_steps_path
from raser.core.current.drift_steps import read_drift_steps
from raser.core.deposit.deposits import drifted
from raser.core.deposit.deposits import hits_slot
from raser.core.deposit.deposits import normalization
from raser.core.deposit.deposits import read_deposits
from raser.core.device.build_device import Detector
from raser.core.reconstruction.event_table import constant_fractions
from raser.core.trigger.coincidence import parse_require
from raser.core.trigger.conditions import _validate_channel
from raser.core.digitizer.digital_waveforms import read_digitized
from raser.core.trigger.draw import draw_trigger_amplitude
from raser.core.trigger.draw import split_amplitudes
from raser.core.trigger.job import read_trigger_stages
from raser.core.trigger.job import read_triggered
from raser.lifecycle import nodes
from raser.lifecycle import workflow
from raser.lifecycle.nodes import node_dir
from raser.lifecycle.workflow import batches
from raser.lifecycle.workflow import complete_points
from raser.lifecycle.workflow import jobs_of_points
from raser.lifecycle.workflow import set_apart
from raser.supports.components import component_directory
from raser.supports.paths import project_root_context


def components_of(jobs, name: str) -> dict[str, Any]:
    """The component files every job of the point read, from its deposit node.
    Two jobs that read different components are an error: an analysis takes the
    jobs of one setup."""
    if not jobs:
        raise ValueError(f"{name}: no jobs to analyse")
    found = None
    first = None
    for experiment, chain in jobs:
        folder = nodes.node_dir(experiment, "deposit", chain["deposit"])
        components = nodes.read(folder)["inputs"]["components"]
        if found is None:
            found, first = components, folder
        elif components != found:
            raise ValueError(
                f"{first} and {folder}: the jobs of {name} read different components; "
                "an analysis takes the jobs of one setup"
            )
    assert found is not None
    return found

# The form of result.json, an input of the analysis node: a node of another
# form is not the node of the point, and the point is analysed anew.
# 2: a constant-fraction time is under the key of its fraction (event.cfd_label).
# 3: the efficiency is over the pairs that entered the drift; collection.left_out.
# 4..6: historical forms on separate L42 (4: WaveformStatistics) and S+B (4..6) branches.
# 7: combined L42 WaveformStatistics/strip-position and S+B positive-energy timing/windows/false_hits/event_rates.
# 8: combined L42 + S+B + L83: adds multi-position trigger_stages, trigger_stages.h5, and noise_and_noise_hz.
# 9: a form that left out Landau fits it rated not credible; withdrawn, its nodes are not used.
# 10: a Landau fit says `attempted`, `converged` and its `diagnostics`; every converged fit gives its
#     parameters with their errors, `mpv_error` among them; 20 values are no longer needed.
# 11: `spatial_resolution` of a device read out pixel by pixel: the residuals of its clusters in x and y.
# 12: `drift_losses` of a point whose jobs hold a step record (drift_steps.h5): the carriers
#     lost on their drift, by group and by depth; the picture drift_loss_depth only when `loss`
#     is not "none" and some carriers are lost.
# 13: single-position (and base) points take collection efficiency from every job's currents
#     (including jobs without a reconstruction table), require recorded trigger files, and
#     write `drift_losses` even when no event triggered.
# 14: each position of an edge trigger draws `trigger_amplitude` over all jobs of the point.
# 15: `equivalent_noise_charge` of a point with noise; every other key keeps its value of 14.
# 16 was the multi-position form paired with 15.
# 17: strip capacitances from the readout circuit, also for points without noise.
# POSITIONS_FORM (= RESULT_FORM + 1 = 18): multi-position points written by `write_point`
#     additionally sum each position's own deposited energy and index `trigger_stages.trigger.level_V`
#     by job (invalidating both historical form 12 and form 13 multi-position nodes).
#     Lazily pre-screened timeres runs keep the same form because their upstream current/readout/digitizer
#     node IDs already differ from unscreened runs; their result.json additionally records top-level
#     `pre_screened`, per-slot `pre_screened_by` / `pre_screened_skipped` on `positions.<slot>`,
#     `trigger_stages.single_trigger.<slot>`, `timing.false_hits.<other>`, and
#     `timing.event_rates.positions.<slot>`, with `null` for unmeasured single-channel fields
#     (`false_hits.<other>.candidates` / `expected` plus upper bounds, and
#     `event_rates.positions.<slot>.S_hz` / `noise_share`).
RESULT_FORM = 17
POSITIONS_FORM = RESULT_FORM + 1


def positions(jobs):
    """The positions of the jobs: the part after the dot of their slices
    current.p, sorted; [] for jobs whose chain has one position. Jobs that
    all ended before their currents, as those that recorded no event, have
    no node of them: their positions are those of the slices config.json of
    their experiment chooses, so that a point without events keeps them.

    jobs : (experiment folder, slice -> node) pairs, as lifecycle hands them out.
    """
    names = {name for _, job_nodes in jobs for name in job_nodes}
    if not any(name.split(".")[0] == "current" for name in names):
        root = Path(jobs[0][0])
        flow = workflow.WORKFLOWS[json.loads((root / "config.json").read_text())["workflow"]]
        with (
            project_root_context(workflow.active_project_root(flow, root)),
            component_directory(root),
        ):
            names = {
                piece.name
                for piece in workflow.of_run(
                    flow, workflow.read_config(flow, root).get("set", {})
                ).slices
            }
    return sorted(name.split(".", 1)[1] for name in names if name.startswith("current."))


def slice_name(name, position):
    """The slice `name` of `position` ("current.a"), or `name` itself for a
    chain with one position."""
    return name if position is None else f"{name}.{position}"


def slice_file(experiment, job_nodes, name):
    """Path of the file of the slice `name` ("deposit", "current",
    "readout") of a job: in the node of the slice.

    experiment, job_nodes : a job as lifecycle hands it out, the experiment
        folder and the node of each of its slices.
    """
    # a slice after one that ended the job has no node: its file is not there
    return node_dir(experiment, name.split(".")[0], job_nodes.get(name, "none")) / f"{name}.h5"


def trigger_file(experiment, job_nodes, position=None):
    """Require the file of a per-position or shared trigger node.
    A job that ended upstream has no trigger node and returns None."""
    name = slice_name("trigger", position)
    node = name if name in job_nodes else "trigger"
    if node not in job_nodes:
        return None
    path = node_dir(experiment, "trigger", job_nodes[node]) / f"{name}.h5"
    if not path.is_file():
        raise FileNotFoundError(f"{path}: missing file of the recorded {node} node")
    return path


def job_file(experiment, job_nodes, name, *, deposits=None):
    """Path of the file `name` ("current", "readout", "current.<position>",
    ...) of a job, or None when the job, or that position of the job,
    recorded no event: it has a deposits file without events for it and
    nothing after it.

    Of a slice of a position, a missing file is an error when the slice's
    node records events, or when the deposit node kept its node.json and the
    slice has no node record; of `current.<position>` the deposits decide
    even when its node records no event: an event `drifted` gives for the
    position needs the file. Of a later slice of a position, a node that
    records no event has no file; without a record, an event that hits the
    position (`hits_slot`) needs it.

    deposits : the Deposits of the job's deposit.h5, when the caller has
               read them already; otherwise the file is read when `name` is
               missing.
    """
    path = slice_file(experiment, job_nodes, name)
    if path.exists():
        return path
    deposit_path = slice_file(experiment, job_nodes, "deposit")
    if deposits is None:
        deposits = read_deposits(str(deposit_path))
    recorded = len(deposits.events)
    if not recorded:
        return None
    stage, sep, position = name.partition(".")
    if not sep:
        raise FileNotFoundError(f"{path}: the job recorded {recorded} events but left no {name} file")
    node = job_nodes.get(name)
    if node is not None:
        folder = node_dir(experiment, stage, node)
        if (folder / "node.json").is_file():
            events_note = nodes.read(folder).get("notes", {}).get("events")
            if events_note == 0 and stage != "current":
                return None
            if events_note not in (None, 0):
                raise FileNotFoundError(f"{path}: the job recorded {recorded} events but left no {name} file")
        elif (deposit_path.parent / "node.json").is_file():
            raise FileNotFoundError(f"{path}: the job recorded {recorded} events but left no {name} file")
    if stage == "current":
        at_position = len(drifted(deposits, position))
    else:
        at_position = sum(1 for event in deposits.events if hits_slot(deposits, event, position))
    if at_position:
        raise FileNotFoundError(
            f"{path}: the job recorded {at_position} events for {position} but left no {name} file"
        )
    return None


def device_of(experiment, job_nodes, position):
    """The Detector the job of `position` was read out with, from the device
    files its deposit node recorded.

    The `current` node of the position names the field it reads and with it
    the device-table slot: "field.<slot>" is that slot's device file, even
    when only one device remains in the deposit record; the unsuffixed
    "field" of a chain of one device is the deposit node's single device
    file, whether it sits under "device" or under the one reference slot of
    a setup. A deposit node that names no device, or several, for an
    unsuffixed field is an error, so is a suffix that is not one of the
    device files. Raises FileNotFoundError for a job that kept no deposit
    node, as a table built outside the chain."""
    record = slice_file(experiment, job_nodes, "deposit").parent / "node.json"
    if not record.is_file():
        raise FileNotFoundError(f"{record}: missing deposit node.json")
    body = json.loads(record.read_text(encoding="utf-8"))
    inputs = body.get("inputs") if isinstance(body, dict) else None
    components = inputs.get("components") if isinstance(inputs, dict) else None
    if not isinstance(components, dict):
        raise ValueError(f"{record}: missing inputs.components")
    devices = _device_files(components)
    slot = field_slot(experiment, job_nodes, position)
    if slot is None:
        if len(devices) != 1:
            raise ValueError(
                f"{record}: the field of {_where(position)} names no device slot, "
                f"and the deposit node has {len(devices)} device files {sorted(devices)}"
            )
        definition = next(iter(devices.values()))
    elif slot not in devices:
        raise ValueError(
            f"{record}: {_where(position)} is read out at the slot {slot!r}, "
            f"which is not one of the device files {sorted(devices)}"
        )
    else:
        definition = devices[slot]
    if not isinstance(definition, dict) or "det_name" not in definition:
        raise ValueError(f"{record}: the device of {_where(position)} has no det_name: {definition!r}")
    return Detector(str(record), definition)


def _device_files(components):
    """The device files of a deposit node's components, by slot: a setup of
    several devices records {"device": {...}} under each slot name, the one
    tested device of a chain is the device file itself under "device"."""
    devices = {}
    for name, block in components.items():
        if not isinstance(block, dict):
            continue
        if isinstance(block.get("device"), dict):
            devices[name] = block["device"]
        elif name == "device" and "det_name" in block:
            devices[name] = block
    return devices


def _slice_pre_screening(experiment, job_nodes, position: str) -> tuple[str | None, int]:
    """Read (pre_screened_by, pre_screened_skipped) recorded on current.<position>."""
    name = slice_name("current", position)
    cur_path = slice_file(experiment, job_nodes, name)
    if cur_path.is_file():
        with h5py.File(str(cur_path), "r") as file:
            if "pre_screened_by" in file.attrs:
                return (
                    str(file.attrs["pre_screened_by"]),
                    int(file.attrs.get("pre_screened_skipped", 0)),
                )
    record = cur_path.parent / "node.json"
    if record.is_file():
        notes = json.loads(record.read_text(encoding="utf-8")).get("notes") or {}
        if "pre_screened_by" in notes:
            return (
                str(notes["pre_screened_by"]),
                int(notes.get("pre_screened_skipped", 0)),
            )
    return None, 0


def _pre_screened_of(jobs, found: list[str]) -> dict[str, tuple[str, int]]:
    """Pre-screening metadata across the jobs of a point: position -> (by, total_skipped)."""
    screened: dict[str, tuple[str, int]] = {}
    for position in found:
        name = slice_name("current", position)
        modes: set[str | None] = set()
        total_skipped = 0
        for experiment, job_nodes in jobs:
            if name not in job_nodes:
                continue
            cur_path = slice_file(experiment, job_nodes, name)
            if not cur_path.is_file() and not (cur_path.parent / "node.json").is_file():
                continue
            by, skipped = _slice_pre_screening(experiment, job_nodes, position)
            modes.add(by)
            total_skipped += skipped
        if len(modes) > 1:
            raise ValueError(
                f"{_where(position)}: its jobs mix pre-screened and unscreened currents: "
                f"{sorted(modes, key=str)}"
            )
        if modes:
            only = next(iter(modes))
            if only is not None:
                screened[position] = (only, total_skipped)
    return screened


def field_slot(experiment, job_nodes, position):
    """The device-table slot the field of `position` reads, from the upstream
    of its current node; None for a chain of one device, whose field is
    "field" without a slot suffix."""
    record = slice_file(experiment, job_nodes, slice_name("current", position)).parent / "node.json"
    if not record.is_file():
        raise ValueError(
            f"{record}: {_where(position)} kept no current node, so the slot of its field is not recorded"
        )
    upstream = json.loads(record.read_text(encoding="utf-8"))["inputs"]["upstream"]
    fields = [name for name in upstream if name == "field" or name.startswith("field.")]
    if len(fields) > 1 and position is not None:
        screener, _ = _slice_pre_screening(experiment, job_nodes, position)
        if screener is not None and screener != position:
            screener_slot = field_slot(experiment, job_nodes, screener)
            if screener_slot is not None:
                fields = [name for name in fields if name != f"field.{screener_slot}"]
    if len(fields) != 1:
        raise ValueError(f"{record}: {_where(position)} reads {sorted(fields)} for its field, not one")
    field = fields[0]
    return None if field == "field" else field.split(".", 1)[1]


def _where(position):
    """The point the messages name: the position, or the chain of one."""
    return "the point" if position is None else f"the point {position!r}"


def _resolve_device(tables, position: str | None) -> Detector:
    found: tuple[str, Detector] | None = None
    for _, experiment, job_nodes, _ in tables:
        device = device_of(experiment, job_nodes, position)
        encoded = json.dumps(device.device_dict, sort_keys=True)
        if found is not None and encoded != found[0]:
            raise ValueError("the jobs of the point have different detector definitions")
        found = (encoded, device)

    assert found is not None
    return found[1]


def _optional_device(experiment, job_nodes, position) -> Detector | None:
    """The Detector of `position` when the job kept a deposit node.json, or
    None for a table built outside the chain."""
    record = slice_file(experiment, job_nodes, "deposit").parent / "node.json"
    if not record.is_file():
        return None
    return device_of(experiment, job_nodes, position)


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
    for place, (experiment, job_nodes) in enumerate(jobs):
        path = job_file(experiment, job_nodes, name)
        if path is None:
            continue
        table = read_signal_table(path, f"job {place} in {experiment}")
        tables.append((place, experiment, job_nodes, table))
    check_table_settings(
        [(f"job {place} in {experiment}", table) for place, experiment, _, table in tables]
    )
    return tables


def _current_tables(tables, position=None):
    """The current file of the job of each table of `point_tables`, with the
    table. A job with a reconstruction table that left no current file is an
    error: `job_file` gives None for it only when it recorded no event there."""
    name = slice_name("current", position)
    for _, experiment, job_nodes, table in tables:
        path = job_file(experiment, job_nodes, name)
        if path is None:
            raise FileNotFoundError(
                f"{slice_file(experiment, job_nodes, name)}: the job has a reconstruction table "
                f"but left no {name} file"
            )
        yield path, table


def job_currents(jobs, tables, position=None):
    """The currents of every job of a point, for the efficiency, whether its
    trigger recorded an event or not: (current file, its reconstruction table
    or None) of each job that left a current file of `position`, and the
    deposit.h5 of those jobs in the same order. A job that recorded events
    there but left no current file is an error (`job_file`).

    jobs   : (experiment folder, slice -> node) pairs, as lifecycle hands them out
    tables : what `point_tables` gives for these jobs and `position`
    """
    name = slice_name("current", position)
    table_of = {place: table for place, _, _, table in tables}
    currents, deposit_paths = [], []
    for place, (experiment, job_nodes) in enumerate(jobs):
        path = job_file(experiment, job_nodes, name)
        if path is None:
            continue
        currents.append((path, table_of.get(place)))
        deposit_paths.append(slice_file(experiment, job_nodes, "deposit"))
    return currents, deposit_paths


def deposit_summaries(jobs, found):
    """What `summarize_deposits` gives of the deposit.h5 of each job, in the
    order of `jobs`, at the positions `found` ([None] for a chain of one):
    each file is read once for the whole point."""
    return [summarize_deposits(slice_file(experiment, job_nodes, "deposit"), found) for experiment, job_nodes in jobs]


def _digitizer_files(tables, position):
    """The digitizer file of `position` of the job of each table; None for
    a chain of one, whose times read no digitizer file."""
    if position is None:
        return None
    return [slice_file(experiment, job_nodes, f"digitizer.{position}") for _, experiment, job_nodes, _ in tables]


def _timing_entries(tables, summary_of):
    """The entries of `event_times`; `summary_of` gives the DepositSummary
    of the job at a place in `jobs`, asked only for a table with rows."""
    return [
        (place, f"job {place} in {experiment}", partial(summary_of, place), table)
        for place, experiment, _, table in tables
    ]


def _strip_entries(tables):
    return [
        (f"{experiment} {job_nodes}", slice_file(experiment, job_nodes, "deposit"), table)
        for _, experiment, job_nodes, table in tables
    ]


def point_resolution(jobs):
    """Time resolution of one point over the finished `jobs`. Only a job
    whose table has rows has its deposit.h5 read, after its table is checked."""

    def summary_of(place):
        experiment, job_nodes = jobs[place]
        return summarize_deposits(slice_file(experiment, job_nodes, "deposit"), [None])

    return _core_point_resolution(_timing_entries(point_tables(jobs), summary_of))


def write_strip_position(result, tables, pictures, position=None):
    """Resolve the position's Detector from its deposit node and delegate
    strip spatial-resolution fitting and plotting to core/analysis."""
    if not tables:
        return
    if any(table.hits != "signal" for _, _, _, table in tables):
        return
    device = _optional_device(tables[0][1], tables[0][2], position)
    _core_write_strip_position(result, _strip_entries(tables), device, pictures, position=position)


def write_pixel_position(result, tables, pictures, position=None):
    """Resolve the Detector the jobs of the point share from their deposit
    nodes and delegate the pixel residuals, maps and plotting to
    core/analysis. Jobs of different detector definitions are an error; a
    job that kept no deposit node.json, as a table built outside the chain,
    leaves the point without a pixel position."""
    if not tables:
        return
    if any(table.hits != "signal" for _, _, _, table in tables):
        return
    for _, experiment, job_nodes, _ in tables:
        if not (slice_file(experiment, job_nodes, "deposit").parent / "node.json").is_file():
            return
    device = _resolve_device(tables, position)
    _core_write_pixel_position(result, _strip_entries(tables), device, pictures, position=position)


def _strip_capacitance(file):
    """Capacitances [pF] used in the readout circuit of a row of strips."""
    if "device_circuit" not in file.attrs:
        return None
    circuit = json.loads(file.attrs["device_circuit"])
    between = circuit.get("between_electrodes")
    if between is None:
        return None
    total = circuit["junction_capacitance"]["farad"]
    # Each entry already refers to one neighbour at that distance.
    neighbours = between["farad"]
    coupling = circuit["coupling_capacitance"]
    return {
        "total": {name: farad * 1e12 for name, farad in total.items()},
        "nearest_neighbour": neighbours[0] * 1e12 if neighbours else None,
        "ac_coupling": coupling["farad"] * 1e12 if coupling is not None else None,
    }


def write_enc(result, jobs, position=None):
    """Add `equivalent_noise_charge` [electrons] to `result`: by electrode,
    that of a charge put on it within one time bin. The jobs of a point
    differ only in the length of their record, and one too short for the
    pulse to peak gives too large a value: the smallest is taken, None where
    the charge moves the output in no job. Without noise or behind a
    resistive layer the files have no ENC. A strip row also contributes its
    capacitances [pF], which must agree across jobs at this position."""
    name = slice_name("readout", position)
    smallest: dict[str, float] = {}
    capacitance = None
    for experiment, job_nodes in jobs:
        path = job_file(experiment, job_nodes, name) if name in job_nodes else None
        if path is None:
            continue
        with h5py.File(path, "r") as file:
            values = _strip_capacitance(file)
            if values is not None:
                if capacitance is not None and values != capacitance:
                    raise ValueError(
                        f"{path}: strip capacitances differ between jobs of the point"
                    )
                capacitance = values
            if "enc_injection" not in file:
                continue
            for electrode, value in zip(file.attrs["electrodes"].tolist(), file["enc_injection"][()]):
                smallest[electrode] = float(np.fmin(smallest.get(electrode, math.nan), value))
    if capacitance is not None:
        result["strip_capacitance_pF"] = capacitance
    if smallest:
        result["equivalent_noise_charge"] = {
            electrode: None if math.isnan(value) else value for electrode, value in smallest.items()
        }


# bins of depth of the loss figure, over the thickness of the device
LOSS_DEPTH_BINS = 50


def write_drift_losses(result, tables, pictures, position=None):
    """Add "drift_losses" to `result` and draw `drift_loss_depth` in
    `pictures`, from the step records (drift_steps.h5) the current nodes of
    the jobs of the point hold.

    Nothing is added or drawn when no job holds a record: the jobs ran
    without current.record_steps. Jobs of which some hold a record and some
    do not, or whose records differ in `loss` or `mode`, are an error; so
    the loss is named as the records name it and never read off a part of
    the point.
    """
    name = slice_name("current", position)
    paths = []
    for _, experiment, job_nodes, _ in tables:
        currents = job_file(experiment, job_nodes, name)
        if currents is not None:
            paths.append(Path(drift_steps_path(currents)))
    held = [path for path in paths if path.is_file()]
    if not held:
        return
    if len(held) != len(paths):
        lacking = sorted(str(path) for path in paths if not path.is_file())
        raise ValueError(
            f"{_where(position)}: {len(held)} of its {len(paths)} jobs hold a step record, "
            f"{lacking[0]} is not there: its jobs did not all run with current.record_steps"
        )
    records = [read_drift_steps(path) for path in held]
    kinds = sorted({(record.loss, record.mode) for record in records})
    if len(kinds) != 1:
        raise ValueError(f"{_where(position)}: its step records differ in loss and mode: {kinds}")
    (loss, mode), = kinds
    edges = np.linspace(0.0, float(_resolve_device(tables, position).l_z), LOSS_DEPTH_BINS + 1)
    losses = merged_losses(losses_by_depth(record, edges) for record in records)
    entry: dict[str, Any] = {"loss": loss, "mode": mode, "clusters": sum(len(record) for record in records)}
    for group, found in losses.items():
        entry[group] = {key: found[key] for key in ("clusters", "set_off", "lost", "lost_outside")}
        if found["set_off"] > 0:
            entry[group]["lost_fraction"] = found["lost"] / found["set_off"]
    result["drift_losses"] = entry
    if loss != "none" and sum(found["lost"] for found in losses.values()) > 0:
        plots.draw_loss_depth(losses, edges, loss, pictures)


# what the false hits read of a digitizer file that drew noise
_DIGITIZED = (
    "sampling_period",
    "noise_count",
    "noise_correlation",
    "noise_baseline_rms_V",
    "pre_window",
    "electrodes",
    "pulse_edge",
    "ideal",
    "bits",
    "lsb_V",
    "offset_V",
)


def windows(experiment, job_nodes, position, truth):
    """Of the digitizer file of a position of one job, whose deposits give
    `truth` there (what `hit_times` gives): event -> (miss,
    samples of the window), and what the false hits take of its noise (None
    for a file that drew no noise, which has no B): sigma, the rms [V] of
    the noise of each electrode; correlation and baseline_rms, for each
    window length [samples], the correlation of neighbouring samples and
    the rms [V] of the mean of the baseline of each electrode; period [s];
    baseline, the samples of pre_window, as the reconstruction counts them;
    electrodes, pulse_edge, and bits, lsb and offset [V] of the codes
    (lsb None for an ideal digitizer)."""
    path = slice_file(experiment, job_nodes, f"digitizer.{position}")
    with h5py.File(str(path), "r") as file:
        found = {
            int(event): (bool(np.isnan(truth[event])), int(count))
            for event, count in zip(file["event"][()], file["count"][()])
        }
        if "noise_rms_V" not in file.attrs:
            return found, None
        attrs = file.attrs
        missing = [key for key in _DIGITIZED if key not in attrs]
        if missing:
            raise ValueError(f"{path} has no attribute {', '.join(missing)}: run its digitizer again")
        period = float(attrs["sampling_period"])
        counts = attrs["noise_count"].tolist()
        ideal = bool(attrs["ideal"])
        if ideal and not (int(attrs["bits"]) == 0 and np.isnan(attrs["lsb_V"]) and np.isnan(attrs["offset_V"])):
            raise ValueError(f"{path} is ideal with bits, lsb_V, offset_V not 0, NaN, NaN")
        return found, {
            "sigma": attrs["noise_rms_V"][()],
            "correlation": dict(zip(counts, attrs["noise_correlation"][()])),
            "baseline_rms": dict(zip(counts, attrs["noise_baseline_rms_V"][()])),
            "period": period,
            "baseline": math.floor(float(attrs["pre_window"]) / period * (1 + 1e-12)),
            "electrodes": [str(name) for name in attrs["electrodes"]],
            "pulse_edge": [str(edge) for edge in attrs["pulse_edge"]],
            "bits": None if ideal else int(attrs["bits"]),
            "lsb": None if ideal else float(attrs["lsb_V"]),
            "offset": None if ideal else float(attrs["offset_V"]),
        }


def draw_trigger_amplitudes(tables, position, folder):
    """Draw `trigger_amplitude` of `position` over every job of the point: the
    amplitude (towards the slope) of the source electrode of each stored
    window of its digitizer files, recorded or discarded by its edge
    trigger, 60 bins, with the levels of the jobs. A point whose trigger of
    the position is not an edge, or with no trigger node, draws nothing.
    Jobs triggered on different sources or slopes are a ValueError."""
    recorded_V: list[float] = []
    discarded_V: list[float] = []
    levels: list[float] = []
    edge = None
    for _, experiment, job_nodes, _ in tables:
        path = trigger_file(experiment, job_nodes, position)
        if path is None:
            continue
        with h5py.File(str(path), "r") as file:
            attrs = dict(file.attrs)
        if attrs.get("mode") != "edge":
            return None
        this = (str(attrs["source"]), str(attrs["slope"]))
        if edge is not None and this != edge:
            raise ValueError(f"the jobs of {position} were triggered on {edge} and {this}")
        edge = this
        place = int(_validate_channel(edge[0], f"{path}: source")[2:]) - 1
        recorded = set(read_triggered(path).event.tolist())
        name = f"digitizer.{position}"
        digitized = read_digitized(slice_file(experiment, job_nodes, name), name)
        kept, dropped = split_amplitudes(digitized, place, edge[1], recorded)
        recorded_V += kept
        discarded_V += dropped
        levels.append(float(attrs["level_V"]))
    if edge is None or not (recorded_V or discarded_V):
        return None
    return draw_trigger_amplitude(folder, [(edge[0], recorded_V, discarded_V, levels)], bins=60)


def coincidence_of(jobs, found):
    """The logic expression and the coincidence window [s] (None without one)
    the trigger recorded the windows of the positions `found` with: those of
    the trigger device, from the attributes of its files; with each position
    triggered by its own oscilloscope, all of them in the same window. Jobs
    whose files say otherwise than the first are a ValueError."""
    settings: set[tuple[str, float | None]] = set()
    for experiment, job_nodes in jobs:
        path = trigger_file(experiment, job_nodes, found[0])
        if path is None:
            continue
        with h5py.File(str(path), "r") as file:
            if file.attrs.get("mode") != "coincidence":
                settings.add(("all", None))
                continue
            width = float(file.attrs["coincidence_window_s"])
            settings.add((str(file.attrs["require"]), None if np.isnan(width) else width))
    if len(settings) > 1:
        raise ValueError(f"the jobs of the point were triggered differently: {sorted(settings, key=str)}")
    if not settings:
        return parse_require("all", found), None
    require, window = settings.pop()
    return parse_require(require, found), window


def trigger_of(experiment, job_nodes, position, noise, *, in_require: bool = True):
    """What `false_hit_probability` takes of the trigger of a position of one
    job, and its level [V] (None without one): None without a trigger node or
    for a coincidence slot outside `require`, "all", ("edge", electrode, what
    `code_level` gives), or ("coincidence", what `code_level` gives). A
    pattern, an edge not the pulse_edge of its electrode, or a missing
    attribute is an error."""
    path = trigger_file(experiment, job_nodes, position)
    if path is None:
        return None, None
    with h5py.File(str(path), "r") as file:
        attrs = dict(file.attrs)
    if "mode" not in attrs:
        raise ValueError(f"{path} has no attribute mode: run its trigger again")
    mode = str(attrs["mode"])
    if mode == "coincidence":
        if not in_require:
            return None, None
        for key in ("slope", "level_V"):
            if key not in attrs:
                raise ValueError(f"{path} has no attribute {key}")
        slope, level = str(attrs["slope"]), float(attrs["level_V"])
        if not np.isfinite(level):
            raise ValueError(
                f"{path} has no trigger level: its source electrode had no waveform"
            )
        for name, edge in zip(noise["electrodes"], noise["pulse_edge"]):
            if slope != edge:
                raise ValueError(
                    f"{path}: a {slope} trigger on {name}, whose pulses are "
                    f"{edge}: the false hits are not computed"
                )
        return (
            "coincidence",
            code_level(level, slope, noise["bits"], noise["lsb"], noise["offset"]),
        ), level
    if "source" not in attrs:
        raise ValueError(f"{path} has no attribute source: run its trigger again")
    source = str(attrs["source"])
    if mode == "all":
        if source:
            raise ValueError(f"{path}: an all trigger with the source {source}")
        return "all", None
    if mode != "edge":
        raise ValueError(f"{path}: the false hits of a {mode} trigger are not computed")
    for key in ("slope", "level_V"):
        if key not in attrs:
            raise ValueError(f"{path} has no attribute {key}")
    place = int(_validate_channel(source, f"{path}: source")[2:]) - 1
    if place >= len(noise["electrodes"]):
        raise ValueError(f"{path}: the source {source} of {len(noise['electrodes'])} electrodes")
    slope, level = str(attrs["slope"]), float(attrs["level_V"])
    if not np.isfinite(level):
        raise ValueError(
            f"{path} has no trigger level: its source electrode had no waveform"
        )
    if slope != noise["pulse_edge"][place]:
        raise ValueError(
            f"{path}: a {slope} trigger on {noise['electrodes'][place]}, whose pulses are "
            f"{noise['pulse_edge'][place]}: the false hits are not computed"
        )
    return (
        "edge",
        place,
        code_level(level, slope, noise["bits"], noise["lsb"], noise["offset"]),
    ), level


def _effective_fraction(samples):
    """Weight by equivalent source decays when different jobs used different blocks."""
    if not samples:
        return 1.0
    if any(n > 0 and not 0 < p <= 1 for n, p in samples):
        raise ValueError("generated events require a positive source probability in (0, 1]")
    if len({f for _, f in samples}) == 1:
        return samples[0][1]
    total = sum(n for n, _ in samples)
    if not total:
        return 0.0
    return total / math.fsum(n / f for n, f in samples if n)


def rate_of_events(jobs):
    """Of the deposits of the jobs: what `event_rate` gives, from the source
    the node of the deposits of the first job was made with and the events
    generated by all (None for a source without an activity), and the events
    recorded by all."""
    generated, recorded = 0, 0
    samples = []
    for experiment, job_nodes in jobs:
        with h5py.File(str(slice_file(experiment, job_nodes, "deposit")), "r") as file:
            count = int(file.attrs["generated_events"])
            generated += count
            recorded += int(file.attrs["recorded_events"])
            samples.append((count, normalization(file.attrs)[1]))
    fraction = _effective_fraction(samples)
    experiment, job_nodes = jobs[0]
    source = nodes.read(node_dir(experiment, "deposit", job_nodes["deposit"]))
    return event_rate(source["inputs"]["components"]["source"], generated, fraction), recorded


def pair_timing(jobs, times, amplitudes, folder, summaries, *, pre_screened=None):
    """What `core.analysis.pairs.pair_timing` gives for the events selected
    at every position of a point, read from the digitizer files of its jobs,
    and the picture pair_time_difference_<a>_<b> of each pair in `folder`.

    jobs   : (experiment folder, slice -> node) pairs, as lifecycle hands them out
    times  : position -> what `event_times` gives for its selected events
    amplitudes : position -> the amplitude threshold [V] of its selection
    summaries  : what `deposit_summaries` gives of `jobs` at every position
    pre_screened : optional position -> (by_position, skipped_count) mapping for
               lazily pre-screened positions
    """
    found = sorted(times)
    trigger_logic = coincidence_of(jobs, found)
    require, _ = trigger_logic
    noise: dict[str, dict] = {}
    probabilities: dict[str, dict] = {}
    levels: dict[str, dict] = {}
    for position in found:
        noise[position], probabilities[position], levels[position] = {}, {}, {}
        in_require = position in require.names()
        for place, (experiment, job_nodes) in enumerate(jobs):
            if not slice_file(experiment, job_nodes, f"digitizer.{position}").exists():
                continue
            window, drawn = windows(experiment, job_nodes, position, summaries[place].earliest[position])
            if drawn is not None:
                trigger, level = trigger_of(
                    experiment, job_nodes, position, drawn, in_require=in_require
                )
                levels[position][place] = (
                    amplitudes[position] if level is None else level
                )
                selected_probs = {
                    count: false_hit_probability(
                        (drawn["sigma"], rho, drawn["baseline_rms"][count]),
                        count,
                        drawn["baseline"],
                        amplitudes[position],
                        None,
                    )
                    for count, rho in drawn["correlation"].items()
                }
                opened_probs = (
                    selected_probs
                    if trigger is None
                    else {
                        count: false_hit_probability(
                            (drawn["sigma"], rho, drawn["baseline_rms"][count]),
                            count,
                            drawn["baseline"],
                            amplitudes[position],
                            trigger,
                        )
                        for count, rho in drawn["correlation"].items()
                    }
                )
                probabilities[position][place] = (
                    opened_probs,
                    selected_probs,
                    drawn["period"],
                )
            for event, flag_and_length in window.items():
                noise[position][(place, event)] = flag_and_length
    selected = {
        position: {
            (int(job), int(event)): row
            for row, (job, event) in enumerate(
                zip(times[position]["job"], times[position]["event"])
            )
        }
        for position in found
    }
    per_event, recorded = rate_of_events(jobs)
    deposit_hits = (
        {
            pos: {
                (place, int(event))
                for place, summary in enumerate(summaries)
                for event, t in summary.earliest[pos].items()
                if not np.isnan(t)
            }
            for pos in pre_screened
        }
        if pre_screened
        else None
    )
    result, differences = _core_pair_timing(
        times,
        selected,
        noise,
        probabilities,
        levels,
        per_event,
        recorded,
        trigger_logic,
        pre_screened=pre_screened,
        deposit_hits=deposit_hits,
    )
    for pair, (values, signal) in differences.items():
        plots.draw_pair_differences(
            pair, values, signal, result["differences"][pair], folder
        )
    return result


def _point_result(jobs, tables, position, events_path, pictures, summaries, *, pre_screened=None):
    """The result of one position of a point and what it has no result of for
    too few events.

    jobs        : (experiment folder, slice -> node) pairs of the point
    tables      : what `point_tables` gives of the jobs at `position`
    position    : the position whose slices current.<position> and
                  reconstruction.<position> are read; None for a chain of one
    events_path : the file the events of the selected events go to
    pictures    : the folder of the plots
    summaries   : what `deposit_summaries` gives of the jobs of the point at
                  `position`

    Returns (result, missing, times): the content of result.json for this
    position, the list of what it has no result of, and what `event_times`
    gives (None when the jobs recorded no event). A fit that fails with enough
    events is an error.
    """
    no_drift: list[int] = []
    name = slice_name("current", position)
    table_of = {place: table for place, _, _, table in tables}
    currents, places = [], []
    for place, (experiment, job_nodes) in enumerate(jobs):
        path = job_file(experiment, job_nodes, name)
        if path is None:
            if place in table_of:
                raise FileNotFoundError(
                    f"{slice_file(experiment, job_nodes, name)}: the job has a reconstruction table "
                    f"but left no {name} file"
                )
            continue
        currents.append((path, table_of.get(place)))
        places.append(place)
    missed = None if position is None else [summaries[place].missed[position] for place in places]
    efficiencies, charges = event_collection(currents, no_drift=no_drift, missed=missed)
    result: dict[str, Any] = {}
    if pre_screened is not None:
        result["pre_screened_by"], result["pre_screened_skipped"] = pre_screened
    if tables:
        threshold, amplitude_threshold, fractions, edge = table_setting(tables[0][3])
        result["reconstruction"] = {
            "threshold": threshold,
            "amplitude_threshold": amplitude_threshold,
            "fractions": list(fractions),
            "edge": list(edge),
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
    result["energy_resolution"] = {"charge": energy_resolution(charges)}
    energies = np.array([energy for summary in summaries for energy in summary.energies[position]], dtype="float64")
    result["deposited_energy"] = energy_spread(energies)
    write_enc(result, jobs, position)
    write_drift_losses(result, tables, pictures, position)
    if position is not None:
        draw_trigger_amplitudes(tables, position, pictures)
    if not sum(len(table) for *_, table in tables):
        result["timing"] = {"events": 0, "selected": 0, "error": "the jobs recorded no event"}
        missing.append("no time resolution: the jobs recorded no event")
        if position is None or not tables:
            return result, missing, None
        result["timing"]["windows"] = _windows(tables, position, summaries)
        times = _no_times(tables)
        _write_events(events_path, times)
        return result, missing, times

    count, polarity, times = _core_event_times(
        _timing_entries(tables, summaries.__getitem__), position, _digitizer_files(tables, position)
    )
    _write_events(events_path, times)
    result["timing"] = {"events": count, "selected": len(times["truth"]), "polarity": polarity}
    if position is not None:
        result["timing"]["windows"] = _windows(tables, position, summaries)
    result["energy_resolution"]["amplitude"] = energy_resolution(times["amplitude"])
    if len(times["amplitude"]) >= 2:
        plots.draw_amplitudes(
            times["amplitude"], tables[0][3].amplitude_threshold, count, pictures
        )
    try:
        widths = time_widths(times)
    except TooFewValues as too_few:
        result["timing"]["error"] = str(too_few)
        missing.append(f"no time resolution: {too_few}")
    else:
        result["timing"]["times"] = widths
        plots.draw_differences(times, widths, pictures)
        plots.draw_fractions(widths, pictures)
    if tables:
        device = _resolve_device(tables, position)
        _core_write_waveform_distributions(
            result, [table for *_, table in tables], device, charges, times, pictures
        )
    write_strip_position(result, tables, pictures, position)
    write_pixel_position(result, tables, pictures, position)
    return result, missing, times


def _write_events(path, times):
    """Write what `event_times` gives into the events file `path`: job and
    event as int64, noise_only as bool, the rest as float64."""
    with h5py.File(path, "w") as file:
        for name, values in times.items():
            file[name] = values.astype("int64") if name in ("job", "event") else values


def _no_times(tables):
    """What `event_times` gives of a position whose jobs wrote windows but
    recorded none of them: every quantity, without an event."""
    _, labels = constant_fractions(tables[0][3].fractions)
    names = ("job", "event", "truth", "ToA", "ToT", "amplitude", "baseline", "noise", "CoG", *labels)
    return {**{name: np.empty(0) for name in names}, "noise_only": np.empty(0, dtype=bool)}


def _windows(tables, position, summaries):
    """Of every window the digitizer wrote at the position, triggered or
    not: how many are S and how many B, by the deposits, how many of each
    the trigger recorded and how many the reconstruction selected; the
    rest of each is unselected."""
    cells = {kind: {"windows": 0, "triggered": 0, "selected": 0, "unselected": 0} for kind in ("S", "B")}
    for place, experiment, job_nodes, table in tables:
        chosen = dict(zip(table.columns["event"].tolist(), table.columns["selected"].tolist()))
        truth = summaries[place].earliest[position]
        for number, (miss, _) in windows(experiment, job_nodes, position, truth)[0].items():
            cell = cells["B" if miss else "S"]
            cell["windows"] += 1
            cell["triggered"] += number in chosen
            cell["selected" if chosen.get(number, False) else "unselected"] += 1
    return cells


def _event_pairs_array(pairs: set[tuple[int, int]]) -> np.ndarray:
    ordered = sorted(pairs)
    if not ordered:
        return np.empty((0, 2), dtype=np.int64)
    return np.asarray(ordered, dtype=np.int64)


def _stage_summary(count: int, generated: int, per_event: float | None) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "events": count,
        "fraction": (count / generated) if generated > 0 else 0.0,
    }
    if per_event is not None:
        entry["rate_hz"] = per_event * count
    return entry


def _write_trigger_stages(
    jobs, found: list[str], folder: Path, *, pre_screened=None
) -> dict[str, Any]:
    """Save pre-trigger, per-slot single-trigger, coincidence-trigger and
    actually-triggered (job, event) pairs into trigger_stages.h5 and return
    their counts, fractions and rates [Hz] for result.json."""
    generated = 0
    samples = []
    for experiment, job_nodes in jobs:
        dep_path = slice_file(experiment, job_nodes, "deposit")
        if dep_path.exists():
            with h5py.File(str(dep_path), "r") as file:
                count = int(file.attrs["generated_events"])
                generated += count
                samples.append((count, normalization(file.attrs)[1]))
    fraction = _effective_fraction(samples)
    per_event: float | None = None
    rate_error: str | None = None
    if generated > 0:
        try:
            first_exp, first_nodes = jobs[0]
            dep_node = nodes.read(
                node_dir(first_exp, "deposit", first_nodes["deposit"])
            )
            source = dep_node["inputs"]["components"]["source"]
            per_event = event_rate(source, generated, fraction)
            if per_event is None:
                rate_error = "the source has no activity: the events have no rate in Hz"
        except (FileNotFoundError, KeyError, ValueError) as error:
            rate_error = str(error)
    else:
        rate_error = "no generated events recorded in deposit.h5"

    before: set[tuple[int, int]] = set()
    single: dict[str, set[tuple[int, int]]] = {pos: set() for pos in found}
    coincidence: set[tuple[int, int]] = set()
    triggered: set[tuple[int, int]] = set()
    mode: str | None = None
    require: str | None = None
    window_s: float | None = None
    levels: dict[str, list[float | None]] = {pos: [None] * len(jobs) for pos in found}

    for place, (experiment, job_nodes) in enumerate(jobs):
        job_single: dict[str, set[tuple[int, int]]] = {}
        is_coinc = False
        for pos in found:
            path = trigger_file(experiment, job_nodes, pos)
            if path is None:
                continue
            st = read_trigger_stages(path)
            levels[pos][place] = st.level_V
            if st.seen_event is not None:
                is_coinc = True
                mode = "coincidence"
                require = st.require
                window_s = st.coincidence_window_s
                before.update((place, int(ev)) for ev in st.seen_event)
                if st.slot_event is not None:
                    single[pos].update((place, int(ev)) for ev in st.slot_event)
                if st.coincidence_event is not None:
                    coincidence.update((place, int(ev)) for ev in st.coincidence_event)
                triggered.update((place, int(ev)) for ev in st.event)
            else:
                mode = mode or "oscilloscope"
                dig_path = slice_file(experiment, job_nodes, f"digitizer.{pos}")
                if dig_path.exists():
                    with h5py.File(str(dig_path), "r") as file:
                        before.update((place, int(ev)) for ev in file["event"][()])
                job_single[pos] = {(place, int(ev)) for ev in st.event}
                single[pos].update(job_single[pos])
        if not is_coinc and len(job_single) == len(found) and found:
            both = set.intersection(*job_single.values())
            coincidence.update(both)
            triggered.update(both)

    with h5py.File(str(folder / "trigger_stages.h5"), "w") as out:
        out.attrs["generated_events"] = int(generated)
        out.attrs["mode"] = mode or "none"
        if require is not None:
            out.attrs["require"] = require
        out.attrs["coincidence_window_s"] = (
            float("nan") if window_s is None else float(window_s)
        )
        out.create_dataset("before_trigger", data=_event_pairs_array(before))
        single_group = out.create_group("single_trigger")
        for pos in found:
            ds = single_group.create_dataset(pos, data=_event_pairs_array(single[pos]))
            if pre_screened and pos in pre_screened:
                ds.attrs["pre_screened_by"], ds.attrs["pre_screened_skipped"] = pre_screened[pos]
        out.create_dataset("coincidence_trigger", data=_event_pairs_array(coincidence))
        out.create_dataset("triggered", data=_event_pairs_array(triggered))

    single_summary: dict[str, dict[str, Any]] = {}
    for pos in found:
        entry = _stage_summary(len(single[pos]), generated, per_event)
        if pre_screened and pos in pre_screened:
            entry["pre_screened_by"], entry["pre_screened_skipped"] = pre_screened[pos]
        single_summary[pos] = entry

    summary: dict[str, Any] = {
        "generated_events": generated,
        "trigger": {
            "mode": mode,
            "require": require,
            "coincidence_window_s": window_s,
            "level_V": levels,
        },
        "before_trigger": _stage_summary(len(before), generated, per_event),
        "single_trigger": single_summary,
        "coincidence_trigger": _stage_summary(len(coincidence), generated, per_event),
        "triggered": _stage_summary(len(triggered), generated, per_event),
    }
    if per_event is not None:
        summary["per_event_hz"] = per_event
    elif rate_error is not None:
        summary["rate_error"] = rate_error
    return summary


def write_point(jobs, folder):
    """Write the results of a point into `folder`: result.json, the events and
    the plots.

    jobs : (experiment folder, slice -> node) pairs, as lifecycle hands them out.

    A point of a chain of one position writes result.json, events.h5 and the
    plots, in plots/ there.

    A point of several positions writes one result per position into
    result.json, {"positions": {position: result}}, each with the keys below;
    the events of position `p` go to events.<p>.h5 and its plots to plots/<p>/.
    When every position recorded events, result.json also has "timing", what
    `pair_timing` gives for the events selected at all positions, and
    plots/ the figure pair_time_difference_<a>_<b> of each pair.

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
        strip_capacitance_pF  total by electrode, one nearest neighbour and
                    AC coupling [pF] when the readout circuit is a strip row
        equivalent_noise_charge  of a point with noise, what `write_enc`
                    writes: by electrode, in electrons
        timing      events, selected, polarity, times (as `point_resolution`
                    gives them [s]), and `binned_times` (binned Gaussian fits);
                    or `error` in place of `times` when the selected events give
                    no width, and of `polarity` too when the point has no event;
                    of several positions also `windows`, what `_windows` gives
        landau      of `charge`, `area`, `amplitude`, `ToT`, what
                    `WaveformStatistics.amplitude_fit` gives: the parameters
                    of a converged Landau fit with their errors, or `error`,
                    and the diagnostics
        clusters    cluster-size histogram summary from `WaveformStatistics`
                    when the table has more than one electrode
        spatial_resolution  of a device read out pixel by pixel, what
                    `write_pixel_position` writes: the residuals of its
                    clusters along x and y [um], the event counts, and the
                    shared fraction; otherwise
                    strip centroid distribution, Gaussian residual fit,
                    and eta-corrected residual fit per weight (`amplitude`,
                    `area`, `ToT`) for multi-strip signal tables
        drift_losses  when the jobs hold a step record (drift_steps.h5):
                    its `loss` and `mode`, and of the electrons, the holes
                    and those of the gain the carriers that set off and
                    those lost on the way, what `write_drift_losses` writes

    events.h5: one dataset per quantity of `event_times`, one value per
    selected event; the times are in s, the voltages in V.

    Returns what the point has no result of for too few events, or None; of
    several positions, each item is prefixed with the position. A fit that
    fails with enough events is an error.
    """
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    found = positions(jobs)
    # every reconstruction table is checked before any deposit.h5 is read
    tables = {position: point_tables(jobs, position) for position in found or [None]}
    summaries = deposit_summaries(jobs, found or [None])
    if not found:
        result, missing, _ = _point_result(jobs, tables[None], None, folder / "events.h5", folder / "plots", summaries)
        (folder / "result.json").write_text(json.dumps(result, indent=2) + "\n")
        return "; ".join(missing) or None
    screened = _pre_screened_of(jobs, found)
    results, missing, times = {}, [], {}
    for position in found:
        result, absent, times[position] = _point_result(
            jobs,
            tables[position],
            position,
            folder / f"events.{position}.h5",
            folder / "plots" / position,
            summaries,
            pre_screened=screened.get(position),
        )
        results[position] = result
        missing += [f"{position}: {reason}" for reason in absent]
    coincidence_of(jobs, found)
    written: dict[str, Any] = {
        "positions": results,
        "trigger_stages": _write_trigger_stages(
            jobs, found, folder, pre_screened=screened
        ),
    }
    if screened:
        written["pre_screened"] = {
            pos: {"by": by, "skipped": skipped}
            for pos, (by, skipped) in screened.items()
        }
    if all(value is not None for value in times.values()):
        amplitudes = {
            position: results[position]["reconstruction"]["amplitude_threshold"] * 1e-3
            for position in found
        }
        written["timing"] = pair_timing(
            jobs, times, amplitudes, folder / "plots", summaries, pre_screened=screened
        )
    (folder / "result.json").write_text(json.dumps(written, indent=2) + "\n")
    return "; ".join(missing) or None


def _check_result(result, place):
    """Every part of `result` has the items collect and write_points read of
    it: collection.events; collection.mean and collection.mean_error, or
    collection.error in place of both; timing.selected; energy_resolution."""
    parts = (
        [("", result)] if "positions" not in result
        else [(f"positions.{position}.", part) for position, part in result["positions"].items()]
    )
    for prefix, part in parts:
        for name in ("collection.events", "timing.selected", "energy_resolution"):
            value = part
            for key in name.split("."):
                if not isinstance(value, dict) or key not in value:
                    raise ValueError(f"{place / 'result.json'}: no {prefix}{name}")
                value = value[key]
        collection = part.get("collection", {})
        if "error" not in collection:
            for name in ("mean", "mean_error"):
                if name not in collection:
                    raise ValueError(f"{place / 'result.json'}: no {prefix}collection.{name} (nor collection.error)")


def _efficiency_events(result):
    """The events of the efficiency of `result`, and those left out of it."""
    collection = result["collection"]
    return f"efficiency of {collection['events']} events, {collection.get('left_out', 0)} left out"


def _point_signal_files(point_jobs, position=None):
    current_name = slice_name("current", position)
    currents = [job_file(experiment, job_nodes, current_name) for experiment, job_nodes in point_jobs]
    deposits = [slice_file(experiment, job_nodes, "deposit") for experiment, job_nodes in point_jobs]
    return currents, deposits


def collect(
    root,
    generation,
    write=write_point,
    settings=None,
    *,
    form=None,
    check_result=_check_result,
    summary=_efficiency_events,
    write_across=None,
    check_across=None,
):
    """The last stage of the chain: the result of every point of the run
    whose views are in the generation `generation` and whose jobs are all
    done, from the reconstruction tables of its jobs, in the analysis node
    of the point, nodes/analysis/<node>/, which the view of the point in the
    generation links to; and of several points side by side in
    nodes/across/<node>/, which .views/<generation>/analysis links to. When
    every point of the run has its result, the generation is published:
    .views/current links to it.

    The node of a point is named by the jobs it takes together: other jobs
    are another node, and a result is not written over by that of other
    settings. One that is there is used as it is.

    `write(jobs, folder)` writes the result of one point into `folder` and
    returns what the point has no result of for too few events (a string,
    items separated by "; "), or None; a statistic it does not do yet raises
    NotImplementedError, and the point is skipped with the reason printed. By
    default, `write_point`. `settings`, when given, are the settings of the
    analysis section that `write` uses; they are part of what names the node,
    so other settings are another node.

    For a different result format, pass its form number `form`, a validator
    `check_result(result, folder)`, a `summary(result)` of each point or
    position and a writer `write_across(points, results, folder)`. Without
    `form`, a point is of RESULT_FORM, or of POSITIONS_FORM when the default
    `write_point` writes it with several positions. `check_across(folder)`,
    when given, checks the cross-point node before it is linked; see
    `link_across`."""
    root = Path(root)
    whole = complete_points(root, generation)
    if not whole:
        return
    code = workflow._commit()
    done, results, done_jobs, analysed, point_nodes = [], [], [], [], []
    for name, values, jobs, others in jobs_of_points(root, generation):
        if name not in whole:
            print(f"{root}: {name}: no analysis yet, its jobs are not all done")
            continue
        if not jobs:
            # Its jobs are done, and a job that recorded no event is still a job:
            # a point that none of them measures is a fault, not a result of no events.
            why = f"{root}: {name}: its jobs are done, but no finished job in nodes/ measures it"
            raise ValueError("; ".join([why, *set_apart(others)]))
        for line in set_apart(others):
            print(f"{root}: {name}: {line}")
        point_form = form
        if point_form is None:
            point_form = POSITIONS_FORM if write is write_point and positions(jobs) else RESULT_FORM
        inputs = {"slice": "analysis", "form": point_form, "jobs": sorted(sorted(chain.items()) for _, chain in jobs)}
        if settings is not None:
            inputs["settings"] = settings
        place = nodes.node_dir(root, "analysis", nodes.node_of(inputs))
        written, held = nodes.found(place, inputs), None
        if written is None:
            # Another job that ended at the same time analyses the point: this
            # one waits for it and takes its node, so that the last one of
            # them finds every point analysed and publishes the run.
            held = cast("IO[str] | None", nodes.lock(place, wait=True))
            try:
                written = nodes.found(place, inputs)
            except BaseException:
                if held is not None:
                    held.close()
                raise
        if written is None:
            try:
                part = nodes.start(place, "analysis", inputs, {"code": code}, held)
                # too few events for a width or an efficiency is a result of the point;
                # a fit that fails with enough events raises
                try:
                    error = write(jobs, part)
                except NotImplementedError as limit:
                    # what the analysis does not do yet is told, and the point has no result
                    print(f"{root}: {name}: no analysis: {limit}")
                    continue
                result = json.loads((part / "result.json").read_text())
                check_result(result, part)
                nodes.finish(part, notes={"error": error})
            finally:
                if held is not None:
                    held.close()
        else:
            if held is not None:
                held.close()
            note = nodes.code_differs(written, code)
            if note is not None:
                print(note)
            error = written["notes"].get("error")
            result = json.loads((place / "result.json").read_text())
            check_result(result, place)
        if "positions" in result:
            for position, part in result["positions"].items():
                print(f"{root}: {name}.{position}: {batches(jobs)}: {summary(part)}")
        else:
            print(f"{root}: {name}: {batches(jobs)}: {summary(result)}")
        if error is not None:
            print(f"{place}: {error}")
        print(f"{place / 'result.json'}")
        done.append((name, values))
        done_jobs.append(jobs)
        results.append(result)
        analysed.append(place.name)
        point_nodes.append((name, place))
    if len(done) > 1:

        def side_by_side(part):
            if write_across is not None:
                write_across(done, results, part)
                return
            found = sorted({position for result in results for position in result.get("positions", {})})
            if not found:
                write_points(done, results, part)
                write_signals(
                    done,
                    [_point_signal_files(point_jobs) for point_jobs in done_jobs],
                    part / "plots",
                )
            for position in found:
                write_points(
                    done,
                    [result["positions"][position] for result in results],
                    part,
                    position=position,
                )
                write_signals(
                    done,
                    [
                        _point_signal_files(point_jobs, position=position)
                        for point_jobs in done_jobs
                    ],
                    part / "plots" / position,
                    position=position,
                )

        if not link_across(root, generation, done, analysed, side_by_side, check_across):
            return
    elif point_nodes and not workflow.link_analyses(root, generation, point_nodes):
        return
    workflow.publish_latest(root, generation, analysed=True)


def link_across(root, generation, done, analysed, write, check_across=None) -> bool:
    """The results of the points `done`, (name, scanned values) in the order
    of the table, side by side in the node nodes/across/<node>/, named by
    the points, their scanned values and their analysis nodes `analysed`;
    `write(folder)` writes them into the node. Once the `across` node is
    written, the point and cross-point analysis views
    are linked together under views_lock via `workflow.link_analyses`, while the
    generation is active, no point links an analysis of more jobs, and any
    existing `across` link does not hold more points. `check_across(folder)`,
    when given, is called on the node that is linked, whether this call
    wrote it, found it finished or found it finished after waiting for the
    lock, and raises ValueError to keep it from being linked."""
    inputs = {
        "slice": "across",
        "form": 2,  # Figures live in plots/, separate from the summary tables.
        "points": [
            [name, values, node]
            for (name, values), node in zip(done, analysed, strict=True)
        ],
    }
    place = nodes.node_dir(root, "across", nodes.node_of(inputs))
    if nodes.found(place, inputs) is None:
        held = cast("IO[str] | None", nodes.lock(place, wait=True))
        try:
            if nodes.found(place, inputs) is None:  # written while this one waited for the lock
                part = nodes.start(place, "across", inputs, {"code": workflow._commit()}, held)
                write(part)
                nodes.finish(part)
        finally:
            if held is not None:
                held.close()
    if check_across is not None:
        check_across(place)
    point_nodes = [
        (name, nodes.node_dir(root, "analysis", node))
        for (name, _), node in zip(done, analysed, strict=True)
    ]
    return workflow.link_analyses(root, generation, point_nodes, across=place)
