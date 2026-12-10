"""Inputs to an electron-only DC transfer sweep."""

import math


SWEEP_KEYS = ("drain_bias", "gate_start", "gate_stop", "gate_step")
MAX_GATE_POINTS = 10_001
# Two voltages closer than this fraction of the step are the same grid point.
SAME_POINT = 1e-6


def sweep_settings(options):
    """The four voltages of the transfer sweep, in V, from the field
    settings of `raser hemt`, read before any mesh is built."""
    result = {}
    for key in SWEEP_KEYS:
        value = options.get(key)
        if value is None:
            raise ValueError(f"no field.{key}: the HEMT transfer sweep takes it from the config.json of `raser hemt`")
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise TypeError(f"field.{key} must be a number in V")
        if not math.isfinite(value):
            raise ValueError(f"field.{key} must be finite")
        result[key] = float(value)
    if not 0 <= result["drain_bias"] <= 0.2:
        raise ValueError("field.drain_bias must be in [0, 0.2] V")
    gate_voltages(result)
    return result


def gate_voltages(settings):
    """The ascending gate grid: point k is gate_start + k * gate_step,
    the first point is gate_start and the last is gate_stop."""
    start, stop, step = (settings[key] for key in SWEEP_KEYS[1:])
    if step <= 0 or start > 0 or stop < 0:
        raise ValueError("Gate sweep requires a positive step and start <= 0 <= stop")
    steps = (stop - start) / step
    if not math.isfinite(steps):
        raise ValueError("Gate sweep span divided by its step must be finite")
    last = math.floor(steps + SAME_POINT)
    tolerance = SAME_POINT * step
    stop_on_grid = last > 0 and abs(start + last * step - stop) <= tolerance
    count = last + 1 + (not stop_on_grid and stop != start)
    if count > MAX_GATE_POINTS:
        raise ValueError(f"Gate sweep may contain at most {MAX_GATE_POINTS} points")
    values = [start]
    for k in range(1, last + 1):
        value = start + k * step
        values.append(0.0 if abs(value) <= tolerance else value)
    if stop_on_grid:
        values[-1] = stop
    elif stop != start:
        values.append(stop)
    if 0.0 not in values:
        raise ValueError("Gate sweep grid must include Vg=0")
    return values
