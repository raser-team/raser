"""The weighting field of a strip device whose cross_section has layers on its
front: every layer has its own permittivity, a metal is an electrode on all
its faces, and what is stored is the part in the silicon."""

from __future__ import annotations

import json
import pickle

import numpy as np
import pytest

from raser.core.device.build_device import SOLVER, Detector, device_json
from raser.core.field.assets import field_pickle_path

pytestmark = pytest.mark.devsim

PITCH, DEPTH, WIDTH = 20.0, 30.0, 10.0
NAME, BIAS = "slab", -100.0


def _device(gap: str, over: str | None) -> dict:
    raw = device_json("ATLAS18SS")
    for key in ("layout", "mesh", "doping", "defect"):
        del raw[key]
    layers = [
        {"name": "gap", "material": gap, "thickness_um": 1},
        {
            "name": "metal",
            "material": "Al",
            "thickness_um": 1,
            "width_um": WIDTH,
            "electrode": "top",
        },
    ]
    if over:
        layers.append({"name": "over", "material": over, "thickness_um": 2})
    return raw | {
        "det_name": NAME, "l_x": 9 * PITCH, "l_y": 10000.0, "l_z": DEPTH, "p_x": PITCH, "read_ele_num": 9,
        "area_factor": 1.0, "temperature": 293.0,
        "cross_section": {
            "bulk": {"type": "p", "concentration_cm3": 3e12},
            "implants": [
                {"name": "strip", "type": "n", "concentration_cm3": 1e19,
                 "width_um": 6, "depth_um": 1, "electrode": "top"},
                {"name": "back", "side": "back", "type": "p", "concentration_cm3": 1e15,
                 "depth_um": 1, "electrode": "bot"},
            ],
            "front_layers": layers,
        },
    }  # fmt: skip


def _values(name: str, edge: bool = False) -> np.ndarray:
    import devsim

    read = devsim.get_edge_model_values if edge else devsim.get_node_model_values
    return np.array(read(device=NAME, region=NAME, name=name))


def test_the_flux_of_a_uniform_field_is_that_through_the_layers() -> None:
    import devsim

    from raser.core.field.create_mesh import DevsimMesh
    from raser.core.field.solver_section import _empty_devsim

    try:
        DevsimMesh(Detector("ATLAS18SS", _device("SiO2", "SiO2")), {"weightfield": True},
                   cells_either_side=1).mesh_define(write=False)  # fmt: skip
        for axis in "xy":
            devsim.edge_from_node_model(device=NAME, region=NAME, node_model=axis)
        ends = {
            axis: np.stack([_values(f"{axis}@n{n}", True) for n in (0, 1)]) * 1e4
            for axis in "xy"
        }
        flux = (
            _values("LayerPermittivity", True)
            * _values("EdgeCouple", True)
            * 1e4
            * 11.9
        )
        height = -ends["x"]

        def through(axis: str, at: float, chosen) -> float:
            low, high = np.sort(ends[axis], axis=0)
            return flux[(low < at) & (at < high) & chosen].sum()

        # across a plane between two strips: each layer by its thickness
        air = height.max() - 4
        level = np.isclose(height[0], height[1], atol=1e-9)
        assert through("y", 0.6, level) == pytest.approx(
            11.9 * DEPTH + 3.9 * 4 + 1.0 * air, rel=1e-9
        )
        # up through a plane in each layer: the metal, an electrode, is no part of it
        upright = np.isclose(ends["y"][0], ends["y"][1], atol=1e-9)
        for at, width, permittivity in (
            (-10.1, 3 * PITCH, 11.9),
            (0.51, 3 * PITCH, 3.9),
            (1.51, 3 * (PITCH - WIDTH), 3.9),
            (3.01, 3 * PITCH, 3.9),
            (5.01, 3 * PITCH, 1.0),
        ):
            assert through("x", -at, upright) == pytest.approx(
                width * permittivity, rel=1e-9
            )
    finally:
        _empty_devsim()


def _charges(**at_1_v: float) -> dict:
    """The charge on every contact with those named at 1 V, the others at 0."""
    import devsim

    contacts = devsim.get_contact_list(device=NAME)
    for contact in contacts:
        devsim.set_parameter(
            device=NAME, name=f"{contact}_bias", value=at_1_v.get(contact, 0.0)
        )
    devsim.solve(
        type="dc", absolute_error=1e10, relative_error=1e-9, maximum_iterations=10
    )
    return {
        contact: devsim.get_contact_charge(
            device=NAME, contact=contact, equation="PotentialEquation"
        )
        for contact in contacts
    }


def _capacitances(device: dict, folder, tolerance: float = 0.2) -> tuple[dict, dict]:
    """What RASER stores of the fully depleted device, and the charges with
    the implant of the strip alone at 1 V."""
    from raser.core.field import solver_section

    kwargs = {
        "target": "ATLAS18SS", "cv": False, "wf": True, "irradiation_flux": None, "bias": BIAS,
        "solver": {**SOLVER, "weighting_tolerance": tolerance},
        "_files": {"device": device}, "_field_directory": folder,
    }  # fmt: skip
    folder.mkdir()
    solver_section.build({**kwargs, "wf": False}, write=False)
    points = np.column_stack([_values(axis) for axis in "xy"])
    solver_section._empty_devsim()
    for quantity, voltage in (("Conductive", BIAS), ("NetDoping", 0)):
        with open(field_pickle_path(folder, quantity, voltage), "wb") as stream:
            pickle.dump({"values": np.zeros(len(points)), "points": points,
                         "metadata": {"voltage": voltage, "dimension": 2}}, stream)  # fmt: skip
    try:
        solver_section.main(kwargs)
        implant = _charges(top=1.0)
    finally:
        solver_section._empty_devsim()
    stored = folder / "weightingfield" / "top"
    with open(field_pickle_path(stored, "Potential", BIAS), "rb") as stream:
        potential = pickle.load(stream)
    depth = np.asarray(potential["points"])[:, 0]
    assert depth.min() == 0 and depth.max() == pytest.approx(DEPTH * 1e-4)
    assert potential["metadata"]["triangles"].max() == len(depth) - 1
    assert np.asarray(potential["metadata"]["electrode_cm"])[:, 0].min() == 0
    return json.loads((stored / f"Capacitance_{BIAS:g}V.json").read_text()), implant


def test_metal_and_implant_share_the_capacitance_and_no_charge_is_lost(
    tmp_path,
) -> None:
    results = {
        name: _capacitances(_device(gap, over), tmp_path / name)
        for name, gap, over in (
            ("air", "air", None),
            ("oxide", "SiO2", None),
            ("both", "SiO2", "SiO2"),
        )
    }
    for stored, implant in results.values():
        metal = stored["metal"]
        # the implant alone at 1 V holds on each metal what that metal held on
        # it, and the two solves add up to that of both at 1 V
        assert -implant["top_metal"] == pytest.approx(metal["coupling"], rel=1e-6)
        for name, farad in metal["to_implants"].items():
            assert -implant[f"{name}_metal"] == pytest.approx(farad, rel=1e-6)
            assert -implant[name] - implant[f"{name}_metal"] == pytest.approx(
                stored["to"][name] - metal["to"][name] - farad, rel=1e-6
            )
        assert stored["total"] == pytest.approx(
            implant["top"] - metal["coupling"]
            + sum(metal["to"].values()) + sum(metal["to_implants"].values()),
            rel=1e-6,
        )  # fmt: skip
        assert set(metal["to"]) == set(stored["to"])
        assert "bot" not in metal["to_implants"]
    # at least the plate over the implant, less than one as wide as the metal
    # with the field lines at its edges
    plate = 8.8541878128e-14 * 3.9 * 6 / 1
    assert plate < results["oxide"][0]["metal"]["coupling"] < plate * (WIDTH + 2) / 6
    nearest = {
        name: stored["to"]["neighbour1"] for name, (stored, _) in results.items()
    }
    assert nearest["air"] < nearest["oxide"] < nearest["both"]


@pytest.mark.parametrize("offset", [-5.0, 5.0, -8.0, 8.0])
def test_one_metal_keeps_both_faces_across_the_pitch(offset: float) -> None:
    import devsim

    from raser.core.field.create_mesh import DevsimMesh
    from raser.core.field.solver_section import _empty_devsim

    raw = _device("SiO2", None)
    raw["cross_section"]["front_layers"][1]["centre_um"] = offset
    try:
        DevsimMesh(
            Detector("ATLAS18SS", raw), {"weightfield": True}, cells_either_side=1
        ).mesh_define(write=False)
        nodes = np.unique(
            devsim.get_element_node_list(device=NAME, region=NAME, contact="top_metal")
        )
        z, x = (_values(axis)[nodes] * 1e4 for axis in "xy")
        left = 1.5 * PITCH + offset - WIDTH / 2
        assert (z.min(), z.max()) == pytest.approx((-2, -1))
        assert (x.min(), x.max()) == pytest.approx((left, left + WIDTH))
        for side in (left, left + WIDTH):
            assert sum(np.isclose(x, side)) == 7
        other = np.unique(
            devsim.get_element_node_list(
                device=NAME, region=NAME, contact="neighbour1_metal"
            )
        )
        assert not np.intersect1d(nodes, other).size
    finally:
        _empty_devsim()


@pytest.mark.parametrize("direct", [True, False])
def test_one_cell_stores_only_silicon_contacts_and_external_charge(
    tmp_path, direct: bool
) -> None:
    raw = _device("SiO2", None)
    if direct:
        raw["cross_section"]["front_layers"].pop(0)
    stored, _ = _capacitances(raw, tmp_path / "cell", tolerance=2.0)
    assert set(stored["to"]) == {"bot"}
    assert stored["total"] == stored["to"]["bot"] > 0
    assert ("metal" in stored) is not direct


def test_a_device_without_a_cross_section_reads_nothing_new() -> None:
    from raser.core.field import solver_section

    read = solver_section.read_of(
        {
            "target": "ITk-Si-strip",
            "solver": SOLVER,
            "cv": False,
            "wf": False,
            "irradiation_flux": None,
            "bias": None,
        }
    )["read"]
    assert "cross_section" not in read["keys"]
