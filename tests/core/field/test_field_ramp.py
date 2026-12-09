from __future__ import annotations

import math
from types import SimpleNamespace
from typing import Any

import pytest

from raser.core.field import loop_section
from raser.core.field.solver_section import _resolve_impact_model
from raser.core.field.solver_section import _voltage_milestones


@pytest.fixture
def solved(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The kinds of solve a bias step asks of devsim, in order."""
    kinds: list[str] = []
    devsim = SimpleNamespace(
        error=RuntimeError,
        set_parameter=lambda **_: None,
        circuit_alter=lambda **_: None,
        solve=lambda **asked: kinds.append(asked["type"]),
        get_dimension=lambda **_: 1,
        get_contact_list=lambda **_: ["top", "bot"],
        get_contact_equation_list=lambda **_: (
            "ElectronContinuityEquation",
            "HoleContinuityEquation",
        ),
        get_contact_current=lambda **asked: 1.0 if asked["contact"] == "top" else -1.0,
        get_node_model_values=lambda **_: [0.0],
        set_node_values=lambda **_: None,
        get_circuit_node_value=lambda **_: 1.0,
    )
    monkeypatch.setattr(loop_section, "devsim", devsim)
    monkeypatch.setattr(
        loop_section.physics_drift_diffusion, "PrintCurrents", lambda **_: None
    )
    return kinds


@pytest.mark.parametrize(
    ("solve_model", "with_noise", "each_step"),
    [
        (None, False, ["dc"]),
        ("cv", False, ["dc", "ac"]),
        (None, True, ["dc", "noise"]),
        ("cv", True, ["dc", "ac", "noise"]),
        ("wf", True, ["dc"]),
    ],
)
def test_every_bias_step_gives_one_value_of_each_curve_that_was_asked_for(
    solved: list[str], solve_model: Any, with_noise: bool, each_step: list[str]
) -> None:
    paras = {
        "absolute_error_VoltageSteps": 1.0,
        "relative_error_VoltageSteps": 1.0,
        "maximum_iterations_VoltageSteps": 1,
        "frequency": 1.0,
        "acreal": 1.0,
        "acimag": 0.0,
    }
    ramp = loop_section.loop_section(paras, "d", "r", solve_model, False, "folder", with_noise)

    for bias in (1.0, 2.0):
        ramp.loop_solver(circuit_contact="top", v_trial=bias, area_factor=1.0)

    assert solved == each_step * 2
    assert ramp.get_voltage_values() == [1.0, 2.0]
    assert len(ramp.get_current_values()) == (0 if solve_model == "wf" else 2)
    assert len(ramp.get_cap_values()) == 2 * each_step.count("ac")
    assert len(ramp.get_noise_values()) == 2 * each_step.count("noise")


def test_the_capacitance_of_a_step_is_the_current_of_the_source_over_its_excitation(
    solved: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    # 3 pF at 1 kHz under 2j V: the source carries -j 2 pi f C times 2j V, a real current
    frequency_hz, farad = 1e3, 3e-12
    current_a = -2j * math.pi * frequency_hz * farad * 2j
    monkeypatch.setattr(
        loop_section.devsim,
        "get_circuit_node_value",
        lambda **asked: {"ssac_real": current_a.real, "ssac_imag": current_a.imag}[asked["solution"]],
    )
    paras = {
        "absolute_error_VoltageSteps": 1.0,
        "relative_error_VoltageSteps": 1.0,
        "maximum_iterations_VoltageSteps": 1,
        "frequency": frequency_hz,
        "acreal": 0.0,
        "acimag": 2.0,
    }
    ramp = loop_section.loop_section(paras, "d", "r", "cv", False, "folder")

    ramp.loop_solver(circuit_contact="top", v_trial=1.0, area_factor=0.5)

    # in pF, times the area factor
    assert ramp.get_cap_values() == pytest.approx([1.5], rel=1e-12, abs=0)


@pytest.mark.parametrize(("dimension", "unit"), [(1, "A/cm^2"), (2, "A/cm"), (3, "A")])
@pytest.mark.parametrize("top_current", [2.0, math.nan, math.inf])
def test_a_failed_current_balance_is_not_recorded(
    solved: list[str],
    monkeypatch: pytest.MonkeyPatch,
    dimension: int,
    unit: str,
    top_current: float,
) -> None:
    saved: list[str] = []
    monkeypatch.setattr(loop_section.devsim, "get_dimension", lambda **_: dimension)
    monkeypatch.setattr(
        loop_section.devsim,
        "get_contact_current",
        lambda **kw: top_current if kw["contact"] == "top" else -1.0,
    )
    monkeypatch.setattr(
        loop_section.devsim,
        "write_devices",
        lambda **kw: saved.append(kw["file"]),
        raising=False,
    )
    paras = {
        "absolute_error_VoltageSteps": 1.0,
        "relative_error_VoltageSteps": 1.0,
        "maximum_iterations_VoltageSteps": 1,
    }
    ramp = loop_section.loop_section(paras, "d", "r", None, False, "folder")

    with pytest.raises(loop_section.Unbalanced) as refusal:
        ramp.loop_solver(circuit_contact="top", v_trial=1.0, area_factor=1.0)

    assert solved == ["dc"]
    assert str(refusal.value).endswith(f"1e-18 {unit}")
    assert saved == ["folder/last_solvable.dd"]
    assert ramp.get_voltage_values() == []
    assert ramp.get_current_values() == []
    assert ramp.solved == []


@pytest.mark.parametrize("solve_model", ["cv", None, "wf"])
def test_only_a_capacitance_curve_refuses_an_excitation_of_zero_before_any_solve(
    solved: list[str], solve_model: Any
) -> None:
    paras = {"frequency": 1e3, "acreal": 0.0, "acimag": 0.0}

    if solve_model == "cv":
        with pytest.raises(ValueError, match="excitation"):
            loop_section.loop_section(paras, "d", "r", solve_model, False, "folder")
    else:
        loop_section.loop_section(paras, "d", "r", solve_model, False, "folder")
    assert solved == []


@pytest.mark.parametrize("frequency_hz", [0.0, math.nan, math.inf])
def test_a_noise_curve_refuses_a_frequency_it_cannot_be_solved_at_before_any_solve(
    solved: list[str], frequency_hz: float
) -> None:
    paras = {"frequency": frequency_hz, "acreal": 1.0, "acimag": 0.0}

    with pytest.raises(ValueError, match="frequency"):
        loop_section.loop_section(paras, "d", "r", None, False, "folder", with_noise=True)
    assert solved == []


def _ramp_on_a_line(monkeypatch: pytest.MonkeyPatch, fails_at: float | None = None):
    """A ramp over a fake devsim whose solution at a bias is bias * (0, 0.5, 1)
    for the potential and bias + 1 for both carriers. Returns the ramp and the
    list of what every solve started from."""
    state = {"Potential": [9.0, 9.0, 9.0], "Electrons": [9.0] * 3, "Holes": [9.0] * 3}
    bias = {"value": 0.0}
    started: list[dict[str, list[float]]] = []

    def solve(**_: Any) -> None:
        started.append({name: list(values) for name, values in state.items()})
        if bias["value"] == fails_at:
            for name in state:
                state[name] = [-7.0, -7.0, -7.0]  # what a failed solve leaves behind
            raise RuntimeError("Convergence failure")
        state["Potential"] = [bias["value"] * x for x in (0.0, 0.5, 1.0)]
        state["Electrons"] = state["Holes"] = [bias["value"] + 1.0] * 3

    def set_parameter(**given: Any) -> None:
        bias["value"] = given["value"]

    def set_node_values(**given: Any) -> None:
        state[given["name"]] = list(given["values"])

    devsim = SimpleNamespace(
        error=RuntimeError,
        set_parameter=set_parameter,
        solve=solve,
        get_dimension=lambda **_: 1,
        get_contact_list=lambda **_: ["top", "bot"],
        get_contact_equation_list=lambda **_: (
            "ElectronContinuityEquation",
            "HoleContinuityEquation",
        ),
        get_contact_current=lambda **asked: 1.0 if asked["contact"] == "top" else -1.0,
        get_node_model_values=lambda **asked: state[asked["name"]],
        set_node_values=set_node_values,
        write_devices=lambda **_: None,
    )
    monkeypatch.setattr(loop_section, "devsim", devsim)
    monkeypatch.setattr(
        loop_section.physics_drift_diffusion, "PrintCurrents", lambda **_: None
    )
    paras = {
        "absolute_error_VoltageSteps": 1.0,
        "relative_error_VoltageSteps": 1.0,
        "maximum_iterations_VoltageSteps": 1,
    }
    ramp = loop_section.loop_section(paras, "d", "r", None, False, "folder")
    return ramp, started


def test_a_bias_step_starts_from_the_potential_carried_on_along_the_last_two_biases(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ramp, started = _ramp_on_a_line(monkeypatch)

    for bias in (0.0, 1.0, 3.0):
        ramp.loop_solver(circuit_contact="top", v_trial=bias, area_factor=1.0)

    # from 0 V and 1 V on to 3 V: the potential of 3 V itself, the carriers of 1 V
    assert started[2] == {
        "Potential": [0.0, 1.5, 3.0],
        "Electrons": [2.0, 2.0, 2.0],
        "Holes": [2.0, 2.0, 2.0],
    }


def test_the_try_after_a_failed_step_starts_from_the_solved_biases_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ramp, started = _ramp_on_a_line(monkeypatch, fails_at=3.0)

    for bias in (0.0, 1.0):
        ramp.loop_solver(circuit_contact="top", v_trial=bias, area_factor=1.0)
    with pytest.raises(RuntimeError):
        ramp.loop_solver(circuit_contact="top", v_trial=3.0, area_factor=1.0)
    ramp.loop_solver(circuit_contact="top", v_trial=2.0, area_factor=1.0)

    assert started[3] == {
        "Potential": [0.0, 1.0, 2.0],
        "Electrons": [2.0, 2.0, 2.0],
        "Holes": [2.0, 2.0, 2.0],
    }


def test_field_solver_uses_enabled_avalanche_and_includes_final_bias() -> None:
    disabled = SimpleNamespace(has_avalanche=False, avalanche_model="vanOverstraeten")
    enabled = SimpleNamespace(has_avalanche=True, avalanche_model="vanOverstraeten")

    assert _resolve_impact_model(disabled) is None
    assert _resolve_impact_model(enabled) == "vanOverstraeten"
    assert _voltage_milestones(350.0, 100.0) == [100.0, 200.0, 300.0, 350.0]
    assert _voltage_milestones(-250.0, 100.0) == [-100.0, -200.0, -250.0]


def _fluence_ramp(target, works, limit=60):
    """Run raise_fluence over a solve that `works(trial, reached)` decides.
    Returns what was tried, the fluence reached before each try, how often restore ran, and the fluences reached."""
    tried: list[float] = []
    before: list[float] = []
    restored: list[int] = []
    state = {"reached": 0.0}

    def solve(flux: float) -> bool:
        tried.append(flux)
        before.append(state["reached"])
        assert len(tried) <= limit, "too many solves"
        if works(flux, state["reached"]):
            state["reached"] = flux
            return True
        return False

    def restore() -> None:
        restored.append(len(tried))

    kwargs = dict(first_share=0.01, increase=2.0, decrease=0.5)
    return tried, before, restored, solve, restore, kwargs


def test_a_fluence_that_always_solves_is_raised_in_doubling_steps_and_ends_on_the_target() -> None:
    target = 1e15
    tried, _, _, solve, restore, kw = _fluence_ramp(target, lambda trial, reached: True)
    done = loop_section.raise_fluence(target, kw["first_share"], kw["increase"], kw["decrease"], solve, restore)
    expected = [0.01, 0.03, 0.07, 0.15, 0.31, 0.63, 1.0]
    assert done == pytest.approx([x * target for x in expected], rel=1e-12, abs=0)
    assert done[-1] == target


def test_a_failed_fluence_step_is_undone_and_retried_at_half_the_step() -> None:
    target = 1e15
    tried, before, restored, solve, restore, kw = _fluence_ramp(
        target, lambda trial, reached: trial - reached <= 0.05 * target
    )
    done = loop_section.raise_fluence(target, kw["first_share"], kw["increase"], kw["decrease"], solve, restore)
    assert done[-1] == target
    previous = before
    failed = [i for i, t in enumerate(tried) if t - previous[i] > 0.05 * target]
    assert len(restored) == len(failed) > 0
    for i in failed:
        assert tried[i + 1] - previous[i] == pytest.approx((tried[i] - previous[i]) / 2, rel=1e-12, abs=0)


def test_a_fluence_that_never_solves_stops_with_the_fluence_it_reached() -> None:
    target = 1e15
    tried, _, _, solve, restore, kw = _fluence_ramp(target, lambda trial, reached: False, limit=40)
    with pytest.raises(RuntimeError) as stopped:
        loop_section.raise_fluence(target, kw["first_share"], kw["increase"], kw["decrease"], solve, restore)
    assert "stopped at 0 cm^-2" in str(stopped.value)
    assert "1e+15" in str(stopped.value)
    assert 15 <= len(tried) <= 20
