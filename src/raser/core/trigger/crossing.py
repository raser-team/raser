"""Linear threshold crossings and low/high waveform intervals."""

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
            return crossing_time(
                previous,
                current,
                level,
                t_first + (index - 1) * period,
                t_first + index * period,
            )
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
    boundaries = [t_first, t_first + (values.size - 1) * period]
    for index in range(1, values.size):
        previous, current = values[index - 1], values[index]
        previous_time = t_first + (index - 1) * period
        current_time = t_first + index * period
        if previous == level:
            boundaries.append(previous_time)
        if current == level:
            boundaries.append(current_time)
        if (previous < level and current > level) or (
            previous > level and current < level
        ):
            boundaries.append(
                crossing_time(
                    previous,
                    current,
                    level,
                    previous_time,
                    current_time,
                )
            )
    boundaries.sort()

    def value_at(time):
        index = min(int(np.floor((time - t_first) / period)), values.size - 2)
        fraction = (time - (t_first + index * period)) / period
        return values[index] + fraction * (values[index + 1] - values[index])

    def in_state(value):
        return value < level if state == "low" else value > level

    intervals = []
    for start, stop in zip(boundaries, boundaries[1:]):
        if stop <= start or not in_state(value_at((start + stop) / 2)):
            continue
        # Every boundary comes from a raw sample that lies on the level or
        # from a strict crossing, so each cell is already decided by the
        # samples. Merging a cell with its neighbour would need the voltage
        # at the absolute time of the shared boundary; that recomputation
        # rounds a sample exactly on the level into the state and welds the
        # two sides (seen at 10 ns with a 2 ns period).
        intervals.append((float(start), float(stop)))
    return intervals
