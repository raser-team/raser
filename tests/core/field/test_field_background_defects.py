from __future__ import annotations

from math import exp
from types import SimpleNamespace
from typing import Any

import pytest

from raser.core.field import loop_section, physics_irradiation
from raser.core.model.constants import ELEMENTARY_CHARGE_C


def _written_parameters(monkeypatch: pytest.MonkeyPatch, flux: float) -> dict[str, Any]:
    parameters: dict[str, Any] = {}
    devsim = SimpleNamespace(
        set_parameter=lambda device, region, name, value: parameters.__setitem__(
            name, value
        ),
        get_material=lambda device, region: "SiliconCarbide",
    )
    monkeypatch.setattr(physics_irradiation, "devsim", devsim)
    monkeypatch.setattr(physics_irradiation, "CreateNodeModel", lambda *args: None)
    monkeypatch.setattr(
        physics_irradiation, "CreateNodeModelDerivative", lambda *args: None
    )
    physics_irradiation.CreateIrradiation("d", "r", label="CommonDefect", flux=flux)
    return parameters


@pytest.mark.parametrize(
    ("model", "material", "required"),
    [
        ("CommonDefect", "Silicon", None),
        ("CommonDefect", "Diamond", None),
        ("CommonDefect", "GaN", None),
        ("CommonDefect", "AlGaN", None),
        ("Schwandt", "SiliconCarbide", "Silicon"),
        ("Schwandt", "Diamond", "Silicon"),
        ("Perugia", "SiliconCarbide", "Silicon"),
        ("Perugia", "Diamond", "Silicon"),
    ],
)
def test_incompatible_material_rejected_before_writing_traps(
    monkeypatch: pytest.MonkeyPatch,
    model: str,
    material: str,
    required: str | None,
) -> None:
    monkeypatch.setattr(
        physics_irradiation.devsim, "get_material", lambda **_: material
    )
    monkeypatch.setattr(
        physics_irradiation.devsim,
        "set_parameter",
        lambda **_: pytest.fail("wrote trap parameters"),
    )
    message = (
        rf"CommonDefect defect table is not defined for material {material!r} in region 'r'"
        if required is None
        else rf"{model!r}.*material {material!r}.*requires {required!r}"
    )
    with pytest.raises(ValueError, match=message):
        physics_irradiation.CreateIrradiation("d", "r", label=model, flux=0.0)


@pytest.mark.parametrize(("flux", "expected"), [(0.0, 0.0), (1e14, 1e14)])
def test_common_defect_keeps_its_sic_table_proportional_to_flux(
    monkeypatch: pytest.MonkeyPatch, flux: float, expected: float
) -> None:
    parameters = _written_parameters(monkeypatch, flux)

    assert {name for name in parameters if name.startswith("N_t_irr_")} == {
        "N_t_irr_Z12",
        "N_t_irr_EH67",
    }
    assert parameters["N_t_irr_Z12"] == expected
    assert parameters["N_t_irr_EH67"] == expected
    assert parameters["E_t_Z12"] / ELEMENTARY_CHARGE_C == pytest.approx(0.96)
    assert parameters["E_t_EH67"] / ELEMENTARY_CHARGE_C == pytest.approx(-0.02)


@pytest.mark.parametrize("kind", ["donor", "acceptor"])
def test_diamond_defect_charge_and_trapping_follow_srh(
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
) -> None:
    defect = {
        "name": "trap",
        "type": kind,
        "band_edge": "Ec",
        "depth_ev": 1.7,
        "N_t0": 1e11,
        "g_int": 0.0,
        "sigma_n_irr": 2e-15,
        "sigma_p_irr": 1e-15,
    }
    q = ELEMENTARY_CHARGE_C
    values = {
        "E_g": 5.47 * q,
        "k_T": 0.025852 * q,
        "N_c": 1e20,
        "N_v": 1e20,
        "vel_mean": 1e7,
        "Electrons": 0.2,
        "Holes": 0.3,
        "exp": exp,
        "n_i": 1e-26,
        "ifelse": lambda condition, yes, no: yes if condition else no,
    }
    models: dict[str, str] = {}
    monkeypatch.setattr(
        physics_irradiation,
        "devsim",
        SimpleNamespace(
            get_material=lambda **_: "Diamond",
            set_parameter=lambda name, value, **_: values.update({name: value}),
        ),
    )
    monkeypatch.setattr(
        physics_irradiation,
        "CreateNodeModel",
        lambda device, region, name, expr: models.update({name: expr}),
    )
    monkeypatch.setattr(
        physics_irradiation, "CreateNodeModelDerivative", lambda *_: None
    )
    physics_irradiation.CreateIrradiation(
        "d", "r", label="custom", flux=0, custom_defect=[defect]
    )

    n1 = 1e20 * exp(-1.7 / 0.025852)
    p1 = 1e20 * exp(-(5.47 - 1.7) / 0.025852)
    denominator = 2 * (0.2 + n1) + 0.3 + p1
    filled = 1e11 * (2 * 0.2 + p1) / denominator
    empty = 1e11 - filled
    expected = {
        "TrappedElectrons": filled if kind == "acceptor" else 0.0,
        "TrappedHoles": empty if kind == "donor" else 0.0,
        "TrappingRate_n": 2e-8 * empty,
        "TrappingRate_p": 1e-8 * filled,
        "U_r": 1e11 * 2e-8 * (0.2 * 0.3 - 1e-52) / denominator,
    }
    for name, value in expected.items():
        assert eval(models[name].replace("^", "**"), {}, values) == pytest.approx(
            value, rel=1e-12
        )


@pytest.mark.parametrize("flux", [0.0, 2e11])
@pytest.mark.parametrize("stop", [False, True])
def test_zero_bias_ramps_background_and_rolls_back_rejected_steps(
    monkeypatch: pytest.MonkeyPatch,
    flux: float,
    stop: bool,
) -> None:
    defects = [{"name": "background", "N_t0": 1e11, "g_int": 1.0}]
    target = 1e11 + flux
    density = 0.0
    solution = {name: 0.0 for name in ("Potential", "Electrons", "Holes")}
    solved_density: list[float] = []
    restored_density: list[float] = []
    tried_density: list[float] = []

    class SolveError(Exception):
        pass

    def set_parameter(*, value: float, **_: Any) -> None:
        nonlocal density
        density = value

    def initialize(irradiation_flux: float, **_: Any) -> None:
        physics_irradiation.set_fluence("d", "r", defects, irradiation_flux)

    def solve(**_: Any) -> None:
        if not tried_density:  # Poisson only
            tried_density.append(0.0)
            return
        assert all(
            value == pytest.approx(solved_density[-1] if solved_density else 0.0)
            for value in solution.values()
        )
        tried_density.append(density)
        for name in solution:
            solution[name] = density
        if len(tried_density) == 4 or (stop and len(tried_density) > 4):
            for name in solution:
                solution[name] = -1.0
            raise SolveError("Convergence failure")
        solved_density.append(density)

    def set_nodes(name: str, values: list[float], **_: Any) -> None:
        solution[name] = values[0]
        if name == "Holes":
            restored_density.append(density)

    fake_devsim = SimpleNamespace(
        error=SolveError,
        solve=solve,
        set_parameter=set_parameter,
        get_node_model_values=lambda name, **_: [solution[name]],
        set_node_values=set_nodes,
    )
    monkeypatch.setattr(loop_section, "devsim", fake_devsim)
    monkeypatch.setattr(physics_irradiation, "devsim", fake_devsim)
    monkeypatch.setattr(loop_section, "irradiation_defects", lambda *_: defects)
    monkeypatch.setattr(
        loop_section.initial, "PotentialOnlyInitialSolution", lambda **_: None
    )
    monkeypatch.setattr(
        loop_section.initial, "DriftDiffusionInitialSolution", initialize
    )
    monkeypatch.setattr(loop_section, "delete_init", lambda **_: None)
    paras = {
        "absolute_error_Initial": 1.0,
        "relative_error_Initial": 1e-9,
        "maximum_iterations_Initial": 20,
        "flux_step_initial": 0.25,
        "flux_step_increase": 2.0,
        "flux_step_decrease": 0.5,
    }
    runner = loop_section.loop_section(paras, "d", "r", "iv", True, "")
    if stop:
        with pytest.raises(RuntimeError, match=r"d: .*stopped at 0.25"):
            runner.initial_solver("top", None, "custom", flux, None, None)
        assert density == pytest.approx(0.25 * target)
    else:
        runner.initial_solver("top", None, "custom", flux, None, None)
        assert density == target
        assert solved_density == pytest.approx([0, 0.25 * target, 0.5 * target, target])
    assert all(value == pytest.approx(density) for value in solution.values())
    assert restored_density
    assert restored_density == pytest.approx([0.25 * target] * len(restored_density))
