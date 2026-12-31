from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from raser.core.current.currents import CurrentsWriter, EventCurrents
from raser.core.device import outer_edge
from raser.core.device.build_device import Detector
from raser.core.model.constants import ELEMENTARY_CHARGE_C
from raser.supports.paths import DEFAULT_COMPONENT_ROOT

DEVICE = "CNM-Run9088-S1M-2"
FIXTURE = Path(__file__).with_name("cnm_marker_mesh.json")


def _load_cnm_module() -> Any:
    script = DEFAULT_COMPONENT_ROOT / "device" / f"{DEVICE}.py"
    spec = importlib.util.spec_from_file_location("cnm_run9088_s1m2", script)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _fixture_dict() -> dict[str, Any]:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def _make_iv_definition() -> dict[str, Any]:
    data = _fixture_dict()
    data["boundary_conditions"]["measurement_mode"] = "iv"
    data["boundary_conditions"]["ports"]["bias_ring"]["dc"] = "ammeter_ground"
    data["boundary_conditions"]["ports"]["guard_ring"]["dc"] = "ammeter_ground"
    return data


def _make_beam_definition(*, guard_ring_mode: str) -> dict[str, Any]:
    data = _fixture_dict()
    data["boundary_conditions"]["measurement_mode"] = "beam"
    ports = data["boundary_conditions"]["ports"]
    if guard_ring_mode == "unconnected":
        ports["guard_ring"]["dc"] = "unconnected"
        ports["guard_ring"]["signal"] = "unconnected"
        data["mesh"]["gmsh_mesh"]["contact"] = [
            c for c in data["mesh"]["gmsh_mesh"]["contact"] if c["name"] != "guard_ring"
        ]
    elif guard_ring_mode == "floating":
        ports["guard_ring"]["dc"] = "floating"
        ports["guard_ring"]["signal"] = "floating"
    elif guard_ring_mode == "ground":
        ports["guard_ring"]["dc"] = "ground"
        ports["guard_ring"]["signal"] = "ground"
    else:
        raise AssertionError(guard_ring_mode)
    return data


def _intrinsic_slab(definition: dict[str, Any]) -> None:
    # Zero doping gives a homogeneous three-terminal conductor.
    doping = definition["doping"]
    doping["profiles_cm3"] = dict.fromkeys(doping["profiles_cm3"], "0")
    doping["provenance"] = "Analytic limit of zero net doping"


def _clear_devsim() -> None:
    from raser.core.field.solver_section import _empty_devsim

    _empty_devsim()


def test_validate_outer_edge_distinguishes_cv_iv_and_beam_wiring() -> None:
    cnm = _load_cnm_module()

    cv_spec = cnm.validate_outer_edge(_fixture_dict())
    assert cv_spec["measurement_mode"] == "cv"
    assert cv_spec["connected_contacts"] == ["back", "bias_ring", "guard_ring"]

    iv_spec = cnm.validate_outer_edge(_make_iv_definition())
    assert iv_spec["measurement_mode"] == "iv"
    assert iv_spec["connected_contacts"] == ["back", "bias_ring", "guard_ring"]

    beam_unconn = cnm.validate_outer_edge(
        _make_beam_definition(guard_ring_mode="unconnected")
    )
    assert beam_unconn["measurement_mode"] == "beam"
    assert beam_unconn["connected_contacts"] == ["back", "bias_ring"]

    beam_float = cnm.validate_outer_edge(
        _make_beam_definition(guard_ring_mode="floating")
    )
    assert beam_float["connected_contacts"] == ["back", "bias_ring", "guard_ring"]

    beam_gnd = cnm.validate_outer_edge(_make_beam_definition(guard_ring_mode="ground"))
    assert beam_gnd["connected_contacts"] == ["back", "bias_ring", "guard_ring"]


def test_validate_outer_edge_rejects_missing_or_contradictory_inputs() -> None:
    cnm = _load_cnm_module()

    # CV with floating guard ring violates Allaire Sec. 2.1.
    bad_cv = _fixture_dict()
    bad_cv["boundary_conditions"]["ports"]["guard_ring"]["dc"] = "floating"
    bad_cv["boundary_conditions"]["ports"]["guard_ring"]["signal"] = "floating"
    with pytest.raises(ValueError, match="CV mode requires a grounded guard_ring"):
        cnm.validate_outer_edge(bad_cv)

    # IV with unconnected guard ring violates Allaire Fig. 2 separate curves.
    bad_iv = _make_iv_definition()
    bad_iv["boundary_conditions"]["ports"]["guard_ring"]["dc"] = "unconnected"
    bad_iv["boundary_conditions"]["ports"]["guard_ring"]["signal"] = "unconnected"
    bad_iv["mesh"]["gmsh_mesh"]["contact"] = [
        c for c in bad_iv["mesh"]["gmsh_mesh"]["contact"] if c["name"] != "guard_ring"
    ]
    with pytest.raises(
        ValueError, match="IV mode requires an active DC channel on guard_ring"
    ):
        cnm.validate_outer_edge(bad_iv)

    # Unjustified Dirichlet potential on cut edge is refused.
    bad_cut = _fixture_dict()
    bad_cut["boundary_conditions"]["cut_edge"]["potential_bc"] = "dirichlet"
    with pytest.raises(ValueError, match="conductor_justification"):
        cnm.validate_outer_edge(bad_cut)

    # Missing caller-supplied outer geometry key is refused (no silent default).
    missing_jte = _fixture_dict()
    del missing_jte["outer_edge_section"]["jte_outer_um"]
    with pytest.raises(ValueError, match="jte_outer_um"):
        cnm.validate_outer_edge(missing_jte)

    # Overlapping JTE and p-stop is refused.
    overlap = _fixture_dict()
    overlap["outer_edge_section"]["jte_outer_um"] = 648.0
    with pytest.raises(ValueError, match="ordered radial zones"):
        cnm.validate_outer_edge(overlap)

    # Mismatched mesh contact list vs beam unconnected guard ring is refused.
    bad_beam = _make_beam_definition(guard_ring_mode="unconnected")
    bad_beam["mesh"]["gmsh_mesh"]["contact"].append(
        {
            "gmsh_name": "guard_ring",
            "name": "guard_ring",
            "region": DEVICE,
            "material": "metal",
        }
    )
    with pytest.raises(ValueError, match="do not match connected ports"):
        cnm.validate_outer_edge(bad_beam)


@pytest.mark.devsim
def test_cnm_outer_edge_mesh_physical_groups_and_zone_markers(tmp_path: Path) -> None:
    import devsim

    from raser.core.field.create_mesh import DevsimMesh

    cnm = _load_cnm_module()
    definition = _fixture_dict()
    device_path = tmp_path / "device.json"
    msh_path = tmp_path / f"{DEVICE}.msh"
    device_path.write_text(json.dumps(definition), encoding="utf-8")

    summary = cnm.generate(definition, msh_path, refinement=1.0)
    assert summary["total_area_um2"] == pytest.approx(45.0 * 1200.0, rel=1e-9)
    assert summary["total_perimeter_um"] == pytest.approx(
        2.0 * (45.0 + 1200.0), rel=1e-9
    )
    expected_groups = {
        "optical_window",
        "passivation_core",
        "passivation_edge",
        "bias_ring",
        "passivation_inner",
        "guard_ring",
        "passivation_outer",
        "channel_stop",
        "back",
        "symmetry_axis",
        "cut_edge",
    }
    assert expected_groups == set(summary["boundaries"])
    assert summary["boundaries"]["bias_ring"]["lateral_range_um"] == pytest.approx(
        [300.0, 500.0]
    )
    assert summary["boundaries"]["guard_ring"]["lateral_range_um"] == pytest.approx(
        [800.0, 900.0]
    )
    assert summary["boundaries"]["cut_edge"]["lateral_range_um"] == pytest.approx(
        [1200.0, 1200.0]
    )
    assert summary["boundaries"]["cut_edge"]["length_um"] == pytest.approx(45.0)

    detector = Detector(str(device_path))
    try:
        DevsimMesh(detector, {"weightfield": False}).mesh_define(write=False)
        assert sorted(devsim.get_contact_list(device=DEVICE)) == [
            "back",
            "bias_ring",
            "guard_ring",
        ]
        z_um = (
            np.asarray(
                devsim.get_node_model_values(device=DEVICE, region=DEVICE, name="x")
            )
            * 1e4
        )
        r_um = (
            np.asarray(
                devsim.get_node_model_values(device=DEVICE, region=DEVICE, name="y")
            )
            * 1e4
        )
        net = np.asarray(
            devsim.get_node_model_values(device=DEVICE, region=DEVICE, name="NetDoping")
        )

        # Check donor/acceptor polarity in each outer-edge physical zone.
        probes = [
            (7.5, 400.0, -1.0),  # multiplication layer under central pad (p-type)
            (7.5, 525.0, +1.0),  # deep n+ JTE outside 500 um gain layer (n-type)
            (2.5, 650.0, -1.0),  # p-type marker in this analytic mesh
            (7.5, 850.0, +1.0),  # guard ring n+ implant (n-type)
            (5.0, 1100.0, -1.0),  # channel stop p+ ring near cut edge (p-type)
        ]
        for z_t, r_t, expected_sign in probes:
            nearest = int(np.argmin((z_um - z_t) ** 2 + (r_um - r_t) ** 2))
            assert abs(z_um[nearest] - z_t) <= 0.6
            assert abs(r_um[nearest] - r_t) <= 25.0
            assert np.sign(net[nearest]) == expected_sign, (z_t, r_t, net[nearest])
    finally:
        _clear_devsim()


@pytest.mark.devsim
def test_cnm_two_ring_dc_currents_conservation_and_json_output(tmp_path: Path) -> None:
    from raser.core.field import solver_section

    cnm = _load_cnm_module()
    _clear_devsim()
    definition = _make_iv_definition()
    definition["bias"]["voltage"] = -5.0
    _intrinsic_slab(definition)
    definition["area_factor"] = 0.2

    device_path = tmp_path / "device.json"
    msh_path = tmp_path / f"{DEVICE}.msh"
    out_dir = tmp_path / "field_out"
    device_path.write_text(json.dumps(definition), encoding="utf-8")
    cnm.generate(definition, msh_path, refinement=0.5)

    try:
        solver_section.main(
            {
                "target": str(device_path),
                "solver": {
                    **solver_section.SOLVER,
                    "saved_voltage_interval": 5.0,
                    "curve_voltage_interval": 5.0,
                },
                "bias": -5.0,
                "cv": False,
                "wf": False,
                "irradiation_flux": None,
                "_field_directory": str(out_dir),
            }
        )
    finally:
        _clear_devsim()

    record_path = out_dir / "contact_currents.json"
    assert record_path.is_file()
    records = json.loads(record_path.read_text(encoding="utf-8"))
    assert [row["voltage_V"] for row in records] == pytest.approx([0.0, -5.0])

    row = records[-1]
    assert row["unit"] == "A/cm"
    assert row["balanced"] is True
    assert row["ratio"] <= 1.0
    assert set(row["contacts"]) == {"bias_ring", "guard_ring", "back"}
    # Under reverse bias (-5 V on back), both front contacts collect nonzero current
    # with opposite sign to back hole/electron return current, and sum to zero within limit.
    i_bias = row["contacts"]["bias_ring"]["total"]
    i_guard = row["contacts"]["guard_ring"]["total"]
    i_back = row["contacts"]["back"]["total"]
    for current in row["contacts"].values():
        assert current["total"] == pytest.approx(
            current["electron"] + current["hole"], abs=0
        )
        assert current["scaled_total_A"] == pytest.approx(0.2 * current["total"], abs=0)
    # A 200 um contact conducts more than the 100 um contact. Fringing
    # makes the ratio smaller than the width ratio.
    assert i_bias > i_guard > 0.0
    assert i_bias < 2 * i_guard
    assert abs(i_bias + i_guard + i_back) <= row["limit"]
    assert i_bias * i_back < 0.0
    assert i_guard * i_back < 0.0
    # Unit conversion only. The zero reference is the zero-current limit.
    parameters = {
        "bias_v": 5.0,
        "lengths_cm": {"bias_ring": 0.2, "guard_ring": 0.3},
        "observed_na": {"bias_ring": 0.0, "guard_ring": 0.0},
    }
    comparison = cnm.compare_ring_iv(row, **parameters)
    assert comparison["bias_ring"]["difference_na"] == pytest.approx(i_bias * 2e8)
    assert comparison["guard_ring"]["difference_na"] == pytest.approx(i_guard * 3e8)
    with pytest.raises(ValueError, match="matching bias"):
        cnm.compare_ring_iv(records[0], **parameters)
    for key in ("total", "electron", "hole"):
        row["contacts"]["back"][key] *= -1
    with pytest.raises(ValueError, match="conservation"):
        cnm.compare_ring_iv(row, **parameters)


@pytest.mark.devsim
def test_cnm_weighting_ports_reciprocity_and_grounded_vs_floating_guard_ring(
    tmp_path: Path,
) -> None:
    import devsim

    from raser.core.field import create_parameter, initial
    from raser.core.field.create_mesh import DevsimMesh
    from raser.core.field.physics_drift_diffusion import GetContactBiasName

    cnm = _load_cnm_module()
    definition = _fixture_dict()
    device_path = tmp_path / "device.json"
    msh_path = tmp_path / f"{DEVICE}.msh"
    device_path.write_text(json.dumps(definition), encoding="utf-8")
    cnm.generate(definition, msh_path, refinement=0.6)

    detector = Detector(str(device_path))
    ports = ("bias_ring", "guard_ring", "back")
    matrix = np.zeros((3, 3), dtype=np.float64)
    phi_by_port: dict[str, np.ndarray] = {}

    try:
        DevsimMesh(detector, {"weightfield": True}).mesh_define(write=False)
        create_parameter.create_parameter(detector, DEVICE, DEVICE)
        initial.PotentialOnlyInitialSolution(
            device=DEVICE,
            region=DEVICE,
            paras={"weightfield": True},
            circuit_contacts=None,
            set_contact_type=None,
        )
        create_parameter.delete_init(DEVICE, DEVICE)
        devsim.equation(
            device=DEVICE,
            region=DEVICE,
            name="PotentialEquation",
            variable_name="Potential",
            node_model="",
            edge_model="PotentialEdgeFlux",
            variable_update="default",
        )
        r_um = (
            np.asarray(
                devsim.get_node_model_values(device=DEVICE, region=DEVICE, name="y")
            )
            * 1e4
        )
        z_um = (
            np.asarray(
                devsim.get_node_model_values(device=DEVICE, region=DEVICE, name="x")
            )
            * 1e4
        )

        for col, excited in enumerate(ports):
            for port in ports:
                devsim.set_parameter(
                    device=DEVICE,
                    name=GetContactBiasName(port),
                    value=1.0 if port == excited else 0.0,
                )
            devsim.solve(
                type="dc",
                absolute_error=1e-12,
                relative_error=1e-12,
                maximum_iterations=30,
            )
            phi_by_port[excited] = np.asarray(
                devsim.get_node_model_values(
                    device=DEVICE, region=DEVICE, name="Potential"
                ),
                dtype=np.float64,
            )
            for row_idx, port in enumerate(ports):
                matrix[row_idx, col] = float(
                    devsim.get_contact_charge(
                        device=DEVICE, contact=port, equation="PotentialEquation"
                    )
                )

        # Maxwell matrix reciprocity and column charge conservation.
        max_entry = float(np.max(np.abs(matrix)))
        reciprocity_rel = float(np.max(np.abs(matrix - matrix.T))) / max_entry
        col_sum_rel = float(np.max(np.abs(matrix.sum(axis=0)))) / max_entry
        assert reciprocity_rel < 1e-12
        assert col_sum_rel < 1e-12
        # Off-diagonal mutual capacitances are negative; self-capacitances positive.
        assert matrix[0, 0] > 0.0 and matrix[1, 1] > 0.0
        assert matrix[0, 1] < 0.0 and matrix[0, 2] < 0.0

        # Single-factor comparison: floating guard ring (Delta Q_guard = 0).
        v_gr_float = -matrix[1, 0] / matrix[1, 1]
        assert 0.0 < v_gr_float < 1.0
        devsim.set_parameter(
            device=DEVICE, name=GetContactBiasName("bias_ring"), value=1.0
        )
        devsim.set_parameter(
            device=DEVICE, name=GetContactBiasName("guard_ring"), value=v_gr_float
        )
        devsim.set_parameter(device=DEVICE, name=GetContactBiasName("back"), value=0.0)
        devsim.solve(
            type="dc", absolute_error=1e-12, relative_error=1e-12, maximum_iterations=30
        )
        q_gr_float = float(
            devsim.get_contact_charge(
                device=DEVICE, contact="guard_ring", equation="PotentialEquation"
            )
        )
        c_eff_float = float(
            devsim.get_contact_charge(
                device=DEVICE, contact="bias_ring", equation="PotentialEquation"
            )
        )
        phi_float = np.asarray(
            devsim.get_node_model_values(
                device=DEVICE, region=DEVICE, name="Potential"
            ),
            dtype=np.float64,
        )

        # Floating guard ring has zero net charge residual, reduces effective bias_ring
        # capacitance strictly by C_bg^2 / C_gg, and raises weighting potential near guard ring.
        assert abs(q_gr_float) < 1e-12 * max_entry
        expected_c_float = matrix[0, 0] - (matrix[0, 1] ** 2) / matrix[1, 1]
        assert c_eff_float == pytest.approx(expected_c_float, rel=1e-12, abs=0)
        assert c_eff_float < matrix[0, 0]
        probe_gr = int(np.argmin((z_um - 5.0) ** 2 + (r_um - 850.0) ** 2))
        assert phi_float[probe_gr] > phi_by_port["bias_ring"][probe_gr]
    finally:
        _clear_devsim()


def test_outer_edge_requires_active_profiles_and_supported_boundaries() -> None:
    cnm = _load_cnm_module()
    definition = _fixture_dict()
    for name in definition["doping"]["profiles_cm3"]:
        missing = _fixture_dict()
        del missing["doping"]["profiles_cm3"][name]
        with pytest.raises(ValueError, match=name):
            cnm.validate_outer_edge(missing)
    definition["bias"]["voltage"] = 220
    with pytest.raises(ValueError, match="nonpositive"):
        cnm.validate_outer_edge(definition)
    definition = _fixture_dict()
    boundary = definition["boundary_conditions"]
    boundary["front_passivation"]["fixed_interface_charge_cm2"] = 1
    with pytest.raises(ValueError, match="fixed_interface_charge"):
        cnm.validate_outer_edge(definition)
    boundary["front_passivation"]["fixed_interface_charge_cm2"] = 0
    boundary["cut_edge"]["carrier_flux_bc"] = "surface_recombination"
    with pytest.raises(ValueError, match="insulating"):
        cnm.validate_outer_edge(definition)


@pytest.mark.parametrize("half_width", [1200, 1700])
def test_active_half_width_must_be_inside_cut(half_width: int) -> None:
    data = _fixture_dict()
    section = data["outer_edge_section"]
    assert section["cut_edge_um"] == 1200
    section["active_half_width_um"] = half_width
    with pytest.raises(ValueError, match="active_half_width_um.*cut_edge_um"):
        outer_edge.validate_outer_edge(data)


@pytest.mark.parametrize("center", [600, 700])
def test_active_half_width_and_p_stop_are_independent(center: int) -> None:
    cnm = _load_cnm_module()
    data = _fixture_dict()
    data["outer_edge_section"]["p_stop_center_um"] = center
    spec = cnm.validate_outer_edge(data)
    assert spec["p_stop_interval_um"] == (center - 25, center + 25)
    marks = cnm.outer_edge.lateral_marks(spec)
    assert {center - 25, center, center + 25, 650} <= set(marks)


@pytest.mark.devsim
def test_outer_edge_checks_mesh_divisions_and_individual_profiles(
    tmp_path: Path,
) -> None:
    from raser.core.field.create_mesh import DevsimMesh

    cnm = _load_cnm_module()
    data = _fixture_dict()
    data["mesh"]["plugin"] = True
    with pytest.raises(ValueError, match="axes"):
        cnm.validate_outer_edge(data)
    data = _fixture_dict()
    mesh = tmp_path / f"{DEVICE}.msh"
    cnm.generate(data, mesh)
    data["outer_edge_section"]["jte_outer_um"] += 0.25
    with pytest.raises(ValueError, match="missing front mesh division"):
        cnm.audit_msh(mesh, data)

    data = _fixture_dict()
    data["doping"]["profiles_cm3"].update(front="-1", jte="1")
    path = tmp_path / "device.json"
    path.write_text(json.dumps(data))
    try:
        _clear_devsim()
        with pytest.raises(ValueError, match="profiles_cm3.front"):
            DevsimMesh(Detector(str(path)), {"weightfield": False}).mesh_define(
                write=False
            )
    finally:
        _clear_devsim()


@pytest.mark.devsim
def test_swapped_rings_rejected_before_mesh_import(tmp_path: Path) -> None:
    from raser.core.field.create_mesh import DevsimMesh

    cnm = _load_cnm_module()
    data = _fixture_dict()
    mesh = tmp_path / data["mesh"]["gmsh_mesh"]["file"]
    device = tmp_path / "device.json"
    device.write_text(json.dumps(data))
    cnm.generate(data, mesh)
    swapped = (
        mesh.read_text()
        .replace('"bias_ring"', '"swap"')
        .replace('"guard_ring"', '"bias_ring"')
        .replace('"swap"', '"guard_ring"')
    )
    mesh.write_text(swapped)
    with pytest.raises(ValueError, match="misplaced"):
        cnm.audit_msh(mesh, data)
    with pytest.raises(ValueError, match="misplaced"):
        DevsimMesh(Detector(str(device)), {"weightfield": False}).mesh_define(
            write=False
        )


@pytest.mark.devsim
def test_actual_beam_ports_solve_zero_current_and_zero_charge(tmp_path: Path) -> None:
    from raser.core.field import saved_point, solver_section
    from raser.core.field.loop_section import Unbalanced, check_balance

    cnm = _load_cnm_module()
    capacitances = {}
    for state in ("ground", "floating"):
        folder = tmp_path / state
        folder.mkdir()
        data = _make_beam_definition(guard_ring_mode=state)
        _intrinsic_slab(data)
        device = folder / "device.json"
        device.write_text(json.dumps(data))
        cnm.generate(data, folder / f"{DEVICE}.msh", refinement=0.6)
        field = folder / "field"
        settings = {
            "target": str(device),
            "bias": -5.0,
            "cv": False,
            "irradiation_flux": None,
            "_field_directory": str(field),
        }
        try:
            _clear_devsim()
            solver_section.main({**settings, "wf": False})
            result = json.loads((field / "contact_currents.json").read_text())[-1]
            guard = result["contacts"]["guard_ring"]
            assert result["balanced"] and abs(result["sum"]) <= result["limit"]
            if state == "ground":
                assert guard["total"] > 0
                # The whole device balances, yet the grounded ring draws DC.
                with pytest.raises(Unbalanced, match="floating terminal guard_ring"):
                    check_balance(DEVICE, -5.0, ["guard_ring"])
            else:
                assert abs(guard["total"]) <= 1e-18 + 1e-4 * (
                    abs(guard["electron"]) + abs(guard["hole"])
                )
                assert -5 < guard["floating_voltage_V"] < 0
            _clear_devsim()
            solver_section.main({**settings, "wf": True})
            capacitances[state] = json.loads(
                next(field.rglob("Capacitance_*.json")).read_text()
            )
            _clear_devsim()
            cap, frequency = saved_point.capacitance(
                Detector(str(device)), field, -5.0, solver_section.SOLVER
            )
            assert frequency == 1000
            capacitances[state]["ac"] = cap
        finally:
            _clear_devsim()
    grounded, isolated = capacitances["ground"], capacitances["floating"]
    report = isolated["floating"]["guard_ring"]
    assert 0 < report["potential"] < 1
    assert abs(report["net_charge"]) < 1e-12 * isolated["total"]
    assert set(isolated["to"]) == {"back"}
    assert 0 < isolated["ac"] < grounded["ac"]
    assert isolated["total"] < grounded["total"]
    assert isolated["total"] == pytest.approx(
        grounded["total"]
        - grounded["to"]["guard_ring"] ** 2 / report["self_capacitance"],
        rel=1e-12,
        abs=0,
    )


def test_beam_profile_uses_reconstructed_y_and_strict_threshold() -> None:
    cnm = _load_cnm_module()
    # A triangular three-bin profile, intentionally unrelated to the sample width.
    args = dict(
        y_um=[-10, -10, 0, 0, 10, 10],
        peak_mv=[0, 40, 41, 90, 40, 0],
        bin_edges_um=[-15, -5, 5, 15],
        plateau_window_um=(-1, 1),
    )
    result = cnm.beam_profile(bias_v=220, **args)
    np.testing.assert_array_equal(result["profile"]["total_tracks"], [2, 2, 2])
    np.testing.assert_array_equal(result["profile"]["passed_tracks"], [0, 2, 0])
    assert result["half_plateau"]["left_um"] == -5
    assert result["half_plateau"]["right_um"] == 5
    assert result["difference_um"] == 10 - 958
    assert result["difference_percentage_points"] == pytest.approx(1.4)
    with pytest.raises(ValueError, match="220 V"):
        cnm.beam_profile(bias_v=200, **args)


def test_current_to_beam_profile_keeps_zero_signal_rows() -> None:
    cnm = _load_cnm_module()
    # A rectangular current pulse between two empty tracks.
    currents = np.zeros((3, 100))
    currents[1, 20:40] = -40e-6
    peaks = []
    for scope in (2e9, 3e9):
        result = cnm.beam_from_currents(
            [-10, 0, 10],
            np.arange(100) * 1e-11,
            currents,
            bias_v=220,
            bin_edges_um=[-15, -5, 5, 15],
            plateau_window_um=(-1, 1),
            scope_bandwidth_hz=scope,
            rng=np.random.default_rng(17),
        )
        peaks.append(result["peak_mv"][1])
        np.testing.assert_array_equal(result["profile"]["total_tracks"], [1, 1, 1])
        np.testing.assert_array_equal(result["profile"]["passed_tracks"], [0, 1, 0])
        assert result["half_plateau"]["width_um"] == 10
    assert 40 < peaks[0] < peaks[1] < 188


@pytest.mark.devsim
def test_sheet_and_cut_terms_integrate_over_actual_exposed_segments(
    tmp_path: Path,
) -> None:
    import devsim

    from raser.core.field import initial, solver_section

    data = _make_iv_definition()
    _intrinsic_slab(data)
    boundary = data["boundary_conditions"]
    # Unit coefficients isolate the geometric factors of the two operators.
    boundary["front_passivation"].update(
        model="fixed_charge", fixed_interface_charge_cm2=1
    )
    boundary["cut_edge"].update(
        carrier_flux_bc="surface_recombination",
        model="symmetric_midgap_srh",
        surface_recombination_velocity_cm_s=1,
    )
    path = tmp_path / "device.json"
    path.write_text(json.dumps(data))
    _load_cnm_module().generate(data, tmp_path / f"{DEVICE}.msh")
    region = dict(device=DEVICE, region=DEVICE)

    def values(name: str) -> np.ndarray:
        return np.array(devsim.get_node_model_values(**region, name=name))

    def parameter(name: str) -> float:
        return float(devsim.get_parameter(**region, name=name))

    _clear_devsim()
    try:
        built = solver_section.build(
            dict(target=str(path), bias=0, wf=False, cv=False, irradiation_flux=None),
            write=False,
        )
        volume = values("NodeVolume")
        sheet = values("FrontSheetDensity")
        rate = values("CutSurfaceRate")
        assert np.sum(volume * sheet) == pytest.approx((1200 - 200 - 100) * 1e-4)
        assert np.sum(volume * rate) == pytest.approx(45e-4)
        assert np.all(values("x")[sheet > 0] == 0)
        np.testing.assert_allclose(values("y")[rate > 0], 0.12)
        initial.PotentialOnlyInitialSolution(
            **region, paras=built.paras, circuit_contacts="back"
        )
        charge = parameter("ElectronCharge")
        np.testing.assert_allclose(
            values("PotentialIntrinsicCharge"), -charge * sheet, atol=1e-23
        )
        initial.DriftDiffusionInitialSolution(
            **region, paras=built.paras, circuit_contacts="back"
        )
        ni = parameter("n_i")
        # Equal injected populations give a surface recombination flux S*ni/2.
        for name in ("Electrons", "Holes"):
            devsim.set_node_values(**region, name=name, values=[2 * ni] * len(volume))
        np.testing.assert_allclose(
            values("PotentialNodeCharge"), -charge * sheet, atol=1e-23
        )
        recombination = values("USRH")
        bulk = recombination[rate == 0][0]
        np.testing.assert_allclose(recombination - bulk, rate * ni / 2, rtol=1e-9)
        np.testing.assert_allclose(
            values("ElectronGeneration"), -values("HoleGeneration")
        )
    finally:
        _clear_devsim()


def test_beam_hdf5_joins_sparse_quiet_tracks_by_event_id(tmp_path: Path) -> None:
    cnm = _load_cnm_module()
    path = tmp_path / "current.h5"
    dt = 1e-11
    with CurrentsWriter(path, ["bias_ring"], dt) as writer:
        for event in (4, 9, 2):
            values = np.zeros((1, 1 if event == 9 else 100 + event))
            if event == 4:
                # The cascade peaks after the last drift bin.
                values[0, -1] = -400e-6
            pairs = abs(float(values.sum()) * dt) / ELEMENTARY_CHARGE_C
            writer.append(
                EventCurrents(
                    event=event,
                    t0=-1e-10,
                    current=values,
                    charge=values.sum(axis=1) * dt,
                    pairs=pairs,
                    sensitive_pairs=pairs,
                    carriers_without_field=0,
                )
            )
    settings = dict(
        bias_v=220,
        bin_edges_um=[-15, -5, 5, 15],
        plateau_window_um=(-1, 1),
        scope_bandwidth_hz=2e9,
        rng=np.random.default_rng(17),
    )
    result = cnm.beam_from_current_file(
        path, [9, 4, 2], [-10, 0, 10], window_bins=200, **settings
    )
    np.testing.assert_array_equal(result["profile"]["total_tracks"], [1, 1, 1])
    np.testing.assert_array_equal(result["profile"]["passed_tracks"], [0, 1, 0])
    for ids in ([9, 4], [9, 4, 9]):
        with pytest.raises(ValueError, match="one-to-one"):
            cnm.beam_from_current_file(
                path, ids, [-10, 0, 10][: len(ids)], window_bins=200, **settings
            )
    with pytest.raises(ValueError, match="truncate"):
        cnm.beam_from_current_file(
            path, [9, 4, 2], [-10, 0, 10], window_bins=103, **settings
        )


@pytest.mark.root
@pytest.mark.devsim
def test_intrinsic_slab_drift_to_threshold_at_two_real_ports(tmp_path: Path) -> None:
    """A normalized impulse under each electrode, independent of any sample gain."""
    from raser.core.current.cal_current import CalCurrent, sparse_event
    from raser.core.device.build_device import SOLVER
    from raser.core.field import solver_section
    from raser.core.field.devsim_field import DevsimField

    cnm = _load_cnm_module()
    data = _make_beam_definition(guard_ring_mode="ground")
    _intrinsic_slab(data)
    data["bias"]["voltage"] = -220
    device = tmp_path / "device.json"
    device.write_text(json.dumps(data))
    cnm.generate(data, tmp_path / f"{DEVICE}.msh")
    output = tmp_path / "field"
    try:
        for weighting in (False, True):
            _clear_devsim()
            solver_section.main(
                dict(
                    target=str(device),
                    bias=-220.0,
                    solver={**SOLVER, "current_limit": None},  # the slab conducts 0.16 mA at -7 V
                    cv=False,
                    wf=weighting,
                    irradiation_flux=None,
                    _field_directory=str(output),
                )
            )
    finally:
        _clear_devsim()
    detector = Detector(str(device))
    field = DevsimField(DEVICE, -220, detector.read_out_contact, field_directory=output)
    # One threshold current times 1 ns defines the charge unit in this test.
    unit = 0.040 / 4700 * 1e-9
    positions = [-850, -400, 400, 850]
    samples = []
    for event, y in enumerate(positions):
        current = CalCurrent(
            detector,
            field,
            [unit / ELEMENTARY_CHARGE_C],
            [[abs(y), detector.l_y / 2, detector.l_z / 2, 0.0]],
            diffusion=False,
        )
        assert current.carriers_without_field == 0
        # Either both ends of the drift have zero weighting potential or
        # the electron ends on the unit-potential readout.
        expected = -1 if abs(y) == 400 else 0
        assert current.sparse_charge.sum() / unit == pytest.approx(expected, abs=1e-6)
        samples.append(sparse_event(event, current))
    path = tmp_path / "current.h5"
    with CurrentsWriter(path, current.electrodes, current.t_bin) as writer:
        for event_record in samples:
            writer.append_sparse(event_record)
    for bandwidth in (2e9, 3e9):
        response = cnm.beam_from_current_file(
            path,
            np.arange(4),
            positions,
            bias_v=220,
            bin_edges_um=[-1000, -625, 0, 625, 1000],
            plateau_window_um=(-400, 400),
            window_bins=max(item.count for item in samples) + int(2e-9 / current.t_bin),
            scope_bandwidth_hz=bandwidth,
            rng=np.random.default_rng(17),
        )
        np.testing.assert_array_equal(response["profile"]["total_tracks"], [1] * 4)
        np.testing.assert_array_equal(
            response["profile"]["passed_tracks"], [0, 1, 1, 0]
        )
