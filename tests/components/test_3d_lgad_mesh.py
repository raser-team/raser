"""Contact footprints, doping geometry, and integration weights of 3D-LGAD."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

from raser.core.device.build_device import Detector, device_file, device_json
from raser.core.model.constants import ELEMENTARY_CHARGE_C

pytestmark = pytest.mark.devsim
NAME = "3D-LGAD"
TOL = 1e-8  # um


@pytest.fixture(scope="module")
def mesh(tmp_path_factory: pytest.TempPathFactory) -> dict:
    import devsim

    from raser.core.field.create_mesh import DevsimMesh
    from raser.core.field.mesh_draw import mesh_data_from_devsim

    path = tmp_path_factory.mktemp("column") / "mesh" / "3D-LGAD.msh"
    script = Path(device_file(NAME)).with_suffix(".py")
    subprocess.run([sys.executable, str(script), "--output", str(path)], check=True)
    with path.open() as source:
        assert source.readline().strip() == "$MeshFormat"
        assert source.readline().startswith("2.2 ")
    device = device_json(NAME)
    device["mesh"]["gmsh_mesh"]["file"] = str(path)
    detector = Detector(NAME, device)
    keys = dict(device=NAME, region=NAME)
    DevsimMesh(detector, {"weightfield": False}).mesh_define(write=False)
    try:

        def values(name):
            return np.asarray(devsim.get_node_model_values(**keys, name=name))

        points = np.column_stack([values(axis) for axis in "xyz"]) * 1e4
        return dict(
            section=mesh_data_from_devsim(detector),
            rhs=_poisson_sources(device, keys),
            device=device,
            points=points,
            cells=np.asarray(devsim.get_element_node_list(**keys)),
            doping=values("NetDoping"),
            volume=values(devsim.get_parameter(**keys, name="node_volume_model"))
            * 1e12,
            donors=values("IntegratedDonors"),
            acceptors=values("IntegratedAcceptors"),
            fixed=values("IntegratedDoping"),
            couples=np.asarray(devsim.get_edge_model_values(**keys, name="EdgeCouple")),
            contacts={
                name: np.asarray(devsim.get_element_node_list(**keys, contact=name))
                for name in devsim.get_contact_list(device=NAME)
            },
        )
    finally:
        devsim.delete_device(device=NAME)
        devsim.delete_mesh(mesh=NAME)


def _poisson_sources(device: dict, keys: dict) -> list[np.ndarray]:
    """At zero potential and n=p only the fixed charge contributes."""
    import devsim

    from raser.core.field.create_parameter import (
        CreateGlobalConstant,
        CreateSiliconConstant,
    )
    from raser.core.field.physics_drift_diffusion import (
        CreatePE,
        CreateSiliconPotentialOnly,
    )

    def source() -> np.ndarray:
        system = devsim.get_matrix_and_rhs(format="csr")
        rows = devsim.get_equation_numbers(**keys, variable="Potential")
        return np.asarray(system["static"]["rhs"])[np.asarray(rows, dtype=int)]

    CreateGlobalConstant(device["temperature"], **keys)
    CreateSiliconConstant(device["temperature"], **keys)
    CreateSiliconPotentialOnly(**keys)
    initial = source()
    for name in ("Electrons", "Holes"):
        devsim.node_solution(**keys, name=name)
    CreatePE(**keys, irradiation_model=None)
    return [initial, source()]


def test_both_poisson_equations_integrate_the_fixed_charge(mesh: dict) -> None:
    charge = ELEMENTARY_CHARGE_C * mesh["fixed"] * mesh["volume"] * 1e-12
    for rhs in mesh["rhs"]:
        np.testing.assert_allclose(rhs, charge, rtol=1e-9, atol=1e-30)


def _area(faces: np.ndarray) -> float:
    cross = np.cross(faces[:, 1] - faces[:, 0], faces[:, 2] - faces[:, 0])
    return float(np.linalg.norm(cross, axis=1).sum() / 2)


def test_center_stays_on_the_column(mesh: dict) -> None:
    nodes = np.unique(mesh["contacts"]["center"])
    depth, x, y = mesh["points"][nodes].T
    assert np.all(abs(depth) < TOL)
    assert np.all(np.hypot(x - 17.5, y - 17.5) <= 0.25 + TOL)
    np.testing.assert_allclose(mesh["doping"][nodes], 2e20, rtol=1e-3)


def test_center_covers_the_disk(mesh: dict) -> None:
    faces = mesh["points"][mesh["contacts"]["center"]]
    assert 0.98 < _area(faces) / (np.pi * 0.25**2) <= 1


def test_trench_covers_the_front_ring_and_back(mesh: dict) -> None:
    indices = mesh["contacts"]["trench"]
    faces = mesh["points"][indices]
    front = np.all(abs(faces[:, :, 0]) < TOL, axis=1)
    back = np.all(abs(faces[:, :, 0] - 35) < TOL, axis=1)
    assert np.all(front | back)
    # Each front triangle belongs to a single straight side of the ring.
    lateral = faces[front, :, 1:]
    inside = np.all(lateral <= 0.25 + TOL, axis=1) | np.all(
        lateral >= 34.75 - TOL, axis=1
    )
    assert np.all(inside.any(axis=1))
    assert _area(faces[front]) == pytest.approx(35**2 - 34.5**2)
    assert _area(faces[back]) == pytest.approx(35**2)
    assert np.all(mesh["doping"][indices] < -1.9e19)


def test_doping_follows_the_column_shell_and_spherical_tip(mesh: dict) -> None:
    depth, x, y = mesh["points"].T
    r = np.hypot(x - 17.5, y - 17.5)
    column = (depth <= 25 + TOL) & (r <= 0.25 + TOL)
    tip = (np.hypot(depth - 24.75, r) <= 0.75 + TOL) & ~column
    side = (depth <= 24.75 + TOL) & (r <= 0.75 + TOL) & ~column & ~tip
    heavy = (depth >= 30 - TOL) | (
        np.minimum.reduce([x, y, 35 - x, 35 - y]) <= 0.25 + TOL
    )
    assert np.any(tip & (depth < 24.75 - TOL))
    assert np.any(tip & (abs(depth - 25.5) < TOL) & (r < TOL))
    expected = np.select(
        [column, tip, side, heavy], [2e20, 3e17, 5e17, -2e19], default=-2e13
    )
    np.testing.assert_allclose(mesh["doping"], expected, rtol=1e-3)


def test_tetrahedra_fill_the_pixel_to_the_trench_bottom(mesh: dict) -> None:
    vertices = mesh["points"][mesh["cells"]]
    volume = np.abs(np.linalg.det(vertices[:, 1:] - vertices[:, :1])) / 6
    assert np.all(volume > 0)
    assert volume.sum() == pytest.approx(35**3, rel=1e-9)


def test_node_volumes_cover_the_pixel_once(mesh: dict) -> None:
    volume = mesh["volume"]
    assert np.all(volume > 0)
    assert volume.sum() == pytest.approx(35**3, rel=1e-9)
    # A linear density has its exact first moment at the centre of the cube.
    np.testing.assert_allclose(
        np.average(mesh["points"], axis=0, weights=volume), 17.5, atol=1e-9
    )


def test_fixed_charge_follows_the_material_on_each_side_of_the_tip(mesh: dict) -> None:
    cells = mesh["cells"]
    vertices = mesh["points"][cells]
    depth, x, y = vertices.mean(axis=1).T
    r = np.hypot(x - 17.5, y - 17.5)
    donors = np.select(
        [
            (depth <= 25) & (r <= 0.2501),
            np.hypot(depth - 24.75, r) <= 0.7501,
            (depth <= 24.75) & (r <= 0.7501),
        ],
        [2e20, 3e17, 5e17],
        default=0,
    )
    volume = np.abs(np.linalg.det(vertices[:, 1:] - vertices[:, :1])) / 6
    # Count the donors of every incident cell, including the undoped side.
    expected = np.bincount(cells.ravel(), np.repeat(volume * donors / 4, 4))
    np.testing.assert_allclose(mesh["donors"] * mesh["volume"], expected, rtol=1e-8)
    # The p+ region is the pixel minus its 34.5 x 34.5 x 30 um epitaxy.
    acceptors = (2e13 * 35**3 + 2e19 * (35**3 - 34.5**2 * 30)) * 1e-12
    assert np.sum(mesh["volume"] * mesh["acceptors"]) * 1e-12 == pytest.approx(
        acceptors
    )
    np.testing.assert_allclose(mesh["fixed"], mesh["donors"] - mesh["acceptors"])
    depth, x, y = mesh["points"].T
    tip = (abs(depth - 25.5) < TOL) & (np.hypot(x - 17.5, y - 17.5) < TOL)
    assert tip.any()
    assert np.all((mesh["fixed"][tip] > 0) & (mesh["fixed"][tip] < mesh["doping"][tip]))


def test_bulk_resolves_the_gap_below_the_tip(mesh: dict) -> None:
    depth, x, y = mesh["points"].T
    near_axis = np.hypot(x - 17.5, y - 17.5) < 0.6
    bulk = near_axis & (depth < 30 - TOL) & (mesh["doping"] < 0)
    counts, _ = np.histogram(depth[bulk], bins=np.arange(26, 31))
    assert np.all(counts > 0), counts


def test_trench_and_substrate_cells_stay_near_the_interface(mesh: dict) -> None:
    depth, x, y = mesh["points"].T
    distance = np.minimum.reduce([x - 0.25, y - 0.25, 34.75 - x, 34.75 - y, 30 - depth])
    cells = mesh["cells"]
    touches_p_plus = np.any(mesh["doping"][cells] < -1e19, axis=1)
    # A cell touching p+ must not span half the 4.5 um tip-to-substrate gap.
    assert distance[cells[touches_p_plus]].max() < (30 - 25.5) / 2


def test_edge_couplings_are_nonnegative(mesh: dict) -> None:
    couples = mesh["couples"]
    assert np.all(np.isfinite(couples)) and np.any(couples > 0)
    assert np.all(couples >= 0)


def test_doping_plot_uses_cell_values_to_the_bottom_of_the_trench(
    mesh: dict, tmp_path: Path
) -> None:
    from raser.core.device.draw import doping_section
    from raser.core.field.mesh_draw import slice_tetrahedra_on_plane, mesh_doping

    detector = Detector(NAME, mesh["device"])
    depth, _, analytic = doping_section(detector)
    assert depth[-1] == 35
    assert analytic[-1, 300] < -1e19
    data = mesh["section"]
    x, z, triangles, net = slice_tetrahedra_on_plane(
        data["points"],
        data["elements"],
        data["net"],
        2,
        17.5,
        1,
        0,
        cell_values=data["cell_net"],
    )
    assert net.shape == (len(triangles),)
    assert np.all(np.isin(net, np.unique(data["net"])))
    assert z[triangles[net > 0]].max() == pytest.approx(25.5)
    centre = np.all(abs(x[triangles] - 17.5) < 5, axis=1)
    assert z[triangles[centre & (net < -1e19)]].min() == pytest.approx(30)
    assert mesh_doping(data, tmp_path, NAME).is_file()
