"""Physical checks for the Schwandt thermal velocities and Ip tunneling."""

import math
from pathlib import Path

import devsim
import numpy as np
import pytest

from raser.core.field import physics_irradiation as irr
from raser.core.field import loop_section, saved_point, solver_section
from raser.core.field.model_create import CreateEdgeModelDerivatives, CreateSolution
from raser.core.model.constants import BOLTZMANN_J_PER_K, ELEMENTARY_CHARGE_C


def _gamma(
    monkeypatch: pytest.MonkeyPatch, field_v_cm: float, quasi_fermi_kt: float = 0
) -> float:
    # Evaluate the production algebra without a mesh. The integration test
    # below exercises the same expressions and derivatives in DEVSIM.
    k_t = BOLTZMANN_J_PER_K * 254
    field = irr.hurkx_field_scale(k_t, 0.25)
    values = {
        "exp": math.exp,
        "log": math.log,
        "erf": math.erf,
        "erfc": math.erfc,
        "ifelse": lambda condition, yes, no: yes if condition else no,
        irr.HURKX_FIELD_SQUARED: (field_v_cm / field) ** 2,
        "E_g": 1.12 * ELEMENTARY_CHARGE_C,
        "E_t_Ip": 0.015 * ELEMENTARY_CHARGE_C,
        "k_T": k_t,
        "Electrons": math.exp(quasi_fermi_kt),
        "n_i": 1.0,
    }
    monkeypatch.setattr(
        irr,
        "CreateNodeModel",
        lambda _device, _region, name, expression: values.update(
            {name: eval(expression.replace("^", "**"), {}, values)}
        ),
    )
    monkeypatch.setattr(irr, "CreateNodeModelDerivative", lambda *args: None)
    model = irr.create_hurkx_gamma("device", "region", "Gamma", "Electrons", "E_t_Ip")
    return float(values[model])


def test_hurkx_agrees_with_sentaurus_at_254_k(monkeypatch: pytest.MonkeyPatch) -> None:
    # Low-field resistor and two midline vertices from the trap cross-section run.
    fields = (64000.0, 141319.2294, 344310.7865)
    assert [_gamma(monkeypatch, field) for field in fields] == pytest.approx(
        (1.4371, 3.8459461, 30.9212441), rel=2e-5
    )


def test_hurkx_endpoint_branch_and_smooth_zero_limits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    k_t = 254 * BOLTZMANN_J_PER_K
    e0 = irr.hurkx_field_scale(k_t, 0.25)
    half_gap_kt = 0.56 * ELEMENTARY_CHARGE_C / k_t
    # Occupied band states reduce the integration limit to one kT.
    quasi_fermi = half_gap_kt - 1
    assert _gamma(monkeypatch, 2 * e0, quasi_fermi) == pytest.approx(2.55417873)
    assert _gamma(monkeypatch, 0) == 0
    assert _gamma(monkeypatch, e0 * 1e-8) < 1e-12
    assert _gamma(monkeypatch, e0, half_gap_kt) == pytest.approx(0, abs=1e-18)
    assert _gamma(monkeypatch, e0, half_gap_kt + 1) == 0
    # The branch junction at x=sqrt(1) has the same one-sided slopes.
    h = e0 * 1e-7
    center = _gamma(monkeypatch, e0, quasi_fermi)
    assert (center - _gamma(monkeypatch, e0 - h, quasi_fermi)) / h == pytest.approx(
        (_gamma(monkeypatch, e0 + h, quasi_fermi) - center) / h, rel=2e-4
    )


def test_hptm_electron_and_hole_velocities_scale_as_sqrt_temperature() -> None:
    assert irr.hptm_thermal_velocities(300) == pytest.approx((2.0420e7, 1.5626e7))
    assert irr.hptm_thermal_velocities(254) == pytest.approx(
        (1.87894e7, 1.43782e7), rel=1e-5
    )


@pytest.fixture
def no_devices():
    solver_section._forget_devices()
    yield
    solver_section._forget_devices()


def _device_loop(name: str, voltage: float, folder: Path):
    solve = solver_section.build(
        {
            "target": name,
            "cv": True,
            "wf": False,
            "noise": False,
            "irradiation_flux": None,
            "bias": voltage,
            "_field_directory": folder,
        },
        write=False,
    )
    for setting in ("extended_equation", "extended_model", "extended_solver"):
        devsim.set_parameter(name=setting, value=True)
    runner = loop_section.loop_section(
        solve.paras, solve.device, solve.region, "cv", solve.irradiation, str(folder)
    )
    runner.initial_solver(
        solve.bias_contact,
        None,
        solve.irradiation_model,
        solve.irradiation_flux,
        solve.impact_model,
        solve.mobility_model,
    )
    return solve, runner


@pytest.fixture
def hptm_at_twenty_volts_reverse_bias(no_devices, tmp_path: Path):
    solve, runner = _device_loop("ITk-md8", -30, tmp_path)
    for voltage in (0, -0.1, -0.3, -0.7, -1.5, -3, -5, -10, -20):
        runner.loop_solver(
            solve.bias_contact, voltage, solve.paras["area_factor"], on_curve=False
        )
    return solve, runner


@pytest.mark.devsim
def test_hptm_saved_point_preserves_current_field_and_capacitance(
    hptm_at_twenty_volts_reverse_bias, tmp_path: Path
) -> None:
    solve, runner = hptm_at_twenty_volts_reverse_bias
    mesh = {"device": solve.device, "region": solve.region}
    area = solve.paras["area_factor"]
    runner.loop_solver(solve.bias_contact, -30.0, area)
    field = devsim.get_edge_model_values(**mesh, name="ElectricField")
    saved_point.save_point(solve.device, tmp_path / "-30.0V.devsim")
    solver_section._forget_devices()

    capacitance, _ = saved_point.capacitance(
        solve.MyDetector, tmp_path, -30.0, solver_section.SOLVER
    )
    current_density = sum(
        devsim.get_contact_current(
            device=solve.device, contact=solve.bias_contact, equation=equation
        )
        for equation in ("ElectronContinuityEquation", "HoleContinuityEquation")
    )
    assert current_density == pytest.approx(runner.current[-1] / area, rel=1e-4)
    np.testing.assert_allclose(
        devsim.get_edge_model_values(**mesh, name="ElectricField"),
        field,
        rtol=1e-5,
        atol=1e-3,
    )
    assert capacitance == pytest.approx(runner.capacitance[-1] / area, rel=1e-4)


@pytest.mark.devsim
def test_hptm_projects_converged_field_at_non_curve_saved_point(
    hptm_at_twenty_volts_reverse_bias, tmp_path: Path
) -> None:
    solve, runner = hptm_at_twenty_volts_reverse_bias
    # With 25 V save and 10 V curve intervals, -25 V is a save point only.
    runner.loop_solver(
        solve.bias_contact, -25.0, solve.paras["area_factor"], on_curve=False
    )
    assert -25.0 not in runner.voltage
    saved_point.save_point(solve.device, tmp_path / "-25.0V.devsim")
    mesh = {"device": solve.device, "region": solve.region}
    field_at_save = devsim.get_node_model_values(**mesh, name=irr.HURKX_FIELD_SQUARED)
    irr.project_hurkx_field(solve.device, solve.region)
    np.testing.assert_allclose(
        field_at_save,
        devsim.get_node_model_values(**mesh, name=irr.HURKX_FIELD_SQUARED),
        rtol=1e-12,
    )


@pytest.mark.devsim
def test_hptm_preserves_equilibrium_and_enhances_capture_at_high_field(
    no_devices, tmp_path: Path
) -> None:
    solve, runner = _device_loop("ITk-md8", -350, tmp_path)
    d, r, bias = solve.device, solve.region, solve.bias_contact
    area = solve.paras["area_factor"]
    mesh = {"device": d, "region": r}

    def values(name):
        return np.asarray(devsim.get_node_model_values(**mesh, name=name))

    def parameter(name):
        return devsim.get_parameter(**mesh, name=name)

    def currents(contact):
        return sum(
            devsim.get_contact_current(device=d, contact=contact, equation=equation)
            for equation in ("ElectronContinuityEquation", "HoleContinuityEquation")
        )

    assert set(devsim.get_equation_list(**mesh)) == {
        "PotentialEquation",
        "ElectronContinuityEquation",
        "HoleContinuityEquation",
    }
    runner.loop_solver(bias, 0, area)
    assert max(abs(currents(contact)) for contact in ("bot", "top")) < 1e-12
    assert values("Electrons") * values("Holes") == pytest.approx(
        parameter("n_i") ** 2, rel=1e-5
    )
    for voltage in (-0.1, -0.3, -0.7, -1.5, -3, -5, *range(-10, -351, -10)):
        runner.loop_solver(bias, voltage, area, on_curve=voltage == -350)

    gamma_n, gamma_p = values("HurkxGamma_n"), values("HurkxGamma_p")
    x = values("x")
    bulk = (x > 2e-4) & (x < 0.029)
    assert np.max(gamma_n[bulk]) > 0.5
    assert np.max(gamma_p[bulk]) > 0.5
    thermal_n, thermal_p = irr.hptm_thermal_velocities(parameter("T"))
    electron_rate = np.zeros_like(x)
    hole_rate = np.zeros_like(x)
    for defect in irr.irradiation_defects(d, r, "Schwandt"):
        name = defect["name"]
        cn = thermal_n * defect["sigma_n_irr"]
        cp = thermal_p * defect["sigma_p_irr"]
        if name == "Ip":
            cn *= 1 + gamma_n
            cp *= 1 + gamma_p
        level = defect["E_t_ev"] * ELEMENTARY_CHARGE_C
        half_gap, k_t = parameter("E_g") / 2, parameter("k_T")
        en = cn * parameter("N_c") * np.exp(-(half_gap - level) / k_t)
        ep = cp * parameter("N_v") * np.exp(-(half_gap + level) / k_t)
        fill, empty = cn * values("Electrons") + ep, cp * values("Holes") + en
        density = parameter(f"N_t_irr_{name}")
        electron_rate += density * cn * empty / (fill + empty)
        hole_rate += density * cp * fill / (fill + empty)
    assert values("TrappingRate_n") == pytest.approx(electron_rate, rel=1e-12)
    assert values("TrappingRate_p") == pytest.approx(hole_rate, rel=1e-12)
    assert currents("top") == pytest.approx(-currents("bot"), rel=1e-3, abs=1e-13)


@pytest.mark.devsim
@pytest.mark.parametrize("dimension", (2, 3))
def test_hurkx_projects_uniform_fields_and_potential_derivatives(
    no_devices, dimension
) -> None:
    coords = [(0, 0, 0), (0.01, 0, 0), (0, 0.014, 0), (0, 0, 0.019)][: dimension + 1]
    mesh = {"mesh": "m"}
    bulk = {"device": "m", "region": "bulk"}
    devsim.create_gmsh_mesh(
        **mesh,
        coordinates=[c for pt in coords for c in pt],
        elements=[dimension, 0, *range(dimension + 1)],
        physical_names=["bulk"],
    )
    devsim.add_gmsh_region(**mesh, gmsh_name="bulk", region="bulk", material="Silicon")
    devsim.finalize_mesh(**mesh)
    devsim.create_device(**mesh, device="m")
    CreateSolution("m", "bulk", "Potential")
    components = np.array([40000, -30000, 12000][:dimension])
    coordinates = np.column_stack(
        [devsim.get_node_model_values(**bulk, name=axis) for axis in "xyz"[:dimension]]
    )
    potential = -coordinates @ components
    devsim.set_node_values(**bulk, name="Potential", values=potential.tolist())
    expression = "(Potential@n0 - Potential@n1) * EdgeInverseLength"
    devsim.edge_model(**bulk, name="ElectricField", equation=expression)
    CreateEdgeModelDerivatives("m", "bulk", "ElectricField", expression, "Potential")
    k_t = BOLTZMANN_J_PER_K * 254
    irr.create_hurkx_field("m", "bulk", k_t)
    nodes, weights, _ = irr.project_hurkx_field("m", "bulk")
    expected = (components @ components) / irr.hurkx_field_scale(k_t, 0.25) ** 2
    assert devsim.get_node_model_values(
        **bulk, name=irr.HURKX_FIELD_SQUARED
    ) == pytest.approx([expected] * len(potential), rel=1e-12)
    # Compare the full projection derivative wrt a single vertex with finite differences.
    derivative = np.zeros_like(potential)
    for output, weight in zip(nodes[:2], weights):
        for i, index in enumerate(nodes):
            local = np.asarray(
                devsim.get_element_model_values(
                    **bulk, name=f"{irr.HURKX_PROJECTION}:Potential@en{i}"
                )
            )
            np.add.at(derivative, output, weight * local * (index == 0))

    def at_shift(shift):
        shifted = potential.copy()
        shifted[0] += shift
        devsim.set_node_values(**bulk, name="Potential", values=shifted.tolist())
        irr.project_hurkx_field("m", "bulk")
        return np.array(
            devsim.get_node_model_values(**bulk, name=irr.HURKX_FIELD_SQUARED)
        )

    np.testing.assert_allclose(
        (at_shift(1e-3) - at_shift(-1e-3)) / 2e-3, derivative, rtol=1e-8
    )


@pytest.mark.devsim
def test_su2020_diamond_keeps_static_low_bias_capacitance(
    no_devices, tmp_path: Path
) -> None:
    solve, runner = _device_loop("Su2020-Diamond", 0.1, tmp_path)
    mesh = {"device": solve.device, "region": solve.region}
    assert irr.HURKX_FIELD_SQUARED not in devsim.get_node_model_list(**mesh)
    assert devsim.get_parameter(**mesh, name="vel_mean") == 1e7
    for voltage in (0, 0.1):
        runner.loop_solver(solve.bias_contact, voltage, solve.paras["area_factor"])
    assert runner.capacitance == pytest.approx(
        [2.7844304, 2.7844304], rel=1e-4, abs=0
    )
