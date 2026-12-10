"""Gate-grid and transfer-sweep input validation before the field solve."""

import pytest

from raser.core.field.hemt_sweep import gate_voltages, sweep_settings


SWEEP = {"drain_bias": 0.05, "gate_start": -3.0, "gate_stop": 1.0, "gate_step": 0.25}


@pytest.mark.parametrize("key", SWEEP)
def test_every_sweep_setting_is_required(key):
    with pytest.raises(ValueError, match=rf"no field\.{key}: .*raser hemt"):
        sweep_settings({name: value for name, value in SWEEP.items() if name != key})


@pytest.mark.parametrize("value", [True, "0.05"])
def test_sweep_rejects_non_numeric_values(value):
    with pytest.raises(TypeError, match=r"field\.drain_bias must be a number"):
        sweep_settings({**SWEEP, "drain_bias": value})


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"gate_start": float("nan")}, "gate_start must be finite"),
        ({"gate_step": float("inf")}, "gate_step must be finite"),
        ({"drain_bias": -0.01}, r"must be in \[0, 0.2\] V"),
        ({"drain_bias": 0.21}, r"must be in \[0, 0.2\] V"),
        ({"gate_step": 0}, "requires a positive step"),
        ({"gate_step": -0.25}, "requires a positive step"),
        ({"gate_start": 0.25}, "requires a positive step"),
        ({"gate_stop": -0.25}, "requires a positive step"),
        ({"gate_step": 1e-320}, "span divided by its step must be finite"),
        ({"gate_start": -0.2}, "must include Vg=0"),
        ({"gate_step": 1e-9}, "at most 10001 points"),
        (
            {"gate_start": 0, "gate_stop": 10_000.5, "gate_step": 1},
            "at most 10001 points",
        ),
    ],
)
def test_sweep_rejects_unusable_voltages(changes, message):
    with pytest.raises(ValueError, match=message):
        sweep_settings({**SWEEP, **changes})


STARTS = (0.0, -1e-9, -0.3, -0.300000001, -0.5, -1.0, -2.9999999, -3.0)
STOPS = (0.0, 1e-7, 0.3, 0.500000005, 0.6, 0.999999, 1.0, 1.0000001)
STEPS = (1e-3, 0.1, 0.25, 0.3, 0.999999, 1.0, 1.0000000001, 2.0)
GRIDS = [(start, stop, step) for start in STARTS for stop in STOPS for step in STEPS]


@pytest.mark.parametrize(("start", "stop", "step"), GRIDS)
def test_grid_rises_from_its_start_to_its_stop(start, stop, step):
    tolerance = 1e-6 * step
    settings = {"gate_start": start, "gate_stop": stop, "gate_step": step}
    # 0 V lies on the grid when a point i * step from the start is within
    # the tolerance of 0 V and not within it of the stop, or the stop is 0 V.
    zero = stop == 0 or any(
        abs(start + i * step) <= tolerance and start + i * step < stop - tolerance
        for i in range(int((stop - start) / step) + 2)
    )
    if not zero:
        with pytest.raises(ValueError, match="must include Vg=0"):
            gate_voltages(settings)
        return
    grid = gate_voltages(settings)
    assert all(a < b for a, b in zip(grid, grid[1:]))
    assert start <= grid[0] and grid[-1] == stop and 0.0 in grid
    if start < stop - tolerance:
        assert grid[0] == (0.0 if abs(start) <= tolerance else start)
    else:
        assert grid == [stop]
    # A point taken as 0 V moves by up to the tolerance, so a gap next to it
    # differs from the step by up to that much more.
    assert all(b - a == pytest.approx(step, abs=2 * tolerance) for a, b in zip(grid[:-1], grid[1:-1]))
    if len(grid) > 1:
        assert grid[-1] - grid[-2] <= step + 2 * tolerance


def test_grid_ends_at_a_stop_less_than_one_step_from_the_start():
    assert gate_voltages({"gate_start": 0.0, "gate_stop": 0.999999, "gate_step": 1.0}) == [0.0, 0.999999]


def test_grid_whose_zero_lies_within_the_tolerance_of_its_stop_has_no_zero():
    with pytest.raises(ValueError, match="must include Vg=0"):
        gate_voltages({"gate_start": -0.5, "gate_stop": 1e-7, "gate_step": 0.5})


def test_grid_at_the_point_limit_is_valid():
    settings = sweep_settings(
        {**SWEEP, "gate_start": -5000, "gate_stop": 5000, "gate_step": 1}
    )
    assert len(gate_voltages(settings)) == 10_001
