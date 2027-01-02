"""Run edge and pattern triggering on a digitizer file."""

from dataclasses import dataclass
import math

import h5py
import numpy as np

from raser.core.digitizer.digital_waveforms import read_digitized, trace_volts
from raser.core.digitizer.digital_waveforms import require_representable
from raser.core.digitizer.bandwidth import samples_before_pulse

from .coincidence import CoincidenceSettings, coincidence_time, parse_require
from .conditions import TriggerCondition
from .conditions import TriggerConditions
from .crossing import first_crossing, state_intervals
from .draw import amplitude, draw_trigger_amplitude, split_amplitudes
from .level import level_from_waveforms


# The edge of the pulses a pattern channel waits for in its state: below the
# level ("low") a falling one, above it ("high") a rising one.
_STATE_EDGE = {"low": "falling", "high": "rising"}


@dataclass(frozen=True)
class Triggered:
    events_seen: int
    event: np.ndarray
    trigger_time: np.ndarray


@dataclass(frozen=True)
class TriggerStages:
    events_seen: int
    event: np.ndarray
    seen_event: np.ndarray | None
    slot_event: np.ndarray | None
    coincidence_event: np.ndarray | None
    mode: str | None
    require: str | None
    coincidence_window_s: float | None
    level_V: float | None
    cable_delay_s: float | None = None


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


def _write_trigger_file(
    path, events_seen, events, trigger_times, attributes=None, extra_datasets=None
):
    """Write ``trigger.h5``: attribute events_seen and the `attributes`,
    datasets event and trigger_time (s), plus optional int64 `extra_datasets`."""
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
        for name, values in (extra_datasets or {}).items():
            output.create_dataset(
                name, data=np.asarray(values, dtype=np.int64), dtype="int64"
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


def _samples_before(path, record, label, name=None):
    """The samples [V] before the pulse of the stored traces of a digitized
    file, of the electrode ``name`` only when it is given, one array per
    trace; ``label`` names the file and channel in an error."""
    try:
        before = samples_before_pulse(record.pre_window, record.sampling_period)
    except ValueError as error:
        raise ValueError(f"{path} {label}: {error}") from error
    pooled = []
    for event in record.events:
        for row, electrode in enumerate(event.electrodes):
            if name is not None and electrode != name:
                continue
            trace = trace_volts(record, event, row)
            if trace.size < before:
                raise ValueError(
                    f"{path} {label}: event {event.event} on {electrode} "
                    f"has {trace.size} "
                    f"samples, fewer than the {before} before the pulse"
                )
            pooled.append(trace[:before])
    return pooled


def _slot_edge(path, digitized, slot, slope, level):
    """The slope and level [V] of the slot ``slot`` of a coincidence, and
    what sets them, as the used dict of write_triggered. A slope None takes
    the pulse_edge of the electrodes of the slot, which must all go one
    way; a level None is set from the samples before the pulse of all the
    stored traces of the slot (Eq. (4)), NaN when the slot has none."""
    if slope is not None:
        used = {"slope": slope, "slope_from": "config"}
    else:
        edges = set(digitized.pulse_edge)
        if len(edges) != 1:
            raise ValueError(
                f"{path}: slot {slot}: its electrodes go {' and '.join(sorted(edges))}: "
                "give the slope of the slot in key 'slope'"
            )
        used = {"slope": edges.pop(), "slope_from": "pulse_edge"}
    if level is not None:
        used.update(level_V=float(level), level_from="config")
        return used
    if digitized.ideal:
        raise ValueError(
            f"{path}: slot {slot}: the 5-sigma level (key 'level_V' null) is only "
            "for a real digitizer with verified noise: write key 'level_V'"
        )
    # a slot with no stored trace has no level, whatever its pre-window
    if not any(len(event.electrodes) for event in digitized.events):
        used.update(level_V=float("nan"), level_from="none")
        return used
    pooled = _samples_before(path, digitized, f"slot {slot}")
    if not pooled:
        used.update(level_V=float("nan"), level_from="none")
        return used
    volts = np.concatenate(pooled)
    try:
        value, baseline, noise = level_from_waveforms(volts, used["slope"])
    except ValueError as error:
        raise ValueError(f"{path}: slot {slot}: {error}") from error
    used.update(
        level_V=value,
        level_from="waveforms",
        baseline_V=baseline,
        noise_V=noise,
        samples_used=int(volts.size),
    )
    return used


def _evaluate_slot(path, digitized, slot, slope, level):
    """Evaluate one coincidence slot on its already-read digitized file.

    Returns ``(hit_times, edge)`` where ``hit_times`` maps each hitting event
    number to its earliest crossing time [s] and ``edge`` holds the resolved
    slope/level metadata (including ``reached``).
    """
    edge = _slot_edge(path, digitized, slot, slope, level)
    # A level no sample of the slot reaches leaves it hit in no event.
    edge["reached"] = require_representable(
        digitized,
        edge["level_V"],
        path,
        "key 'level_V'",
        f"digitizer.{slot}",
        edge["slope"],
    )
    numbers = [event.event for event in digitized.events]
    if len(set(numbers)) != len(numbers):
        raise ValueError(f"{path} has an event number twice")
    hits: dict[int, float] = {}
    if math.isfinite(edge["level_V"]) and edge["reached"]:
        for event in digitized.events:
            time = _slot_hit_time(digitized, event, edge["level_V"], edge["slope"])
            if time is not None:
                hits[event.event] = time
    return hits, edge


def slot_hit_events(digitizer_path, settings: CoincidenceSettings, slot: str) -> set[int]:
    """Event numbers that cross the coincidence trigger threshold of ``slot``."""
    if slot not in settings.slots:
        raise ValueError(f"slot {slot!r} is not one of the coincidence slots {list(settings.slots)}")
    digitized = read_digitized(digitizer_path, f"digitizer.{slot}")
    hits, _ = _evaluate_slot(
        digitizer_path,
        digitized,
        slot,
        settings.slope[slot],
        settings.level_V[slot],
    )
    return set(hits)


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
    in it, is not hit. Each slot crosses its own level with its own slope,
    set from its waveforms where the settings leave them None (_slot_edge);
    a level no waveform set (NaN, level_from "none", before the pre-window
    is looked at) leaves its slot hit in no event.

    Returns, for every slot with a file, the used dict of its edge: slope,
    level_V [V], slope_from, level_from, and baseline_V, noise_V [V] and
    samples_used when the level is set from the waveforms; and reached,
    False for a level beyond a rail no sample of the slope of the slot is
    clipped at (require_representable), which leaves the slot hit in no
    event.
    """
    slots = list(settings.slots)
    if set(digitizer_paths) != set(slots) or set(trigger_paths) != set(slots):
        raise ValueError(
            f"digitizer_paths and trigger_paths must have exactly the slots {slots}"
        )
    waveforms = {
        slot: read_digitized(digitizer_paths[slot], f"digitizer.{slot}")
        for slot in slots
        if digitizer_paths[slot] is not None
    }
    slot_hits: dict[str, dict[int, float]] = {}
    edges = {}
    seen_sets: list[set[int]] = []
    for slot, digitized in waveforms.items():
        hits, edge = _evaluate_slot(
            digitizer_paths[slot],
            digitized,
            slot,
            settings.slope[slot],
            settings.level_V[slot],
        )
        slot_hits[slot] = hits
        edges[slot] = edge
        seen_sets.append({event.event for event in digitized.events})
    numbers = sorted(set().union(*seen_sets)) if seen_sets else []
    used_slots = settings.require.names()
    all_slots = parse_require("all", slots)
    slot_events: dict[str, list[int]] = {slot: [] for slot in slots}
    coincidence_events: list[int] = []
    recorded = []
    for number in numbers:
        hit_times = {}
        for slot, hits in slot_hits.items():
            time = hits.get(number)
            if time is not None:
                hit_times[slot] = time + settings.cable_delay_s[slot]
                slot_events[slot].append(number)
        used_hits = {slot: time for slot, time in hit_times.items() if slot in used_slots}
        trigger_time = coincidence_time(
            settings.require, used_hits, settings.coincidence_window_s
        )
        if trigger_time is not None:
            recorded.append((number, trigger_time))
        if (
            coincidence_time(all_slots, hit_times, settings.coincidence_window_s)
            is not None
        ):
            coincidence_events.append(number)
    window_s = (
        float("nan")
        if settings.coincidence_window_s is None
        else float(settings.coincidence_window_s)
    )
    for slot in slots:
        slope = edges[slot]["slope"] if slot in edges else settings.slope[slot]
        level = edges[slot]["level_V"] if slot in edges else settings.level_V[slot]
        _write_trigger_file(
            trigger_paths[slot],
            len(numbers),
            [item[0] for item in recorded],
            [item[1] for item in recorded],
            attributes={
                "mode": "coincidence",
                "require": settings.require_text,
                "slope": slope if slope is not None else "",
                "level_V": float(level) if level is not None else float("nan"),
                "coincidence_window_s": window_s,
                "cable_delay_s": float(settings.cable_delay_s[slot]),
                "slots": list(slots),
            },
            extra_datasets={
                "seen_event": numbers,
                "slot_event": slot_events[slot],
                "coincidence_event": coincidence_events,
            },
        )
    recorded_numbers = {item[0] for item in recorded}
    panels = []
    for slot in slots:
        kept: list[float] = []
        dropped: list[float] = []
        slope = edges[slot]["slope"] if slot in edges else settings.slope[slot]
        for event in waveforms[slot].events if slot in waveforms else []:
            if len(event.electrodes) == 0:
                continue
            digitized = waveforms[slot]
            values = [
                amplitude(trace_volts(digitized, event, row), slope)
                for row in range(len(event.electrodes))
            ]
            value = min(values) if slope == "falling" else max(values)
            (kept if event.event in recorded_numbers else dropped).append(value)
        level = edges[slot]["level_V"] if slot in edges else settings.level_V[slot]
        panels.append((slot, kept, dropped, level))
    if any(kept or dropped for _, kept, dropped, _ in panels):
        draw_trigger_amplitude(plot_path, panels)
    return edges


def _edge_from_digitized(paths, digitized, condition: TriggerCondition):
    """Resolve an edge condition from already-read digitized files."""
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
                pooled.extend(_samples_before(path, record, condition.channel, name))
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


def edge_from_digitized_files(digitizer_paths, condition: TriggerCondition):
    """The edge `condition` with its slope and level set, and what sets them.

    All files belong to one scan point: their pulse_edge and their being
    ideal or real must agree. A slope left None takes the pulse_edge of the
    source electrode. A level left None is set from the pre-pulse samples of
    the source channel over every event of every file (Eq. (4)), rounded
    once away from the baseline, regardless of the files' ADC ranges.
    A channel with no waveform at all gives NaN and level_from "none" before the
    pre-window is even looked at. A level left None on an ideal digitizer is
    refused."""
    paths = list(digitizer_paths)
    if not paths:
        raise ValueError("there is no digitizer file to set the trigger level from")
    digitized = [read_digitized(path) for path in paths]
    return _edge_from_digitized(paths, digitized, condition)


def write_triggered(
    digitizer_path,
    trigger_path,
    conditions: TriggerConditions,
    plot_path,
    resolved_edge=None,
    slot="digitizer",
):
    """Write event numbers and trigger times to ``trigger.h5``.

    An edge whose slope or level is None has it set first (see
    edge_from_digitized_files) unless ``resolved_edge`` is given: the edge
    and its used dict set once for the whole scan point by
    edge_from_digitized_files. The slope and level used and where they come from
    are attributes of the file. ``slot`` names the slot of the digitized file
    in the error of a level its ADC cannot represent. Returns them for an
    edge, as a dict with the keys slope, level_V [V], slope_from, level_from,
    pulse_edge (the way the pulses of the source electrode go), and
    baseline_V, noise_V [V], and samples_used when the level is set from the
    waveforms; None for a pattern or the all trigger."""
    digitized = read_digitized(digitizer_path, slot)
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
            {"mode": "all", "source": ""},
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
            edge, used = _edge_from_digitized([digitizer_path], [digitized], condition)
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
    reached = []
    for condition in conditions:
        if conditions.mode == "edge":
            what = f"trigger.level_V of {condition.channel}"
            direction = condition.slope
        else:
            what = f"trigger.channels.{condition.channel}.level_V"
            direction = _STATE_EDGE[condition.state]
        reached.append(
            require_representable(
                digitized, condition.level_V, digitizer_path, what, slot, direction
            )
        )
    recorded = []
    # A level no sample reaches records no event: an edge is never crossed,
    # and a pattern channel never leaves its state, or never enters it.
    for event in digitized.events if all(reached) else []:
        trigger_time = _trigger_time(event, digitized, conditions)
        if trigger_time is not None:
            recorded.append((event, trigger_time))
    _write_trigger_file(
        trigger_path,
        len(digitized.events),
        [item[0].event for item in recorded],
        [item[1] for item in recorded],
        {"mode": "pattern", "source": ""}
        if used is None
        else {
            "mode": "edge",
            "source": conditions.conditions[0].channel,
            **{
                key: used[key]
                for key in ("slope", "level_V", "slope_from", "level_from")
            },
        },
    )
    recorded_numbers = {item[0].event for item in recorded}
    panels = []
    for condition in conditions:
        direction = condition.slope or condition.state
        kept, dropped = split_amplitudes(
            digitized, condition.place, direction, recorded_numbers
        )
        panels.append((condition.channel, kept, dropped, condition.level_V))
    if any(kept or dropped for _, kept, dropped, _ in panels):
        draw_trigger_amplitude(plot_path, panels)
    return used


_TRIGGER_DATASETS = {"event", "trigger_time"}
_COINCIDENCE_DATASETS = {"seen_event", "slot_event", "coincidence_event"}


def read_triggered(path):
    """Read a trigger result file."""
    with h5py.File(str(path), "r") as file:
        keys = set(file)
        if not _TRIGGER_DATASETS.issubset(keys) or not keys.issubset(
            _TRIGGER_DATASETS | _COINCIDENCE_DATASETS
        ):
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


def read_trigger_stages(path) -> TriggerStages:
    """Read event lists and metadata of the trigger stages from ``trigger.h5``."""
    with h5py.File(str(path), "r") as file:
        events_seen = int(file.attrs["events_seen"])
        event = file["event"][()].astype(np.int64)
        seen = file["seen_event"][()].astype(np.int64) if "seen_event" in file else None
        slot = file["slot_event"][()].astype(np.int64) if "slot_event" in file else None
        coinc = (
            file["coincidence_event"][()].astype(np.int64)
            if "coincidence_event" in file
            else None
        )
        mode = str(file.attrs["mode"]) if "mode" in file.attrs else None
        require = str(file.attrs["require"]) if "require" in file.attrs else None
        raw_window = (
            float(file.attrs["coincidence_window_s"])
            if "coincidence_window_s" in file.attrs
            else float("nan")
        )
        window_s = None if np.isnan(raw_window) else raw_window
        raw_level = (
            float(file.attrs["level_V"]) if "level_V" in file.attrs else float("nan")
        )
        level_V = None if np.isnan(raw_level) else raw_level
        raw_delay = (
            float(file.attrs["cable_delay_s"])
            if "cable_delay_s" in file.attrs
            else float("nan")
        )
        cable_delay_s = None if np.isnan(raw_delay) else raw_delay
    return TriggerStages(
        events_seen,
        event,
        seen,
        slot,
        coinc,
        mode,
        require,
        window_s,
        level_V,
        cable_delay_s,
    )
