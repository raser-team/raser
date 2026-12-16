from __future__ import annotations

import json
import os
import pickle
from pathlib import Path
from types import SimpleNamespace

import h5py
import numpy as np
import pytest

from raser.core.field.solver_section import _empty_devsim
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
    tdr = _tdr(
        tmp_path / "solved.tdr", {"anode": 0.0, "cathode": -200.0, "guard": -50.0}
    )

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
    devsim.add_1d_region(
        mesh="bar", material="Silicon", region="bulk", tag1="top", tag2="bottom"
    )
    devsim.finalize_mesh(mesh="bar")
    devsim.create_device(mesh="bar", device="bar")
    try:
        x = np.array(
            devsim.get_node_model_values(device="bar", region="bulk", name="x")
        )
        held_by = set_up_weighting("bar", 1, {"bulk": (x >= 6.0).astype(float)})

        solve_weighting("bar", held_by, "top")
        of_top = np.array(
            devsim.get_node_model_values(device="bar", region="bulk", name="Potential")
        )
        solve_weighting("bar", held_by, "bottom")
        of_bottom = np.array(
            devsim.get_node_model_values(device="bar", region="bulk", name="Potential")
        )
    finally:
        _empty_devsim()

    assert of_top == pytest.approx(np.clip(1 - x / 6.0, 0, 1), abs=1e-6)
    assert of_bottom == pytest.approx(np.clip(x / 6.0, 0, 1), abs=1e-6)


@pytest.fixture
def tcad_strip(tmp_path: Path) -> Path:
    """A 2D strip whose mesh comes from the imported field."""
    device = tmp_path / "strip.json"
    device.write_text(
        json.dumps(
            {
                "det_name": "strip",
                "det_model": "strip",
                "electrodes": "strip",
                "material": "Si",
                "l_x": 30,
                "l_y": 100,
                "l_z": 10,
                "p_x": 11,
                "read_ele_num": 2,
                "read_out_contact": [{"name": "left"}, {"name": "right"}],
                "bias": {"electrode": "bottom", "voltage": -200},
                "temperature": 300,
                "default_dimension": 2,
                "area_factor": 0.01,
            }
        ),
        encoding="utf-8",
    )
    return device


def _import_kwargs(tdr: Path, device: Path) -> dict:
    return {
        "target": device,
        "cv": None,
        "wf": False,
        "irradiation_flux": None,
        "bias": None,
        "input": str(tdr),
    }


def test_what_an_import_reads_is_found_without_a_mesh_of_the_device(
    tmp_path: Path, monkeypatch, tcad_strip: Path
) -> None:
    from raser.core.field import solver_section

    monkeypatch.chdir(tmp_path)
    found = solver_section.read_of(
        _import_kwargs(tmp_path / "not-read.tdr", tcad_strip)
    )

    assert found["axes"] == ["z", "x"]
    assert set(found["read"]["keys"]["bias"]) == {"electrode"}
    assert "read_out_contact" in found["read"]["keys"]
    assert list(tmp_path.iterdir()) == [tcad_strip]


def test_an_import_records_what_read_of_reads(
    tmp_path: Path, monkeypatch, tcad_strip: Path
) -> None:
    from raser.core.device.build_device import Detector
    from raser.core.field import tcad

    my_d = Detector(tcad_strip)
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
    monkeypatch.setattr(tcad, "_write_undepleted", lambda *arguments: None)
    monkeypatch.setattr(
        tcad.circuit_draw,
        "maybe_draw_device_circuit",
        lambda *arguments, **keywords: None,
    )
    folder = tmp_path / "field"
    folder.mkdir()

    tcad.import_field(tdr, my_d, folder)

    recorded = json.loads((folder / "node.json").read_text())
    expected = tcad.read_of(my_d)
    assert recorded["read"] == expected["read"]
    assert recorded["axes"] == expected["axes"]


def test_tcad_materials_have_their_permittivities_or_conduct() -> None:
    from raser.core.field.tcad import METALS, PERMITTIVITY
    from raser.core.model.material import RELATIVE_PERMITTIVITY

    assert PERMITTIVITY["Silicon"] == RELATIVE_PERMITTIVITY["Si"]
    assert PERMITTIVITY["SiliconCarbide"] == RELATIVE_PERMITTIVITY["SiC"]
    assert "Tungsten" in METALS
    # an oxynitride between the oxide and the nitride, a silicon-rich oxide
    # between the oxide and silicon
    assert PERMITTIVITY["Oxide"] < PERMITTIVITY["Oxynitride"] < PERMITTIVITY["Nitride"]
    assert PERMITTIVITY["Oxide"] < PERMITTIVITY["SRO"] < PERMITTIVITY["Silicon"]
    assert PERMITTIVITY["Air"] == PERMITTIVITY["air"] == 1.0


def _layer(name: str, material: str) -> None:
    """A 1D layer 4 long of `material`, region "layer", between two electrodes."""
    import devsim

    devsim.create_1d_mesh(mesh=name)
    devsim.add_1d_mesh_line(mesh=name, pos=0.0, ps=1.0, tag="left")
    devsim.add_1d_mesh_line(mesh=name, pos=4.0, ps=1.0, tag="right")
    devsim.add_1d_contact(mesh=name, name="left", tag="left", material="metal")
    devsim.add_1d_contact(mesh=name, name="right", tag="right", material="metal")
    devsim.add_1d_region(
        mesh=name, material=material, region="layer", tag1="left", tag2="right"
    )
    devsim.finalize_mesh(mesh=name)
    devsim.create_device(mesh=name, device=name)


@pytest.mark.parametrize(
    ("material", "conducts"), [("Tungsten", True), ("Oxynitride", False)]
)
def test_a_tungsten_region_of_a_tcad_file_conducts_everywhere(
    material: str, conducts: bool
) -> None:
    import devsim

    from raser.core.field.tcad import conductive_nodes

    _layer("wire", material)
    try:
        assert list(conductive_nodes("wire", "layer", {})) == [float(conducts)] * 5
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


def _stored(device: str, region: str, values: dict[str, list[float]]) -> None:
    """Node values of a region, by the names a TCAD file has for them."""
    import devsim

    for name, of_nodes in values.items():
        devsim.node_solution(device=device, region=region, name=name)
        devsim.set_node_values(device=device, region=region, name=name, values=of_nodes)


@pytest.mark.devsim
def test_a_1d_tcad_field_is_that_of_its_semiconductor_alone(
    tmp_path: Path, monkeypatch
) -> None:
    """2 um of silicon on 1 um of oxide, which holds the potential and the
    field but no doping and no carriers; no region holds a space charge."""
    import devsim

    from raser.core.field import save_milestone as storing
    from raser.core.field.assets import field_pickle_path

    devsim.create_1d_mesh(mesh="imported")
    for position, tag in ((0.0, "top"), (2.0, "mid"), (3.0, "bottom")):
        devsim.add_1d_mesh_line(mesh="imported", pos=position, ps=1.0, tag=tag)
    devsim.add_1d_contact(mesh="imported", name="top", tag="top", material="metal")
    devsim.add_1d_contact(
        mesh="imported", name="bottom", tag="bottom", material="metal"
    )
    devsim.add_1d_region(
        mesh="imported", material="Silicon", region="bulk", tag1="top", tag2="mid"
    )
    devsim.add_1d_region(
        mesh="imported", material="Oxide", region="oxide", tag1="mid", tag2="bottom"
    )
    devsim.add_1d_interface(mesh="imported", name="mid", tag="mid")
    devsim.finalize_mesh(mesh="imported")
    devsim.create_device(mesh="imported", device="imported")
    drawn = {}
    monkeypatch.setattr(
        storing.field_plots.devsim_draw,
        "draw_profile",
        lambda x, curves, label, path, name, *rest, **more: drawn.update(
            {name: (x, curves)}
        ),
    )
    try:
        _stored(
            "imported",
            "bulk",
            {
                "ElectrostaticPotential": [0.0, -1.0, -2.0],
                "ElectricField_0": [1e4, 2e4, 3e4],
                "DopingConcentration": [1e12] * 3,
                "eDensity": [1.0] * 3,
                "hDensity": [1.0] * 3,
                "eGapStatesRecombination": [0.0] * 3,
                "hGapStatesRecombination": [0.0] * 3,
            },
        )
        _stored(
            "imported",
            "oxide",
            {"ElectrostaticPotential": [-2.0, -5.0], "ElectricField_0": [9e4, 9e4]},
        )

        storing.save_milestone(
            "imported", -5.0, str(tmp_path), 1, None, False, is_tcad=True
        )
    finally:
        _empty_devsim()

    potential = pickle.loads(
        field_pickle_path(tmp_path, "Potential", -5.0).read_bytes()
    )
    assert potential["points"] == pytest.approx([0.0, 1e-4, 2e-4], rel=1e-12, abs=0)
    assert potential["values"] == pytest.approx([0.0, -1.0, -2.0], rel=1e-12, abs=0)
    depth_um, ((field_kv_per_cm, *_),) = drawn["electric_field"]
    assert depth_um == pytest.approx([0.0, 1.0, 2.0], rel=1e-12, abs=0)
    assert field_kv_per_cm == pytest.approx([10.0, 20.0, 30.0], rel=1e-12, abs=0)


@pytest.mark.devsim
def test_a_flipped_3d_tcad_field_lies_on_the_points_of_its_conductive_part(
    tmp_path: Path, monkeypatch
) -> None:
    """One tetrahedron with a potential of x + 10 y + 100 z in um: flipped,
    its points are stored as (z, y, x) in cm, as import_field stores those
    of the conductive part, each with its own potential."""
    import devsim

    from raser.core.field import save_milestone as storing
    from raser.core.field.assets import field_pickle_path
    from raser.core.field.tcad import MICROMETRE
    from raser.core.field.tcad import _nodes

    corners = [(0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 2.0, 0.0), (0.0, 0.0, 3.0)]
    devsim.create_gmsh_mesh(
        mesh="solid",
        coordinates=[value for corner in corners for value in corner],
        elements=[3, 0, 0, 1, 2, 3],
        physical_names=["bulk"],
    )
    devsim.add_gmsh_region(
        mesh="solid", gmsh_name="bulk", region="bulk", material="Silicon"
    )
    devsim.finalize_mesh(mesh="solid")
    devsim.create_device(mesh="solid", device="solid")
    monkeypatch.setattr(
        storing.field_plots.devsim_draw, "draw_field_map", lambda *drawn, **more: None
    )
    monkeypatch.setattr(storing.field_plots, "_depth_boundaries", lambda *asked, **more: [])
    try:
        nodes_um = _nodes("solid", "bulk", 3)
        _stored(
            "solid",
            "bulk",
            {
                "ElectrostaticPotential": list(nodes_um @ [1.0, 10.0, 100.0]),
                "DopingConcentration": [1e12] * 4,
                "eDensity": [1.0] * 4,
                "hDensity": [1.0] * 4,
                "eGapStatesRecombination": [0.0] * 4,
                "hGapStatesRecombination": [0.0] * 4,
            },
        )

        storing.save_milestone(
            "solid",
            -5.0,
            str(tmp_path),
            3,
            None,
            False,
            is_tcad=True,
            is_flip=True,
            axes=["x", "y", "z"],
        )
    finally:
        _empty_devsim()

    potential = pickle.loads(
        field_pickle_path(tmp_path, "Potential", -5.0).read_bytes()
    )
    points = np.array(potential["points"])
    np.testing.assert_array_equal(
        np.sort(potential["elements"], axis=1), [[0, 1, 2, 3]]
    )
    assert points == pytest.approx(MICROMETRE * nodes_um[:, ::-1], rel=1e-12, abs=0)
    assert sorted(map(tuple, points / MICROMETRE)) == sorted(
        corner[::-1] for corner in corners
    )
    assert potential["values"] == pytest.approx(
        points @ [100.0, 10.0, 1.0] / MICROMETRE, rel=1e-12, abs=1e-12
    )


@pytest.mark.devsim
@pytest.mark.parametrize(
    "upper, rows, below, above, integral",
    [
        # one silicon: continuous through the face, as in a single region
        ("Silicon", 5, 249.9999985, 250.0000015, 0.6081241428),
        # silicon under an insulator that holds the potential: each side its own
        ("Oxide", 8, 100.0, 400.0, None),
    ],
)
def test_a_3d_tcad_field_saved_by_region_is_continuous_within_one_material(
    tmp_path: Path, monkeypatch, upper, rows, below, above, integral
) -> None:
    """Two tetrahedra on either side of the face z = 1 um, each its own
    region, with a potential of -25 (z - 1) - 15 (z - 1)^2 V in um: the cell
    fields are 100 and 400 kV/cm, the field recovered on the face 250."""
    import devsim

    from raser.core.field import save_milestone as storing
    from raser.core.field.assets import field_pickle_path
    from raser.core.field.devsim_field import DevsimField

    corners = [(0, 0, 1), (2, 0, 1), (1, 2, 1), (1, 1, 0), (1, 1, 2)]
    devsim.create_gmsh_mesh(
        mesh="two",
        coordinates=[float(value) for corner in corners for value in corner],
        elements=[3, 0, 0, 1, 2, 3, 3, 1, 0, 1, 2, 4, 2, 2, 0, 1, 2],
        physical_names=["lower", "upper", "face"],
    )
    devsim.add_gmsh_region(
        mesh="two", gmsh_name="lower", region="lower", material="Silicon"
    )
    devsim.add_gmsh_region(
        mesh="two", gmsh_name="upper", region="upper", material=upper
    )
    devsim.add_gmsh_interface(
        mesh="two", gmsh_name="face", name="face", region0="lower", region1="upper"
    )
    devsim.finalize_mesh(mesh="two")
    devsim.create_device(mesh="two", device="two")
    monkeypatch.setattr(
        storing.field_plots.devsim_draw, "draw_field_map", lambda *drawn, **more: None
    )
    monkeypatch.setattr(storing.field_plots, "_depth_boundaries", lambda *asked, **more: [])
    try:
        for region in ("lower", "upper"):
            z = np.array(
                devsim.get_node_model_values(device="two", region=region, name="z")
            )
            _stored(
                "two",
                region,
                {
                    "ElectrostaticPotential": list(-25 * (z - 1) - 15 * (z - 1) ** 2),
                    "DopingConcentration": list(1e12 * (1 + z)),
                    "eDensity": [1.0] * len(z),
                    "hDensity": [1.0] * len(z),
                    "eGapStatesRecombination": [0.0] * len(z),
                    "hGapStatesRecombination": [0.0] * len(z),
                },
            )
        storing.save_milestone(
            "two", 57, str(tmp_path), 3, None, False, is_tcad=True, axes=["x", "y", "z"]
        )
    finally:
        _empty_devsim()

    potential = pickle.loads(field_pickle_path(tmp_path, "Potential", 57).read_bytes())
    doping = pickle.loads(field_pickle_path(tmp_path, "NetDoping", 57).read_bytes())
    assert len(potential["points"]) == rows
    # the other fields keep one row per node of each region
    assert len(doping["points"]) == 8
    np.testing.assert_array_equal(doping["elements"], [[0, 1, 2, 3], [4, 5, 6, 7]])

    field = object.__new__(DevsimField)
    field.name, field.voltage, field.axes = "device", 57, ("x", "y", "z")
    field.set_potential(field_pickle_path(tmp_path, "Potential", 57))
    field.set_doping(field_pickle_path(tmp_path, "NetDoping", 57))
    np.testing.assert_array_equal(
        field.Potential(*field.potential_points.T), potential["values"]
    )
    sides = [field.get_e_field(1, 1, 1 + dz)[2] / 1e3 for dz in (-1e-8, 1e-8)]
    assert sides == pytest.approx([below, above], rel=1e-9)
    assert field.get_doping(1, 1, 1) == pytest.approx(2e12)
    device = SimpleNamespace(
        material="Si", avalanche_model="vanOverstraeten", temperature=300.0
    )
    if integral is None:
        with pytest.raises(ValueError, match="breaks down"):
            field.check_breakdown(device)
    else:
        assert field.check_breakdown(device) == pytest.approx(integral, rel=1e-9)


def _gmsh_rect_2d(
    name: str,
    xs: list[float],
    ys: list[float],
    regions: list[tuple[str, str, int, int]],
    contacts: list[tuple[str, str, list[tuple[int, int]]]],
    interfaces: list[tuple[str, str, str, list[tuple[int, int]]]] | None = None,
) -> None:
    """Build a 2D rectangular mesh via create_gmsh_mesh (same path as tdr_import):
    `regions` lists (region_name, material, ix_start, ix_end); `contacts` lists
    (contact_name, region_name, [(n0, n1), ...]); `interfaces` lists
    (iface_name, region0, region1, [(n0, n1), ...])."""
    import devsim

    if interfaces is None:
        interfaces = []
    ny = len(ys)

    def node(ix: int, iy: int) -> int:
        return ix * ny + iy

    coordinates: list[float] = []
    for x_val in xs:
        for y_val in ys:
            coordinates.extend([float(x_val), float(y_val), 0.0])

    physical_names = (
        [region_name for region_name, _, _, _ in regions]
        + [contact_name for contact_name, _, _ in contacts]
        + [iface_name for iface_name, _, _, _ in interfaces]
    )
    physical_index = {pname: idx for idx, pname in enumerate(physical_names)}

    elements: list[int] = []
    for region_name, _, ix_start, ix_end in regions:
        pidx = physical_index[region_name]
        for ix in range(ix_start, ix_end):
            for iy in range(ny - 1):
                a = node(ix, iy)
                b = node(ix + 1, iy)
                c = node(ix + 1, iy + 1)
                d = node(ix, iy + 1)
                elements.extend([2, pidx, a, b, c, 2, pidx, a, c, d])
    for contact_name, _, edges in contacts:
        pidx = physical_index[contact_name]
        for n0, n1 in edges:
            elements.extend([1, pidx, n0, n1])
    for iface_name, _, _, edges in interfaces:
        pidx = physical_index[iface_name]
        for n0, n1 in edges:
            elements.extend([1, pidx, n0, n1])

    devsim.create_gmsh_mesh(
        mesh=name,
        coordinates=coordinates,
        physical_names=physical_names,
        elements=elements,
    )
    for region_name, material, _, _ in regions:
        devsim.add_gmsh_region(
            mesh=name, gmsh_name=region_name, region=region_name, material=material
        )
    for contact_name, region_name, _ in contacts:
        devsim.add_gmsh_contact(
            mesh=name,
            gmsh_name=contact_name,
            name=contact_name,
            region=region_name,
            material="metal",
        )
    for iface_name, region0, region1, _ in interfaces:
        devsim.add_gmsh_interface(
            mesh=name,
            gmsh_name=iface_name,
            name=iface_name,
            region0=region0,
            region1=region1,
        )
    devsim.finalize_mesh(mesh=name)
    devsim.create_device(mesh=name, device=name)


@pytest.mark.devsim
def test_tcad_weighting_capacitances_match_analytic_parallel_plate_and_series_dielectrics() -> (
    None
):
    """1D silicon slab with a conductive tail and 2D Oxide+Silicon series stack
    match closed-form parallel-plate / series-capacitor formulas in F/cm^2 and F/cm."""
    import devsim

    from raser.core.field.circuit_parameters import VACUUM_PERMITTIVITY_F_CM
    from raser.core.field.tcad import PERMITTIVITY
    from raser.core.field.tcad import capacitances
    from raser.core.field.tcad import set_up_weighting
    from raser.core.field.tcad import solve_weighting

    # 1D: 10 um Silicon bar, x >= 6 um conductive -> 6 um dielectric slab.
    devsim.create_1d_mesh(mesh="bar1d")
    devsim.add_1d_mesh_line(mesh="bar1d", pos=0.0, ps=1.0, tag="top")
    devsim.add_1d_mesh_line(mesh="bar1d", pos=10.0, ps=1.0, tag="bottom")
    devsim.add_1d_contact(mesh="bar1d", name="top", tag="top", material="metal")
    devsim.add_1d_contact(mesh="bar1d", name="bottom", tag="bottom", material="metal")
    devsim.add_1d_region(
        mesh="bar1d", material="Silicon", region="bulk", tag1="top", tag2="bottom"
    )
    devsim.finalize_mesh(mesh="bar1d")
    devsim.create_device(mesh="bar1d", device="bar1d")
    try:
        x = np.array(
            devsim.get_node_model_values(device="bar1d", region="bulk", name="x")
        )
        held_by = set_up_weighting("bar1d", 1, {"bulk": (x >= 6.0).astype(float)})
        solve_weighting("bar1d", held_by, "top")
        cap_top = capacitances("bar1d", 1, held_by, "top")
        solve_weighting("bar1d", held_by, "bottom")
        cap_bottom = capacitances("bar1d", 1, held_by, "bottom")
        # An electrode with no held mesh nodes is refused instead of returning 0.
        empty_top = {"bulk": [None if c == "top" else c for c in held_by["bulk"]]}
        with pytest.raises(ValueError, match=r"contact top.*has no nodes"):
            capacitances("bar1d", 1, empty_top, "top")
    finally:
        _empty_devsim()

    expected_1d = VACUUM_PERMITTIVITY_F_CM * PERMITTIVITY["Silicon"] / (6.0 * 1e-4)
    assert cap_top["bottom"] == pytest.approx(expected_1d, rel=1e-6, abs=0)
    assert cap_bottom["top"] == pytest.approx(expected_1d, rel=1e-6, abs=0)

    # 2D: 20 um wide, 2 um Oxide (eps=3.9) + 8 um Silicon (eps=11.9, x >= 8 um conductive -> 6 um depleted).
    xs = [float(ix) for ix in range(11)]
    ys = [float(2 * iy) for iy in range(11)]
    ny = len(ys)
    _gmsh_rect_2d(
        "stack2d",
        xs,
        ys,
        regions=[("oxide", "Oxide", 0, 2), ("bulk", "Silicon", 2, 10)],
        contacts=[
            ("top", "oxide", [(0 * ny + iy, 0 * ny + iy + 1) for iy in range(ny - 1)]),
            (
                "bottom",
                "bulk",
                [(10 * ny + iy, 10 * ny + iy + 1) for iy in range(ny - 1)],
            ),
        ],
        interfaces=[
            (
                "ox_si",
                "oxide",
                "bulk",
                [(2 * ny + iy, 2 * ny + iy + 1) for iy in range(ny - 1)],
            )
        ],
    )
    try:
        x_ox = np.array(
            devsim.get_node_model_values(device="stack2d", region="oxide", name="x")
        )
        x_si = np.array(
            devsim.get_node_model_values(device="stack2d", region="bulk", name="x")
        )
        held_by = set_up_weighting(
            "stack2d",
            2,
            {"oxide": np.zeros(len(x_ox)), "bulk": (x_si >= 8.0).astype(float)},
        )
        solve_weighting("stack2d", held_by, "top")
        cap_2d = capacitances("stack2d", 2, held_by, "top")
    finally:
        _empty_devsim()

    expected_2d = (
        VACUUM_PERMITTIVITY_F_CM
        * 20.0
        / (2.0 / PERMITTIVITY["Oxide"] + 6.0 / PERMITTIVITY["Silicon"])
    )
    assert cap_2d["bottom"] == pytest.approx(expected_2d, rel=1e-5, abs=0)


def _three_strip_2d(name: str) -> None:
    """A 2D silicon slab 10 um deep and 30 um wide with three symmetric top strips
    (left, mid, right) and one back contact (bottom), built via create_gmsh_mesh."""
    xs = [float(ix) for ix in range(11)]
    ys = [float(iy) for iy in range(31)]
    ny = len(ys)
    _gmsh_rect_2d(
        name,
        xs,
        ys,
        regions=[("bulk", "Silicon", 0, 10)],
        contacts=[
            ("left", "bulk", [(iy, iy + 1) for iy in range(2, 6)]),
            ("mid", "bulk", [(iy, iy + 1) for iy in range(13, 17)]),
            ("right", "bulk", [(iy, iy + 1) for iy in range(24, 28)]),
            (
                "bottom",
                "bulk",
                [(10 * ny + iy, 10 * ny + iy + 1) for iy in range(ny - 1)],
            ),
        ],
    )


@pytest.mark.devsim
def test_tcad_weighting_capacitances_satisfy_reciprocity_and_refuse_shorted_electrodes() -> (
    None
):
    """In a three-strip 2D sensor, C(mid, left) == C(left, mid), left/right are
    symmetric, inter-strip coupling adds to the back capacitance, and a conductive
    path joining two electrodes raises ValueError."""
    import devsim

    from raser.core.field.tcad import capacitances
    from raser.core.field.tcad import set_up_weighting
    from raser.core.field.tcad import solve_weighting

    _three_strip_2d("strips3")
    try:
        x = np.array(
            devsim.get_node_model_values(device="strips3", region="bulk", name="x")
        )
        held_by = set_up_weighting("strips3", 2, {"bulk": (x >= 8.0).astype(float)})
        solve_weighting("strips3", held_by, "mid")
        to_mid = capacitances("strips3", 2, held_by, "mid")
        solve_weighting("strips3", held_by, "left")
        to_left = capacitances("strips3", 2, held_by, "left")
    finally:
        _empty_devsim()

    assert to_mid["left"] == pytest.approx(to_mid["right"], rel=1e-5, abs=0)
    assert to_mid["left"] == pytest.approx(to_left["mid"], rel=1e-5, abs=0)
    assert to_mid["left"] > 0.0
    assert sum(to_mid.values()) > to_mid["bottom"]

    # Conductive bulk spanning all nodes shorts the electrodes -> ValueError.
    _three_strip_2d("shorted")
    try:
        x = np.array(
            devsim.get_node_model_values(device="shorted", region="bulk", name="x")
        )
        held_by = set_up_weighting("shorted", 2, {"bulk": np.ones(len(x))})
        solve_weighting("shorted", held_by, "mid")
        with pytest.raises(ValueError, match="conductive piece.*joins the electrodes"):
            capacitances("shorted", 2, held_by, "mid")
    finally:
        _empty_devsim()


@pytest.mark.devsim
def test_import_field_writes_capacitance_json_for_each_readout_electrode(
    tmp_path: Path, monkeypatch, tcad_strip: Path
) -> None:
    """tcad.import_field writes weightingfield/<contact>/Capacitance_<V>V.json
    with unit, of, total and to for every listed readout electrode."""
    import devsim

    from raser.core.device.build_device import Detector
    from raser.core.field import tcad
    from raser.core.field.assets import field_pickle_path

    my_d = Detector(tcad_strip)
    tdr = _tdr(tmp_path / "solved.tdr", {"bottom": -200.0, "left": 0.0, "right": 0.0})

    def _fake_import_tdr(_input_path, output_path):
        _three_strip_2d("imported")
        x = np.array(
            devsim.get_node_model_values(device="imported", region="bulk", name="x")
        )
        conductive_back = x >= 8.0
        for name, values in (
            ("eDensity", np.full(len(x), 1e2)),
            ("hDensity", np.where(conductive_back, 1e19, 1e2)),
            ("DopingConcentration", np.where(conductive_back, -1e19, -1e12)),
            ("eMobility", np.full(len(x), 1450.0)),
            ("hMobility", np.full(len(x), 500.0)),
        ):
            devsim.node_solution(device="imported", region="bulk", name=name)
            devsim.set_node_values(
                device="imported",
                region="bulk",
                name=name,
                values=[float(v) for v in values],
            )
        Path(output_path).write_text("placeholder", encoding="utf-8")
        return "imported"

    monkeypatch.setattr(tcad, "import_tdr", _fake_import_tdr)
    monkeypatch.setattr(tcad, "save_milestone", lambda *args, **kwargs: None)
    folder = tmp_path / "field"
    folder.mkdir()

    bias = tcad.import_field(tdr, my_d, folder)

    assert bias == -200.0
    left_json = json.loads(
        field_pickle_path(folder / "weightingfield" / "left", "Capacitance", -200.0)
        .with_suffix(".json")
        .read_text(encoding="utf-8")
    )
    right_json = json.loads(
        field_pickle_path(folder / "weightingfield" / "right", "Capacitance", -200.0)
        .with_suffix(".json")
        .read_text(encoding="utf-8")
    )
    assert left_json["unit"] == "F/cm"
    assert left_json["of"] == "left"
    assert right_json["of"] == "right"
    # Strip width 3 um over 8 um depleted silicon: fringing raises C(left, bottom)
    # above the 1D parallel-plate slab estimate for a 3 um strip.
    from raser.core.field.circuit_parameters import VACUUM_PERMITTIVITY_F_CM
    from raser.core.field.tcad import PERMITTIVITY

    plate_bound = VACUUM_PERMITTIVITY_F_CM * PERMITTIVITY["Silicon"] * 3.0 / 8.0
    assert left_json["to"]["bottom"] > plate_bound
    assert left_json["total"] > left_json["to"]["bottom"]
    assert left_json["total"] == pytest.approx(
        sum(left_json["to"].values()), rel=1e-12, abs=0
    )
    assert left_json["total"] == pytest.approx(right_json["total"], rel=1e-5, abs=0)
    assert left_json["to"]["right"] == pytest.approx(
        right_json["to"]["left"], rel=1e-5, abs=0
    )
    recorded = json.loads((folder / "node.json").read_text(encoding="utf-8"))
    assert -200.0 in recorded["solved"]["weighting"]


@pytest.mark.devsim
def test_tcad_weighting_capacitances_with_floating_conductor_conserve_flux_and_reciprocity() -> (
    None
):
    """An isolated floating conductive island floats to a uniform intermediate
    potential with zero net charge, preserves reciprocity and Gauss conservation
    on the active electrode, and increases inter-strip coupling."""
    import devsim

    from raser.core.field.circuit_parameters import VACUUM_PERMITTIVITY_F_CM
    from raser.core.field.tcad import capacitances
    from raser.core.field.tcad import set_up_weighting
    from raser.core.field.tcad import solve_weighting

    _three_strip_2d("no_float")
    try:
        x = np.array(
            devsim.get_node_model_values(device="no_float", region="bulk", name="x")
        )
        held_by = set_up_weighting("no_float", 2, {"bulk": (x >= 8.0).astype(float)})
        solve_weighting("no_float", held_by, "mid")
        base_mid = capacitances("no_float", 2, held_by, "mid")
    finally:
        _empty_devsim()

    _three_strip_2d("with_float")
    try:
        x = np.array(
            devsim.get_node_model_values(device="with_float", region="bulk", name="x")
        )
        y = np.array(
            devsim.get_node_model_values(device="with_float", region="bulk", name="y")
        )
        island = (x >= 2.0) & (x <= 4.0) & (y >= 8.0) & (y <= 22.0)
        cond = ((x >= 8.0) | island).astype(float)
        held_by = set_up_weighting("with_float", 2, {"bulk": cond})

        solve_weighting("with_float", held_by, "mid")
        pot = np.array(
            devsim.get_node_model_values(
                device="with_float", region="bulk", name="Potential"
            )
        )
        island_pot = pot[island]
        assert island_pot.max() - island_pot.min() < 1e-6
        assert 0.05 < float(island_pot.mean()) < 0.95

        # Active electrode outward flux equals sum of capacitances to all other contacts
        # (proving the floating island carries zero net charge).
        n0 = np.asarray(
            devsim.get_edge_model_values(
                device="with_float", region="bulk", name="node_index@n0"
            ),
            dtype=int,
        )
        n1 = np.asarray(
            devsim.get_edge_model_values(
                device="with_float", region="bulk", name="node_index@n1"
            ),
            dtype=int,
        )
        eflux = np.asarray(
            devsim.get_edge_model_values(
                device="with_float", region="bulk", name="EdgeCouple"
            ),
            dtype=float,
        ) * np.asarray(
            devsim.get_edge_model_values(
                device="with_float", region="bulk", name="WeightingFlux"
            ),
            dtype=float,
        )
        mid_nodes = np.array([c == "mid" for c in held_by["bulk"]], dtype=bool)
        active_flux = float(
            eflux[mid_nodes[n0] & ~mid_nodes[n1]].sum()
            - eflux[mid_nodes[n1] & ~mid_nodes[n0]].sum()
        )
        float_mid = capacitances("with_float", 2, held_by, "mid")

        solve_weighting("with_float", held_by, "left")
        float_left = capacitances("with_float", 2, held_by, "left")
    finally:
        _empty_devsim()

    assert active_flux * VACUUM_PERMITTIVITY_F_CM == pytest.approx(
        sum(float_mid.values()), rel=1e-5, abs=0
    )
    assert float_mid["left"] == pytest.approx(float_mid["right"], rel=1e-5, abs=0)
    assert float_mid["left"] == pytest.approx(float_left["mid"], rel=1e-5, abs=0)
    assert float_mid["left"] > base_mid["left"]
    assert sum(float_mid.values()) > sum(base_mid.values())


@pytest.mark.devsim
def test_import_field_for_resistive_layer_writes_layer_contact_and_matches_analytic_field_circuit(
    tmp_path: Path, monkeypatch
) -> None:
    """A resistive-layer TCAD import solves and writes Capacitance_<V>V.json on
    resistive_layer.contact (not read_out_contact), matching field_circuit end-to-end
    with the closed-form parallel-plate capacitance."""
    import json

    import devsim

    from raser.core.device.build_device import Detector
    from raser.core.device.build_device import device_file
    from raser.core.field import tcad
    from raser.core.field.assets import field_pickle_path
    from raser.core.field.circuit_parameters import VACUUM_PERMITTIVITY_F_CM
    from raser.core.field.circuit_parameters import field_circuit

    content = json.loads(device_file("HPK-Si-PiN").read_text(encoding="utf-8"))
    content["bias"] = {"electrode": "top", "voltage": 200.0}
    content["read_out_contact"] = [{"x_span": 0, "y_span": 0, "name": "node"}]
    content["resistive_layer"] = {"sheet_resistance": 630.0, "contact": "top"}
    my_d = Detector("HPK-Si-PiN", content)
    tdr = _tdr(tmp_path / "resistive.tdr", {"top": 200.0, "bottom": 0.0})

    def _fake_import_tdr(_input_path, output_path):
        devsim.create_1d_mesh(mesh="res1d")
        devsim.add_1d_mesh_line(mesh="res1d", pos=0.0, ps=1.0, tag="top")
        devsim.add_1d_mesh_line(mesh="res1d", pos=10.0, ps=1.0, tag="bottom")
        devsim.add_1d_contact(mesh="res1d", name="top", tag="top", material="metal")
        devsim.add_1d_contact(
            mesh="res1d", name="bottom", tag="bottom", material="metal"
        )
        devsim.add_1d_region(
            mesh="res1d", material="Silicon", region="bulk", tag1="top", tag2="bottom"
        )
        devsim.finalize_mesh(mesh="res1d")
        devsim.create_device(mesh="res1d", device="res1d")
        x = np.array(
            devsim.get_node_model_values(device="res1d", region="bulk", name="x")
        )
        cond_back = x >= 6.0
        for name, values in (
            ("eDensity", np.full(len(x), 1e2)),
            ("hDensity", np.where(cond_back, 1e19, 1e2)),
            ("DopingConcentration", np.where(cond_back, -1e19, -1e12)),
            ("eMobility", np.full(len(x), 1450.0)),
            ("hMobility", np.full(len(x), 500.0)),
        ):
            devsim.node_solution(device="res1d", region="bulk", name=name)
            devsim.set_node_values(
                device="res1d",
                region="bulk",
                name=name,
                values=[float(v) for v in values],
            )
        Path(output_path).write_text("placeholder", encoding="utf-8")
        return "res1d"

    monkeypatch.setattr(tcad, "import_tdr", _fake_import_tdr)
    monkeypatch.setattr(tcad, "save_milestone", lambda *args, **kwargs: None)
    folder = tmp_path / "field"
    folder.mkdir()

    bias = tcad.import_field(tdr, my_d, folder)

    assert bias == 200.0
    assert not (folder / "weightingfield" / "node").exists()
    cap_path = field_pickle_path(
        folder / "weightingfield" / "top", "Capacitance", 200.0
    ).with_suffix(".json")
    stored = json.loads(cap_path.read_text(encoding="utf-8"))
    expected_per_area = (
        VACUUM_PERMITTIVITY_F_CM * tcad.PERMITTIVITY["Silicon"] / (6.0 * 1e-4)
    )
    assert stored["unit"] == "F/cm^2"
    assert stored["of"] == "top"
    assert stored["total"] == pytest.approx(expected_per_area, rel=1e-6, abs=0)

    # read_of records only resistive_layer.contact, not sheet_resistance.
    assert tcad.read_of(my_d)["read"]["keys"]["resistive_layer"] == {"contact": "top"}

    # field_circuit consumes the imported Capacitance_200V.json as a whole-device
    # scalar, and the undepleted bulk the import wrote: none, the light p bulk
    # is depleted and the p+ back is below 10 Ohm cm.
    row, solved_f, undepleted = field_circuit(folder, my_d)
    assert row is None
    assert undepleted is None
    assert isinstance(solved_f, float)
    assert solved_f == pytest.approx(expected_per_area * 0.0169, rel=1e-6, abs=0)


def _add_nodal_dataset(
    state: h5py.Group,
    index: int,
    *,
    name: str,
    region: int,
    values: np.ndarray,
    unit: str | None = None,
    conversion_factor: float | None = 1.0,
    nrows: int = 1,
    location_type: int = 0,
) -> int:
    dataset = state.create_group(f"dataset_{index}")
    dataset.attrs["name"] = np.bytes_(name)
    dataset.attrs["region"] = region
    dataset.attrs["structure type"] = 0 if nrows == 1 else 1
    dataset.attrs["location type"] = location_type
    dataset.attrs["number of values"] = len(values)
    dataset.attrs["number of rows"] = nrows
    if unit is not None:
        dataset.attrs["unit:name"] = np.bytes_(unit)
    if conversion_factor is not None:
        dataset.attrs["conversion factor"] = conversion_factor
    dataset.create_dataset("values", data=np.asarray(values, dtype=float))
    return index + 1


def _write_2d_tcad_tdr(
    path: Path,
    *,
    extra_datasets: list[dict] | None = None,
    with_second_bulk: bool = False,
    with_oxide: bool = True,
    voltage: float = -100.0,
    bulk_material: str = "Silicon",
    data_on_every_bulk: bool = False,
    hole_density: float | np.ndarray = 1.0e5,
    mobilities: tuple[float | np.ndarray, float | np.ndarray] = (1400.0, 450.0),
    mobility_unit: str = "cm^2*V^-1*s^-1",
    left_out: tuple[str, ...] = (),
) -> Path:
    """Write a minimal valid 2D Sentaurus TDR file without SpaceCharge. The
    silicon holds `mobilities` (electrons, holes) in `mobility_unit` and
    every carrier dataset but those `left_out`."""
    with h5py.File(path, "w") as target:
        geometry = target.create_group("collection").create_group("geometry_0")
        geometry.attrs["dimension"] = 2

        if with_second_bulk:
            vertices = np.array(
                [
                    (0.0, 0.0),
                    (10.0, 0.0),
                    (20.0, 0.0),
                    (0.0, 10.0),
                    (10.0, 10.0),
                    (20.0, 10.0),
                ],
                dtype=[("x", "f8"), ("y", "f8")],
            )
            bulk_specs = [
                ("bulk_left", bulk_material, [2, 0, 1, 3, 2, 1, 4, 3], 4),
                ("bulk_right", bulk_material, [2, 1, 2, 4, 2, 2, 5, 4], 4),
            ]
            contacts = [
                ("top", 0, [1, 0, 3], 0.0),
                ("bot", 1, [1, 2, 5], voltage),
            ]
        elif with_oxide:
            vertices = np.array(
                [
                    (-5.0, 0.0),
                    (0.0, 0.0),
                    (20.0, 0.0),
                    (-5.0, 10.0),
                    (0.0, 10.0),
                    (20.0, 10.0),
                ],
                dtype=[("x", "f8"), ("y", "f8")],
            )
            bulk_specs = [
                ("silicon", bulk_material, [2, 1, 2, 4, 2, 2, 5, 4], 4),
                ("oxide", "Oxide", [2, 0, 1, 3, 2, 1, 4, 3], 4),
            ]
            contacts = [
                ("top", 0, [1, 1, 4], 0.0),
                ("bot", 0, [1, 2, 5], voltage),
            ]
        else:
            vertices = np.array(
                [(0.0, 0.0), (20.0, 0.0), (0.0, 10.0), (20.0, 10.0)],
                dtype=[("x", "f8"), ("y", "f8")],
            )
            bulk_specs = [
                ("silicon", bulk_material, [2, 0, 1, 2, 2, 1, 3, 2], 4),
            ]
            contacts = [
                ("top", 0, [1, 0, 2], 0.0),
                ("bot", 0, [1, 1, 3], voltage),
            ]

        geometry.create_dataset("vertex", data=vertices)
        geometry.attrs["number of regions"] = len(bulk_specs) + len(contacts)

        for index, (name, material, elements, _) in enumerate(bulk_specs):
            region = geometry.create_group(f"region_{index}")
            region.attrs["name"] = np.bytes_(name)
            region.attrs["material"] = np.bytes_(material)
            region.attrs["type"] = 0
            region.attrs["number of parts"] = 1
            region.create_dataset("elements_0", data=np.array(elements))

        for offset, (name, bulk_index, elements, _) in enumerate(contacts):
            region = geometry.create_group(f"region_{len(bulk_specs) + offset}")
            region.attrs["name"] = np.bytes_(name)
            region.attrs["type"] = 1
            region.attrs["bulk 0"] = bulk_index
            region.attrs["number of parts"] = 1
            region.create_dataset("elements_0", data=np.array(elements))

        state = geometry.create_group("state_0")
        ds_index = 0
        for index, (name, material, elements, count) in enumerate(bulk_specs):
            node_ids = sorted(set(np.delete(np.array(elements), np.s_[0::4]).tolist()))
            xs = np.array([vertices[node_id]["x"] for node_id in node_ids], dtype=float)
            potential = -5.0 * np.maximum(xs, 0.0)
            ds_index = _add_nodal_dataset(
                state,
                ds_index,
                name="ElectrostaticPotential",
                region=index,
                values=potential,
                unit="V",
            )
            if material == "Silicon" or data_on_every_bulk:
                for name, values, unit in (
                    ("DopingConcentration", np.full(count, -4.2e12), "cm^-3"),
                    ("eDensity", np.full(count, 1.0e5), "cm^-3"),
                    ("hDensity", np.full(count, hole_density), "cm^-3"),
                    ("eMobility", np.full(count, mobilities[0]), mobility_unit),
                    ("hMobility", np.full(count, mobilities[1]), mobility_unit),
                ):
                    if name not in left_out:
                        ds_index = _add_nodal_dataset(
                            state,
                            ds_index,
                            name=name,
                            region=index,
                            values=values,
                            unit=unit,
                        )

        for spec in extra_datasets or []:
            ds_index = _add_nodal_dataset(state, ds_index, **spec)

        for offset, (_, _, _, voltage) in enumerate(contacts):
            dataset = state.create_group(f"dataset_{ds_index}")
            dataset.attrs["name"] = np.bytes_("ContactExternalVoltage")
            dataset.attrs["region"] = len(bulk_specs) + offset
            dataset.attrs["structure type"] = 0
            dataset.attrs["location type"] = 4
            dataset.attrs["unit:name"] = np.bytes_("V")
            dataset.create_dataset("values", data=np.array([voltage]))
            ds_index += 1
    return path


# The 10 um cube cut around its diagonal 0-6, and the five tetrahedra of a
# cube that are not of a Delaunay mesh: their node volumes add up to 5/3 of it.
# Each comes with the triangles of its face z = 10 um, the contact bot.
SIX_TETRAHEDRA = (
    (0, 1, 2, 6),
    (0, 2, 3, 6),
    (0, 3, 7, 6),
    (0, 7, 4, 6),
    (0, 4, 5, 6),
    (0, 5, 1, 6),
)
SIX_BOTTOM = ((4, 5, 6), (4, 6, 7))
FIVE_TETRAHEDRA = ((0, 1, 2, 5), (0, 2, 3, 7), (0, 4, 5, 7), (2, 5, 6, 7), (0, 2, 5, 7))
FIVE_BOTTOM = ((4, 5, 7), (5, 6, 7))


def _write_3d_tcad_tdr(
    path: Path,
    *,
    extra_datasets: list[dict] | None = None,
    hole_density: float | np.ndarray = 1.0e5,
    tetrahedra: tuple[tuple[int, int, int, int], ...] = SIX_TETRAHEDRA,
    bottom: tuple[tuple[int, int, int], ...] = SIX_BOTTOM,
) -> Path:
    """Write a minimal valid 3D Sentaurus TDR cube of 8 vertices, cut into
    `tetrahedra`, with the contact bot on the triangles `bottom`: by default
    the six around the diagonal 0-6, whose node volumes are each an eighth
    of the cube."""
    vertices = np.array(
        [
            (0.0, 0.0, 0.0),  # 0
            (10.0, 0.0, 0.0),  # 1
            (10.0, 10.0, 0.0),  # 2
            (0.0, 10.0, 0.0),  # 3
            (0.0, 0.0, 10.0),  # 4
            (10.0, 0.0, 10.0),  # 5
            (10.0, 10.0, 10.0),  # 6
            (0.0, 10.0, 10.0),  # 7
        ],
        dtype=[("x", "f8"), ("y", "f8"), ("z", "f8")],
    )
    elements = [item for tet in tetrahedra for item in (5, *tet)]
    with h5py.File(path, "w") as target:
        geometry = target.create_group("collection").create_group("geometry_0")
        geometry.attrs["dimension"] = 3
        geometry.attrs["number of regions"] = 3
        geometry.create_dataset("vertex", data=vertices)

        bulk = geometry.create_group("region_0")
        bulk.attrs["name"] = np.bytes_("silicon")
        bulk.attrs["material"] = np.bytes_("Silicon")
        bulk.attrs["type"] = 0
        bulk.attrs["number of parts"] = 1
        bulk.create_dataset("elements_0", data=np.array(elements))

        top = geometry.create_group("region_1")
        top.attrs["name"] = np.bytes_("top")
        top.attrs["type"] = 1
        top.attrs["bulk 0"] = 0
        top.attrs["number of parts"] = 1
        top.create_dataset("elements_0", data=np.array([2, 0, 1, 2, 2, 0, 2, 3]))

        bot = geometry.create_group("region_2")
        bot.attrs["name"] = np.bytes_("bot")
        bot.attrs["type"] = 1
        bot.attrs["bulk 0"] = 0
        bot.attrs["number of parts"] = 1
        bot.create_dataset(
            "elements_0",
            data=np.array([item for face in bottom for item in (2, *face)]),
        )

        state = geometry.create_group("state_0")
        ds_index = 0
        zs = np.array([vertex["z"] for vertex in vertices], dtype=float)
        for name, values, unit in (
            ("ElectrostaticPotential", -10.0 * zs, "V"),
            ("DopingConcentration", np.full(8, -4.2e12), "cm^-3"),
            ("eDensity", np.full(8, 1.0e5), "cm^-3"),
            ("hDensity", np.full(8, hole_density), "cm^-3"),
            ("eMobility", np.full(8, 1400.0), "cm^2*V^-1*s^-1"),
            ("hMobility", np.full(8, 450.0), "cm^2*V^-1*s^-1"),
        ):
            ds_index = _add_nodal_dataset(
                state, ds_index, name=name, region=0, values=values, unit=unit
            )
        for spec in extra_datasets or []:
            ds_index = _add_nodal_dataset(state, ds_index, **spec)

        for region_index, voltage in ((1, 0.0), (2, -100.0)):
            dataset = state.create_group(f"dataset_{ds_index}")
            dataset.attrs["name"] = np.bytes_("ContactExternalVoltage")
            dataset.attrs["region"] = region_index
            dataset.attrs["structure type"] = 0
            dataset.attrs["location type"] = 4
            dataset.attrs["unit:name"] = np.bytes_("V")
            dataset.create_dataset("values", data=np.array([voltage]))
            ds_index += 1
    return path


@pytest.mark.devsim
def test_a_tcad_import_with_a_depth_axis_gives_the_readout_its_undepleted_bulk(
    tmp_path: Path,
) -> None:
    """Import -> field_circuit with no file written by hand. In the 10 um cube
    of p-type silicon, 4.2e12 cm^-3 acceptors, a face of nodes with as many
    holes is undepleted, of resistivity rho = 1 / (q (450 cm^2/(V s) 4.2e12
    cm^-3 + 1400 cm^2/(V s) 1e5 cm^-3)), and the rest, with 1e5 cm^-3 holes,
    depleted: r = rho W and c = epsilon / W; with no face undepleted the
    device is fully depleted. A paired layer of the device file is taken in place of
    the field."""
    import json

    from raser.core.field.circuit_parameters import VACUUM_PERMITTIVITY_F_CM
    from raser.core.field.circuit_parameters import device_circuit
    from raser.core.field.circuit_parameters import field_circuit
    from raser.core.field.tcad import PERMITTIVITY
    from raser.core.field.tcad import import_field
    from raser.core.model.constants import ELEMENTARY_CHARGE_C

    my_d = _synthetic_tcad_detector(tmp_path, 3)
    rho = 1.0 / (ELEMENTARY_CHARGE_C * (450.0 * 4.2e12 + 1400.0 * 1.0e5))
    assert rho > 10.0
    epsilon = PERMITTIVITY["Silicon"] * VACUUM_PERMITTIVITY_F_CM
    area_cm2 = 10e-4 * 10e-4
    widths_um = []
    for name, face in (("front", np.arange(8) < 4), ("back", np.arange(8) >= 4)):
        folder = tmp_path / name
        folder.mkdir()
        holes = np.where(face, 4.2e12, 1.0e5)
        import_field(
            _write_3d_tcad_tdr(tmp_path / f"{name}.tdr", hole_density=holes),
            my_d,
            folder,
        )
        assert json.loads((folder / "node.json").read_text())["solved"][
            "undepleted"
        ] == [-100.0]
        layer = json.loads((folder / "-100.0V.undepleted.json").read_text())
        # each face holds four of the eight node volumes of 125 um^3: half of
        # the cube over its 100 um^2, and the two faces add up to its 10 um
        assert layer["undepleted_width_um"] == pytest.approx(5.0, rel=1e-9)
        widths_um.append(layer["undepleted_width_um"])
        width_cm = 5.0e-4
        assert layer["specific_resistance_ohm_cm2"] == pytest.approx(
            rho * width_cm, rel=1e-9
        )
        assert layer["specific_capacitance_pF"] == pytest.approx(
            1e12 * epsilon / width_cm, rel=1e-9
        )
        assert field_circuit(folder, my_d)[2] == (
            pytest.approx(rho * width_cm / area_cm2, rel=1e-9),
            pytest.approx(epsilon / width_cm * area_cm2, rel=1e-9),
        )
        assert field_circuit(folder, my_d)[2] == (
            pytest.approx(1.65119e6, rel=1e-5),
            pytest.approx(2.10730e-15, rel=1e-5),
        )
    assert sum(widths_um) == pytest.approx(10.0, rel=1e-9)

    depleted = tmp_path / "depleted"
    depleted.mkdir()
    import_field(_write_3d_tcad_tdr(tmp_path / "depleted.tdr"), my_d, depleted)
    assert field_circuit(depleted, my_d)[2] is None

    back = tmp_path / "back"
    my_d.device_dict["undepleted_resistance_ohm"] = 1.0e3
    my_d.device_dict["undepleted_capacitance_pF"] = 2.0
    (back / "-100.0V.undepleted.json").unlink()
    assert field_circuit(back, my_d)[2] is None
    _, values = device_circuit(my_d, ["top"], None)
    assert values["undepleted_layer"] == {
        "ohm": 1.0e3,
        "farad": 2.0e-12,
        "from": "device file",
    }


@pytest.mark.devsim
def test_a_3d_import_whose_node_volumes_do_not_fill_its_tetrahedra_is_refused(
    tmp_path: Path,
) -> None:
    """The five tetrahedra of the cube give node volumes that add up to 1666.67
    um^3, the cube is 1000 um^3: its undepleted bulk would be 5/3 too wide, and
    the import is refused naming the region and both volumes, publishing nothing."""
    from raser.core.field.tcad import import_field

    my_d = _synthetic_tcad_detector(tmp_path, 3)
    folder = tmp_path / "field"
    folder.mkdir()
    holes = np.where(np.arange(8) < 4, 4.2e12, 1.0e5)
    tdr = _write_3d_tcad_tdr(
        tmp_path / "five.tdr",
        hole_density=holes,
        tetrahedra=FIVE_TETRAHEDRA,
        bottom=FIVE_BOTTOM,
    )
    with pytest.raises(
        ValueError,
        match=r"the node volumes of the region silicon add up to 1666\.67 um\^3, its tetrahedra to 1000 um\^3",
    ):
        import_field(tdr, my_d, folder)
    assert list(folder.iterdir()) == []


@pytest.mark.devsim
def test_the_undepleted_faces_of_an_imported_2d_field_add_up_to_its_thickness(
    tmp_path: Path,
) -> None:
    """The 20 um x 10 um rectangle of two right triangles, whose node volumes
    are exact: the undepleted front face (depth 0) and back face (depth
    20 um) each hold half of it, 10 um of width over the 10 um span, and the
    two add up to the 20 um of the device."""
    import json

    from raser.core.field.tcad import import_field

    my_d = _synthetic_tcad_detector(tmp_path, 2)
    widths_um = []
    for name, depth_um in (("front", 0.0), ("back", 20.0)):
        folder = tmp_path / name
        folder.mkdir()
        holes = np.where(np.array([0.0, 20.0, 0.0, 20.0]) == depth_um, 4.2e12, 1.0e5)
        tdr = _write_2d_tcad_tdr(
            tmp_path / f"{name}.tdr", with_oxide=False, hole_density=holes
        )
        import_field(tdr, my_d, folder)
        layer = json.loads((folder / "-100.0V.undepleted.json").read_text())
        widths_um.append(layer["undepleted_width_um"])
    assert widths_um == [pytest.approx(10.0, rel=1e-9), pytest.approx(10.0, rel=1e-9)]


@pytest.mark.devsim
@pytest.mark.parametrize(
    ("data", "refusal"),
    [
        (
            {"mobilities": (1400.0, np.nan)},
            r"dataset hMobility in region silicon of .* contains non-finite values",
        ),
        (
            {"mobilities": (0.0, 0.0)},
            r"2 nodes of the undepleted bulk have a conductivity that is not finite and positive \(first: 0\.0",
        ),
        (
            {"mobilities": (0.14, 0.045), "mobility_unit": "m^2*V^-1*s^-1"},
            r"dataset eMobility in region silicon of .* has unit 'm\^2\*V\^-1\*s\^-1': expected 'cm\^2\*V\^-1\*s\^-1'",
        ),
    ],
    ids=["nan-hole-mobility", "zero-mobilities", "mobility-in-m2"],
)
def test_an_import_whose_carriers_give_no_resistance_publishes_no_node(
    tmp_path: Path, data: dict, refusal: str
) -> None:
    """The 2D rectangle of the test above with its front face undepleted
    (W = 10 um, R = 3.302e6 Ohm in the readout with 1400 and 450 cm^2/(V s)),
    and mobilities that give no resistance: NaN, zero, or in m^2/(V s). The
    import is refused and the folder holds no node.json, no undepleted bulk
    and no left-over staging."""
    from raser.core.field.tcad import import_field

    my_d = _synthetic_tcad_detector(tmp_path, 2)
    folder = tmp_path / "field"
    folder.mkdir()
    holes = np.where(np.array([0.0, 20.0, 0.0, 20.0]) == 0.0, 4.2e12, 1.0e5)
    tdr = _write_2d_tcad_tdr(
        tmp_path / "bad.tdr", with_oxide=False, hole_density=holes, **data
    )
    with pytest.raises(ValueError, match=refusal):
        import_field(tdr, my_d, folder)
    assert list(folder.iterdir()) == []


@pytest.mark.devsim
@pytest.mark.parametrize("left_out", ["eDensity", "DopingConcentration", "hMobility"])
def test_an_import_whose_silicon_lacks_a_carrier_dataset_names_it(
    tmp_path: Path, left_out: str
) -> None:
    """Whichever of the five carrier datasets the silicon lacks is named with
    its region before anything is saved, and the error says that the paired
    undepleted R and C of a device do not stand in for it."""
    from raser.core.field.tcad import import_field

    my_d = _synthetic_tcad_detector(tmp_path, 2)
    folder = tmp_path / "field"
    folder.mkdir()
    tdr = _write_2d_tcad_tdr(
        tmp_path / "lacking.tdr", with_oxide=False, left_out=(left_out,)
    )
    with pytest.raises(
        ValueError,
        match=rf"the region silicon of .* holds no {left_out}: .*replaces only the undepleted bulk of its readout",
    ):
        import_field(tdr, my_d, folder)
    assert list(folder.iterdir()) == []


def _second_bulk_tdr(path: Path, material: str, left_out: tuple[str, ...]) -> Path:
    """Two bulk regions side by side, the right one of `material` lacking
    the carrier datasets `left_out`."""
    import h5py

    tdr = _write_2d_tcad_tdr(path, with_oxide=False, with_second_bulk=True)
    with h5py.File(tdr, "r+") as source:
        geometry = source["collection/geometry_0"]
        geometry["region_1"].attrs["material"] = np.bytes_(material)
        state = geometry["state_0"]
        for key in list(state):
            dataset = state[key]
            if (
                dataset.attrs["region"] == 1
                and dataset.attrs["name"].decode() in left_out
            ):
                del state[key]
    return tdr


@pytest.mark.devsim
def test_a_silicon_region_without_any_carrier_dataset_is_named_not_dropped(
    tmp_path: Path,
) -> None:
    """A silicon region lacking all five carrier datasets is refused by name,
    with all five, beside a complete one: it is not left out of the saved
    field and the undepleted bulk. An existing node stays as it was."""
    import hashlib

    from raser.core.field.tcad import CARRIERS
    from raser.core.field.tcad import import_field

    my_d = _synthetic_tcad_detector(tmp_path, 2)
    folder = tmp_path / "field"
    folder.mkdir()
    import_field(_second_bulk_tdr(tmp_path / "whole.tdr", "Silicon", ()), my_d, folder)

    def files() -> dict[str, str]:
        return {
            path.relative_to(folder).as_posix(): hashlib.sha256(
                path.read_bytes()
            ).hexdigest()
            for path in sorted(folder.rglob("*"))
            if path.is_file()
        }

    before = files()
    assert "Potential_-100V.pkl" in before
    with pytest.raises(
        ValueError,
        match=r"the region bulk_right of .* holds no eDensity, hDensity, DopingConcentration, eMobility, hMobility: ",
    ):
        import_field(
            _second_bulk_tdr(tmp_path / "bare.tdr", "Silicon", CARRIERS), my_d, folder
        )
    assert files() == before

    fresh = tmp_path / "fresh"
    fresh.mkdir()
    with pytest.raises(
        ValueError, match=r"the region silicon of .* holds no eDensity, hDensity, "
    ):
        import_field(
            _write_2d_tcad_tdr(
                tmp_path / "lone.tdr", with_oxide=False, left_out=CARRIERS
            ),
            my_d,
            fresh,
        )
    assert list(fresh.iterdir()) == []


@pytest.mark.devsim
@pytest.mark.parametrize("material", ["Oxide", "Air", "air"])
def test_a_region_that_is_no_semiconductor_needs_no_carrier_dataset(
    tmp_path: Path, material: str
) -> None:
    """A region of oxide or air without carrier datasets beside a complete
    silicon is imported: only the silicon is saved."""
    import pickle

    from raser.core.field.tcad import CARRIERS
    from raser.core.field.tcad import import_field

    my_d = _synthetic_tcad_detector(tmp_path, 2)
    folder = tmp_path / "field"
    folder.mkdir()
    import_field(
        _second_bulk_tdr(tmp_path / "side.tdr", material, CARRIERS), my_d, folder
    )
    points = pickle.loads((folder / "Potential_-100V.pkl").read_bytes())["points"]
    assert np.ptp(points, axis=0) * 1e4 == pytest.approx([10.0, 10.0])


def _synthetic_tcad_detector(tmp_path: Path, dimension: int):
    import json

    from raser.core.device.build_device import Detector

    layout = (
        {"det_model": "strip", "electrodes": "strip", "p_x": 10.0, "read_ele_num": 1}
        if dimension == 2
        else {
            "det_model": "pixel",
            "electrodes": "pixel",
            "p_x": 10.0,
            "p_y": 10.0,
            "x_ele_num": 1,
            "y_ele_num": 1,
        }
    )
    config = {
        "det_name": f"synthetic_tcad_{dimension}d",
        **layout,
        "material": "Si",
        "l_x": 10.0,
        "l_y": 10.0,
        "l_z": 20.0 if dimension == 2 else 10.0,
        "bias": {"electrode": "bot", "voltage": -100.0},
        "temperature": 300.0,
        "default_dimension": dimension,
        "read_out_contact": [{"x_span": 0, "y_span": 0, "name": "top"}],
        "mesh": {"tcad_mesh": {"file": "synthetic.tdr"}},
    }
    device_path = tmp_path / f"synthetic_tcad_{dimension}d.json"
    device_path.write_text(json.dumps(config))
    return Detector(str(device_path), config)


@pytest.mark.devsim
@pytest.mark.parametrize("unit", ["s^-1", "1/s"])
def test_tcad_import_reads_validated_custom_trapping_rates_in_2d(
    tmp_path: Path, unit: str
) -> None:
    import json
    import pickle

    from raser.core.current.drift import surviving
    from raser.core.current.trapping import Trapping
    from raser.core.field.devsim_field import DevsimField
    from raser.core.field.tcad import import_field

    tdr = _write_2d_tcad_tdr(
        tmp_path / "custom_trap.tdr",
        extra_datasets=[
            {
                "name": "TrappingRate_n",
                "region": 0,
                "values": np.full(4, 1.5e8),
                "unit": unit,
                "conversion_factor": 2.0,
            },
            {
                "name": "TrappingRate_p",
                "region": 0,
                "values": np.full(4, 2.5e8),
                "unit": unit,
                "conversion_factor": 2.0,
            },
        ],
    )
    folder = tmp_path / "field"
    folder.mkdir()
    my_d = _synthetic_tcad_detector(tmp_path, 2)

    bias = import_field(tdr, my_d, folder)

    assert bias == -100.0
    record = json.loads((folder / "node.json").read_text())
    assert record["trapping"]["by_bias"]["-100"] == {"available": True, "source": "tdr"}
    assert (folder / "plots" / "trapping_rate_-100V.png").is_file()

    stored_n = pickle.loads((folder / "TrappingRate_n_-100V.pkl").read_bytes())
    stored_p = pickle.loads((folder / "TrappingRate_p_-100V.pkl").read_bytes())
    assert stored_n["values"] == pytest.approx(np.full(4, 3.0e8))
    assert stored_p["values"] == pytest.approx(np.full(4, 5.0e8))

    field = DevsimField(
        my_d.det_name, -100.0, my_d.read_out_contact, field_directory=folder
    )
    assert field.has_trapping is True
    assert field.get_trap_e(5.0, 0.0, 10.0) == pytest.approx(3.0e8)
    assert field.get_trap_h(5.0, 0.0, 10.0) == pytest.approx(5.0e8)

    path = np.array([[5.0, 0.0, 5.0, 0.0], [5.0, 0.0, 15.0, 1.0e-9]])
    decay = 3.0e8 * 1.0e-9
    assert surviving(path, -100.0, field, Trapping(trap=True))[0] == pytest.approx(
        -100.0 * (-np.expm1(-decay) / decay)
    )


@pytest.mark.devsim
@pytest.mark.parametrize(
    ("extra", "with_second_bulk", "pattern"),
    [
        (
            [
                {
                    "name": "TrappingRate_n",
                    "region": 0,
                    "values": np.full(4, 1.0e8),
                    "unit": "cm^-3*s^-1",
                },
                {
                    "name": "TrappingRate_p",
                    "region": 0,
                    "values": np.full(4, 1.0e8),
                    "unit": "cm^-3*s^-1",
                },
            ],
            False,
            r"has unit 'cm\^-3\*s\^-1': expected 's\^-1' or '1/s'",
        ),
        (
            [
                {
                    "name": "TrappingRate_n",
                    "region": 0,
                    "values": np.full(4, 1.0e8),
                    "unit": None,
                },
                {
                    "name": "TrappingRate_p",
                    "region": 0,
                    "values": np.full(4, 1.0e8),
                    "unit": "s^-1",
                },
            ],
            False,
            r"has unit None: expected 's\^-1' or '1/s'",
        ),
        (
            [
                {
                    "name": "TrappingRate_n",
                    "region": 0,
                    "values": np.array([1.0e8, -1.0, 0.0, 2.0e8]),
                    "unit": "s^-1",
                },
                {
                    "name": "TrappingRate_p",
                    "region": 0,
                    "values": np.full(4, 1.0e8),
                    "unit": "s^-1",
                },
            ],
            False,
            "must be non-negative",
        ),
        (
            [
                {
                    "name": "TrappingRate_n",
                    "region": 0,
                    "values": np.array([1.0e8, np.nan, 0.0, 2.0e8]),
                    "unit": "s^-1",
                },
                {
                    "name": "TrappingRate_p",
                    "region": 0,
                    "values": np.full(4, 1.0e8),
                    "unit": "s^-1",
                },
            ],
            False,
            "non-finite",
        ),
        (
            [
                {
                    "name": "TrappingRate_n",
                    "region": 0,
                    "values": np.full(4, 1.0e8),
                    "unit": "s^-1",
                    "conversion_factor": 0.0,
                },
                {
                    "name": "TrappingRate_p",
                    "region": 0,
                    "values": np.full(4, 1.0e8),
                    "unit": "s^-1",
                },
            ],
            False,
            "invalid conversion factor",
        ),
        (
            [
                {
                    "name": "TrappingRate_n",
                    "region": 0,
                    "values": np.full(4, 1.0e8),
                    "unit": "s^-1",
                },
            ],
            False,
            "incomplete custom trapping rates.*TrappingRate_p",
        ),
        (
            [
                {
                    "name": "TrappingRate_n",
                    "region": 0,
                    "values": np.full(4, 1.0e8),
                    "unit": "s^-1",
                },
                {
                    "name": "TrappingRate_p",
                    "region": 0,
                    "values": np.full(4, 1.0e8),
                    "unit": "s^-1",
                },
            ],
            True,
            "incomplete custom trapping rates.*bulk_right:TrappingRate_n",
        ),
        (
            [
                {
                    "name": "TrappingRate_n",
                    "region": 0,
                    "values": np.full(4, 1.0e8),
                    "unit": "s^-1",
                    "nrows": 1.5,
                },
                {
                    "name": "TrappingRate_p",
                    "region": 0,
                    "values": np.full(4, 1.0e8),
                    "unit": "s^-1",
                },
            ],
            False,
            "integer number of rows",
        ),
        (
            [
                {
                    "name": "TrappingRate_n",
                    "region": 0,
                    "values": np.full(4, 1.0e8),
                    "unit": "s^-1",
                    "conversion_factor": True,
                },
                {
                    "name": "TrappingRate_p",
                    "region": 0,
                    "values": np.full(4, 1.0e8),
                    "unit": "s^-1",
                },
            ],
            False,
            "conversion factor",
        ),
        (
            [
                {
                    "name": "TrappingRate_n",
                    "region": 0,
                    "values": np.array([1.0e8, -1.0e-300, 1.0e8, 1.0e8]),
                    "unit": "s^-1",
                    "conversion_factor": 1.0e-100,
                },
                {
                    "name": "TrappingRate_p",
                    "region": 0,
                    "values": np.full(4, 1.0e8),
                    "unit": "s^-1",
                },
            ],
            False,
            "must be non-negative",
        ),
        (
            [
                {
                    "name": "TrappingRate_n",
                    "region": 0,
                    "values": np.full(4, 1.0e8),
                    "unit": "s^-1",
                    "location_type": 4,
                },
                {
                    "name": "TrappingRate_p",
                    "region": 0,
                    "values": np.full(4, 1.0e8),
                    "unit": "s^-1",
                },
            ],
            False,
            "is not scalar nodal data",
        ),
    ],
)
def test_tcad_import_rejects_invalid_or_partial_custom_trapping_rates(
    tmp_path: Path, extra: list[dict], with_second_bulk: bool, pattern: str
) -> None:
    from raser.core.field.tcad import import_field

    tdr = _write_2d_tcad_tdr(
        tmp_path / "bad_trap.tdr",
        extra_datasets=extra,
        with_second_bulk=with_second_bulk,
    )
    folder = tmp_path / "field"
    folder.mkdir()

    with pytest.raises(ValueError, match=pattern):
        import_field(tdr, _synthetic_tcad_detector(tmp_path, 2), folder)
    assert not (folder / "TrappingRate_n_-100V.pkl").exists()
    assert not (folder / "TrappingRate_p_-100V.pkl").exists()


@pytest.mark.devsim
def test_tcad_import_without_custom_trapping_ignores_recombination_and_lifetime_and_blocks_downstream_trapping(
    tmp_path: Path,
) -> None:
    import json

    from raser.core.current.drift import surviving
    from raser.core.current.trapping import Trapping
    from raser.core.field.devsim_field import DevsimField
    from raser.core.field.tcad import import_field

    # Deliberately omit SpaceCharge, and include negative/large recombination rates plus lifetimes.
    tdr = _write_2d_tcad_tdr(
        tmp_path / "standard_unirradiated.tdr",
        extra_datasets=[
            {
                "name": "eGapStatesRecombination",
                "region": 0,
                "values": np.array([-1.0e14, -5.0e13, 1.0e15, 2.0e15]),
                "unit": "cm^-3*s^-1",
            },
            {
                "name": "hGapStatesRecombination",
                "region": 0,
                "values": np.array([-2.0e14, -1.0e13, 3.0e15, 4.0e15]),
                "unit": "cm^-3*s^-1",
            },
            {
                "name": "eLifetime",
                "region": 0,
                "values": np.full(4, 1.0e-8),
                "unit": "s",
            },
            {
                "name": "hLifetime",
                "region": 0,
                "values": np.full(4, 2.0e-8),
                "unit": "s",
            },
        ],
    )
    folder = tmp_path / "field"
    folder.mkdir()
    my_d = _synthetic_tcad_detector(tmp_path, 2)

    bias = import_field(tdr, my_d, folder)

    assert bias == -100.0
    record = json.loads((folder / "node.json").read_text())
    assert record["trapping"]["by_bias"]["-100"] == {
        "available": False,
        "source": "none",
    }
    assert not (folder / "TrappingRate_n_-100V.pkl").exists()
    assert not (folder / "TrappingRate_p_-100V.pkl").exists()
    assert not (folder / "plots" / "trapping_rate_-100V.png").exists()

    field = DevsimField(
        my_d.det_name, -100.0, my_d.read_out_contact, field_directory=folder
    )
    assert field.has_trapping is False
    assert field.get_e_field(5.0, 0.0, 10.0)[2] == pytest.approx(5.0e4)

    path = np.array([[5.0, 0.0, 5.0, 0.0], [5.0, 0.0, 15.0, 1.0e-9]])
    assert surviving(path, -100.0, field, Trapping(trap=False)) == pytest.approx(
        [-100.0]
    )

    with pytest.raises(ValueError, match="has no electron trapping rate"):
        field.get_trap_e(5.0, 0.0, 10.0)
    with pytest.raises(ValueError, match="has no hole trapping rate"):
        field.get_trap_h(5.0, 0.0, 10.0)
    with pytest.raises(ValueError, match="has no electron trapping rate"):
        surviving(path, -100.0, field, Trapping(trap=True))


@pytest.mark.devsim
def test_tcad_import_explicit_lifetime_mode_computes_inverse_lifetime_in_2d(
    tmp_path: Path,
) -> None:
    import json
    import pickle

    from raser.core.field.devsim_field import DevsimField
    from raser.core.field.tcad import import_field

    tdr = _write_2d_tcad_tdr(
        tmp_path / "lifetime.tdr",
        extra_datasets=[
            {
                "name": "eLifetime",
                "region": 0,
                "values": np.full(4, 2.0),
                "unit": "s",
                "conversion_factor": 1.0e-9,
            },
            {
                "name": "hLifetime",
                "region": 0,
                "values": np.full(4, 5.0),
                "unit": "s",
                "conversion_factor": 1.0e-9,
            },
        ],
    )
    folder = tmp_path / "field"
    folder.mkdir()
    my_d = _synthetic_tcad_detector(tmp_path, 2)

    bias = import_field(tdr, my_d, folder, trapping="lifetime")

    assert bias == -100.0
    record = json.loads((folder / "node.json").read_text())
    assert record["trapping"]["by_bias"]["-100"] == {
        "available": True,
        "source": "lifetime",
    }
    assert (folder / "plots" / "trapping_rate_-100V.png").is_file()

    stored_n = pickle.loads((folder / "TrappingRate_n_-100V.pkl").read_bytes())
    stored_p = pickle.loads((folder / "TrappingRate_p_-100V.pkl").read_bytes())
    assert stored_n["values"] == pytest.approx(np.full(4, 5.0e8))
    assert stored_p["values"] == pytest.approx(np.full(4, 2.0e8))

    field = DevsimField(
        my_d.det_name, -100.0, my_d.read_out_contact, field_directory=folder
    )
    assert field.get_trap_e(5.0, 0.0, 10.0) == pytest.approx(5.0e8)
    assert field.get_trap_h(5.0, 0.0, 10.0) == pytest.approx(2.0e8)


@pytest.mark.devsim
@pytest.mark.parametrize(
    ("extra", "pattern"),
    [
        ([], "missing silicon:eLifetime, silicon:hLifetime"),
        (
            [
                {
                    "name": "eLifetime",
                    "region": 0,
                    "values": np.full(4, 1.0e-8),
                    "unit": "s",
                }
            ],
            "missing silicon:hLifetime",
        ),
        (
            [
                {
                    "name": "eLifetime",
                    "region": 0,
                    "values": np.full(4, 10.0),
                    "unit": "ns",
                },
                {
                    "name": "hLifetime",
                    "region": 0,
                    "values": np.full(4, 1.0e-8),
                    "unit": "s",
                },
            ],
            "has unit 'ns': expected 's'",
        ),
        (
            [
                {
                    "name": "eLifetime",
                    "region": 0,
                    "values": np.full(4, 1.0e-8),
                    "unit": None,
                },
                {
                    "name": "hLifetime",
                    "region": 0,
                    "values": np.full(4, 1.0e-8),
                    "unit": "s",
                },
            ],
            "has unit None: expected 's'",
        ),
        (
            [
                {
                    "name": "eLifetime",
                    "region": 0,
                    "values": np.array([1e-8, 0.0, 1e-8, 1e-8]),
                    "unit": "s",
                },
                {
                    "name": "hLifetime",
                    "region": 0,
                    "values": np.full(4, 1.0e-8),
                    "unit": "s",
                },
            ],
            "must be strictly positive",
        ),
        (
            [
                {
                    "name": "eLifetime",
                    "region": 0,
                    "values": np.array([1e-8, -1e-9, 1e-8, 1e-8]),
                    "unit": "s",
                },
                {
                    "name": "hLifetime",
                    "region": 0,
                    "values": np.full(4, 1.0e-8),
                    "unit": "s",
                },
            ],
            "must be strictly positive",
        ),
        (
            [
                {
                    "name": "eLifetime",
                    "region": 0,
                    "values": np.array([1e-8, np.nan, 1e-8, 1e-8]),
                    "unit": "s",
                },
                {
                    "name": "hLifetime",
                    "region": 0,
                    "values": np.full(4, 1.0e-8),
                    "unit": "s",
                },
            ],
            "non-finite",
        ),
    ],
)
def test_tcad_import_lifetime_mode_rejects_missing_wrong_unit_or_non_positive_lifetimes(
    tmp_path: Path, extra: list[dict], pattern: str
) -> None:
    from raser.core.field.tcad import import_field

    tdr = _write_2d_tcad_tdr(tmp_path / "bad_lifetime.tdr", extra_datasets=extra)
    folder = tmp_path / "field"
    folder.mkdir()

    with pytest.raises(ValueError, match=pattern):
        import_field(
            tdr, _synthetic_tcad_detector(tmp_path, 2), folder, trapping="lifetime"
        )


@pytest.mark.devsim
@pytest.mark.parametrize("mode", ["none", "tdr", "lifetime"])
def test_tcad_import_3d_trapping_modes_end_to_end(tmp_path: Path, mode: str) -> None:
    import json

    from raser.core.field.devsim_field import DevsimField
    from raser.core.field.tcad import import_field

    extra: list[dict] = []
    if mode == "tdr":
        extra = [
            {
                "name": "TrappingRate_n",
                "region": 0,
                "values": np.full(8, 4.0e8),
                "unit": "s^-1",
            },
            {
                "name": "TrappingRate_p",
                "region": 0,
                "values": np.full(8, 6.0e8),
                "unit": "s^-1",
            },
        ]
    elif mode == "lifetime":
        extra = [
            {
                "name": "eLifetime",
                "region": 0,
                "values": np.full(8, 2.5e-9),
                "unit": "s",
            },
            {
                "name": "hLifetime",
                "region": 0,
                "values": np.full(8, 5.0e-9),
                "unit": "s",
            },
        ]
    tdr = _write_3d_tcad_tdr(tmp_path / f"cube_{mode}.tdr", extra_datasets=extra)
    folder = tmp_path / f"field_{mode}"
    folder.mkdir()
    my_d = _synthetic_tcad_detector(tmp_path, 3)

    trapping_arg = "lifetime" if mode == "lifetime" else "tdr"
    bias = import_field(tdr, my_d, folder, trapping=trapping_arg)

    for asset in folder.rglob("*.pkl"):
        stored = pickle.loads(asset.read_bytes())
        vertices = np.array(stored["points"])[stored["elements"]]
        assert vertices.shape == (6, 4, 3)
        volumes = np.abs(np.linalg.det(vertices[:, 1:] - vertices[:, :1])) / 6
        assert volumes.sum() == pytest.approx(
            np.prod(np.ptp(stored["points"], axis=0)), rel=1e-12, abs=0
        )
    assert bias == -100.0
    record = json.loads((folder / "node.json").read_text())
    expected_record = {
        "none": {"available": False, "source": "none"},
        "tdr": {"available": True, "source": "tdr"},
        "lifetime": {"available": True, "source": "lifetime"},
    }[mode]
    assert record["trapping"]["by_bias"]["-100"] == expected_record

    field = DevsimField(
        my_d.det_name, -100.0, my_d.read_out_contact, field_directory=folder
    )
    if mode == "none":
        assert not (folder / "TrappingRate_n_-100V.pkl").exists()
        with pytest.raises(ValueError, match="has no electron trapping rate"):
            field.get_trap_e(5.0, 5.0, 5.0)
    elif mode == "tdr":
        assert field.get_trap_e(5.0, 5.0, 5.0) == pytest.approx(4.0e8)
        assert field.get_trap_h(5.0, 5.0, 5.0) == pytest.approx(6.0e8)
    else:
        assert field.get_trap_e(5.0, 5.0, 5.0) == pytest.approx(4.0e8)
        assert field.get_trap_h(5.0, 5.0, 5.0) == pytest.approx(2.0e8)


@pytest.mark.devsim
def test_1d_tcad_milestone_skips_oxide_region_for_electric_field_and_handles_optional_trapping(
    tmp_path: Path,
) -> None:
    import pickle

    import devsim

    from raser.core.field.save_milestone import save_milestone

    devsim.create_1d_mesh(mesh="mos1d")
    devsim.add_1d_mesh_line(mesh="mos1d", pos=0.0, ps=2.5, tag="gate")
    devsim.add_1d_mesh_line(mesh="mos1d", pos=5.0, ps=2.5, tag="iface")
    devsim.add_1d_mesh_line(mesh="mos1d", pos=25.0, ps=5.0, tag="back")
    devsim.add_1d_contact(mesh="mos1d", name="gate", tag="gate", material="metal")
    devsim.add_1d_contact(mesh="mos1d", name="back", tag="back", material="metal")
    devsim.add_1d_interface(mesh="mos1d", name="ox_si", tag="iface")
    devsim.add_1d_region(
        mesh="mos1d", material="Oxide", region="oxide", tag1="gate", tag2="iface"
    )
    devsim.add_1d_region(
        mesh="mos1d", material="Silicon", region="silicon", tag1="iface", tag2="back"
    )
    devsim.finalize_mesh(mesh="mos1d")
    devsim.create_device(mesh="mos1d", device="mos1d")
    try:
        # Oxide has neither DopingConcentration nor ElectricField_0.
        ox_x = np.array(
            devsim.get_node_model_values(device="mos1d", region="oxide", name="x")
        )
        devsim.node_solution(
            device="mos1d", region="oxide", name="ElectrostaticPotential"
        )
        devsim.set_node_values(
            device="mos1d",
            region="oxide",
            name="ElectrostaticPotential",
            values=np.zeros_like(ox_x),
        )

        # Silicon has semiconductor fields and ElectricField_0, but no SpaceCharge or recombination.
        si_x = np.array(
            devsim.get_node_model_values(device="mos1d", region="silicon", name="x")
        )
        for name, values in (
            ("ElectrostaticPotential", -5.0 * (si_x - 5.0)),
            ("DopingConcentration", np.full_like(si_x, -4.2e12)),
            ("eDensity", np.full_like(si_x, 1.0e5)),
            ("hDensity", np.full_like(si_x, 1.0e5)),
            ("ElectricField_0", np.full_like(si_x, 5.0e4)),
        ):
            devsim.node_solution(device="mos1d", region="silicon", name=name)
            devsim.set_node_values(
                device="mos1d", region="silicon", name=name, values=values
            )

        no_trap_dir = tmp_path / "no_trap"
        no_trap_dir.mkdir()
        save_milestone(
            "mos1d",
            -100.0,
            str(no_trap_dir),
            1,
            None,
            False,
            is_tcad=True,
            trapping_rates=None,
        )

        assert (no_trap_dir / "Potential_-100V.pkl").is_file()
        assert (no_trap_dir / "plots" / "electric_field_-100V.png").is_file()
        assert not (no_trap_dir / "TrappingRate_n_-100V.pkl").exists()
        assert not (no_trap_dir / "TrappingRate_p_-100V.pkl").exists()
        assert not (no_trap_dir / "plots" / "trapping_rate_-100V.png").exists()

        with_trap_dir = tmp_path / "with_trap"
        with_trap_dir.mkdir()
        save_milestone(
            "mos1d",
            -100.0,
            str(with_trap_dir),
            1,
            None,
            False,
            is_tcad=True,
            trapping_rates={
                "silicon": (np.full_like(si_x, 1.2e8), np.full_like(si_x, 3.4e8))
            },
        )
        assert (with_trap_dir / "plots" / "trapping_rate_-100V.png").is_file()
        assert pickle.loads((with_trap_dir / "TrappingRate_n_-100V.pkl").read_bytes())[
            "values"
        ] == pytest.approx(np.full_like(si_x, 1.2e8))
        assert pickle.loads((with_trap_dir / "TrappingRate_p_-100V.pkl").read_bytes())[
            "values"
        ] == pytest.approx(np.full_like(si_x, 3.4e8))
    finally:
        _empty_devsim()


@pytest.mark.devsim
def test_two_biases_imported_into_one_folder_keep_their_own_trapping(
    tmp_path: Path,
) -> None:
    import json

    from raser.core.field.devsim_field import DevsimField
    from raser.core.field.tcad import import_field

    my_d = _synthetic_tcad_detector(tmp_path, 2)
    folder = tmp_path / "field"
    folder.mkdir()
    plain = _write_2d_tcad_tdr(tmp_path / "plain.tdr", voltage=-100.0)
    trapped = _write_2d_tcad_tdr(
        tmp_path / "trapped.tdr",
        voltage=-200.0,
        extra_datasets=[
            {
                "name": "TrappingRate_n",
                "region": 0,
                "values": np.full(4, 1.0e8),
                "unit": "s^-1",
            },
            {
                "name": "TrappingRate_p",
                "region": 0,
                "values": np.full(4, 2.0e8),
                "unit": "s^-1",
            },
        ],
    )

    import_field(plain, my_d, folder)
    import_field(trapped, my_d, folder)

    record = json.loads((folder / "node.json").read_text())
    assert record["trapping"]["by_bias"] == {
        "-100": {"available": False, "source": "none"},
        "-200": {"available": True, "source": "tdr"},
    }
    assert not (folder / "TrappingRate_n_-100V.pkl").exists()
    assert (folder / "TrappingRate_n_-200V.pkl").is_file()

    without = DevsimField(
        my_d.det_name, -100.0, my_d.read_out_contact, field_directory=folder
    )
    assert without.has_trapping is False
    with pytest.raises(ValueError, match="has no electron trapping rate"):
        without.get_trap_e(5.0, 0.0, 10.0)

    with_trapping = DevsimField(
        my_d.det_name, -200.0, my_d.read_out_contact, field_directory=folder
    )
    assert with_trapping.get_trap_e(5.0, 0.0, 10.0) == pytest.approx(1.0e8)
    assert with_trapping.get_trap_h(5.0, 0.0, 10.0) == pytest.approx(2.0e8)


@pytest.mark.devsim
def test_a_failed_import_leaves_no_half_written_trapping_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from raser.core.field import tcad

    my_d = _synthetic_tcad_detector(tmp_path, 2)
    folder = tmp_path / "field"
    folder.mkdir()
    tdr = _write_2d_tcad_tdr(
        tmp_path / "trapped.tdr",
        extra_datasets=[
            {
                "name": "TrappingRate_n",
                "region": 0,
                "values": np.full(4, 1.0e8),
                "unit": "s^-1",
            },
            {
                "name": "TrappingRate_p",
                "region": 0,
                "values": np.full(4, 2.0e8),
                "unit": "s^-1",
            },
        ],
    )

    def unavailable(*arguments, **keywords):
        raise RuntimeError("the weighting solver is unavailable")

    monkeypatch.setattr(tcad, "solve_weighting", unavailable)
    with pytest.raises(RuntimeError, match="weighting solver is unavailable"):
        tcad.import_field(tdr, my_d, folder)

    assert not (folder / "TrappingRate_n_-100V.pkl").exists()
    assert not (folder / "TrappingRate_p_-100V.pkl").exists()
    assert not (folder / "node.json").exists()
    assert list(folder.iterdir()) == []


@pytest.mark.devsim
def test_a_failed_publish_restores_the_readable_node(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import errno
    import json
    import math
    import os

    from raser.core.field import tcad
    from raser.core.field.devsim_field import DevsimField

    my_d = _synthetic_tcad_detector(tmp_path, 2)
    folder = tmp_path / "field"
    folder.mkdir()
    plain = _write_2d_tcad_tdr(tmp_path / "plain.tdr")
    trapped = _write_2d_tcad_tdr(
        tmp_path / "trapped.tdr",
        extra_datasets=[
            {
                "name": "TrappingRate_n",
                "region": 0,
                "values": np.full(4, 1.0e8),
                "unit": "s^-1",
            },
            {
                "name": "TrappingRate_p",
                "region": 0,
                "values": np.full(4, 2.0e8),
                "unit": "s^-1",
            },
        ],
    )
    tcad.import_field(plain, my_d, folder)
    before = {
        path.relative_to(folder): path.read_bytes()
        for path in folder.rglob("*")
        if path.is_file()
    }

    real_replace = os.replace
    calls = {"staged": 0}

    def fails_on_the_second_staged_file(source, target):
        source = Path(source)
        if any(part.startswith(".import-") for part in source.parts):
            calls["staged"] += 1
            if calls["staged"] == 2:
                # the old record stays readable until its own atomic replace
                assert (folder / "node.json").read_bytes() == before[Path("node.json")]
                raise OSError(errno.ENOSPC, "No space left on device")
        return real_replace(source, target)

    monkeypatch.setattr(tcad.os, "replace", fails_on_the_second_staged_file)
    with pytest.raises(OSError, match="No space left"):
        tcad.import_field(trapped, my_d, folder)

    after = {
        path.relative_to(folder): path.read_bytes()
        for path in folder.rglob("*")
        if path.is_file()
    }
    assert after == before
    assert not list(folder.glob(".backup-*"))
    assert not list(folder.glob(".import-*"))
    assert not list(folder.glob(".node-*.json"))
    assert json.loads((folder / "node.json").read_text())["trapping"]["by_bias"][
        "-100"
    ] == {
        "available": False,
        "source": "none",
    }

    field = DevsimField(
        my_d.det_name, -100.0, my_d.read_out_contact, field_directory=folder
    )
    assert field.has_trapping is False
    assert math.isfinite(field.get_potential(5.0, 0.0, 10.0))
    with pytest.raises(ValueError, match="has no electron trapping rate"):
        field.get_trap_e(5.0, 0.0, 10.0)


@pytest.mark.devsim
def test_a_failed_rollback_keeps_the_backup_and_names_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import errno
    import os

    from raser.core.field import tcad

    my_d = _synthetic_tcad_detector(tmp_path, 2)
    folder = tmp_path / "field"
    folder.mkdir()
    plain = _write_2d_tcad_tdr(tmp_path / "plain.tdr")
    trapped = _write_2d_tcad_tdr(
        tmp_path / "trapped.tdr",
        extra_datasets=[
            {
                "name": "TrappingRate_n",
                "region": 0,
                "values": np.full(4, 1.0e8),
                "unit": "s^-1",
            },
            {
                "name": "TrappingRate_p",
                "region": 0,
                "values": np.full(4, 2.0e8),
                "unit": "s^-1",
            },
        ],
    )
    tcad.import_field(plain, my_d, folder)
    before = (folder / "node.json").read_bytes()

    real_replace = os.replace

    def fails_when_it_reaches_node_json(source, target):
        if Path(target) == folder / "node.json":
            raise OSError(errno.ENOSPC, "No space left on device")
        return real_replace(source, target)

    monkeypatch.setattr(tcad.os, "replace", fails_when_it_reaches_node_json)
    with pytest.raises(RuntimeError) as raised:
        tcad.import_field(trapped, my_d, folder)

    backups = list(folder.glob(".backup-*"))
    assert len(backups) == 1
    assert str(backups[0]) in str(raised.value)
    # the backup is the only copy that survived the failed rollback
    assert (backups[0] / "node.json").read_bytes() == before
    assert (folder / "node.json").read_bytes() == before
    assert not list(folder.glob(".import-*"))
    assert not list(folder.glob(".node-*.json"))


def test_an_unknown_solver_falls_back_to_the_snapshot_devsim_loaded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from raser.core.field import tcad

    monkeypatch.setattr(
        tcad, "_solver_parameters", lambda: {"direct_solver": "unknown"}
    )
    monkeypatch.setattr(
        tcad, "_INITIAL_SOLVER_PARAMETERS", {"direct_solver": "superlu"}
    )
    calls = []
    monkeypatch.setattr(
        tcad.devsim, "set_parameter", lambda **keywords: calls.append(keywords)
    )

    tcad._restore_solver(tcad._solver_snapshot())

    assert calls == [{"name": "direct_solver", "value": "superlu"}]


@pytest.mark.devsim
def test_an_import_without_a_usable_solver_raises_before_writing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from raser.core.field import tcad

    my_d = _synthetic_tcad_detector(tmp_path, 2)
    folder = tmp_path / "field"
    folder.mkdir()
    tdr = _write_2d_tcad_tdr(tmp_path / "plain.tdr")
    monkeypatch.setattr(
        tcad, "_solver_parameters", lambda: {"direct_solver": "unknown"}
    )
    monkeypatch.setattr(
        tcad, "_INITIAL_SOLVER_PARAMETERS", {"direct_solver": "unknown"}
    )

    with pytest.raises(RuntimeError, match="no usable linear solver"):
        tcad.import_field(tdr, my_d, folder)

    assert list(folder.iterdir()) == []


@pytest.mark.devsim
def test_two_imports_after_a_reset_use_the_solver_devsim_loaded(
    tmp_path: Path,
) -> None:
    import devsim

    from raser.core.field import tcad

    my_d = _synthetic_tcad_detector(tmp_path, 2)
    folder = tmp_path / "field"
    folder.mkdir()
    loaded = tcad._INITIAL_SOLVER_PARAMETERS["direct_solver"]
    assert loaded not in (None, "unknown")

    devsim.reset_devsim()
    tcad.import_field(
        _write_2d_tcad_tdr(tmp_path / "first.tdr", voltage=-100.0), my_d, folder
    )
    devsim.reset_devsim()
    tcad.import_field(
        _write_2d_tcad_tdr(tmp_path / "second.tdr", voltage=-200.0), my_d, folder
    )

    assert devsim.get_parameter(name="direct_solver") == loaded
    assert len(list(folder.glob("weightingfield/top/Potential_*.pkl"))) == 2


@pytest.mark.devsim
def test_reimporting_without_trapping_drops_the_old_files_and_plot(
    tmp_path: Path,
) -> None:
    import json

    from raser.core.field.tcad import import_field

    my_d = _synthetic_tcad_detector(tmp_path, 2)
    folder = tmp_path / "field"
    folder.mkdir()
    trapped = _write_2d_tcad_tdr(
        tmp_path / "trapped.tdr",
        extra_datasets=[
            {
                "name": "TrappingRate_n",
                "region": 0,
                "values": np.full(4, 1.0e8),
                "unit": "s^-1",
            },
            {
                "name": "TrappingRate_p",
                "region": 0,
                "values": np.full(4, 2.0e8),
                "unit": "s^-1",
            },
        ],
    )
    plain = _write_2d_tcad_tdr(tmp_path / "plain.tdr")

    import_field(trapped, my_d, folder)
    assert (folder / "TrappingRate_n_-100V.pkl").is_file()
    assert (folder / "plots" / "trapping_rate_-100V.png").is_file()
    assert (folder / "plots" / "trapping_rate_-100V.pdf").is_file()

    import_field(plain, my_d, folder)

    assert not (folder / "TrappingRate_n_-100V.pkl").exists()
    assert not (folder / "TrappingRate_p_-100V.pkl").exists()
    assert not (folder / "plots" / "trapping_rate_-100V.png").exists()
    assert not (folder / "plots" / "trapping_rate_-100V.pdf").exists()
    record = json.loads((folder / "node.json").read_text())
    assert record["trapping"]["by_bias"]["-100"] == {
        "available": False,
        "source": "none",
    }


@pytest.mark.devsim
def test_consecutive_imports_in_one_process_restore_the_global_solver(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json

    import devsim

    from raser.core.field import tcad
    from raser.core.field.tcad import import_field

    # the reset an environment without a remembered solver leaves: without a
    # fix the second import of the process solves with "unknown"
    real_reset = devsim.reset_devsim

    def reset_without_a_solver():
        real_reset()
        devsim.set_parameter(name="direct_solver", value="unknown")

    monkeypatch.setattr(tcad.devsim, "reset_devsim", reset_without_a_solver)
    my_d = _synthetic_tcad_detector(tmp_path, 2)

    # several biases in one node
    folder = tmp_path / "multi"
    folder.mkdir()
    import_field(
        _write_2d_tcad_tdr(tmp_path / "first.tdr", voltage=-100.0), my_d, folder
    )
    import_field(
        _write_2d_tcad_tdr(tmp_path / "second.tdr", voltage=-200.0), my_d, folder
    )
    assert devsim.get_parameter(name="direct_solver") != "unknown"
    record = json.loads((folder / "node.json").read_text())
    assert record["trapping"]["by_bias"] == {
        "-100": {"available": False, "source": "none"},
        "-200": {"available": False, "source": "none"},
    }

    # a re-import without trapping rates drops the files of the bias
    folder = tmp_path / "reimport"
    folder.mkdir()
    trapped = _write_2d_tcad_tdr(
        tmp_path / "trapped.tdr",
        extra_datasets=[
            {
                "name": "TrappingRate_n",
                "region": 0,
                "values": np.full(4, 1.0e8),
                "unit": "s^-1",
            },
            {
                "name": "TrappingRate_p",
                "region": 0,
                "values": np.full(4, 2.0e8),
                "unit": "s^-1",
            },
        ],
    )
    import_field(trapped, my_d, folder)
    import_field(_write_2d_tcad_tdr(tmp_path / "plain.tdr"), my_d, folder)
    assert devsim.get_parameter(name="direct_solver") != "unknown"
    assert not (folder / "TrappingRate_n_-100V.pkl").exists()

    # a 3D import in both coordinate directions
    my_d3 = _synthetic_tcad_detector(tmp_path, 3)
    cube = _write_3d_tcad_tdr(tmp_path / "cube.tdr")
    for flip in (False, True):
        folder = tmp_path / f"three-{flip}"
        folder.mkdir()
        import_field(cube, my_d3, folder, flip=flip)
        assert devsim.get_parameter(name="direct_solver") != "unknown"
        assert list(folder.glob("weightingfield/*/Potential_-100V.pkl"))


def test_a_repeated_dataset_name_in_one_region_is_refused(tmp_path: Path) -> None:
    from raser.core.field.tdr_reader import read_dataset_metadata

    tdr = _write_2d_tcad_tdr(
        tmp_path / "repeated.tdr",
        extra_datasets=[
            {
                "name": "TrappingRate_n",
                "region": 0,
                "values": np.full(4, 1.0e8),
                "unit": "s^-1",
            },
            {
                "name": "TrappingRate_n",
                "region": 0,
                "values": np.full(4, 1.0e8),
                "unit": "cm^-3",
            },
        ],
    )

    with pytest.raises(ValueError, match="dataset TrappingRate_n.*is repeated"):
        read_dataset_metadata(tdr)


@pytest.mark.devsim
def test_a_three_dimensional_import_with_flip_stores_one_coordinate_order(
    tmp_path: Path,
) -> None:
    import pickle

    from raser.core.field.tcad import import_field

    extra = [
        {
            "name": "TrappingRate_n",
            "region": 0,
            "values": np.arange(8, dtype=float),
            "unit": "s^-1",
        },
        {
            "name": "TrappingRate_p",
            "region": 0,
            "values": np.arange(8, dtype=float) + 1.0,
            "unit": "s^-1",
        },
    ]
    tdr = _write_3d_tcad_tdr(tmp_path / "cube.tdr", extra_datasets=extra)
    my_d = _synthetic_tcad_detector(tmp_path, 3)
    plain = tmp_path / "plain"
    flipped = tmp_path / "flipped"
    plain.mkdir()
    flipped.mkdir()

    import_field(tdr, my_d, plain, flip=False)
    import_field(tdr, my_d, flipped, flip=True)

    def points(folder: Path, name: str):
        stored = pickle.loads((folder / name).read_bytes())
        return np.asarray(stored["points"], dtype=float)

    trapped = points(flipped, "TrappingRate_n_-100V.pkl")
    for name in (
        "Conductive_-100V.pkl",
        "Potential_-100V.pkl",
        "weightingfield/top/Potential_-100V.pkl",
    ):
        assert np.allclose(trapped, points(flipped, name))
    # the flipped coordinates are those of the plain import reversed
    assert np.allclose(trapped, points(plain, "TrappingRate_n_-100V.pkl")[:, ::-1])


def _write_1d_tcad_tdr(path: Path, *, voltage: float = -100.0) -> Path:
    """A 1D TDR line 20 um long between the contacts top (0) and bot (voltage)."""
    vertices = np.array([(0.0,), (10.0,), (20.0,)], dtype=[("x", "f8")])
    with h5py.File(path, "w") as target:
        geometry = target.create_group("collection").create_group("geometry_0")
        geometry.attrs["dimension"] = 1
        geometry.attrs["number of regions"] = 3
        geometry.create_dataset("vertex", data=vertices)

        bulk = geometry.create_group("region_0")
        bulk.attrs["name"] = np.bytes_("silicon")
        bulk.attrs["material"] = np.bytes_("Silicon")
        bulk.attrs["type"] = 0
        bulk.attrs["number of parts"] = 1
        bulk.create_dataset("elements_0", data=np.array([1, 0, 1, 1, 1, 2]))

        for index, (name, node, held) in enumerate(
            (("top", 0, 0.0), ("bot", 2, voltage)), start=1
        ):
            contact = geometry.create_group(f"region_{index}")
            contact.attrs["name"] = np.bytes_(name)
            contact.attrs["type"] = 1
            contact.attrs["bulk 0"] = 0
            contact.attrs["number of parts"] = 1
            contact.create_dataset("elements_0", data=np.array([0, node]))

        state = geometry.create_group("state_0")
        xs = np.array([0.0, 10.0, 20.0])
        index = 0
        for name, values, unit in (
            ("ElectrostaticPotential", -5.0 * xs, "V"),
            ("DopingConcentration", np.full(3, -4.2e12), "cm^-3"),
            ("eDensity", np.full(3, 1.0e5), "cm^-3"),
            ("hDensity", np.full(3, 1.0e5), "cm^-3"),
            ("eMobility", np.full(3, 1400.0), "cm^2*V^-1*s^-1"),
            ("hMobility", np.full(3, 450.0), "cm^2*V^-1*s^-1"),
            ("ElectricField_0", np.full(3, 5.0e3), "V*cm^-1"),
        ):
            index = _add_nodal_dataset(
                state, index, name=name, region=0, values=values, unit=unit
            )
        for region_index, held in ((1, 0.0), (2, voltage)):
            dataset = state.create_group(f"dataset_{index}")
            dataset.attrs["name"] = np.bytes_("ContactExternalVoltage")
            dataset.attrs["region"] = region_index
            dataset.attrs["structure type"] = 0
            dataset.attrs["location type"] = 4
            dataset.attrs["unit:name"] = np.bytes_("V")
            dataset.create_dataset("values", data=np.array([held]))
            index += 1
    return path


def _synthetic_1d_tcad_detector(tmp_path: Path):
    import json

    from raser.core.device.build_device import Detector

    config = {
        "det_name": "synthetic_tcad_1d",
        "material": "Si",
        "l_x": 10.0,
        "l_y": 10.0,
        "l_z": 20.0,
        "bias": {"electrode": "bot", "voltage": -100.0},
        "temperature": 300.0,
        "default_dimension": 1,
        "read_out_contact": [{"x_span": 0, "y_span": 0, "name": "top"}],
        "mesh": {"tcad_mesh": {"file": "synthetic.tdr"}},
    }
    device_path = tmp_path / "synthetic_tcad_1d.json"
    device_path.write_text(json.dumps(config))
    return Detector(str(device_path), config)


def test_a_one_dimensional_tdr_file_is_read(tmp_path: Path) -> None:
    from raser.core.field.tdr_reader import read_tdr

    tdr = _write_1d_tcad_tdr(tmp_path / "line.tdr")
    data = read_tdr(tdr)

    assert data["dimension"] == 1
    assert data["physical_names"][0] == "silicon"
    assert data["regions"][0]["elements"]["dim"] == 1
    assert data["coordinates"] == pytest.approx(
        [0.0, 0.0, 0.0, 10.0, 0.0, 0.0, 20.0, 0.0, 0.0]
    )


@pytest.mark.devsim
def test_a_one_dimensional_tcad_file_is_imported_and_loaded(tmp_path: Path) -> None:
    from raser.core.field.devsim_field import DevsimField
    from raser.core.field.tcad import import_field

    tdr = _write_1d_tcad_tdr(tmp_path / "line.tdr")
    my_d = _synthetic_1d_tcad_detector(tmp_path)
    folder = tmp_path / "field"
    folder.mkdir()

    bias = import_field(tdr, my_d, folder)

    assert bias == -100.0
    field = DevsimField(
        my_d.det_name, -100.0, my_d.read_out_contact, field_directory=folder
    )
    assert field.axes == ("z",)
    assert field.get_potential(0.0, 0.0, 10.0) == pytest.approx(-50.0)


@pytest.mark.devsim
def test_a_one_dimensional_field_of_two_silicon_regions_is_saved_along_x(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import pickle

    import devsim

    from raser.core.field import save_milestone as module

    devsim.create_1d_mesh(mesh="sandwich")
    devsim.add_1d_mesh_line(mesh="sandwich", pos=0.0, ps=5.0, tag="left")
    devsim.add_1d_mesh_line(mesh="sandwich", pos=10.0, ps=5.0, tag="mid1")
    devsim.add_1d_mesh_line(mesh="sandwich", pos=15.0, ps=5.0, tag="mid2")
    devsim.add_1d_mesh_line(mesh="sandwich", pos=20.0, ps=5.0, tag="right")
    devsim.add_1d_contact(mesh="sandwich", name="left", tag="left", material="metal")
    devsim.add_1d_contact(mesh="sandwich", name="right", tag="right", material="metal")
    devsim.add_1d_interface(mesh="sandwich", name="mid1", tag="mid1")
    devsim.add_1d_interface(mesh="sandwich", name="mid2", tag="mid2")
    devsim.add_1d_region(
        mesh="sandwich",
        material="Silicon",
        region="silicon_left",
        tag1="left",
        tag2="mid1",
    )
    devsim.add_1d_region(
        mesh="sandwich", material="Oxide", region="oxide", tag1="mid1", tag2="mid2"
    )
    devsim.add_1d_region(
        mesh="sandwich",
        material="Silicon",
        region="silicon_right",
        tag1="mid2",
        tag2="right",
    )
    devsim.finalize_mesh(mesh="sandwich")
    devsim.create_device(mesh="sandwich", device="sandwich")
    try:
        rates = {}
        for region in ("silicon_left", "silicon_right"):
            x = np.array(
                devsim.get_node_model_values(device="sandwich", region=region, name="x")
            )
            for name, values in (
                ("ElectrostaticPotential", -10.0 * x),
                ("DopingConcentration", np.full_like(x, -4.2e12)),
                ("eDensity", np.full_like(x, 1.0e5)),
                ("hDensity", np.full_like(x, 1.0e5)),
                ("ElectricField_0", np.full_like(x, 1.0e4)),
            ):
                devsim.node_solution(device="sandwich", region=region, name=name)
                devsim.set_node_values(
                    device="sandwich", region=region, name=name, values=values
                )
            rates[region] = (x * 1.0e6, x * 2.0e6)

        # the later region is read first, as the region list of a TCAD file may
        # give them, and its profile would run back to x = 0 without sorting
        monkeypatch.setattr(
            module,
            "tcad_semiconductor_regions",
            lambda device: ["silicon_right", "silicon_left"],
        )
        folder = tmp_path / "field"
        folder.mkdir()
        module.save_milestone(
            "sandwich",
            -100.0,
            str(folder),
            1,
            None,
            False,
            is_tcad=True,
            trapping_rates=rates,
        )

        stored = pickle.loads((folder / "Potential_-100V.pkl").read_bytes())
        assert np.all(np.diff(stored["points"]) >= 0)
        assert stored["points"][0] == pytest.approx(0.0)
        assert stored["points"][-1] == pytest.approx(20.0e-4)  # cm
        trap_n = pickle.loads((folder / "TrappingRate_n_-100V.pkl").read_bytes())
        assert np.all(np.diff(trap_n["values"]) >= 0)
    finally:
        _empty_devsim()


@pytest.mark.devsim
def test_a_field_without_a_semiconductor_region_is_refused_by_name(
    tmp_path: Path,
) -> None:
    import devsim

    from raser.core.field.save_milestone import save_milestone

    _layer("air_layer", "air")
    try:
        with pytest.raises(ValueError, match="no semiconductor region"):
            save_milestone("air_layer", 0.0, str(tmp_path), 1, None, False)
    finally:
        devsim.delete_device(device="air_layer")
        devsim.delete_mesh(mesh="air_layer")


@pytest.mark.devsim
@pytest.mark.parametrize("material", ["Air", "air"])
def test_an_air_region_is_skipped_whatever_its_case(material: str) -> None:
    import devsim

    from raser.core.field.save_milestone import tcad_semiconductor_regions

    _layer("air_case", material)
    try:
        x = np.array(
            devsim.get_node_model_values(device="air_case", region="layer", name="x")
        )
        devsim.node_solution(
            device="air_case", region="layer", name="DopingConcentration"
        )
        devsim.set_node_values(
            device="air_case",
            region="layer",
            name="DopingConcentration",
            values=np.zeros_like(x),
        )
        assert tcad_semiconductor_regions("air_case") == []
    finally:
        devsim.delete_device(device="air_case")
        devsim.delete_mesh(mesh="air_case")


@pytest.mark.devsim
@pytest.mark.parametrize("material", ["Air", "air"])
def test_an_air_region_with_semiconductor_data_is_refused_by_an_import(
    tmp_path: Path, material: str
) -> None:
    from raser.core.field.tcad import import_field

    my_d = _synthetic_tcad_detector(tmp_path, 2)
    tdr = _write_2d_tcad_tdr(
        tmp_path / "air.tdr",
        with_oxide=False,
        bulk_material=material,
        data_on_every_bulk=True,
    )
    folder = tmp_path / "field"
    folder.mkdir()

    with pytest.raises(ValueError, match="no semiconductor region"):
        import_field(tdr, my_d, folder)
    assert list(folder.iterdir()) == []


@pytest.mark.devsim
def test_tcad_import_and_complete_weighting_apply_assembly_threads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import devsim

    from raser.core.field import tcad

    my_d = _synthetic_tcad_detector(tmp_path, 2)
    tdr = _write_2d_tcad_tdr(tmp_path / "threads.tdr", with_oxide=False)
    folder = tmp_path / "field"
    folder.mkdir()

    seen: list[int] = []
    real_write_weighting = tcad._write_weighting

    def capture_threads(*args, **kwargs):
        seen.append(int(devsim.get_parameter(name="threads_available")))
        return real_write_weighting(*args, **kwargs)

    monkeypatch.setattr(tcad, "_write_weighting", capture_threads)

    tcad.import_field(tdr, my_d, folder, threads=7)
    assert seen == [7]

    # Remove the written weighting file so complete_weighting solves it again.
    for path in (folder / "weightingfield").rglob("*.pkl"):
        path.unlink()
    tcad.complete_weighting(tdr, my_d, folder, threads=5)
    assert seen == [7, 5]


def _without_weighting(folder: Path) -> None:
    """Remove the weighting files of an imported node, so that
    complete_weighting solves them again."""
    for path in (folder / "weightingfield").rglob("*.pkl"):
        path.unlink()


@pytest.mark.devsim
def test_two_completions_in_one_process_leave_the_solver_the_caller_held(
    tmp_path: Path,
) -> None:
    import devsim

    from raser.core.field import tcad

    my_d = _synthetic_tcad_detector(tmp_path, 2)
    tdr = _write_2d_tcad_tdr(tmp_path / "twice.tdr", with_oxide=False)
    folder = tmp_path / "field"
    folder.mkdir()
    try:
        tcad.import_field(tdr, my_d, folder)
        held = tcad._solver_parameters()
        assert held["direct_solver"] not in (None, "unknown")
        (potential,) = folder.glob("weightingfield/top/Potential_*.pkl")
        first = pickle.loads(potential.read_bytes())["values"]

        for _ in range(2):
            _without_weighting(folder)
            tcad.complete_weighting(tdr, my_d, folder)
            # direct_solver and, on a build with UMFPACK, its solver_callback
            assert tcad._solver_parameters() == held
            assert devsim.get_device_list() == ()
            assert pickle.loads(potential.read_bytes())["values"] == pytest.approx(
                first, rel=1e-12, abs=0
            )
    finally:
        _empty_devsim()


@pytest.mark.devsim
def test_a_completion_that_fails_leaves_the_solver_the_caller_held(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import devsim

    from raser.core.field import tcad

    my_d = _synthetic_tcad_detector(tmp_path, 2)
    tdr = _write_2d_tcad_tdr(tmp_path / "fails.tdr", with_oxide=False)
    folder = tmp_path / "field"
    folder.mkdir()
    try:
        tcad.import_field(tdr, my_d, folder)
        held = tcad._solver_parameters()
        _without_weighting(folder)

        def fails(*args, **kwargs):
            raise RuntimeError("the weighting field failed")

        with monkeypatch.context() as patched:
            patched.setattr(tcad, "_write_weighting", fails)
            with pytest.raises(RuntimeError, match="the weighting field failed"):
                tcad.complete_weighting(tdr, my_d, folder)
        assert tcad._solver_parameters() == held
        assert devsim.get_device_list() == ()
        assert not list(folder.glob("weightingfield/top/Potential_*.pkl"))

        # the same process solves the weighting field after the failure
        tcad.complete_weighting(tdr, my_d, folder)
        assert tcad._solver_parameters() == held
        assert len(list(folder.glob("weightingfield/top/Potential_*.pkl"))) == 1
    finally:
        _empty_devsim()


@pytest.mark.devsim
def test_a_completion_without_a_usable_solver_raises_before_writing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from raser.core.field import tcad

    my_d = _synthetic_tcad_detector(tmp_path, 2)
    tdr = _write_2d_tcad_tdr(tmp_path / "plain.tdr", with_oxide=False)
    folder = tmp_path / "field"
    folder.mkdir()
    try:
        tcad.import_field(tdr, my_d, folder)
        _without_weighting(folder)
        before = sorted(path for path in folder.rglob("*") if path.is_file())
        record = (folder / "node.json").read_bytes()
        with monkeypatch.context() as patched:
            patched.setattr(
                tcad, "_solver_parameters", lambda: {"direct_solver": "unknown"}
            )
            patched.setattr(
                tcad, "_INITIAL_SOLVER_PARAMETERS", {"direct_solver": "unknown"}
            )
            with pytest.raises(RuntimeError, match="no usable linear solver"):
                tcad.complete_weighting(tdr, my_d, folder)
        assert sorted(path for path in folder.rglob("*") if path.is_file()) == before
        assert (folder / "node.json").read_bytes() == record
    finally:
        _empty_devsim()


def test_three_tcad_biases_with_distinct_internal_nodes_read_own_net_doping(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Analytic import test (not a measured device): three biases (-100, -200, 0 V)
    share N(z) = -4.2e12 * (1 + (z / 20 um)^2) on 1D meshes with interior nodes at
    10, 5, and 15 um respectively. Loading -200 V at z = 5 um must return -4.4625e12
    regardless of os.listdir order, and removing NetDoping_-200V.pkl must raise
    FileNotFoundError rather than falling back to 0 V (-4.9875e12, +11.76%) or
    -100 V (-4.725e12, +5.88%)."""
    from raser.core.field import devsim_field as loader
    from raser.core.field import tcad as tcad_mod
    from raser.core.field.assets import field_pickle_name, field_pickle_path

    detector = _synthetic_1d_tcad_detector(tmp_path)
    out = tmp_path / "three_biases"
    out.mkdir()
    for voltage, pivot_um in ((-100.0, 10.0), (-200.0, 5.0), (0.0, 15.0)):
        tdr = _write_1d_tcad_tdr(
            tmp_path / f"analytic_{int(voltage)}V.tdr", voltage=voltage
        )
        with h5py.File(tdr, "r+") as handle:
            geo = handle["collection/geometry_0"]
            vertex = geo["vertex"][:]
            vertex[1] = (pivot_um,)
            geo["vertex"][...] = vertex
            xs = vertex["x"]
            for dataset in geo["state_0"].values():
                name = dataset.attrs["name"].decode()
                if name == "DopingConcentration":
                    dataset["values"][...] = -4.2e12 * (1.0 + (xs / 20.0) ** 2)
                elif name == "ElectrostaticPotential":
                    dataset["values"][...] = voltage * xs / 20.0
                elif name == "ElectricField_0":
                    dataset["values"][...] = -voltage / 20e-4
        assert tcad_mod.import_field(tdr, detector, out) == voltage

    real_listdir = os.listdir
    for first_bias in (0.0, -100.0, -200.0):
        first_name = field_pickle_name("NetDoping", first_bias)

        def ordered_listdir(
            path: os.PathLike[str] | str, _first: str = first_name
        ) -> list[str]:
            names = real_listdir(path)
            if Path(path) == out:
                names.sort(key=lambda item: item != _first)
            return names

        monkeypatch.setattr(loader.os, "listdir", ordered_listdir)
        loaded = loader.DevsimField(
            detector.det_name, -200.0, detector.read_out_contact, field_directory=out
        )
        assert Path(loaded._doping_file).name == "NetDoping_-200V.pkl"
        assert loaded.get_potential(0.0, 0.0, 5.0) == pytest.approx(-50.0)
        assert loaded.get_doping(0.0, 0.0, 5.0) == pytest.approx(-4.4625e12)
    monkeypatch.undo()

    # Importing into a folder carrying a stale CLI DEVSIM inputs.settings.imported=None
    # leaves conflicting provenance and must be refused rather than silently reading 0 V.
    mixed = tmp_path / "mixed_provenance"
    mixed.mkdir()
    (mixed / "node.json").write_text(
        json.dumps({"inputs": {"settings": {"umf": False, "imported": None}}}),
        encoding="utf-8",
    )
    for voltage in (0.0, -200.0):
        assert (
            tcad_mod.import_field(
                tmp_path / f"analytic_{int(voltage)}V.tdr", detector, mixed
            )
            == voltage
        )
    with pytest.raises(ValueError, match="conflicting field provenance"):
        loader.DevsimField(
            detector.det_name, -200.0, detector.read_out_contact, field_directory=mixed
        )

    Path(field_pickle_path(out, "NetDoping", -200.0)).unlink()
    assert Path(field_pickle_path(out, "NetDoping", 0.0)).is_file()
    assert Path(field_pickle_path(out, "NetDoping", -100.0)).is_file()
    with pytest.raises(FileNotFoundError, match=r"NetDoping_-200V\.pkl"):
        loader.DevsimField(
            detector.det_name, -200.0, detector.read_out_contact, field_directory=out
        )
