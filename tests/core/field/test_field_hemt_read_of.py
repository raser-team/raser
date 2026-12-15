from __future__ import annotations

import copy
import csv
import json
import math
from typing import cast

import pytest

from raser.core.device import build_device
from raser.core.device.build_device import Detector, device_json
from raser.core.field.create_mesh import DevsimMesh
from raser.core.field import solver_section
from raser.core.field import hemt_solver_2d_transport_v1
from raser.core.field.reading import Reading, changed
from raser.core.field.hemt_plots import interface_sheet_density
from raser.core.model.constants import ELEMENTARY_CHARGE_C
from raser.lifecycle.nodes import node_of

pytestmark = pytest.mark.devsim

DEVICE = "AlGaN_GaN_HEMT_TRANSPORT_V1"
SETTINGS = {"voltage": 0.0, "irradiation_flux": 0.0, "mode": "full"}
# The transfer sweep `raser hemt` gives the field, in V.
SWEEP = {"drain_bias": 0.05, "gate_start": -3.0, "gate_stop": 1.0, "gate_step": 0.25}


def _kwargs(device: str, **more) -> dict:
    return {
        "target": device,
        "cv": None,
        "wf": False,
        "irradiation_flux": None,
        "bias": None,
        "own": SWEEP,
        **more,
    }


def _node_number(device_dict: dict) -> str:
    kwargs = _kwargs(DEVICE, _files={"device": device_dict})
    return node_of(
        {"settings": SETTINGS, "read": solver_section.read_of(kwargs)["read"]}
    )


def test_only_the_changed_generation_rate_invalidates_the_hemt_field() -> None:
    device = device_json(DEVICE)
    zero = {**device, "G_const": 0}
    rates = {**device, "G_const": {"GaN": 1e12}}
    read = solver_section.read_of(_kwargs(DEVICE, _files={"device": device}))["read"]
    assert read["keys"]["G_const"] == {"AlGaN": 0, "GaN": 0}
    assert changed(read, Detector(DEVICE, zero)) == []
    assert changed(read, Detector(DEVICE, rates)) == ["G_const.GaN"]
    assert _node_number(device) == _node_number(zero) != _node_number(rates)


def test_a_different_al_mole_fraction_gives_a_different_node(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.chdir(tmp_path)
    before = copy.deepcopy(device_json(DEVICE))
    after = copy.deepcopy(device_json(DEVICE))

    # al_mole_fraction sets the polarization charge and the band offsets, hence the field.
    after["hemt_physics"]["al_mole_fraction"] = 0.30

    assert _node_number(after) != _node_number(before)


def test_a_key_the_solve_does_not_read_leaves_the_node(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    before = copy.deepcopy(device_json(DEVICE))
    after = copy.deepcopy(device_json(DEVICE))

    # comment is a note on the device; adding it in any allowed section leaves the field node unchanged.
    after["hemt_physics"]["comment"] = "another note"
    after["hemt_physics"]["transport_v1"]["comment"] = "transport note"
    after["doping"]["comment"] = "doping note"
    after["doping"]["by_region"]["comment"] = "region map note"
    after["doping"]["by_region"]["GaN_buffer"]["comment"] = "buffer note"
    after["mesh"]["2D_mesh"]["comment"] = "mesh note"

    before_read = solver_section.read_of(_kwargs(DEVICE, _files={"device": before}))["read"]
    assert _node_number(after) == _node_number(before)
    assert changed(before_read, Detector(DEVICE, after)) == []

    # Changing a real doping value inside by_region still invalidates the node.
    changed_doping = copy.deepcopy(after)
    changed_doping["doping"]["by_region"]["GaN_buffer"]["Donors"] = "2.0e15"
    assert _node_number(changed_doping) != _node_number(before)


def test_hemt_mesh_line_comment_preserves_node_and_devsim_arguments(
    tmp_path, monkeypatch
):
    import devsim
    from raser.core.field.create_mesh import DevsimMesh

    monkeypatch.chdir(tmp_path)
    device = device_json(DEVICE)
    node = _node_number(device)
    line = device["mesh"]["2D_mesh"]["mesh_line"][0]
    expected = {"mesh": DEVICE, **line}
    line["comment"] = "mesh line note"
    assert _node_number(device) == node

    calls = []
    add_line = devsim.add_2d_mesh_line

    def record(**kwargs):
        calls.append(kwargs)
        return add_line(**kwargs)

    monkeypatch.setattr(devsim, "add_2d_mesh_line", record)
    try:
        DevsimMesh(Detector(DEVICE, device), {"weightfield": False}).create2DMesh()
        assert calls[0] == expected
    finally:
        solver_section._empty_devsim()


def test_a_frequency_the_hemt_does_not_read_leaves_the_node(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.chdir(tmp_path)
    before = copy.deepcopy(device_json(DEVICE))
    after = copy.deepcopy(device_json(DEVICE))

    # The HEMT branch is a DC transfer sweep and never reads the small-signal frequency.
    after["frequency"] = 2000.0

    assert _node_number(after) == _node_number(before)


def test_material_values_the_model_gives_otherwise_put_the_field_out_of_date(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.chdir(tmp_path)
    kwargs = _kwargs(DEVICE, _files={"device": device_json(DEVICE)})
    read = solver_section.read_of(kwargs)["read"]
    assert changed(read, Detector(DEVICE, device_json(DEVICE))) == []

    # The same device file, with core/model giving GaN another permittivity.
    model = build_device.resolve_hemt_material_values

    def other_model(device_dict):
        temperature, values = model(device_dict)
        return temperature, {**values, "eps_GaN": values["eps_GaN"] + 0.1}

    monkeypatch.setattr(build_device, "resolve_hemt_material_values", other_model)

    assert changed(read, Detector(DEVICE, device_json(DEVICE))) == ["material_values"]


def test_a_region_value_the_model_gives_otherwise_puts_the_field_out_of_date(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.chdir(tmp_path)
    kwargs = _kwargs(DEVICE, _files={"device": device_json(DEVICE)})
    read = solver_section.read_of(kwargs)["read"]

    # The same material values, with core/model deriving another GaN N_c from them.
    region = build_device.hemt_region_parameters

    def other_region(temperature, material, values):
        result = region(temperature, material, values)
        return {**result, "N_c": result["N_c"] * 1.01} if material == "GaN" else result

    monkeypatch.setattr(build_device, "hemt_region_parameters", other_region)

    assert changed(read, Detector(DEVICE, device_json(DEVICE))) == ["material_values"]


def test_a_hemt_solve_that_reads_more_than_its_build_is_an_error(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.chdir(tmp_path)

    def stub(detector, kwargs, paras):
        # a key the build did not read, read by the solve
        detector.device_dict["det_model"]
        return None

    monkeypatch.setattr(hemt_solver_2d_transport_v1, "run_hemt_transport", stub)

    with pytest.raises(RuntimeError, match="the solve read"):
        solver_section.main(
            _kwargs(
                DEVICE,
                _files={"device": device_json(DEVICE)},
                _field_directory=str(tmp_path),
            )
        )


@pytest.mark.slow
def test_bulk_generation_in_both_regions_gives_a_rising_transfer_curve(tmp_path):
    import devsim

    solver_section._empty_devsim()
    device = {**device_json(DEVICE), "G_const": 1e12}
    kwargs = _kwargs(
        DEVICE,
        bias=0.0,
        own={**SWEEP, "gate_start": -0.5, "gate_stop": 0.5},
        _files={"device": device},
        _field_directory=str(tmp_path),
    )
    try:
        summary = solver_section.main(kwargs)
        assert summary["status"] == "COMPLETED_EXPLORATORY_TRANSPORT_SWEEP"
        for region in ("AlGaN_barrier", "GaN_buffer"):
            source = devsim.get_node_model_values(
                device=DEVICE, region=region, name="ElectronGeneration"
            )
            assert set(source) == {ELEMENTARY_CHARGE_C * 1e12}
    finally:
        solver_section._forget_devices()

    with (tmp_path / "HEMT_TRANSPORT_IdVg.csv").open(encoding="utf-8") as table:
        rows = list(csv.DictReader(table))
    assert [float(row["Vg_V"]) for row in rows] == [-0.5, -0.25, 0, 0.25, 0.5]
    currents = [float(row["Id_mA_per_mm"]) for row in rows]
    assert all(math.isfinite(i) and i > 0 for i in currents)
    assert all(a < b for a, b in zip(currents, currents[1:]))


@pytest.mark.slow
def test_unconverged_hemt_stops_without_publishing_a_sweep(tmp_path):
    solver_section._empty_devsim()
    device = {**device_json(DEVICE), "G_const": 1e12}
    device["hemt_physics"]["transport_v1"]["maximum_iterations"] = 1
    kwargs = _kwargs(
        DEVICE, bias=0.0, _files={"device": device}, _field_directory=str(tmp_path)
    )
    try:
        with pytest.raises(
            RuntimeError, match="solve failed during initial equilibrium"
        ):
            solver_section.main(kwargs)
    finally:
        solver_section._forget_devices()
    assert not (tmp_path / "HEMT_TRANSPORT_IdVg.csv").exists()
    assert not (tmp_path / "node.json").exists()


@pytest.mark.parametrize(("contact", "wall_cm"), [("source", 0.0), ("drain", 5e-4)])
def test_ohmic_contact_covers_the_entire_gan_sidewall(
    contact: str, wall_cm: float, tmp_path, monkeypatch
) -> None:
    import devsim

    monkeypatch.chdir(tmp_path)
    region = "GaN_buffer"
    try:
        DevsimMesh(Detector(DEVICE), {"weightfield": False}).mesh_define(write=False)
        x = devsim.get_node_model_values(device=DEVICE, region=region, name="x")
        wall = {i for i, position in enumerate(x) if position == wall_cm}
        edges = devsim.get_element_node_list(
            device=DEVICE, region=region, contact=contact
        )
        nodes = {node for edge in edges for node in edge}
        assert len(nodes) > 1
        assert nodes == wall
    finally:
        if DEVICE in devsim.get_device_list():
            devsim.delete_device(device=DEVICE)
        if DEVICE in devsim.get_mesh_list():
            devsim.delete_mesh(mesh=DEVICE)


def test_the_hemt_solve_turns_its_contact_currents_into_the_transfer_curve(
    tmp_path, monkeypatch
) -> None:
    import devsim

    monkeypatch.chdir(tmp_path)
    device = copy.deepcopy(device_json(DEVICE))
    device["G_const"] = {"GaN": 1e12}
    transport = device["hemt_physics"]["transport_v1"]
    # A short sweep: the solves themselves are stubbed out, the mesh, the material
    # parameters, the region models and the CSV/summary writers are real.
    transport.update(
        {
            "drain_ramp_steps": 1,
            "gate_ramp_steps": 1,
            "polarization_ramp_steps": 1,
        }
    )
    monkeypatch.setattr(
        hemt_solver_2d_transport_v1, "_solve", lambda *args, **kwargs: None
    )
    # The drain current at Vg = -0.5, 0, 0.5 V in A/cm, the source current
    # opposite: 0.25, 0.75 and 1.25 mA/mm, crossing 1 mA/mm at Vg = 0.25 V
    # with a slope of 1 mA/mm per V.
    currents = {
        "drain": iter([2.5e-3, 7.5e-3, 12.5e-3]),
        "source": iter([-2.5e-3, -7.5e-3, -12.5e-3]),
    }
    monkeypatch.setattr(
        hemt_solver_2d_transport_v1,
        "_contact_current",
        lambda device, contact: next(currents[contact]),
    )

    sweep = {"drain_bias": 0.05, "gate_start": -0.5, "gate_stop": 0.5, "gate_step": 0.5}
    kwargs = _kwargs(
        DEVICE,
        bias=0.0,
        own=sweep,
        _files={"device": device},
        _field_directory=str(tmp_path),
    )
    try:
        summary = solver_section.main(kwargs)
        for region, rate in (("GaN_buffer", 1e12), ("AlGaN_barrier", 0)):
            source = devsim.get_node_model_values(
                device=DEVICE, region=region, name="ElectronGeneration"
            )
            assert set(source) == {1.602176634e-19 * rate}
        for region in ("AlGaN_barrier", "GaN_buffer"):
            equation = devsim.get_equation_command(
                device=DEVICE, region=region, name="ElectronContinuityEquation"
            )
            assert equation["variable_update"] == "log_damp"
    finally:
        if DEVICE in devsim.get_device_list():
            devsim.delete_device(device=DEVICE)
        if DEVICE in devsim.get_mesh_list():
            devsim.delete_mesh(mesh=DEVICE)

    assert summary["status"] == "COMPLETED_EXPLORATORY_TRANSPORT_SWEEP"
    with (tmp_path / "HEMT_TRANSPORT_IdVg.csv").open(encoding="utf-8") as table:
        rows = list(csv.DictReader(table))
    assert [float(row["Vg_V"]) for row in rows] == [-0.5, 0.0, 0.5]
    assert [float(row["Id_mA_per_mm"]) for row in rows] == pytest.approx(
        [0.25, 0.75, 1.25], rel=1e-12, abs=0
    )
    assert [float(row["source_drain_current_mismatch_relative"]) for row in rows] == [
        0.0,
        0.0,
        0.0,
    ]
    assert summary["threshold_constant_current_1mA_per_mm_V"] == pytest.approx(
        0.25, rel=1e-12, abs=0
    )
    assert summary["peak_gm_mS_per_mm"] == pytest.approx(1.0, rel=1e-12, abs=0)
    assert summary["number_of_gate_points"] == 3
    record = json.loads((tmp_path / "node.json").read_text(encoding="utf-8"))
    assert list(record["axes"]) == ["z", "x"]
    assert record["solved"] == {"potential": [0.0]}
    assert "frequency" not in record["read"]["keys"]
    assert "outer_edge_section" not in record["read"]["keys"]
    assert record["read"]["keys"]["parameter"] == ["absent"]

    assert (tmp_path / "HEMT_TRANSPORT_2DEG_sheet_density.csv").is_file()
    for stem in (
        "IdVg",
        "electron_density_2D",
        "2DEG_profile",
        "2DEG_interface_zoom",
        "2DEG_sheet_density",
    ):
        for extension in ("png", "pdf"):
            plot = tmp_path / f"HEMT_TRANSPORT_{stem}.{extension}"
            assert plot.stat().st_size > 0


def test_sheet_density_groups_nearby_mesh_coordinates_and_omits_shallow_columns():
    def sample(x, y, n):
        return {"region": "GaN_buffer", "x_um": x, "y_nm": y, "electrons_cm3": n}

    shallow = [sample(2.5, 20, 3e18), sample(2.5 + 5e-9, 80, 1e18)]
    profile = [*shallow, sample(2.5 + 8e-9, 500, 1e18)]
    result = interface_sheet_density(profile, interface_nm=20)
    assert result == [
        {"x_um": 2.5, "background_cm3": 1e18, "sheet_density_cm-2": pytest.approx(6e12)}
    ]

    assert interface_sheet_density(shallow, interface_nm=20) == []


@pytest.mark.parametrize("use_by_region", [True, False])
def test_hemt_mesh_define_does_not_read_outer_edge_section(
    use_by_region: bool, tmp_path, monkeypatch
) -> None:
    monkeypatch.chdir(tmp_path)
    device = copy.deepcopy(device_json(DEVICE))
    if not use_by_region:
        device["doping"] = {"Donors": "1e15", "Acceptors": "1e14"}
    tracked = Reading(Detector(DEVICE, device))
    solver_section._empty_devsim()
    try:
        DevsimMesh(cast(Detector, tracked), {"weightfield": False}).mesh_define(
            write=False
        )
    finally:
        solver_section._forget_devices()
    assert "outer_edge_section" not in tracked.read["keys"]
