"""Run edge and pattern triggering on a digitizer file."""

from dataclasses import dataclass

import h5py
import numpy as np

from raser.core.digitizer.digital_waveforms import read_digitized, trace_volts

from .coincidence import CoincidenceSettings, coincidence_time
from .conditions import TriggerCondition
from .conditions import TriggerConditions
from .crossing import first_crossing, state_intervals
from .draw import amplitude, draw_trigger_amplitude
from .level import level_from_waveforms, samples_before_pulse


@dataclass(frozen=True)
class Triggered:
    events_seen: int
    event: np.ndarray
    trigger_time: np.ndarray


def _pattern_time(event, digitized, conditions):
    by_place = {
        digitized.electrodes.index(name): row
        for row, name in enumerate(event.electrodes)
    }
    if any(condition.place not in by_place for condition in conditions):
        return None
    intersections = None
    first_times = []
    for condition in conditions:
        row = by_place[condition.place]
        volts = trace_volts(digitized, event, row)
        first_time = float(event.t0[row])
        first_times.append(first_time)
        intervals = state_intervals(
            volts,
            condition.level_V,
            condition.state,
            first_time,
            digitized.sampling_period,
        )
        if intersections is None:
            intersections = intervals
        else:
            combined = []
            for left_start, left_stop in intersections:
                for right_start, right_stop in intervals:
                    start = max(left_start, right_start)
                    stop = min(left_stop, right_stop)
                    if stop > start:
                        combined.append((start, stop))
            intersections = combined
    if not intersections:
        return None
    t_first = max(first_times)
    intersections.sort()
    for start, _ in intersections:
        if start > t_first:
            return start
    return None


def _trigger_time(event, digitized, conditions):
    by_place = {
        digitized.electrodes.index(name): row
        for row, name in enumerate(event.electrodes)
    }
    if conditions.mode == "edge":
        condition = conditions.conditions[0]
        if condition.place not in by_place:
            return None
        row = by_place[condition.place]
        volts = trace_volts(digitized, event, row)
        return first_crossing(
            volts,
            condition.level_V,
            condition.slope,
            float(event.t0[row]),
            digitized.sampling_period,
        )
    return _pattern_time(event, digitized, conditions)


def _write_trigger_file(path, events_seen, events, trigger_times, attributes=None):
    """Write ``trigger.h5``: attribute events_seen and the `attributes`,
    datasets event and trigger_time (s)."""
    with h5py.File(str(path), "w") as output:
        output.attrs["events_seen"] = int(events_seen)
        for key, value in (attributes or {}).items():
            output.attrs[key] = value
        output.create_dataset(
            "event", data=np.asarray(events, dtype=np.int64), dtype="int64"
        )
        output.create_dataset(
            "trigger_time",
            data=np.asarray(trigger_times, dtype=np.float64),
            dtype="float64",
        )


def _slot_hit_time(digitized, event, level_V, slope):
    """Earliest crossing time (s) over the stored electrodes of one event, or None."""
    times = []
    for row in range(len(event.electrodes)):
        volts = trace_volts(digitized, event, row)
        crossing = first_crossing(
            volts, level_V, slope, float(event.t0[row]), digitized.sampling_period
        )
        if crossing is not None:
            times.append(crossing)
    return min(times) if times else None


def write_coincidence(
    digitizer_paths,
    trigger_paths,
    settings: CoincidenceSettings,
    plot_path,
):
    """Write one identical ``trigger.h5`` per slot for a coincidence trigger.

    ``digitizer_paths`` and ``trigger_paths`` map every slot of ``settings`` to
    a path; a slot whose digitizer path is ``None`` has no file and is hit in
    no event. Events are matched by event number over the union of the events
    of the slot files; a slot without the event, or without a stored electrode
    in it, is not hit.
    """
    slots = list(settings.slots)
    if set(digitizer_paths) != set(slots) or set(trigger_paths) != set(slots):
        raise ValueError(
            f"digitizer_paths and trigger_paths must have exactly the slots {slots}"
        )
    waveforms = {
        slot: read_digitized(digitizer_paths[slot])
        for slot in slots
        if digitizer_paths[slot] is not None
    }
    events = {}
    for slot, digitized in waveforms.items():
        numbers = [event.event for event in digitized.events]
        if len(set(numbers)) != len(numbers):
            raise ValueError(f"{digitizer_paths[slot]} has an event number twice")
        events[slot] = {event.event: event for event in digitized.events}
    numbers = sorted(set().union(*(set(by_number) for by_number in events.values())))
    recorded = []
    for number in numbers:
        hit_times = {}
        for slot in events:
            event = events[slot].get(number)
            if event is None:
                continue
            time = _slot_hit_time(
                waveforms[slot], event, settings.level_V[slot], settings.slope
            )
            if time is not None:
                hit_times[slot] = time
        trigger_time = coincidence_time(
            settings.require, hit_times, settings.coincidence_window_s
        )
        if trigger_time is not None:
            recorded.append((number, trigger_time))
    for slot in slots:
        _write_trigger_file(
            trigger_paths[slot],
            len(numbers),
            [item[0] for item in recorded],
            [item[1] for item in recorded],
        )
    recorded_numbers = {item[0] for item in recorded}
    panels = []
    for slot in slots:
        kept: list[float] = []
        dropped: list[float] = []
        for event in waveforms[slot].events if slot in waveforms else []:
            if len(event.electrodes) == 0:
                continue
            digitized = waveforms[slot]
            values = [
                amplitude(trace_volts(digitized, event, row), settings.slope)
                for row in range(len(event.electrodes))
            ]
            value = min(values) if settings.slope == "falling" else max(values)
            (kept if event.event in recorded_numbers else dropped).append(value)
        panels.append((slot, kept, dropped, settings.level_V[slot]))
    if any(kept or dropped for _, kept, dropped, _ in panels):
        draw_trigger_amplitude(plot_path, panels)


def edge_from_digitized_files(digitizer_paths, condition: TriggerCondition):
    """The edge `condition` with its slope and level set, and what sets them.

    All files belong to one scan point: their pulse_edge and their being
    ideal or real must agree. A slope left None takes the pulse_edge of the
    source electrode. A level left None is set from the pre-pulse samples of
    the source channel over every event of every file (Eq. (4)); a channel
    with no waveform at all gives NaN and level_from "none" before the
    pre-window is even looked at. A level left None on an ideal digitizer is
    refused."""
    paths = list(digitizer_paths)
    if not paths:
        raise ValueError("there is no digitizer file to set the trigger level from")
    digitized = [read_digitized(path) for path in paths]
    for path, record in zip(paths, digitized, strict=True):
        if condition.place >= len(record.electrodes):
            raise ValueError(
                f"trigger channel {condition.channel} is outside the "
                f"{len(record.electrodes)} electrodes of {path}"
            )
    edges = {record.pulse_edge[condition.place] for record in digitized}
    ideals = {bool(record.ideal) for record in digitized}
    electrode_names = {record.electrodes[condition.place] for record in digitized}
    if len(edges) != 1:
        raise ValueError(
            "the pulse_edge of the source channel differs between the jobs of "
            "the scan point"
        )
    if len(ideals) != 1:
        raise ValueError(
            "the jobs of the scan point mix ideal and real digitizer files"
        )
    if len(electrode_names) != 1:
        raise ValueError(
            "the source electrode name differs between the jobs of the scan point"
        )
    pulse_edge = edges.pop()
    if condition.slope is not None:
        slope, slope_from = condition.slope, "config"
    else:
        slope, slope_from = pulse_edge, "pulse_edge"
    used = {"slope": slope, "slope_from": slope_from, "pulse_edge": pulse_edge}
    if condition.level_V is not None:
        level, level_from = condition.level_V, "config"
    else:
        if any(record.ideal for record in digitized):
            raise ValueError(
                "5-sigma auto-trigger (trigger.level_V=null) is only for a real "
                "digitizer with verified noise: on an ideal digitizer use "
                "trigger.mode='all' or write trigger.level_V"
            )
        name = electrode_names.pop()
        with_wave = [
            (path, record)
            for path, record in zip(paths, digitized, strict=True)
            if any(name in event.electrodes for event in record.events)
        ]
        if not with_wave:
            level, level_from = float("nan"), "none"
        else:
            pooled = []
            for path, record in with_wave:
                try:
                    before = samples_before_pulse(
                        record.pre_window, record.sampling_period
                    )
                except ValueError as error:
                    raise ValueError(f"{path} {condition.channel}: {error}") from error
                for event in record.events:
                    if name not in event.electrodes:
                        continue
                    trace = trace_volts(
                        record, event, list(event.electrodes).index(name)
                    )
                    if trace.size < before:
                        raise ValueError(
                            f"{path} {condition.channel}: event {event.event} on {name} "
                            f"has {trace.size} "
                            f"samples, fewer than the {before} before the pulse"
                        )
                    pooled.append(trace[:before])
            volts = np.concatenate(pooled)
            try:
                level, baseline, noise = level_from_waveforms(volts, slope)
            except ValueError as error:
                raise ValueError(f"{paths[0]} {condition.channel}: {error}") from error
            level_from = "waveforms"
            used.update(
                baseline_V=baseline, noise_V=noise, samples_used=int(volts.size)
            )
    used.update(level_V=float(level), level_from=level_from)
    return TriggerCondition(condition.channel, float(level), slope=slope), used


def write_triggered(
    digitizer_path,
    trigger_path,
    conditions: TriggerConditions,
    plot_path,
    resolved_edge=None,
):
    """Write event numbers and trigger times to ``trigger.h5``.

    An edge whose slope or level is None has it set first (see
    edge_from_digitized_files) unless ``resolved_edge`` is given: the edge
    and its used dict set once for the whole scan point by
    write_triggered_point. The slope and level used and where they come from
    are attributes of the file. Returns them for an edge, as a dict with the
    keys slope, level_V [V], slope_from, level_from, pulse_edge (the way the
    pulses of the source electrode go), and baseline_V, noise_V [V], and
    samples_used when the level is set from the waveforms; None for a
    pattern or the all trigger."""
    digitized = read_digitized(digitizer_path)
    for condition in conditions:
        if condition.place >= len(digitized.electrodes):
            raise ValueError(
                f"trigger channel {condition.channel} is outside the "
                f"{len(digitized.electrodes)} electrodes of {digitizer_path}"
            )
    if conditions.mode != "edge" and resolved_edge is not None:
        raise ValueError(
            f"resolved_edge is only valid for mode='edge', not {conditions.mode!r}"
        )
    if conditions.mode == "all":
        recorded = [
            event
            for event in digitized.events
            if len(event.electrodes) > 0 and not bool(np.all(event.noise_only))
        ]
        _write_trigger_file(
            trigger_path,
            len(digitized.events),
            [event.event for event in recorded],
            [float("nan")] * len(recorded),
            {"mode": "all"},
        )
        return None
    used = None
    if conditions.mode == "edge":
        condition = conditions.conditions[0]
        if digitized.ideal and condition.level_V is None:
            raise ValueError(
                "5-sigma auto-trigger (trigger.level_V=null) is only for a real "
                "digitizer with verified noise: on an ideal digitizer use "
                "trigger.mode='all' or write trigger.level_V"
            )
        if resolved_edge is None:
            edge, used = edge_from_digitized_files([digitizer_path], condition)
        else:
            edge, used = resolved_edge
            if edge.channel != condition.channel:
                raise ValueError(
                    f"the resolved edge is for {edge.channel}, not {condition.channel}"
                )
            if used["pulse_edge"] != digitized.pulse_edge[condition.place]:
                raise ValueError(
                    f"the resolved edge has the pulse_edge {used['pulse_edge']!r} "
                    f"of another file, not {digitized.pulse_edge[condition.place]!r}"
                )
        conditions = TriggerConditions("edge", (edge,))
    recorded = []
    for event in digitized.events:
        trigger_time = _trigger_time(event, digitized, conditions)
        if trigger_time is not None:
            recorded.append((event, trigger_time))
    _write_trigger_file(
        trigger_path,
        len(digitized.events),
        [item[0].event for item in recorded],
        [item[1] for item in recorded],
        None
        if used is None
        else {key: used[key] for key in ("slope", "level_V", "slope_from", "level_from")},
    )
    recorded_numbers = {item[0].event for item in recorded}
    panels = []
    for condition in conditions:
        direction = condition.slope or condition.state
        kept: list[float] = []
        dropped: list[float] = []
        for event in digitized.events:
            names = list(event.electrodes)
            name = digitized.electrodes[condition.place]
            if name not in names:
                continue
            volts = trace_volts(digitized, event, names.index(name))
            value = amplitude(volts, direction)
            (kept if event.event in recorded_numbers else dropped).append(value)
        panels.append((condition.channel, kept, dropped, condition.level_V))
    if any(kept or dropped for _, kept, dropped, _ in panels):
        draw_trigger_amplitude(plot_path, panels)
    return used


def write_triggered_point(digitizer_paths, trigger_paths, conditions, plot_paths):
    """Trigger every job of one scan point with the same edge.

    An edge's slope and level are set once from all the jobs' digitizer
    files, so every job uses exactly the same level and writes its own plot
    into its ``plot_paths`` entry. Returns ``(edge, used)`` for an edge and
    None otherwise."""
    paths = list(digitizer_paths)
    outputs = list(trigger_paths)
    folders = list(plot_paths)
    if not paths:
        raise ValueError("there is no digitizer file to trigger")
    if not (len(paths) == len(outputs) == len(folders)):
        raise ValueError(
            "digitizer_paths, trigger_paths, and plot_paths must have the same length"
        )
    resolved = None
    if conditions.mode == "edge":
        resolved = edge_from_digitized_files(paths, conditions.conditions[0])
    for path, output, plot_path in zip(paths, outputs, folders, strict=True):
        write_triggered(
            path, output, conditions, plot_path, resolved_edge=resolved
        )
    return resolved


def read_triggered(path):
    """Read a trigger result file."""
    with h5py.File(str(path), "r") as file:
        if set(file) != {"event", "trigger_time"}:
            raise ValueError(f"{path} must contain event and trigger_time datasets")
        if "events_seen" not in file.attrs:
            raise ValueError(f"{path} is missing attribute 'events_seen'")
        event = file["event"][()]
        trigger_time = file["trigger_time"][()]
        if event.dtype != np.dtype("int64") or trigger_time.dtype != np.dtype(
            "float64"
        ):
            raise ValueError(f"{path} has trigger datasets of the wrong type")
        if event.shape != trigger_time.shape:
            raise ValueError(f"{path} has event and trigger_time lengths that differ")
        events_seen = int(file.attrs["events_seen"])
    return Triggered(events_seen, event, trigger_time)
