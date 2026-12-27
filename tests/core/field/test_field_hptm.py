"""Physical checks for the Schwandt thermal velocities and Ip tunneling."""

import math
from pathlib import Path
from unittest.mock import Mock

import devsim
import numpy as np
import pytest
from scipy.spatial import Delaunay

from raser.core.field import physics_irradiation as irr
from raser.core.field import loop_section, saved_point, solver_section
from raser.core.field.create_mesh import _tetrahedral_quadrature
from raser.core.field.model_create import CreateEdgeModelDerivatives, CreateSolution
from raser.core.model.band_structure import BAND_STRUCTURE, silicon_thermal_velocities
from raser.core.model.constants import (
    BOLTZMANN_J_PER_K,
    ELECTRON_MASS_KG,
    ELEMENTARY_CHARGE_C,
    PLANCK_J_S,
)


def _gamma(
    monkeypatch: pytest.MonkeyPatch, field_v_cm: float, quasi_fermi_kt: float = 0
) -> float:
    # Evaluate the production algebra without a mesh. The integration test
    # below exercises the same expressions and derivatives in DEVSIM.
    # Here N_c = n_i * exp(E_g / (2 k T)) represents symmetric bands (E_i = E_m),
    # so quasi_fermi_kt = (E_Fn - E_m) / (k T) matches the band-edge formula.
    k_t = BOLTZMANN_J_PER_K * 254
    field = irr.hurkx_field_scale(k_t, 0.25)
    e_g = 1.12 * ELEMENTARY_CHARGE_C
    values = {
        "exp": math.exp,
        "log": math.log,
        "erf": math.erf,
        "erfc": math.erfc,
        "ifelse": lambda condition, yes, no: yes if condition else no,
        irr.HURKX_FIELD_SQUARED: (field_v_cm / field) ** 2,
        "E_g": e_g,
        "E_t_Ip": 0.015 * ELEMENTARY_CHARGE_C,
        "k_T": k_t,
        "Electrons": math.exp(quasi_fermi_kt),
        "N_c": math.exp(e_g / (2.0 * k_t)),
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


def test_hurkx_agrees_with_reference_at_254_k(monkeypatch: pytest.MonkeyPatch) -> None:
    # Low-field resistor and two midline vertices from the trap cross-section run.
    fields = (64000.0, 141319.2294, 344310.7865)
    assert [_gamma(monkeypatch, field) for field in fields] == pytest.approx(
        (1.4371, 3.8459461, 30.9212441), rel=2e-5
    )


def test_hurkx_e0_formulation_matches_hurkx_1992_eq_a2_and_a4(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Verify E_0 = F_Gamma / sqrt(3) matches Hurkx, Klaassen & Knuvers (1992)
    # Eqs. (8), (A2), (A3) and (A4) verbatim at the same electric field.
    temperature = 254.0
    k_t = BOLTZMANN_J_PER_K * temperature
    hbar = PLANCK_J_S / (2.0 * math.pi)
    m_star = 0.25 * ELECTRON_MASS_KG
    # Eq. (A3): F_Gamma = sqrt(24 m* (kT)^3) / (q hbar) [V/cm]
    f_gamma = math.sqrt(24.0 * m_star * k_t**3) / (100.0 * ELEMENTARY_CHARGE_C * hbar)
    assert f_gamma == pytest.approx(
        math.sqrt(3.0) * irr.hurkx_field_scale(k_t, 0.25), rel=1e-12
    )

    # Low-field branch (K > (2/3) DeltaE/kT, deep barrier): Eq. (A2)
    for field_v_cm in (3.0e4, 6.4e4, 1.4e5):
        gamma_a2 = (
            2.0
            * math.sqrt(3.0 * math.pi)
            * (field_v_cm / f_gamma)
            * math.exp((field_v_cm / f_gamma) ** 2)
        )
        assert _gamma(monkeypatch, field_v_cm) == pytest.approx(gamma_a2, rel=1e-6)

    # High-field / shallow-barrier branch (K < (2/3) DeltaE/kT): Eq. (8) + Eq. (A4)
    delta_e_kt = 1.0
    delta_e_j = delta_e_kt * k_t
    half_gap_kt = 0.56 * ELEMENTARY_CHARGE_C / k_t
    quasi_fermi = half_gap_kt - delta_e_kt
    field_v_cm = 2.0 * irr.hurkx_field_scale(k_t, 0.25)
    k_hurkx = (
        (4.0 / 3.0)
        * math.sqrt(2.0 * m_star * delta_e_j**3)
        / (100.0 * ELEMENTARY_CHARGE_C * hbar * field_v_cm)
    )
    a_h = 0.375 * k_hurkx
    b_h = 0.5 * delta_e_kt - 0.75 * k_hurkx
    c_h = k_hurkx - delta_e_kt
    gamma_a4 = (
        0.5
        * delta_e_kt
        * math.sqrt(math.pi / a_h)
        * math.exp((b_h**2 - a_h * c_h) / a_h)
        * math.erfc(b_h / math.sqrt(a_h))
    )
    assert _gamma(monkeypatch, field_v_cm, quasi_fermi) == pytest.approx(
        gamma_a4, rel=1e-12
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


def test_hptm_electron_and_hole_velocities_match_green_1990() -> None:
    # Green (1990) Eqs. (10)-(12) and Table I.
    assert irr.hptm_thermal_velocities(300.0) == silicon_thermal_velocities(300.0)
    assert irr.hptm_thermal_velocities(300.0) == pytest.approx(
        (2.0460e7, 1.6805e7), rel=1e-4
    )
    assert irr.hptm_thermal_velocities(254.0) == pytest.approx(
        (1.8908e7, 1.5463e7), rel=1e-4
    )


@pytest.mark.devsim
@pytest.mark.parametrize("temperature", [253.15, 300.0])
def test_hurkx_barrier_uses_band_edge_reference_for_both_carriers(
    no_devices, temperature: float
) -> None:
    # Regression for M1: quasi-Fermi limit must share the band-edge energy zero
    # with the trap level (ln(N_c/n) and ln(N_v/p)), not midgap vs E_i which
    # differed by (1/2) ln(N_v/N_c). Verify across Slotboom BGN nodes and check
    # carrier & field derivatives against finite differences.
    from raser.core.field.create_parameter import (
        CreateGlobalConstant,
        CreateSiliconConstant,
    )

    mesh = {"mesh": "m"}
    bulk = {"device": "m", "region": "r"}
    devsim.create_gmsh_mesh(
        **mesh,
        coordinates=[0, 0, 0, 1e-4, 0, 0, 0, 1e-4, 0],
        elements=[2, 0, 0, 1, 2],
        physical_names=["r"],
    )
    devsim.add_gmsh_region(**mesh, gmsh_name="r", region="r", material="Silicon")
    devsim.finalize_mesh(**mesh)
    devsim.create_device(**mesh, device="m")
    for name in ("Potential", "Electrons", "Holes", "Donors", "Acceptors"):
        CreateSolution("m", "r", name)
    devsim.set_node_values(**bulk, name="Donors", values=[1e15, 1e17, 1e19])
    devsim.set_node_values(**bulk, name="Acceptors", values=[1e15, 0.0, 0.0])
    CreateGlobalConstant(temperature, "m", "r")
    CreateSiliconConstant(temperature, "m", "r", "Slotboom")
    irr.set_defect_parameters(
        "m", "r", irr.CreateIrradiationModel_Schwandt("m", "r"), 0.0
    )
    devsim.node_solution(**bulk, name=irr.HURKX_FIELD_SQUARED)
    devsim.set_node_values(**bulk, name=irr.HURKX_FIELD_SQUARED, values=[1.0, 1.0, 1.0])

    n_c = devsim.get_parameter(**bulk, name="N_c")
    n_v = devsim.get_parameter(**bulk, name="N_v")
    k_t = devsim.get_parameter(**bulk, name="k_T")
    e_g = np.asarray(devsim.get_node_model_values(**bulk, name="E_g"))
    ip_depth_j = 0.545 * ELEMENTARY_CHARGE_C

    for carrier, dos, level, trap_depth_kt in (
        ("Electrons", n_c, "E_t_Ip", np.full(3, ip_depth_j / k_t)),
        ("Holes", n_v, "-E_t_Ip", (e_g - ip_depth_j) / k_t),
    ):
        name = f"Gamma{carrier}"
        irr.create_hurkx_gamma(
            "m",
            "r",
            name,
            carrier,
            level,
            dos="N_c" if carrier == "Electrons" else "N_v",
        )
        # Band-edge limit: carrier == N_band -> barrier is 0, Gamma is 0.
        devsim.set_node_values(**bulk, name=carrier, values=[dos, dos, dos])
        np.testing.assert_allclose(
            devsim.get_node_model_values(**bulk, name=f"{name}Depth"), 0.0, atol=1e-12
        )
        np.testing.assert_allclose(
            devsim.get_node_model_values(**bulk, name=name), 0.0, atol=1e-18
        )

        # Quasi-Fermi limited regime: carrier == N_band * exp(-3) -> barrier is 3.0 kT on all nodes.
        c3 = dos * math.exp(-3.0)
        devsim.set_node_values(**bulk, name=carrier, values=[c3, c3, c3])
        np.testing.assert_allclose(
            devsim.get_node_model_values(**bulk, name=f"{name}Depth"), 3.0, rtol=1e-12
        )

        # Check carrier derivative against central finite difference at quasi-Fermi regime.
        d_ana = np.asarray(
            devsim.get_node_model_values(**bulk, name=f"{name}:{carrier}")
        )
        dc = c3 * 1e-6
        devsim.set_node_values(**bulk, name=carrier, values=[c3 + dc] * 3)
        gp = np.asarray(devsim.get_node_model_values(**bulk, name=name))
        devsim.set_node_values(**bulk, name=carrier, values=[c3 - dc] * 3)
        gm = np.asarray(devsim.get_node_model_values(**bulk, name=name))
        np.testing.assert_allclose((gp - gm) / (2 * dc), d_ana, rtol=1e-6)

        # Deep trap-limited regime: carrier << n1/p1 -> barrier equals band-edge trap depth.
        devsim.set_node_values(**bulk, name=carrier, values=[1.0, 1.0, 1.0])
        np.testing.assert_allclose(
            devsim.get_node_model_values(**bulk, name=f"{name}Depth"),
            trap_depth_kt,
            rtol=1e-12,
        )


def test_removed_xingchen_and_unknown_irradiation_models_raise_value_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(irr.devsim, "get_material", lambda device, region: "Silicon")
    with pytest.raises(ValueError, match="unknown irradiation_model 'XingChen'"):
        irr.irradiation_defects("d", "r", "XingChen")
    with pytest.raises(ValueError, match="unknown irradiation_model 'NoSuchModel'"):
        irr.irradiation_defects("d", "r", "NoSuchModel")
    custom = [
        {
            "name": "c",
            "type": "acceptor",
            "E_t_ev": 0.0,
            "g_int": 1.0,
            "sigma_n_irr": 1e-15,
            "sigma_p_irr": 1e-15,
        }
    ]
    assert irr.irradiation_defects("d", "r", "custom", custom_defect=custom) == custom


@pytest.mark.parametrize("model", ["Schwandt", "Perugia"])
def test_band_edge_anchored_defects_keep_constant_distance_to_band_edges_across_temperatures(
    monkeypatch: pytest.MonkeyPatch, model: str
) -> None:
    # Changing temperature changes E_g(T), but Ec - E_t (for Ec-anchored defects)
    # and E_t - Ev (for Ev-anchored defects) must stay strictly invariant.
    def eval_levels(temperature: float) -> dict[str, tuple[float, float, float, float]]:
        e_g = BAND_STRUCTURE["Si"]["E_g"].value(T=temperature)
        n_c = BAND_STRUCTURE["Si"]["N_c"].value(T=temperature)
        n_v = BAND_STRUCTURE["Si"]["N_v"].value(T=temperature)
        k_t = BOLTZMANN_J_PER_K * temperature
        params: dict[str, float] = {
            "E_g": e_g,
            "N_c": n_c,
            "N_v": n_v,
            "k_T": k_t,
            "T": temperature,
        }
        models: dict[str, str] = {}
        monkeypatch.setattr(
            irr.devsim, "get_material", lambda device, region: "Silicon"
        )
        monkeypatch.setattr(
            irr.devsim,
            "set_parameter",
            lambda device, region, name, value: params.__setitem__(name, value),
        )
        monkeypatch.setattr(
            irr,
            "CreateNodeModel",
            lambda _d, _r, name, expr: models.__setitem__(name, expr),
        )
        defects = irr.irradiation_defects("d", "r", model)
        irr.set_defect_parameters("d", "r", defects, flux=1e15)
        out: dict[str, tuple[float, float, float, float]] = {}
        for defect in defects:
            name = defect["name"]
            e_t = float(eval(models[f"E_t_{name}"], {"__builtins__": {}}, params))
            ec_dist = (e_g / 2.0 - e_t) / ELEMENTARY_CHARGE_C
            ev_dist = (e_t + e_g / 2.0) / ELEMENTARY_CHARGE_C
            out[name] = (
                ec_dist,
                ev_dist,
                e_g / ELEMENTARY_CHARGE_C,
                defect["depth_ev"],
            )
        return out

    cold = eval_levels(253.15)
    warm = eval_levels(300.0)
    monkeypatch.setattr(irr.devsim, "get_material", lambda device, region: "Silicon")
    for defect in irr.irradiation_defects("d", "r", model):
        name = defect["name"]
        assert cold[name][2] != warm[name][2]  # E_g actually changed with temperature
        if defect["band_edge"] == "Ec":
            assert cold[name][0] == pytest.approx(defect["depth_ev"], rel=1e-12)
            assert warm[name][0] == pytest.approx(defect["depth_ev"], rel=1e-12)
            assert cold[name][1] != pytest.approx(warm[name][1], rel=1e-4)
        else:
            assert cold[name][1] == pytest.approx(defect["depth_ev"], rel=1e-12)
            assert warm[name][1] == pytest.approx(defect["depth_ev"], rel=1e-12)
            assert cold[name][0] != pytest.approx(warm[name][0], rel=1e-4)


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
    folder = tmp_path
    solve, runner = _device_loop("ITk-md8", -30, folder)
    for voltage in (0, -0.1, -0.3, -0.7, -1.5, -3, -5, -10, -20):
        runner.loop_solver(
            solve.bias_contact, voltage, solve.paras["area_factor"], on_curve=False
        )
    return solve, runner


def _check_trap_charge_jacobian(mesh, assemble) -> None:
    """Check the ordered off-node derivatives on the restored diode."""
    matrix, _, _ = assemble("MATRIXONLY", "DC")
    nodes, weights, volume = irr.project_hurkx_field(**mesh)
    potential = devsim.get_equation_numbers(**mesh, variable="Potential")
    charge = devsim.get_node_model_values(**mesh, name="HptmCharge:HurkxFieldSquared")
    # The two carrier diagonals precede the chain rule for the trap charge.
    start = 6 * len(volume)
    expected: list[int | float] = []
    for output, weight in zip(nodes, weights):
        for i, neighbour in enumerate(nodes):
            derivative = devsim.get_edge_model_values(
                **mesh, name=f"{irr.HURKX_PROJECTION}:Potential@n{i}"
            )
            for a, b, w, slope in zip(output, neighbour, weight, derivative):
                value = volume[a] * charge[a] * w * slope
                expected.extend((potential[a], potential[b], value))
    assert any(expected[2::3])
    assert matrix[start : start + len(expected)] == expected


@pytest.mark.devsim
def test_hptm_saved_point_preserves_current_field_and_capacitance(
    hptm_at_twenty_volts_reverse_bias, tmp_path: Path, monkeypatch
) -> None:
    solve, runner = hptm_at_twenty_volts_reverse_bias
    mesh = {"device": solve.device, "region": solve.region}
    area = solve.paras["area_factor"]
    runner.loop_solver(solve.bias_contact, -30.0, area)
    field = devsim.get_edge_model_values(**mesh, name="ElectricField")
    saved_point.save_point(solve.device, tmp_path / "-30.0V.devsim")
    solver_section._forget_devices()

    register = Mock(wraps=devsim.custom_equation)
    monkeypatch.setattr(devsim, "custom_equation", register)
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
    _check_trap_charge_jacobian(mesh, register.call_args.kwargs["procedure"])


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
    assert "BandgapNarrowing" in devsim.get_node_model_list(**mesh)
    assert max(abs(currents(contact)) for contact in ("bot", "top")) < 1e-12
    n_i_nodes = values("n_i")
    assert np.max(n_i_nodes) > 2.0 * np.min(
        n_i_nodes
    )  # heavy-doping contacts have larger n_i
    assert values("Electrons") * values("Holes") == pytest.approx(
        n_i_nodes**2, rel=1e-5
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
    e_g_nodes = values("E_g")
    k_t = parameter("k_T")
    for defect in irr.irradiation_defects(d, r, "Schwandt"):
        name = defect["name"]
        cn = thermal_n * defect["sigma_n_irr"]
        cp = thermal_p * defect["sigma_p_irr"]
        if name == "Ip":
            cn *= 1 + gamma_n
            cp *= 1 + gamma_p
        depth_j = defect["depth_ev"] * ELEMENTARY_CHARGE_C
        if defect["band_edge"] == "Ec":
            en = cn * parameter("N_c") * np.exp(-depth_j / k_t)
            ep = cp * parameter("N_v") * np.exp(-(e_g_nodes - depth_j) / k_t)
        else:
            en = cn * parameter("N_c") * np.exp(-(e_g_nodes - depth_j) / k_t)
            ep = cp * parameter("N_v") * np.exp(-depth_j / k_t)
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
def test_hurkx_averages_tetrahedra_by_their_own_volumes(
    no_devices, tmp_path: Path
) -> None:
    # A cube of 4 x 4 x 4 nodes whose inner nodes are moved: some circumcentres
    # lie outside their cell, where the volumes of DEVSIM do not add up.
    side = np.arange(4.0)
    points = np.stack(np.meshgrid(side, side, side, indexing="ij"), -1).reshape(-1, 3)
    inner = np.all((points > 0) & (points < 3), axis=1)
    points[inner] += np.random.default_rng(1).uniform(-0.2, 0.2, (inner.sum(), 3))
    cells = Delaunay(points @ (np.eye(3) + 1e-5 * np.tri(3, k=-1))).simplices
    corners = points[cells]
    volume = abs(np.linalg.det(corners[:, 1:] - corners[:, :1])) / 6
    cells, volume = cells[volume > 1e-6], volume[volume > 1e-6]
    mesh = {"device": "m", "region": "bulk"}
    devsim.create_gmsh_mesh(
        mesh="m",
        coordinates=(points * 1e-4).ravel().tolist(),
        elements=[i for cell in cells.tolist() for i in (3, 0, *cell)],
        physical_names=["bulk"],
    )
    devsim.add_gmsh_region(
        mesh="m", gmsh_name="bulk", region="bulk", material="Silicon"
    )
    devsim.finalize_mesh(mesh="m")
    devsim.create_device(mesh="m", device="m")
    _tetrahedral_quadrature(**mesh, doping=None)
    CreateSolution("m", "bulk", "Potential")
    potential = np.random.default_rng(2).uniform(0, 10, len(points))
    devsim.set_node_values(**mesh, name="Potential", values=potential.tolist())
    expression = "(Potential@n0 - Potential@n1) * EdgeInverseLength"
    devsim.edge_model(**mesh, name="ElectricField", equation=expression)
    CreateEdgeModelDerivatives("m", "bulk", "ElectricField", expression, "Potential")
    k_t = BOLTZMANN_J_PER_K * 254
    irr.create_hurkx_field(**mesh, k_t=k_t)

    corners, rise = points[cells] * 1e-4, potential[cells]
    field = np.linalg.solve(
        corners[:, 1:] - corners[:, :1], (rise[:, 1:] - rise[:, :1])[..., None]
    )
    squared = (field[..., 0] ** 2).sum(1) / irr.hurkx_field_scale(k_t, 0.25) ** 2
    nodes = cells.ravel()
    expected = np.bincount(nodes, np.repeat(volume * squared, 4)) / np.bincount(
        nodes, np.repeat(volume, 4)
    )

    def projected():
        irr.project_hurkx_field(**mesh)
        return devsim.get_node_model_values(**mesh, name=irr.HURKX_FIELD_SQUARED)

    np.testing.assert_allclose(projected(), expected, rtol=1e-9)
    saved_point.save_point("m", tmp_path / "0.0V.devsim")
    devsim.delete_device(device="m")
    devsim.delete_mesh(mesh="m")
    saved_point.load_point("m", tmp_path / "0.0V.devsim")
    np.testing.assert_allclose(projected(), expected, rtol=1e-9)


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
    assert runner.capacitance == pytest.approx([2.7844304, 2.7844304], rel=1e-4, abs=0)
