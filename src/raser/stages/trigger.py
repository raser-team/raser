"""The trigger slice of a signal job: the oscilloscope's own trigger, or a
trigger device of its own over several positions."""

import math
import os
from typing import Any

from raser.core.trigger.coincidence import CoincidenceSettings
from raser.core.trigger.conditions import TriggerCondition
from raser.core.trigger.conditions import TriggerConditions
from raser.core.trigger.job import edge_from_digitized_files
from raser.core.trigger.job import read_triggered
from raser.core.trigger.job import slot_hit_events
from raser.core.trigger.job import write_coincidence
from raser.core.trigger.job import write_triggered
from raser.stages.files import output
from raser.stages.files import plots
from raser.stages.files import trigger_output


def _component(kwargs, kind, address):
    """The content of the component of the slot `address`, as lifecycle gives
    it in kwargs["_files"][kind]."""
    if kind not in kwargs.get("_files", {}):
        raise ValueError(f"the trigger slice needs the component {address}")
    return kwargs["_files"][kind]


SETTINGS = ("mode", "source", "slope", "level_V", "channels")  # the keys of the trigger section the oscilloscope reads


def _edge_together(
    kwargs: dict[str, Any], positions, condition: TriggerCondition
) -> tuple[TriggerCondition, dict[str, Any]]:
    paths = [
        output(kwargs, f"digitizer.{other}")
        for other in positions
        if os.path.exists(output(kwargs, f"digitizer.{other}"))
    ]
    job_cache = kwargs.get("_job_cache")
    if not isinstance(job_cache, dict):
        return edge_from_digitized_files(paths, condition)
    key = ("trigger.edge", tuple(paths), condition)
    cached = job_cache.get(key)
    if cached is None:
        resolved = edge_from_digitized_files(paths, condition)
        job_cache[key] = (resolved[0], dict(resolved[1]))
        return resolved[0], dict(resolved[1])
    return cached[0], dict(cached[1])


def _described(conditions, used=None):
    """The condition of a TriggerConditions as text, with the slope and level
    an edge was given when they were set from the waveforms."""
    if conditions.mode == "all":
        return "the all trigger"
    if conditions.mode == "edge":
        condition = conditions.conditions[0]
        slope = condition.slope if used is None else used["slope"]
        level = condition.level_V if used is None else used["level_V"]
        if level is None or not math.isfinite(level):
            return f"edge {condition.channel} {slope} at level unset, no waveform"
        return f"edge {condition.channel} {slope} at {level:g} V"
    return "pattern " + ", ".join(
        f"{condition.channel} {condition.state} at {condition.level_V:g} V"
        for condition in conditions
    )


def triggered(kwargs, position=None, *, together=None):
    """The events the oscilloscope's own trigger records, as the settings
    trigger.mode, .source, .slope, .level_V and .channels (kwargs under
    their bare names) set it: trigger.h5 (event numbers and trigger times
    [s]) and the picture trigger_amplitude in plots/ of its node. Returns
    {"events": the number of events recorded}.

    An edge whose slope or level_V is null has it set from the file it
    triggers on, and one line printed says what it is. A slope written
    against the pulse_edge of the source electrode is used as written, and
    one line printed says so.

    With a position, the slice trigger.<position> on the file of
    digitizer.<position>; a position that left no digitized waveforms leaves
    no file and {"events": 0}.

    `together` are the positions of this job read as one chain, this one
    among them: an edge whose slope or level_V is null has it set once from
    the digitized waveforms of all of them.

    A trigger that records none of the events says so, with its condition,
    after the path of the digitized waveforms it read."""
    upstream = "digitizer" if position is None else f"digitizer.{position}"
    name = "trigger" if position is None else f"trigger.{position}"
    conditions = TriggerConditions.from_settings({key: kwargs[key] for key in SETTINGS})
    if position is not None and not os.path.exists(output(kwargs, upstream)):
        return {"events": 0}
    if (
        together
        and kwargs.get("_resolved_edge") is None
        and conditions.mode == "edge"
    ):
        condition = conditions.conditions[0]
        if condition.slope is None or condition.level_V is None:
            kwargs = {
                **kwargs,
                "_resolved_edge": _edge_together(kwargs, together, condition),
            }
    used = write_triggered(
        output(kwargs, upstream),
        output(kwargs, name),
        conditions,
        plots(kwargs, name),
        resolved_edge=kwargs.get("_resolved_edge"),
        slot=upstream,
    )
    if used is not None:
        condition = conditions.conditions[0]
        if condition.slope is None or condition.level_V is None:
            print(f"{output(kwargs, name)}: {_said(condition.channel, used)}", flush=True)
        if used["slope"] != used["pulse_edge"]:
            print(
                f"{output(kwargs, name)}: trigger.slope {used['slope']} is against the pulses of "
                f"{condition.channel}, which go {used['pulse_edge']} (pulse_edge)",
                flush=True,
            )
    record = read_triggered(output(kwargs, name))
    if record.event.size == 0:
        print(
            f"{output(kwargs, upstream)}: the trigger recorded 0 of {record.events_seen} "
            f"events: {_described(conditions, used)}"
        )
    return {"events": int(record.event.size)}


def _said(channel, used):
    """The line that says the slope and level an edge used and where they come from."""
    if used["level_from"] == "none":
        level = "level unset, no waveform"
    elif used["level_from"] == "waveforms":
        level = f"level from the waveforms: baseline {used['baseline_V']:.3g} V, noise {used['noise_V']:.3g} V"
    else:
        level = "level from config.json"
    return (
        f"trigger on {channel} {used['slope']} at {used['level_V']:.3g} V "
        f"(slope from {'pulse_edge' if used['slope_from'] == 'pulse_edge' else 'config.json'}, {level})"
    )


def resolve_point_edge(digitizer_paths, kwargs):
    """The one edge of a scan point, set from all its digitizer files.

    ``kwargs`` gives the trigger condition shared by the jobs of the point.
    Returns ``(edge, used)`` for an edge and None for a pattern or the all
    trigger."""
    conditions = TriggerConditions.from_settings(
        {key: kwargs[key] for key in SETTINGS}
    )
    if conditions.mode != "edge":
        return None
    return edge_from_digitized_files(list(digitizer_paths), conditions.conditions[0])


def triggered_point(job_kwargs_list, position=None):
    """Trigger every job of one scan point with the same edge.

    The slope and level are set once from all the jobs' digitizer files, then
    every job writes its trigger.h5 with that level. A job without a
    digitized file at the position writes nothing. Returns the resolved edge
    for an edge trigger, None otherwise."""
    jobs = list(job_kwargs_list)
    if not jobs:
        raise ValueError("there is no job to trigger")
    conditions = TriggerConditions.from_settings(
        {key: jobs[0][key] for key in SETTINGS}
    )
    for job in jobs:
        if TriggerConditions.from_settings({key: job[key] for key in SETTINGS}) != conditions:
            raise ValueError(
                "the jobs of a scan point must use the same trigger condition"
            )
    upstream = "digitizer" if position is None else f"digitizer.{position}"
    if position is None:
        missing = [output(job, upstream) for job in jobs if not os.path.exists(output(job, upstream))]
        if missing:
            raise FileNotFoundError(f"missing upstream digitizer file: {missing[0]}")
        selected = jobs
    else:
        selected = [job for job in jobs if os.path.exists(output(job, upstream))]
        if not selected:
            return None
    resolved = (
        resolve_point_edge(
            [output(job, upstream) for job in selected], jobs[0]
        )
        if conditions.mode == "edge"
        else None
    )
    for job in selected:
        triggered({**job, "_resolved_edge": resolved}, position)
    return resolved


def coincident(kwargs, positions):
    """The events a trigger device of its own, the component of the slot
    trigger.device (kwargs["_files"]["trigger"]), records over the positions (a list of names), each a slot of the device:
    trigger.<position>.h5 for each position, all holding the same events and
    trigger times [s], and the picture trigger_amplitude in plots/ of the
    node "trigger". Returns {"events": the number of events recorded}.

    A position that left no digitized waveforms has no file to read: its slot
    is hit in no event. A slot whose slope or level is null in the component
    has it set from its own waveforms, and one line printed per slot says
    what it is. A coincidence that records none of the events says so,
    after the path of the digitized waveforms of the first position that left
    them."""
    positions = list(positions)
    values = _component(kwargs, "trigger", "trigger.device")
    settings = CoincidenceSettings.from_component(values, positions)
    inputs = {}
    for position in positions:
        path = output(kwargs, f"digitizer.{position}")
        inputs[position] = path if os.path.exists(path) else None
    outputs = {
        position: trigger_output(kwargs, position) for position in positions
    }
    edges = write_coincidence(inputs, outputs, settings, plots(kwargs, "trigger"))
    for position, used in edges.items():
        if used["slope_from"] != "config" or used["level_from"] != "config":
            print(f"{inputs[position]}: {_said(position, used)}")
    record = read_triggered(outputs[positions[0]])
    if record.event.size == 0:
        sources = [path for path in inputs.values() if path is not None]
        if sources:
            print(
                f"{sources[0]}: the trigger recorded 0 of {record.events_seen} "
                "events: the coincidence of trigger.device"
            )
    return {"events": int(record.event.size)}


def screened_events(
    kwargs: dict[str, Any],
    screen_by: str,
    *,
    coincidence_positions: tuple[str, ...] | None = None,
) -> set[int]:
    """Event numbers that passed the trigger on ``screen_by`` for lazy pre-screening.

    In oscilloscope trigger mode (``coincidence_positions is None``), reads the
    already-written ``trigger.<screen_by>.h5``. In standalone coincidence device
    mode, evaluates ``screen_by`` directly on ``digitizer.<screen_by>.h5`` using
    the exact same slot edge/crossing logic as ``write_coincidence``.
    """
    job_cache = kwargs.get("_job_cache")
    cache_key = ("trigger.screened_events", screen_by, coincidence_positions)
    if isinstance(job_cache, dict) and cache_key in job_cache:
        return set(job_cache[cache_key])
    if coincidence_positions is None:
        trigger_path = output(kwargs, f"trigger.{screen_by}")
        if not os.path.exists(trigger_path):
            kept: set[int] = set()
        else:
            kept = {int(ev) for ev in read_triggered(trigger_path).event.tolist()}
    else:
        values = _component(kwargs, "trigger", "trigger.device")
        settings = CoincidenceSettings.from_component(values, coincidence_positions)
        dig_path = output(kwargs, f"digitizer.{screen_by}")
        if not os.path.exists(dig_path):
            kept = set()
        else:
            kept = slot_hit_events(dig_path, settings, screen_by)
    if isinstance(job_cache, dict):
        job_cache[cache_key] = frozenset(kept)
    return kept
