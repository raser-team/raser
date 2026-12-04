"""Linear threshold crossings and low/high waveform intervals."""

import math

import numpy as np


def crossing_time(previous, current, level, previous_time, current_time):
    """Return equation (1) for two samples on opposite sides of a level."""
    denominator = float(current) - float(previous)
    if denominator == 0:
        raise ValueError("crossing samples must have different voltages")
    return float(
        previous_time
        + (float(level) - float(previous))
        / denominator
        * (float(current_time) - float(previous_time))
    )


def first_crossing(volts, level, slope, t_first, period):
    """Return the first crossing in the requested direction."""
    values = np.asarray(volts, dtype=np.float64)
    if values.ndim != 1:
        raise ValueError("volts must be one-dimensional")
    if slope not in {"falling", "rising"}:
        raise ValueError("slope must be 'falling' or 'rising'")
    if not np.isfinite(values).all():
        raise ValueError("volts must be finite")
    level = float(level)
    t_first = float(t_first)
    period = float(period)
    if (
        not np.isfinite(level)
        or not np.isfinite(t_first)
        or not np.isfinite(period)
        or period <= 0
    ):
        raise ValueError("level and t_first must be finite and period must be positive")
    if values.size < 2:
        return None
    for index in range(1, values.size):
        previous, current = values[index - 1], values[index]
        if slope == "falling":
            crossed = previous > level >= current
        else:
            crossed = previous < level <= current
        if crossed:
            fraction = (level - float(previous)) / (float(current) - float(previous))
            return float(t_first + ((index - 1) + fraction) * period)
    return None


def state_intervals(volts, level, state, t_first, period):
    """Return the intervals in which a sampled channel has ``state``.

    A sample on the level and a segment that stays on it belong to neither
    state: the boundaries include every sample equal to the level, so a
    plateau does not extend an interval before or after it.
    """
    values = np.asarray(volts, dtype=np.float64)
    if values.ndim != 1:
        raise ValueError("volts must be one-dimensional")
    if state not in {"low", "high"}:
        raise ValueError("state must be 'low' or 'high'")
    if values.size < 2:
        return []
    level = float(level)
    t_first = float(t_first)
    period = float(period)
    if (
        not np.isfinite(values).all()
        or not np.isfinite(level)
        or not np.isfinite(t_first)
        or not np.isfinite(period)
        or period <= 0
    ):
        raise ValueError(
            "volts, level, and t_first must be finite and period must be positive"
        )
    # Partition and test intervals in sample-index coordinates [0, N - 1]
    # before shifting by t_first so large time offsets (e.g. 1e9 s) cannot
    # collapse sub-ulp interval midpoints onto a threshold boundary.
    boundaries = [0.0, float(values.size - 1)]
    for index in range(1, values.size):
        previous, current = float(values[index - 1]), float(values[index])
        if previous == level:
            boundaries.append(float(index - 1))
        if current == level:
            boundaries.append(float(index))
        if (previous < level and current > level) or (
            previous > level and current < level
        ):
            fraction = (level - previous) / (current - previous)
            boundaries.append(float((index - 1) + fraction))
    boundaries.sort()

    def in_state(value: float) -> bool:
        return value < level if state == "low" else value > level

    def segment_active(y0: float, y1: float) -> bool:
        if state == "high":
            return (y0 >= level and y1 >= level) and (y0 > level or y1 > level)
        return (y0 <= level and y1 <= level) and (y0 < level or y1 < level)

    intervals = []
    for u_start, u_stop in zip(boundaries, boundaries[1:]):
        if u_stop <= u_start:
            continue
        k_interior = math.floor(u_start) + 1
        if k_interior < u_stop:
            active = in_state(float(values[k_interior]))
        else:
            index = min(int(math.floor(u_start)), values.size - 2)
            y0 = float(values[index])
            y1 = float(values[index + 1])
            if u_start == index and u_stop == index + 1:
                if (y0 < level < y1) or (y0 > level > y1):
                    fraction = (level - y0) / (y1 - y0)
                    active = in_state(y1 if fraction < 0.5 else y0)
                else:
                    active = segment_active(y0, y1)
            elif u_start == index:
                active = in_state(y0)
            else:
                active = in_state(y1)
        if not active:
            continue
        start_time = float(t_first + u_start * period)
        stop_time = float(t_first + u_stop * period)
        if stop_time > start_time:
            intervals.append((start_time, stop_time))
    return intervals
