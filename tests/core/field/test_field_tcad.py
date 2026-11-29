from __future__ import annotations

from pathlib import Path

import h5py
import numpy as np
import pytest

from raser.core.field.tcad import bias_of


def _tdr(path: Path, voltages: dict[str, float]) -> Path:
    """A TDR file that holds only its electrodes and the voltage on each."""
    with h5py.File(path, "w") as target:
        geometry = target.create_group("collection").create_group("geometry_0")
        state = geometry.create_group("state_0")
        bulk = state.create_group("dataset_0")  # a node quantity, among the voltages
        bulk.attrs["name"] = np.bytes_("ElectrostaticPotential")
        bulk.attrs["region"] = 0
        for index, (name, voltage) in enumerate(voltages.items(), start=1):
            geometry.create_group(f"region_{index}").attrs["name"] = np.bytes_(name)
            dataset = state.create_group(f"dataset_{index}")
            dataset.attrs["name"] = np.bytes_("ContactExternalVoltage")
            dataset.attrs["region"] = index
            dataset.create_dataset("values", data=np.array([voltage]))
    return path


def test_the_bias_of_a_tcad_file_is_the_voltage_on_the_biased_electrode(
    tmp_path: Path,
) -> None:
    tdr = _tdr(tmp_path / "solved.tdr", {"anode": 0.0, "cathode": -200.0, "guard": -50.0})

    assert bias_of(tdr, "cathode") == -200.0
    assert bias_of(tdr, "cathode", asked=-200) == -200.0


def test_a_tcad_file_is_refused_at_another_bias_or_without_the_biased_electrode(
    tmp_path: Path,
) -> None:
    tdr = _tdr(tmp_path / "solved.tdr", {"anode": 0.0, "cathode": -200.0})

    with pytest.raises(ValueError, match=r"-200\.0 V on cathode, not at -500"):
        bias_of(tdr, "cathode", asked=-500)
    with pytest.raises(ValueError, match=r"no electrode center.*anode.*cathode"):
        bias_of(tdr, "center")


def test_a_tcad_file_without_electrode_voltages_takes_the_bias_of_the_command(
    tmp_path: Path,
) -> None:
    tdr = _tdr(tmp_path / "solved.tdr", {})

    assert bias_of(tdr, "cathode", asked=-500) == -500.0
    with pytest.raises(ValueError, match="give its bias with -bias"):
        bias_of(tdr, "cathode")


@pytest.mark.devsim
def test_the_weighting_potential_falls_across_the_dielectric_and_is_flat_in_a_conductor() -> (
    None
):
    """A bar 10 long between two electrodes whose last 4 conduct: the weighting
    potential of the first electrode falls from 1 to 0 over the first 6."""
    import devsim

    from raser.core.field.tcad import set_up_weighting
    from raser.core.field.tcad import solve_weighting

    devsim.create_1d_mesh(mesh="bar")
    devsim.add_1d_mesh_line(mesh="bar", pos=0.0, ps=1.0, tag="top")
    devsim.add_1d_mesh_line(mesh="bar", pos=10.0, ps=1.0, tag="bottom")
    devsim.add_1d_contact(mesh="bar", name="top", tag="top", material="metal")
    devsim.add_1d_contact(mesh="bar", name="bottom", tag="bottom", material="metal")
    devsim.add_1d_region(mesh="bar", material="Silicon", region="bulk", tag1="top", tag2="bottom")
    devsim.finalize_mesh(mesh="bar")
    devsim.create_device(mesh="bar", device="bar")
    try:
        x = np.array(devsim.get_node_model_values(device="bar", region="bulk", name="x"))
        held_by = set_up_weighting("bar", 1, {"bulk": (x >= 6.0).astype(float)})

        solve_weighting("bar", held_by, "top")
        of_top = np.array(devsim.get_node_model_values(device="bar", region="bulk", name="Potential"))
        solve_weighting("bar", held_by, "bottom")
        of_bottom = np.array(
            devsim.get_node_model_values(device="bar", region="bulk", name="Potential")
        )
    finally:
        devsim.reset_devsim()

    assert of_top == pytest.approx(np.clip(1 - x / 6.0, 0, 1), abs=1e-6)
    assert of_bottom == pytest.approx(np.clip(x / 6.0, 0, 1), abs=1e-6)


def _import_kwargs(tdr: Path) -> dict:
    return {
        "target": "CMOS_strip_tcad",
        "cv": None,
        "wf": False,
        "noise": False,
        "irradiation_flux": None,
        "bias": None,
        "input": str(tdr),
    }


def test_what_an_import_reads_is_found_without_a_mesh_of_the_device(tmp_path: Path, monkeypatch) -> None:
    from raser.core.field import solver_section

    monkeypatch.chdir(tmp_path)
    # CMOS_strip_tcad has only a TCAD mesh: building it as a mesh of its own fails
    found = solver_section.read_of(_import_kwargs(tmp_path / "not-read.tdr"))

    assert found["axes"] == ["z", "x"]
    assert set(found["read"]["keys"]["bias"]) == {"electrode"}
    assert "read_out_contact" in found["read"]["keys"]
    assert list(tmp_path.iterdir()) == []


def test_an_import_records_what_read_of_reads(tmp_path: Path, monkeypatch) -> None:
    import json

    from raser.core.device.build_device import Detector
    from raser.core.field import tcad

    my_d = Detector("CMOS_strip_tcad")
    electrode = my_d.device_dict["bias"]["electrode"]
    tdr = _tdr(tmp_path / "solved.tdr", {electrode: -210.0})
    # the mesh, the field and the weighting potential are left out: only the
    # reading of the device and the record are of this test
    monkeypatch.setattr(tcad, "import_tdr", lambda *arguments: "converted")
    monkeypatch.setattr(tcad, "save_milestone", lambda *arguments, **keywords: None)
    monkeypatch.setattr(tcad.devsim, "get_region_list", lambda **keywords: [])
    monkeypatch.setattr(tcad, "_store", lambda *arguments: None)
    monkeypatch.setattr(tcad, "set_up_weighting", lambda *arguments: {})
    monkeypatch.setattr(tcad, "solve_weighting", lambda *arguments: None)
    folder = tmp_path / "field"
    folder.mkdir()

    tcad.import_field(tdr, my_d, folder)

    recorded = json.loads((folder / "node.json").read_text())
    assert recorded["read"] == tcad.read_of(Detector("CMOS_strip_tcad"))["read"]
    assert recorded["axes"] == tcad.read_of(Detector("CMOS_strip_tcad"))["axes"]


def test_the_materials_of_a_cmos_strip_have_their_permittivities_or_conduct() -> None:
    from raser.core.field.tcad import METALS, PERMITTIVITY

    assert "Tungsten" in METALS
    # an oxynitride between the oxide and the nitride, a silicon-rich oxide
    # between the oxide and silicon
    assert PERMITTIVITY["Oxide"] < PERMITTIVITY["Oxynitride"] < PERMITTIVITY["Nitride"]
    assert PERMITTIVITY["Oxide"] < PERMITTIVITY["SRO"] < PERMITTIVITY["Silicon"]


def _layer(name: str, material: str) -> None:
    """A 1D layer 4 long of `material`, region "layer", between two electrodes."""
    import devsim

    devsim.create_1d_mesh(mesh=name)
    devsim.add_1d_mesh_line(mesh=name, pos=0.0, ps=1.0, tag="left")
    devsim.add_1d_mesh_line(mesh=name, pos=4.0, ps=1.0, tag="right")
    devsim.add_1d_contact(mesh=name, name="left", tag="left", material="metal")
    devsim.add_1d_contact(mesh=name, name="right", tag="right", material="metal")
    devsim.add_1d_region(mesh=name, material=material, region="layer", tag1="left", tag2="right")
    devsim.finalize_mesh(mesh=name)
    devsim.create_device(mesh=name, device=name)


@pytest.mark.parametrize(("material", "conducts"), [("Tungsten", True), ("Oxynitride", False)])
def test_a_tungsten_region_of_a_tcad_file_conducts_everywhere(material: str, conducts: bool) -> None:
    import devsim

    from raser.core.field.tcad import conductive_nodes

    _layer("wire", material)
    try:
        assert list(conductive_nodes("wire", "layer")) == [float(conducts)] * 5
    finally:
        devsim.delete_device(device="wire")
        devsim.delete_mesh(mesh="wire")


def test_a_region_of_a_material_not_known_is_refused_by_name() -> None:
    import devsim

    from raser.core.field.tcad import set_up_weighting

    _layer("odd", "Hafnia")
    try:
        with pytest.raises(ValueError, match="layer.*Hafnia.*not known"):
            set_up_weighting("odd", 1, {"layer": [0.0] * 5})
    finally:
        devsim.delete_device(device="odd")
        devsim.delete_mesh(mesh="odd")
