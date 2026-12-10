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
    """The ascending gate grid: gate_start + i * gate_step for every i whose
    point lies below gate_stop by more than SAME_POINT of a step, then
    gate_stop itself. A point within SAME_POINT of a step of 0 V is 0 V."""
    start, stop, step = (settings[key] for key in SWEEP_KEYS[1:])
    if step <= 0 or start > 0 or stop < 0:
        raise ValueError("Gate sweep requires a positive step and start <= 0 <= stop")
    steps = (stop - start) / step
    if not math.isfinite(steps):
        raise ValueError("Gate sweep span divided by its step must be finite")
    if steps >= MAX_GATE_POINTS:
        raise ValueError(f"Gate sweep may contain at most {MAX_GATE_POINTS} points")
    tolerance = SAME_POINT * step
    values = []
    for i in range(math.ceil(steps)):
        value = start + i * step
        if value >= stop - tolerance:
            break
        values.append(0.0 if abs(value) <= tolerance else value)
    values.append(stop)
    if len(values) > MAX_GATE_POINTS:
        raise ValueError(f"Gate sweep may contain at most {MAX_GATE_POINTS} points")
    if 0.0 not in values:
        raise ValueError("Gate sweep grid must include Vg=0")
    return values
