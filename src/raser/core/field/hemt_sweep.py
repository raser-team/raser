"""Inputs to an electron-only DC transfer sweep."""

import math


SWEEP_KEYS = ("drain_bias", "gate_start", "gate_stop", "gate_step")
MAX_GATE_POINTS = 10_001


def _gate_grid_size(start, stop, step):
    intervals = (stop - start) / step
    if not math.isfinite(intervals):
        raise ValueError("Gate sweep span divided by its step must be finite")
    count = math.floor(intervals + 1e-10) + 1
    if count > MAX_GATE_POINTS:
        raise ValueError(f"Gate sweep may contain at most {MAX_GATE_POINTS} points")
    last = round(start + (count - 1) * step, 10)
    append_stop = abs(last - stop) > 1e-8 or (stop == 0 and last != 0)
    if count == MAX_GATE_POINTS and append_stop:
        raise ValueError(f"Gate sweep may contain at most {MAX_GATE_POINTS} points")
    return count, append_stop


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
    start, stop, step = (result[key] for key in SWEEP_KEYS[1:])
    if step <= 0 or start > 0 or stop < 0:
        raise ValueError("Gate sweep requires a positive step and start <= 0 <= stop")
    _gate_grid_size(start, stop, step)
    interval = -start / step
    if abs(stop) >= 1e-8 and abs(start + round(interval) * step) >= 1e-8:
        raise ValueError("Gate sweep grid must include Vg=0")
    return result


def gate_voltages(settings):
    """Generate the ascending grid, including its endpoints and zero."""
    start, stop, step = (settings[key] for key in SWEEP_KEYS[1:])
    count, append_stop = _gate_grid_size(start, stop, step)
    values = [round(start + i * step, 10) for i in range(count)]
    if append_stop:
        values.append(stop)
    if len(set(values)) != len(values):
        raise ValueError("Gate sweep step is too small to give distinct voltages")
    return values
