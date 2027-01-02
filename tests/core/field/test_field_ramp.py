from __future__ import annotations

import json
import math
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from raser.core.field import loop_section
from raser.core.field import saved_point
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
        get_region_list=lambda **_: (),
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
    ("solve_model", "each_step"),
    [
        (None, ["dc", "dc"]),  # the solve and its uncut step
        ("cv", ["dc", "dc", "ac"]),
        ("wf", ["dc"]),
    ],
)
def test_every_bias_step_gives_one_value_of_each_curve_that_was_asked_for(
    solved: list[str], solve_model: Any, each_step: list[str]
) -> None:
    paras = {
        "absolute_error_VoltageSteps": 1.0,
        "relative_error_VoltageSteps": 1.0,
        "maximum_iterations_VoltageSteps": 1,
        "frequency": 1.0,
        "acreal": 1.0,
        "acimag": 0.0,
    }
    ramp = loop_section.loop_section(paras, "d", "r", solve_model, False, "folder")

    for bias in (1.0, 2.0):
        ramp.loop_solver(circuit_contact="top", v_trial=bias, area_factor=1.0)

    assert solved == each_step * 2
    assert ramp.get_voltage_values() == [1.0, 2.0]
    assert len(ramp.get_current_values()) == (0 if solve_model == "wf" else 2)
    assert len(ramp.get_cap_values()) == 2 * each_step.count("ac")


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


def test_a_capacitance_that_fails_is_told_as_such_and_is_no_failed_bias_step(
    solved: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The ramp takes an error of devsim for a step that is too long and
    tries a shorter one: this one is raised as another."""

    class DevsimError(Exception):
        pass

    def solve(**asked):
        if asked["type"] == "ac":
            raise DevsimError("Convergence failure")

    monkeypatch.setattr(loop_section.devsim, "error", DevsimError)
    monkeypatch.setattr(loop_section.devsim, "solve", solve)
    paras = {
        "absolute_error_VoltageSteps": 1.0,
        "relative_error_VoltageSteps": 1.0,
        "maximum_iterations_VoltageSteps": 1,
        "frequency": 1.0,
        "acreal": 1.0,
        "acimag": 0.0,
    }
    ramp = loop_section.loop_section(paras, "d", "r", "cv", False, "folder")

    with pytest.raises(RuntimeError, match="the AC solve at 1.0 V failed: Convergence failure"):
        ramp.loop_solver(circuit_contact="top", v_trial=1.0, area_factor=1.0)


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

    assert solved == ["dc", "dc"]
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


def _ramp_on_a_line(monkeypatch: pytest.MonkeyPatch, fails_at: float | None = None):
    """A ramp over a fake devsim whose solution at a bias is bias * (0, 0.5, 1)
    for the potential and bias + 1 for both carriers. Returns the ramp and the
    list of what every solve started from."""
    state = {"Potential": [9.0, 9.0, 9.0], "Electrons": [9.0] * 3, "Holes": [9.0] * 3}
    bias = {"value": 0.0}
    started: list[dict[str, list[float]]] = []

    def solve(*, type: str, **_: Any) -> None:
        if type == "transient_dc":
            raise RuntimeError("Convergence failure")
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
        circuit_alter=lambda **_: None,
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
    monkeypatch.setattr(loop_section, "solve_uncut", lambda *_, **__: None)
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


def _ramp_with_transient_retry(
    monkeypatch: pytest.MonkeyPatch, failure: str | None = None
):
    """Record the actual potentials and carriers presented to each solver."""

    def nodes_at(bias: float) -> dict[str, list[float]]:
        return {
            "Potential": [0.0, bias / 2, bias],
            "Electrons": [10.0 + bias] * 3,
            "Holes": [20.0 + bias] * 3,
        }

    state = nodes_at(0.0)
    bias = 0.0
    damping = "log_damp"
    warmed = False
    attempts: list[dict[str, Any]] = []
    equation_updates: list[str] = []
    circuit_changes: list[dict[str, Any]] = []

    def set_parameter(*, value: float, **_: Any) -> None:
        nonlocal bias
        bias = value

    def set_equation(*, variable_update: str, **_: Any) -> None:
        nonlocal damping
        damping = variable_update
        equation_updates.append(damping)

    def solve(*, type: str, tdelta: float | None = None, **_: Any) -> None:
        nonlocal warmed
        attempts.append(
            {
                "kind": type,
                "bias": bias,
                "damping": damping,
                "tdelta": tdelta,
                "nodes": {name: list(values) for name, values in state.items()},
            }
        )
        if type == "transient_dc":
            state.update(nodes_at(10.0))
        elif type == "transient_bdf1":
            state.update(nodes_at(20.0))
            if failure == "bdf1":
                raise RuntimeError("BDF1 produced a non-finite update")
            warmed = True
        else:
            if bias == 3.0 and (not warmed or failure == "second_dc"):
                state.update(nodes_at(30.0))
                reason = "second DC" if warmed else "initial DC"
                raise RuntimeError(f"Convergence failure in {reason}")
            state.update(nodes_at(bias))

    backend = SimpleNamespace(
        error=RuntimeError,
        set_parameter=set_parameter,
        circuit_alter=lambda **kwargs: circuit_changes.append(kwargs),
        solve=solve,
        get_dimension=lambda **_: 1,
        get_contact_list=lambda **_: ["top", "bot"],
        get_contact_equation_list=lambda **_: (
            "ElectronContinuityEquation",
            "HoleContinuityEquation",
        ),
        get_contact_current=lambda **asked: 1.0 if asked["contact"] == "top" else -1.0,
        get_node_model_values=lambda **asked: state[asked["name"]],
        set_node_values=lambda **asked: state.update(
            {asked["name"]: list(asked["values"])}
        ),
        get_equation_command=lambda **_: {"variable_update": damping},
        equation=set_equation,
        write_devices=lambda **_: None,
    )
    monkeypatch.setattr(loop_section, "devsim", backend)
    monkeypatch.setattr(loop_section, "solve_uncut", lambda *_, **__: attempts.append({"kind": "uncut"}))
    monkeypatch.setattr(
        loop_section.physics_drift_diffusion, "PrintCurrents", lambda **_: None
    )
    paras = {
        "absolute_error_VoltageSteps": 1e20,
        "relative_error_VoltageSteps": 1e-4,
        "maximum_iterations_VoltageSteps": 100,
    }
    ramp = loop_section.loop_section(paras, "d", "r", None, False, "folder")
    for bias_to_keep in (0.0, 1.0):
        ramp.loop_solver("bot", bias_to_keep, area_factor=1.0, on_curve=False)
    return ramp, attempts, equation_updates, circuit_changes


def test_dc_retry_starts_from_the_saved_nodes_and_extrapolates_the_trial_potential(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ramp, attempts, equation_updates, circuit_changes = _ramp_with_transient_retry(
        monkeypatch
    )
    ramp.loop_solver("bot", 3.0, area_factor=1.0)

    history = next(attempt for attempt in attempts if attempt["kind"] == "transient_dc")
    assert (history["bias"], history["damping"]) == (1.0, "log_damp")
    assert history["nodes"] == {
        "Potential": [0.0, 0.5, 1.0],
        "Electrons": [11.0] * 3,
        "Holes": [21.0] * 3,
    }
    steps = [attempt for attempt in attempts if attempt["kind"] == "transient_bdf1"]
    assert [step["tdelta"] for step in steps] == [1e-13, 1e-11, 1e-9, 1e-7, 1e-5, 1e-3]
    assert all((step["bias"], step["damping"]) == (3.0, "default") for step in steps)
    assert steps[0]["nodes"] == {
        "Potential": [0.0, 1.5, 3.0],
        "Electrons": [11.0] * 3,
        "Holes": [21.0] * 3,
    }
    # the uncut step follows each DC solve that converged, the one after the transient too
    assert [attempt["kind"] for attempt in attempts] == [
        "dc", "uncut", "dc", "uncut", "dc", "transient_dc", *["transient_bdf1"] * 6, "dc", "uncut"
    ]
    assert attempts[-2]["damping"] == "log_damp"
    assert attempts[-2]["nodes"]["Electrons"] == [30.0] * 3
    assert equation_updates == ["default", "log_damp"]
    assert circuit_changes == []
    assert ramp.get_voltage_values() == [3.0]
    assert ramp.get_current_values() == [-2.0]


def test_bdf1_error_restores_damping_and_propagates_the_initial_dc_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ramp, attempts, equation_updates, _ = _ramp_with_transient_retry(
        monkeypatch, "bdf1"
    )

    with pytest.raises(
        RuntimeError, match="Convergence failure in initial DC"
    ) as failure:
        ramp.loop_solver("bot", 3.0, area_factor=1.0)

    assert str(failure.value.__cause__) == "BDF1 produced a non-finite update"
    assert equation_updates == ["default", "log_damp"]
    assert [bias for bias, _ in ramp.solved] == [0.0, 1.0]
    assert ramp.solved[-1][1]["Electrons"].tolist() == [11.0] * 3
    assert ramp.get_voltage_values() == []

    ramp.loop_solver("bot", 2.0, area_factor=1.0)
    assert (attempts[-2]["bias"], attempts[-2]["damping"]) == (2.0, "log_damp")
    assert attempts[-2]["nodes"] == {
        "Potential": [0.0, 1.0, 2.0],
        "Electrons": [11.0] * 3,
        "Holes": [21.0] * 3,
    }
    assert ramp.get_voltage_values() == [2.0]


def test_second_dc_failure_allows_a_smaller_step_without_changing_the_circuit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ramp, attempts, _, circuit_changes = _ramp_with_transient_retry(
        monkeypatch, "second_dc"
    )

    with pytest.raises(RuntimeError, match="Convergence failure in second DC"):
        ramp.loop_solver("bot", 3.0, area_factor=1.0)

    assert circuit_changes == []
    assert [bias for bias, _ in ramp.solved] == [0.0, 1.0]
    assert ramp.get_voltage_values() == []
    ramp.loop_solver("bot", 2.0, area_factor=1.0)
    assert attempts[-2]["nodes"] == {
        "Potential": [0.0, 1.0, 2.0],
        "Electrons": [11.0] * 3,
        "Holes": [21.0] * 3,
    }
    assert ramp.get_voltage_values() == [2.0]


def test_avalanche_scan_uses_dc_continuation_after_a_failed_step(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ramp, attempts, equation_updates, circuit_changes = _ramp_with_transient_retry(monkeypatch)
    monkeypatch.setattr(loop_section.initial, "PotentialOnlyInitialSolution", lambda **_: None)
    monkeypatch.setattr(loop_section.initial, "DriftDiffusionInitialSolution", lambda **_: None)
    monkeypatch.setattr(loop_section, "delete_init", lambda **_: None)
    monkeypatch.setattr(ramp, "_initial_solve", lambda _: None)
    ramp.initial_solver("bot", None, None, 0.0, "vanOverstraeten", None)

    with pytest.raises(RuntimeError, match="Convergence failure in initial DC"):
        ramp.loop_solver("bot", 3.0, area_factor=1.0)

    assert [attempt["kind"] for attempt in attempts] == ["dc", "uncut", "dc", "uncut", "dc"]
    assert equation_updates == []
    assert circuit_changes == []
    assert [bias for bias, _ in ramp.solved] == [0.0, 1.0]


def test_field_solver_uses_enabled_avalanche_and_includes_final_bias() -> None:
    disabled = SimpleNamespace(has_avalanche=False, avalanche_model="vanOverstraeten")
    enabled = SimpleNamespace(has_avalanche=True, avalanche_model="vanOverstraeten", dimension=1)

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


@pytest.mark.parametrize(
    ("initial", "increase", "decrease", "refused"),
    [
        (0.0, 2.0, 0.5, "initial must be a finite number above 0"),
        (-1.0, 2.0, 0.5, "initial must be a finite number above 0"),
        (math.inf, 2.0, 0.5, "initial must be a finite number above 0"),
        (0.01, 1.0, 0.5, "increase_factor must be a finite number above 1"),
        (0.01, math.nan, 0.5, "increase_factor must be a finite number above 1"),
        (0.01, 2.0, 1.0, "decrease_factor must lie strictly between 0 and 1"),
        (0.01, 2.0, 0.0, "decrease_factor must lie strictly between 0 and 1"),
        (0.01, 2.0, math.nan, "decrease_factor must lie strictly between 0 and 1"),
    ],
)
def test_a_fluence_ramp_that_would_not_end_is_refused_before_any_solve(
    initial: float, increase: float, decrease: float, refused: str
) -> None:
    tried, _, _, solve, restore, _ = _fluence_ramp(1e15, lambda trial, reached: True)
    with pytest.raises(ValueError, match=f"flux_step.{refused}"):
        loop_section.raise_fluence(1e15, initial, increase, decrease, solve, restore)
    assert tried == []


@pytest.mark.parametrize("section", ["voltage_step", "flux_step"])
@pytest.mark.parametrize(
    ("key", "value"),
    [("initial", 0.0), ("increase_factor", 1.0), ("decrease_factor", 1.0), ("decrease_factor", 0.0)],
)
def test_the_solver_settings_of_a_ramp_that_would_not_end_are_refused(
    section: str, key: str, value: float
) -> None:
    import copy

    from raser.core.device.build_device import SOLVER
    from raser.core.field.solver_section import _legacy_solver_parameters

    solver = copy.deepcopy(SOLVER)
    assert _legacy_solver_parameters({"solver": solver, "area_factor": 1.0}, weightfield=False)
    solver[section][key] = value
    with pytest.raises(ValueError, match=f"field.solver.{section}.{key}"):
        _legacy_solver_parameters({"solver": solver, "area_factor": 1.0}, weightfield=False)


def _ramp(
    tmp_path: Path, goal: float, monkeypatch: pytest.MonkeyPatch, fails=(), limit=20, tried=None, solves=True, changed=None, **solver
):
    """Run a 1D ramp of HPK-Si-PiN, its json given to `changed` first when
    there is one, with 1 V curve and saved intervals; the
    biases in `fails` do not converge and, with `solves` false, no other bias
    is solved either, so that whether a step converges depends on `fails`
    alone. Returns the biases tried, also appended to `tried` if given."""
    from raser.core.device.build_device import SOLVER
    from raser.core.device.build_device import device_json
    from raser.core.field import solver_section

    device = device_json("HPK-Si-PiN")
    if changed is not None:
        changed(device)
    tried = [] if tried is None else tried
    solve = loop_section.loop_section.loop_solver

    def counted(self, *args, **kwargs):
        tried.append(kwargs["v_trial"])
        assert len(tried) <= limit, f"too many solves: {tried}"
        if kwargs["v_trial"] in fails:
            raise solver_section.devsim.error("Convergence failure")
        if solves:
            return solve(self, *args, **kwargs)

    monkeypatch.setattr(loop_section.loop_section, "loop_solver", counted)
    settings = {**SOLVER, "curve_voltage_interval": 1.0, "saved_voltage_interval": 1.0, **solver}
    try:
        solver_section.main(
            {
                "target": "HPK-Si-PiN",
                "_files": {"device": device},
                "solver": settings,
                "bias": goal,
                "cv": False,
                "wf": False,
                "irradiation_flux": None,
                "_field_directory": str(tmp_path),
            }
        )
    finally:
        solver_section._forget_devices()
    return tried


@pytest.mark.devsim
@pytest.mark.parametrize("goal", [0.0, -0.0, -2.0])
def test_a_ramp_to_its_goal_records_each_bias_once(
    tmp_path: Path, goal: float, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A goal of 0 V, of either sign, is solved once, by the first solve,
    and saved as 0.0V where a single-point capacitance at either zero reads
    it; every bias of a curve is recorded and saved once, whatever retries
    the ramp needs on the way."""
    import json

    from raser.core.device.build_device import SOLVER
    from raser.core.device.build_device import Detector
    from raser.core.field import solver_section

    # -2 V is forward bias here: its current is above the default limit
    tried = _ramp(tmp_path, goal, monkeypatch, current_limit=None)
    expected = [0.0] if goal == 0 else [0.0, -1.0, -2.0]
    if goal == 0:
        assert tried == [0]
    assert tried[0] == 0 and tried[-1] == goal
    record = json.loads((tmp_path / "node.json").read_text())
    assert record["solved"]["potential"] == expected
    curve = json.loads((tmp_path / "contact_currents.json").read_text())
    assert [row["voltage_V"] for row in curve] == expected
    assert sorted(path.name for path in tmp_path.glob("*V.devsim")) == sorted(
        f"{bias}V.devsim" for bias in expected
    )
    specifics = []
    for zero in (0.0, -0.0):
        try:
            specifics.append(saved_point.capacitance(Detector("HPK-Si-PiN"), tmp_path, zero, SOLVER)[0])
        finally:
            solver_section._forget_devices()
    assert math.isfinite(specifics[0]) and specifics[0] > 0.0
    assert specifics[1] == pytest.approx(specifics[0], rel=1e-9)


# Deliberate change: another silicon lifetime in core/model, or one that does not reach DEVSIM.
@pytest.mark.devsim
def test_the_leakage_of_depleted_silicon_is_that_of_one_millisecond_lifetimes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without carriers the traps generate n_i/(tau_n + tau_p) pairs per volume,
    here between the junction, 1 um deep, and the back contact layer at 50 um."""
    from raser.core.device.build_device import Detector
    from raser.core.model.band_structure import BAND_STRUCTURE
    from raser.core.model.constants import ELEMENTARY_CHARGE_C

    _ramp(
        tmp_path,
        100.0,
        monkeypatch,
        curve_voltage_interval=100.0,
        saved_voltage_interval=100.0,
    )
    device = Detector("HPK-Si-PiN").device_dict
    n_i = BAND_STRUCTURE["Si"]["n_i"].value(T=device["temperature"])
    generated = (
        ELEMENTARY_CHARGE_C * n_i / (1e-3 + 1e-3) * 49e-4 * device["area_factor"]
    )
    bias, leakage = (tmp_path / "iv.csv").read_text().splitlines()[-1].split(",")
    assert float(bias) == 100.0
    assert float(leakage) == pytest.approx(generated, rel=0.01)


@pytest.mark.devsim
def test_electron_and_hole_lifetimes_reach_the_saved_solution_and_its_iv(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ramp(
        tmp_path,
        100.0,
        monkeypatch,
        changed=lambda device: device.update(
            srh_lifetime={"tau_n": 0.002, "tau_p": 0.005}
        ),
        curve_voltage_interval=100.0,
        saved_voltage_interval=100.0,
    )
    saved = json.loads((tmp_path / "100.0V.parameters.json").read_text())
    region = saved["regions"]["HPK-Si-PiN"]
    assert (region["taun"], region["taup"]) == (0.002, 0.005)
    # Same depleted volume as above, with 7 ms instead of 2 ms in the denominator.
    assert _iv(tmp_path)[-1][1] == pytest.approx(70.82e-12 * 2 / 7, rel=0.01, abs=0)


def _iv(folder: Path) -> list[tuple[float, float]]:
    rows = (folder / "iv.csv").read_text().splitlines()[1:]
    return [(float(bias), float(current)) for bias, current in (row.split(",") for row in rows)]


@pytest.mark.devsim
def test_a_ramp_ends_at_the_first_bias_whose_current_reaches_the_limit_and_keeps_it_on_the_curve(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The limit is the very current at 1 V, the first step, which lies
    between two curve points, 10 V apart."""
    import json

    _ramp(tmp_path / "to_1V", 1.0, monkeypatch)
    limit = abs(_iv(tmp_path / "to_1V")[-1][1])
    folder = tmp_path / "to_10V"
    _ramp(folder, 10.0, monkeypatch, curve_voltage_interval=10.0, saved_voltage_interval=10.0, current_limit=limit)

    (zero, below), (stop, current) = _iv(folder)
    assert (zero, stop) == (0.0, 1.0)
    assert abs(below) < limit == abs(current)
    record = json.loads((folder / "node.json").read_text())
    assert record["stopped"] == {"voltage_V": stop, "current_A": current, "limit_A": limit}
    assert record["solved"]["potential"] == [0.0]
    assert "read" in record
    assert [row["voltage_V"] for row in json.loads((folder / "contact_currents.json").read_text())] == [0.0, 1.0]


@pytest.mark.devsim
def test_a_ramp_below_the_limit_goes_to_its_goal_and_records_no_stop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json

    _ramp(tmp_path, 2.0, monkeypatch)

    assert [bias for bias, _ in _iv(tmp_path)] == [0.0, 1.0, 2.0]
    assert "stopped" not in json.loads((tmp_path / "node.json").read_text())


@pytest.mark.devsim
@pytest.mark.parametrize("goal", [0.0, 10.0])
def test_a_device_above_the_limit_at_0_V_is_not_ramped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, goal: float
) -> None:
    """The current at 0 V is that of the carriers generated in the bulk; a
    goal of 0 V is reached all the same."""
    import json

    tried = _ramp(tmp_path, goal, monkeypatch, changed=lambda device: device.update(G_const=1e19))

    assert tried == [0]
    ((bias, current),) = _iv(tmp_path)
    assert bias == 0.0 and abs(current) > 1e-4
    record = json.loads((tmp_path / "node.json").read_text())
    assert record["solved"]["potential"] == [0.0]
    stop = {"voltage_V": 0.0, "current_A": current, "limit_A": 1e-4}
    assert record.get("stopped") == (None if goal == 0 else stop)


@pytest.mark.devsim
def test_the_limit_is_a_current_of_a_whole_device(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Without area_factor the currents of a 1D device are per cm^2: the
    default limit, in A, does not stop it, and one of its own is refused."""
    import json

    def per_area(device):
        del device["area_factor"]
        device["G_const"] = 1e19  # more than 1e-4 A/cm^2 at every bias

    _ramp(tmp_path, 1.0, monkeypatch, changed=per_area)
    assert [bias for bias, _ in _iv(tmp_path)] == [0.0, 1.0]
    assert min(abs(current) for _, current in _iv(tmp_path)) > 1e-4
    assert "stopped" not in json.loads((tmp_path / "node.json").read_text())

    def with_a_limit(device):
        del device["area_factor"]
        device["field"] = {"solver": {"current_limit": 1e-3}}

    with pytest.raises(ValueError, match="current_limit is a current in A.*without area_factor"):
        _ramp(tmp_path / "limited", 1.0, monkeypatch, changed=with_a_limit)


class _Above:
    """Every bias above 1 V."""

    def __contains__(self, bias):
        return bias > 1.0


@pytest.mark.devsim
@pytest.mark.parametrize(("interval", "curve"), [(1.0, [0.0, 1.0]), (10.0, [0.0])])
def test_a_ramp_that_cannot_go_on_keeps_the_curve_it_has(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, interval: float, curve: list[float]
) -> None:
    """The error names the last bias of the curve, not the last one solved."""
    with pytest.raises(RuntimeError, match=rf"Step size too small .* The curve up to {curve[-1]} V is in .*iv.csv"):
        _ramp(tmp_path, 20.0, monkeypatch, fails=_Above(), limit=40, curve_voltage_interval=interval)

    assert [bias for bias, _ in _iv(tmp_path)] == curve


@pytest.mark.devsim
def test_a_curve_that_cannot_be_written_does_not_hide_why_the_ramp_ended(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "iv.csv").mkdir()

    with pytest.raises(RuntimeError, match=r"Step size too small .* could not be written: IsADirectoryError"):
        _ramp(tmp_path, 20.0, monkeypatch, fails=_Above(), limit=40)


@pytest.mark.parametrize("limit", [0, -1e-4, math.inf, math.nan, True, "1e-4"])
def test_a_current_limit_that_is_not_a_finite_positive_number_is_refused(limit: Any) -> None:
    from raser.core.device.build_device import SOLVER
    from raser.core.field.solver_section import _legacy_solver_parameters

    def used(value: Any) -> float:
        return _legacy_solver_parameters(
            {"solver": {**SOLVER, "current_limit": value}, "area_factor": 1.0}, weightfield=False
        )["current_limit"]

    assert (used(1e-3), used(None)) == (1e-3, math.inf)
    with pytest.raises(ValueError, match="field.solver.current_limit"):
        used(limit)


@pytest.mark.devsim
def test_a_voltage_retry_that_rounds_back_to_the_failed_bias_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only the step to -2 V fails, and no bias is solved: whether a real step
    converges differs between platforms, and a retry that keeps almost all
    of a failed step does not recover from any other failure."""
    decrease = math.nextafter(1.0, 0.0)
    assert -1.0 + -1.0 * decrease == -2.0
    voltage_step = {"initial": 1.0, "increase_factor": 2.0, "decrease_factor": decrease}
    tried: list[float] = []
    with pytest.raises(RuntimeError, match=r"lands on -2.0 V, not strictly between -1.0 V and -2.0 V"):
        _ramp(
            tmp_path,
            -2.0,
            monkeypatch,
            fails=(-2.0,),
            tried=tried,
            solves=False,
            voltage_step={**_solver_step(), **voltage_step},
        )
    assert tried == [0, -1.0, -2.0]


def _solver_step() -> dict:
    from raser.core.device.build_device import SOLVER

    return dict(SOLVER["voltage_step"])


def test_a_fluence_retry_that_rounds_back_to_the_failed_trial_is_refused() -> None:
    target = 1e15
    tried, _, restored, solve, restore, _ = _fluence_ramp(
        target, lambda trial, reached: trial <= 5e14, limit=5
    )
    with pytest.raises(RuntimeError, match=r"lands on 1000000000000000.0, not strictly between 500000000000000.0 and 1000000000000000.0"):
        loop_section.raise_fluence(target, 0.5, 2.0, math.nextafter(1.0, 0.0), solve, restore)
    assert tried == [5e14, 1e15]
    assert len(restored) == 1


@pytest.mark.parametrize(
    ("value", "refused"),
    [
        (True, "field.solver.voltage_step.initial must be a number, not True"),
        (None, "field.solver.voltage_step.initial must be a number, not None"),
        ("bad", "field.solver.voltage_step.initial must be a number, not 'bad'"),
        ("1.0", "field.solver.voltage_step.initial must be a number, not '1.0'"),
        ("2", "field.solver.voltage_step.initial must be a number, not '2'"),
        (b"0.5", "field.solver.voltage_step.initial must be a number, not b'0.5'"),
        (10**400, "field.solver.voltage_step.initial must be a number, not 1000"),
        pytest.param(10**5000, "field.solver.voltage_step.initial must be a number, not an int too long to show", id="int-of-5001-digits"),
    ],
)
def test_a_step_setting_that_is_not_a_number_is_refused_with_its_key(value: Any, refused: str) -> None:
    with pytest.raises(ValueError, match=refused):
        loop_section.step_settings("voltage_step", value, 2.0, 0.5)
    with pytest.raises(ValueError, match=refused.replace("initial", "decrease_factor")):
        loop_section.step_settings("voltage_step", 1.0, 2.0, value)
    with pytest.raises(ValueError, match=refused.replace("voltage_step.initial", "flux_step.increase_factor")):
        loop_section.step_settings("flux_step", 1.0, value, 0.5)


def _clear_batch_cpu_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in (
        "PYTHON_CPU_COUNT",
        "SLURM_CPUS_PER_TASK",
        "PBS_NP",
        "NSLOTS",
        "_CONDOR_JOB_AD",
        "RASER_LOCAL_WORKERS",
    ):
        monkeypatch.delenv(var, raising=False)


@pytest.mark.parametrize(
    ("workers", "slot", "expected"),
    [
        ("1", None, 4),
        ("6", None, 4),
        ("8", None, 3),
        ("8", "24", 3),
        ("16", None, 1),
        ("32", None, 1),
        ("4", "1", 1),
        ("4", "12", 3),
        ("0", None, 4),
        ("-2", None, 4),
        ("1.5", None, 4),
        ("abc", None, 4),
        ("9" * 5000, None, 1),
    ],
    ids=[
        "one", "six", "eight", "eight-in-slot", "sixteen", "thirty-two", "one-cpu-slot",
        "twelve-cpu-slot", "zero", "negative", "fractional", "text", "long-number",
    ],
)
def test_assembly_threads_share_cpus_among_local_workers(
    monkeypatch: pytest.MonkeyPatch, workers: str, slot: str | None, expected: int
) -> None:
    _clear_batch_cpu_env(monkeypatch)
    monkeypatch.setattr(
        saved_point.os,
        "sched_getaffinity",
        lambda _: set(range(24)),
        raising=False,
    )
    monkeypatch.setenv("RASER_LOCAL_WORKERS", workers)
    if slot is not None:
        monkeypatch.setenv("SLURM_CPUS_PER_TASK", slot)

    assert saved_point.assembly_threads() == expected
    assert saved_point.assembly_threads(16) == 16


def test_assembly_threads_divide_the_condor_slot_before_capping_threads(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _clear_batch_cpu_env(monkeypatch)
    monkeypatch.setattr(
        saved_point.os,
        "sched_getaffinity",
        lambda _: set(range(24)),
        raising=False,
    )
    ad = tmp_path / "job.ad"
    ad.write_text("CpusProvisioned = 13\nRequestCpus = 12\n")
    monkeypatch.setenv("_CONDOR_JOB_AD", str(ad))
    monkeypatch.setenv("RASER_LOCAL_WORKERS", "4")

    assert saved_point.assembly_threads() == 3


@pytest.mark.parametrize(("cpus", "threads"), [(1, 1), (2, 2), (24, 4)])
def test_assembly_takes_no_more_threads_than_the_cpus_it_may_run_on(
    monkeypatch: pytest.MonkeyPatch, cpus: int, threads: int
) -> None:
    _clear_batch_cpu_env(monkeypatch)
    monkeypatch.setattr(
        saved_point.os,
        "sched_getaffinity",
        lambda _: set(range(cpus)),
        raising=False,
    )

    assert saved_point.assembly_threads() == threads


def test_assembly_threads_falls_back_cleanly_on_missing_empty_or_denied_affinity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_batch_cpu_env(monkeypatch)
    os_mod = saved_point.os

    # Empty affinity set falls back to cpu_count()
    monkeypatch.setattr(os_mod, "sched_getaffinity", lambda _: set(), raising=False)
    monkeypatch.setattr(os_mod, "cpu_count", lambda: 2)
    assert saved_point.assembly_threads() == 2

    # PermissionError from sched_getaffinity falls back to cpu_count()
    def _deny(_pid: int) -> set[int]:
        raise PermissionError("denied")

    monkeypatch.setattr(os_mod, "sched_getaffinity", _deny, raising=False)
    monkeypatch.setattr(os_mod, "cpu_count", lambda: 8)
    assert saved_point.assembly_threads() == 4

    # Missing sched_getaffinity with cpu_count() returning None clamps to 1
    monkeypatch.delattr(os_mod, "sched_getaffinity", raising=False)
    monkeypatch.setattr(os_mod, "cpu_count", lambda: None)
    assert saved_point.assembly_threads() == 1


def test_assembly_threads_respects_batch_cpu_env_and_condor_job_ad(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clear_batch_cpu_env(monkeypatch)
    os_mod = saved_point.os
    monkeypatch.setattr(os_mod, "sched_getaffinity", lambda _: set(range(64)), raising=False)

    # OMP_NUM_THREADS=1 is reserved for the linear solver and must not cap assembly threads
    monkeypatch.setenv("OMP_NUM_THREADS", "1")
    assert saved_point.assembly_threads() == 4

    # Positive integer environment variables cap assembly threads; invalid strings are ignored
    for bad in ("0", "000", "-2", "1.5", "1e0", "4(x2)", "abc", ""):
        monkeypatch.setenv("SLURM_CPUS_PER_TASK", bad)
        assert saved_point.assembly_threads() == 4
    # Overlong digit strings (>4300 digits) must not raise ValueError in Python 3.11+
    monkeypatch.setenv("SLURM_CPUS_PER_TASK", "9" * 5000)
    assert saved_point.assembly_threads() == 4
    monkeypatch.setenv("SLURM_CPUS_PER_TASK", "002")
    assert saved_point.assembly_threads() == 2
    monkeypatch.delenv("SLURM_CPUS_PER_TASK")

    for var, value, expected in (
        ("PYTHON_CPU_COUNT", "1", 1),
        ("SLURM_CPUS_PER_TASK", "2", 2),
        ("PBS_NP", "3", 3),
        ("NSLOTS", "2", 2),
    ):
        monkeypatch.setenv(var, value)
        assert saved_point.assembly_threads() == expected
        monkeypatch.delenv(var)

    # Smaller affinity is never raised by a larger batch hint
    monkeypatch.setattr(os_mod, "sched_getaffinity", lambda _: {0, 1}, raising=False)
    monkeypatch.setenv("SLURM_CPUS_PER_TASK", "8")
    assert saved_point.assembly_threads() == 2
    monkeypatch.delenv("SLURM_CPUS_PER_TASK")
    monkeypatch.setattr(os_mod, "sched_getaffinity", lambda _: set(range(64)), raising=False)

    # HTCondor ClassAd: each attribute works independently and smallest value wins regardless of order
    ad_req_only = tmp_path / "req_only.ad"
    ad_req_only.write_text("RequestCpus = 2\n", encoding="utf-8")
    monkeypatch.setenv("_CONDOR_JOB_AD", str(ad_req_only))
    assert saved_point.assembly_threads() == 2

    ad_prov_only = tmp_path / "prov_only.ad"
    ad_prov_only.write_text("CpusProvisioned = 1\n", encoding="utf-8")
    monkeypatch.setenv("_CONDOR_JOB_AD", str(ad_prov_only))
    assert saved_point.assembly_threads() == 1

    ad_first_smaller = tmp_path / "first_smaller.ad"
    ad_first_smaller.write_text("RequestCpus = 1\nCpusProvisioned = 4\n", encoding="utf-8")
    monkeypatch.setenv("_CONDOR_JOB_AD", str(ad_first_smaller))
    assert saved_point.assembly_threads() == 1

    ad_second_smaller = tmp_path / "second_smaller.ad"
    ad_second_smaller.write_text("RequestCpus = 4\nCpusProvisioned = 1\n", encoding="utf-8")
    monkeypatch.setenv("_CONDOR_JOB_AD", str(ad_second_smaller))
    assert saved_point.assembly_threads() == 1

    # Scientific notation (including huge exponents), fractional positive share; expressions/strings ignored
    ad_sci = tmp_path / "sci.ad"
    ad_sci.write_text("RequestCpus = 1.0e+00\n", encoding="utf-8")
    monkeypatch.setenv("_CONDOR_JOB_AD", str(ad_sci))
    assert saved_point.assembly_threads() == 1

    ad_huge = tmp_path / "huge.ad"
    ad_huge.write_text("RequestCpus = 1e1000000000\n", encoding="utf-8")
    monkeypatch.setenv("_CONDOR_JOB_AD", str(ad_huge))
    assert saved_point.assembly_threads() == 4

    ad_frac = tmp_path / "frac.ad"
    ad_frac.write_text("CpusProvisioned = 0.5\n", encoding="utf-8")
    monkeypatch.setenv("_CONDOR_JOB_AD", str(ad_frac))
    assert saved_point.assembly_threads() == 1

    ad_expr = tmp_path / "expr.ad"
    ad_expr.write_text('RequestCpus = ifthenelse(isUndefined(Cpus), 1, 2)\nCpusProvisioned = "1"\n', encoding="utf-8")
    monkeypatch.setenv("_CONDOR_JOB_AD", str(ad_expr))
    assert saved_point.assembly_threads() == 4

    # Minimum of environment variable and ClassAd wins in both directions (including both > 1)
    ad_three = tmp_path / "three.ad"
    ad_three.write_text("RequestCpus = 3\n", encoding="utf-8")
    monkeypatch.setenv("SLURM_CPUS_PER_TASK", "3")
    monkeypatch.setenv("_CONDOR_JOB_AD", str(ad_req_only))
    assert saved_point.assembly_threads() == 2
    monkeypatch.setenv("SLURM_CPUS_PER_TASK", "2")
    monkeypatch.setenv("_CONDOR_JOB_AD", str(ad_three))
    assert saved_point.assembly_threads() == 2
    monkeypatch.setenv("SLURM_CPUS_PER_TASK", "1")
    assert saved_point.assembly_threads() == 1
    monkeypatch.delenv("SLURM_CPUS_PER_TASK")

    # Missing path, directory, oversized file, FIFO, and unreadable ClassAd fall back cleanly
    monkeypatch.setenv("_CONDOR_JOB_AD", str(tmp_path / "missing.ad"))
    assert saved_point.assembly_threads() == 4

    monkeypatch.setenv("_CONDOR_JOB_AD", str(tmp_path))
    assert saved_point.assembly_threads() == 4

    oversized = tmp_path / "oversized.ad"
    oversized.write_text("RequestCpus = 1\n" + ("# padding\n" * 8000), encoding="utf-8")
    monkeypatch.setenv("_CONDOR_JOB_AD", str(oversized))
    assert saved_point.assembly_threads() == 4

    if hasattr(os, "mkfifo"):
        fifo = tmp_path / "pipe.ad"
        os.mkfifo(fifo)
        monkeypatch.setenv("_CONDOR_JOB_AD", str(fifo))
        assert saved_point.assembly_threads() == 4

    # Unreadable ClassAd preserves other valid environment caps
    def _deny_open(*_args: Any, **_kwargs: Any) -> int:
        raise PermissionError("denied")

    monkeypatch.setenv("SLURM_CPUS_PER_TASK", "2")
    monkeypatch.setenv("_CONDOR_JOB_AD", str(ad_prov_only))
    monkeypatch.setattr(os_mod, "open", _deny_open)
    assert saved_point.assembly_threads() == 2


def test_current_record_needs_both_carriers_and_an_explicit_scale(
    solved: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    paras = {
        "absolute_error_VoltageSteps": 1.0,
        "relative_error_VoltageSteps": 1.0,
        "maximum_iterations_VoltageSteps": 1,
        "has_current_scale": False,
    }
    ramp = loop_section.loop_section(paras, "d", "r", None, False, "folder")
    ramp.loop_solver("top", 1.0, area_factor=1.0)
    entry = ramp.get_contact_currents()[0]
    assert entry["unit"] == "A/cm^2"
    assert entry["contacts"]["top"]["total"] == 2.0
    assert entry["contacts"]["top"]["scaled_total_A"] is None
    monkeypatch.setattr(
        loop_section.devsim,
        "get_contact_equation_list",
        lambda **_: ("HoleContinuityEquation",),
    )
    with pytest.raises(loop_section.Unbalanced, match="incomplete"):
        loop_section.check_balance("d", 1.0)
    monkeypatch.setattr(
        loop_section.devsim, "get_contact_equation_list", lambda **_: ()
    )
    with pytest.raises(loop_section.Unbalanced):
        loop_section.check_balance("d", 1.0)


@pytest.mark.devsim
def test_an_undepleted_bulk_that_cannot_be_written_leaves_the_file_there_as_it_was(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A specific resistance that is not finite is refused by the JSON of the
    undepleted bulk part way through the file: what was there stays whole,
    and no <name>.part is left beside it."""
    import json

    from raser.core.field import save_milestone

    _ramp(tmp_path, 0.0, monkeypatch)
    written = tmp_path / "0.0V.undepleted.json"
    before = written.read_bytes()
    assert json.loads(before)["voltage_V"] == 0.0

    monkeypatch.setattr(save_milestone, "undepleted_bulk", lambda *args: (1.0e-4, float("inf")))
    with pytest.raises(ValueError, match="Out of range float values are not JSON compliant"):
        _ramp(tmp_path, 0.0, monkeypatch)
    assert written.read_bytes() == before
    assert not list(tmp_path.glob("*.part"))
