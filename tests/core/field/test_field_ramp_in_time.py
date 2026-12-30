"""A bias that goes up in time: field.solver.voltage_step.ramp_time and hold_time."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import devsim
import numpy as np
import pytest

from raser.core.device.build_device import SOLVER, Detector, device_json
from raser.core.field import loop_section, saved_point, solver_section
from raser.stages import field

UM = 1e-4  # cm


def _solver(ramp_time: Any, hold_time: Any, **others: Any) -> dict[str, Any]:
    step = {**SOLVER["voltage_step"], "ramp_time": ramp_time, "hold_time": hold_time}
    return {
        **SOLVER,
        "voltage_step": step,
        "curve_voltage_interval": 1000.0,
        "saved_voltage_interval": 1000.0,
        **others,
    }


def _solve(
    folder: Path,
    name: str,
    bias: float,
    solver: dict[str, Any],
    definition: dict[str, Any] | None = None,
) -> None:
    folder.mkdir()
    solver_section._forget_devices()
    solver_section.main(
        {
            "target": name,
            "bias": bias,
            "cv": False,
            "wf": False,
            "irradiation_flux": None,
            "_field_directory": str(folder),
            "solver": solver,
            **({"_files": {"device": definition}} if definition else {}),
        }
    )


@pytest.fixture(autouse=True)
def no_devices_left() -> Iterator[None]:
    yield
    solver_section._forget_devices()


@pytest.fixture
def umfpack() -> Iterator[None]:
    """The linear solver `raser field` takes for a ramp in time."""
    names = ("direct_solver", "solver_callback")
    before = {
        name: devsim.get_parameter(name=name)
        for name in names
        if name in devsim.get_parameter_list()
    }
    field._load_umfpack()
    yield
    for name, value in before.items():
        devsim.set_parameter(name=name, value=value)


def _ramp_over_a_fake_devsim(
    monkeypatch: pytest.MonkeyPatch, fails: Any = lambda bias, seconds: False
):
    """A ramp of 2 s/V with holds of 100 s, whose steps grow fivefold and shrink to a
    half, and the list of (kind, bias, seconds) of what it solves."""
    solved: list[tuple[str, float, float | None]] = []
    bias = {"value": 0.0}

    def solve(*, type: str, tdelta: float | None = None, **_: Any) -> None:
        solved.append((type, bias["value"], tdelta))
        if tdelta is not None and fails(bias["value"], tdelta):
            raise RuntimeError("Convergence failure")

    fake = SimpleNamespace(
        error=RuntimeError,
        solve=solve,
        set_parameter=lambda **given: bias.update(value=given["value"]),
        get_node_model_values=lambda **_: [1.0],
        set_node_values=lambda **_: None,
        write_devices=lambda **asked: solved.append(
            (asked["file"], bias["value"], None)
        ),
        get_equation_command=lambda **_: {"variable_update": "log_damp"},
        equation=lambda **_: None,
    )
    monkeypatch.setattr(loop_section, "devsim", fake)
    monkeypatch.setattr(loop_section, "solve_uncut", lambda *_, **__: None)

    def check_balance(device: str, v: float, floating: dict[str, Any]) -> Any:
        solved.append(("balance", v, None))
        return {"contacts": {"bot": {"total": 1.0}}}

    monkeypatch.setattr(loop_section, "check_balance", check_balance)
    monkeypatch.setattr(
        loop_section.physics_drift_diffusion, "PrintCurrents", lambda **_: None
    )
    paras: dict[str, float] = {
        f"{name}_VoltageSteps": 1
        for name in ("absolute_error", "relative_error", "maximum_iterations")
    }
    paras |= {"increase_factor": 5.0, "decrease_factor": 0.5}
    ramp = loop_section.loop_section(paras, "d", "r", None, False, "folder")
    ramp.loop_solver("bot", 0.0, 1.0)
    ramp.start_ramp(2.0, 100.0)
    solved.clear()
    return ramp, solved


def test_a_ramp_holds_and_checks_only_at_the_biases_that_are_recorded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ramp, solved = _ramp_over_a_fake_devsim(monkeypatch)

    ramp.loop_solver("bot", -1.0, 1.0, on_curve=False)
    ramp.loop_solver("bot", -6.0, 1.0, on_curve=False, saved=True)
    ramp.loop_solver("bot", -7.0, 1.0, on_curve=True)

    assert [(kind, bias) for kind, bias, _ in solved] == [
        ("transient_bdf1", -1.0),
        *[("transient_bdf1", -6.0)] * 3,
        ("balance", -6.0),
        *[("transient_bdf1", -7.0)] * 4,
        ("balance", -7.0),
    ]
    assert [
        seconds for kind, _, seconds in solved if kind == "transient_bdf1"
    ] == pytest.approx([2.0, 10.0, 50.0, 50.0, 2.0, 10.0, 50.0, 40.0])
    assert ramp.get_voltage_values() == [0.0, -7.0]


def test_a_smaller_try_after_a_failed_step_takes_less_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ramp, solved = _ramp_over_a_fake_devsim(
        monkeypatch, fails=lambda bias, _: bias == -4.0
    )

    with pytest.raises(RuntimeError, match="^Convergence failure$"):
        ramp.loop_solver("bot", -4.0, 1.0, on_curve=False)
    ramp.loop_solver("bot", -2.0, 1.0, on_curve=False)

    assert [step for step in solved if step[0] == "transient_bdf1"] == [
        ("transient_bdf1", -4.0, 8.0),
        ("transient_bdf1", -2.0, 4.0),
    ]


def test_a_step_of_a_hold_that_fails_is_tried_again_shorter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ramp, solved = _ramp_over_a_fake_devsim(
        monkeypatch, fails=lambda _, seconds: seconds > 40.0
    )

    ramp.loop_solver("bot", -2.0, 1.0)

    times = [seconds for kind, _, seconds in solved if kind == "transient_bdf1"]
    assert times == pytest.approx(
        [4.0, 20.0, 80.0, 40.0, 40.0]
    )  # 20 + 40 + 40 s are the hold


def test_a_hold_that_goes_no_further_does_not_go_back_to_the_bias_before(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ramp, solved = _ramp_over_a_fake_devsim(
        monkeypatch, fails=lambda _, seconds: seconds != 6.0
    )

    # not as a "Convergence failure" alone, which the sweep would answer with a smaller step of the bias
    with pytest.raises(
        RuntimeError,
        match=r"the hold at -3.0 V failed 100 s before its end: Convergence failure; the state is in ",
    ):
        ramp.loop_solver("bot", -3.0, 1.0)

    times = [seconds for kind, _, seconds in solved if kind == "transient_bdf1"]
    assert times[0] == 6.0
    assert times[1:] == pytest.approx([30.0 * 0.5**n for n in range(13)])
    assert solved[-1][0].endswith("last_solvable.dd")


def test_a_hold_after_a_very_small_step_of_the_bias_is_tried_again_too(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    failed: list[float] = []

    def fails(bias: float, seconds: float) -> bool:
        if bias == -1.0 and not failed and seconds > 3e-9:
            failed.append(seconds)
            return True
        return False

    ramp, solved = _ramp_over_a_fake_devsim(monkeypatch, fails)
    ramp.loop_solver("bot", -1.0 + 1e-9, 1.0, on_curve=False)
    solved.clear()

    ramp.loop_solver("bot", -1.0, 1.0)

    times = [seconds for kind, _, seconds in solved if kind == "transient_bdf1"]
    assert failed == pytest.approx([1e-8])
    assert times[:3] == pytest.approx([2e-9, 1e-8, 5e-9])
    assert sum(times) - times[0] - times[1] == pytest.approx(100.0)


@pytest.mark.parametrize(
    ("given", "refused"),
    [
        ({"ramp_time": 1.0}, "hold_time must be a number, not None"),
        ({"hold_time": 1.0}, "ramp_time must be a number, not None"),
        (
            {"ramp_time": 0.0, "hold_time": 1.0},
            "ramp_time must be a finite number of seconds above 0, not 0.0",
        ),
        (
            {"ramp_time": 1.0, "hold_time": float("inf")},
            "hold_time must be a finite number of seconds above 0, not inf",
        ),
        ({"ramp_time": True, "hold_time": 1.0}, "ramp_time must be a number, not True"),
    ],
)
def test_the_times_of_a_ramp_are_given_together_and_above_zero(
    given: dict[str, Any], refused: str
) -> None:
    solver = {**SOLVER, "voltage_step": {**SOLVER["voltage_step"], **given}}

    with pytest.raises(ValueError, match=f"field.solver.voltage_step.{refused}"):
        solver_section._legacy_solver_parameters(
            {"solver": solver, "area_factor": 1.0}, weightfield=False
        )


def _island(temperature: float) -> dict[str, Any]:
    """Half a strip cell 20 um deep: n+ at `top`, and a p region at the surface that no electrode touches."""

    def lines(direction: str, *points: tuple[float, float]) -> list[dict[str, Any]]:
        return [
            {"dir": direction, "pos": at * UM, "ps": step * UM} for at, step in points
        ]

    return {
        "det_name": "ISLAND",
        "det_model": "strip",
        "electrodes": "strip",
        "material": "Si",
        "l_x": 20,
        "l_y": 100,
        "l_z": 20,
        "p_x": 20,
        "read_ele_num": 1,
        "doping": {
            "Donors": "1e18*step(1e-4-x)*step(6e-4-y)",
            "Acceptors": "1e12+1e18*step(x-19e-4)+4e16*step(1e-4-x)*step(y-14e-4)",
        },
        "bias": {"electrode": "bot", "voltage": -20},
        "temperature": temperature,
        "default_dimension": 2,
        "read_out_contact": [{"name": "top"}],
        "mesh": {
            "2D_mesh": {
                "mesh_line": lines(
                    "x",
                    (-1, 1),
                    (0, 0.5),
                    (1, 0.5),
                    (4, 2),
                    (18, 4),
                    (19, 0.5),
                    (20, 1),
                    (21, 1),
                )
                + lines("y", (0, 2), (6, 0.5), (10, 2), (14, 0.5), (20, 2)),
                "region": [
                    {"material": "Silicon", "region": "ISLAND"},
                    {"material": "air", "region": "front", "xl": -1 * UM, "xh": 0},
                    {"material": "air", "region": "back", "xl": 20 * UM, "xh": 21 * UM},
                ],
                "contact": [
                    {
                        "name": "top",
                        "material": "metal",
                        "region": "ISLAND",
                        "xl": 0,
                        "xh": 0,
                        "yl": 0,
                        "yh": 5 * UM,
                        "bloat": 1e-10,
                    },
                    {
                        "name": "bot",
                        "material": "metal",
                        "region": "ISLAND",
                        "xl": 20 * UM,
                        "xh": 20 * UM,
                        "bloat": 1e-10,
                    },
                ],
            }
        },
    }


def _potential_of_the_island(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    temperature: float,
    solver: dict[str, Any],
) -> float:
    components = tmp_path / "components" / "device"
    components.mkdir(parents=True, exist_ok=True)
    (components / "ISLAND.json").write_text(json.dumps(_island(temperature)))
    monkeypatch.setenv("RASER_PROJECT_PATH", str(tmp_path))
    _solve(tmp_path / f"field{len(list(tmp_path.iterdir()))}", "ISLAND", -20.0, solver)
    x, y, potential = (
        np.array(
            devsim.get_node_model_values(device="ISLAND", region="ISLAND", name=name)
        )
        for name in ("x", "y", "Potential")
    )
    return float(potential[np.argmin(np.hypot(x - 0.3 * UM, y - 18 * UM))])


@pytest.mark.devsim
@pytest.mark.usefixtures("umfpack")
def test_a_region_without_an_electrode_reaches_its_dc_potential_in_the_hold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dc = _potential_of_the_island(tmp_path, monkeypatch, 300.0, _solver(None, None))
    held = _potential_of_the_island(tmp_path, monkeypatch, 300.0, _solver(1.0, 1e5))
    brief = _potential_of_the_island(tmp_path, monkeypatch, 300.0, _solver(1e-3, 1e-3))

    assert held == pytest.approx(dc, abs=1e-8)
    # the holes leave the region through its leakage: after 2 ms it has not followed the bias all the way down
    assert dc + 0.1 < brief < 0.0


@pytest.mark.devsim
@pytest.mark.usefixtures("umfpack")
def test_a_cold_ramp_is_saved_as_it_is_and_gives_its_capacitance_without_a_dc_solve(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    solver = _solver(1.0, 1e5)
    potential = _potential_of_the_island(tmp_path, monkeypatch, 243.15, solver)
    (folder,) = tmp_path.glob("field*")
    assert json.loads((folder / "node.json").read_text())["solved"]["potential"] == [
        0.0,
        -20.0,
    ]
    assert -20.0 < potential < 0.0

    solver_section._forget_devices()
    kinds: list[str] = []
    solve = devsim.solve

    def noted(**asked: Any) -> Any:
        kinds.append(asked["type"])
        return solve(**asked)

    monkeypatch.setattr(saved_point.devsim, "solve", noted)
    specific, _ = saved_point.capacitance(Detector("ISLAND"), folder, -20.0, solver)
    assert kinds == ["ac"]
    assert 0.0 < specific < 10.0  # pF/cm


@pytest.mark.devsim
@pytest.mark.usefixtures("umfpack")
def test_traps_come_to_their_dc_charge_in_the_hold(tmp_path: Path) -> None:
    name = "HPK-Si-PiN"
    definition = {
        **device_json(name),
        "temperature": 243.15,
        "defect": {"irradiation_model": "Perugia", "irradiation_flux": 1e14},
    }
    charge = []
    for folder, times in (("dc", (None, None)), ("ramp", (1.0, 1e5))):
        _solve(tmp_path / folder, name, -1.0, _solver(*times), definition)
        (device,) = devsim.get_device_list()
        (region,) = devsim.get_region_list(device=device)
        charge.append(
            np.array(
                devsim.get_node_model_values(
                    device=device, region=region, name="TrappedElectrons"
                )
            )
        )
    currents = [
        json.loads((tmp_path / folder / "contact_currents.json").read_text())[-1][
            "through"
        ]
        for folder in ("dc", "ramp")
    ]

    assert charge[0].max() > 1e12
    assert charge[1] == pytest.approx(charge[0], rel=1e-5)
    assert currents[1] == pytest.approx(currents[0], rel=1e-5)


@pytest.mark.devsim
@pytest.mark.parametrize(
    ("name", "what"),
    [("HPK-Si-LGAD", "an avalanche model"), ("HPK-Si-PiN", "a floating terminal")],
)
def test_a_ramp_in_time_is_refused_where_it_does_not_hold(
    name: str, what: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if what == "a floating terminal":
        monkeypatch.setattr(
            solver_section.terminals, "outer_floating", lambda _: {"ring": 0.0}
        )
    with pytest.raises(
        ValueError,
        match=f"{name}: field.solver.voltage_step.ramp_time does not go with {what}",
    ):
        _solve(tmp_path / "field", name, -1.0, _solver(1.0, 1.0))
