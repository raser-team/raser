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


@pytest.mark.parametrize(
    ("start", "stop", "step", "expected"),
    [
        (-0.5, 0.5, 0.25, [-0.5, -0.25, 0, 0.25, 0.5]),
        (-0.5, 0.6, 0.25, [-0.5, -0.25, 0, 0.25, 0.5, 0.6]),
        (-0.6, 0, 0.25, [-0.6, -0.35, -0.1, 0]),
        (-1e-9, 0, 0.25, [-1e-9, 0]),
        (-1, 0, 2, [-1, 0]),
        (-1, 0, 1.0000000001, [-1, 0]),
        (0, 0.500000005, 0.25, [0, 0.25, 0.500000005]),
        (
            -0.300000001,
            0.3,
            0.1,
            [-0.300000001, -0.200000001, -0.100000001, 0, 0.099999999, 0.199999999, 0.3],
        ),
    ],
)
def test_grid_includes_the_endpoints_and_zero(start, stop, step, expected):
    settings = sweep_settings(
        {**SWEEP, "gate_start": start, "gate_stop": stop, "gate_step": step}
    )
    voltages = gate_voltages(settings)
    assert voltages == pytest.approx(expected, abs=1e-15)
    assert voltages[0] == start and voltages[-1] == stop and 0.0 in voltages


def test_grid_at_the_point_limit_is_valid():
    settings = sweep_settings(
        {**SWEEP, "gate_start": -5000, "gate_stop": 5000, "gate_step": 1}
    )
    assert len(gate_voltages(settings)) == 10_001

