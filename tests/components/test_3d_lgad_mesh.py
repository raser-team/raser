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

        devsim.edge_from_node_model(**keys, node_model="node_index")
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
            voronoi_volume=values("NodeVolume") * 1e12,
            donors=values("IntegratedDonors"),
            acceptors=values("IntegratedAcceptors"),
            fixed=values("IntegratedDoping"),
            couples=np.asarray(
                devsim.get_edge_model_values(
                    **keys, name=devsim.get_parameter(**keys, name="edge_couple_model")
                )
            ),
            edges=np.column_stack(
                [
                    np.asarray(
                        devsim.get_edge_model_values(**keys, name=f"node_index@n{i}"),
                        dtype=int,
                    )
                    for i in range(2)
                ]
            ),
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
        [column, tip, side, heavy], [2e20, 1e17, 5e17, -2e19], default=-2e13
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
        [2e20, 1e17, 5e17],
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


def test_cells_follow_the_upper_half_of_the_tip_sphere(mesh: dict) -> None:
    vertices = mesh["points"][mesh["cells"]]
    corners = np.hypot(vertices[..., 1] - 17.5, vertices[..., 2] - 17.5)
    depth, x, y = vertices.mean(axis=1).T
    r = np.hypot(x - 17.5, y - 17.5)
    shell = (depth < 24.75) & (r > 0.25) & (r < 0.75)
    outside = np.hypot(vertices[..., 0] - 24.75, corners)[shell] - 0.75
    # A cell across the sphere takes one doping on both sides: a stair in the sphere.
    assert not np.any((outside.min(axis=1) < -TOL) & (outside.max(axis=1) > TOL))
    volume = np.abs(np.linalg.det(vertices[:, 1:] - vertices[:, :1])) / 6
    height = np.sqrt(0.75**2 - 0.25**2)
    exact = np.pi * ((0.75**2 - 0.25**2) * height - height**3 / 3)
    tip = shell & (np.hypot(depth - 24.75, r) < 0.75)
    assert volume[tip].sum() == pytest.approx(exact, rel=0.02)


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


def test_radial_steps_resolve_the_depleted_edge_of_the_shell(mesh: dict) -> None:
    # At 50 V the solved shell is depleted over about 40 nm along the shaft and
    # through its whole thickness below the tip, where the field peaks on its face.
    depth, x, y = mesh["points"].T
    r = np.hypot(x - 17.5, y - 17.5)
    shaft = np.unique(np.round(r[(depth < TOL) & (abs(y - 17.5) < TOL)], 9))
    axis = np.unique(np.round(depth[r < TOL], 9))
    for line, edge in ((shaft, 0.75), (axis, 25.5)):
        inside = line[(line > edge - 0.5) & (line < edge - TOL)]
        outside = line[(line > edge + TOL) & (line < edge + 0.5)]
        assert edge - inside.max() < 0.026
        assert outside.min() - edge < 0.030
        assert np.sum(inside > edge - 0.16) >= 3


def test_edge_couplings_are_nonnegative(mesh: dict) -> None:
    # A negative coupling makes carrier densities negative. The four corners of a
    # brick's face lie on one circle, so its diagonal couples by zero.
    assert mesh["couples"].min() >= 0


def test_couplings_are_the_areas_of_the_voronoi_faces(mesh: dict) -> None:
    # Each face is the base of a pyramid to either node: they fill the pixel once.
    length = np.linalg.norm(np.diff(mesh["points"][mesh["edges"]], axis=1), axis=2)
    pyramids = mesh["couples"] * 1e8 * length[:, 0] / 3
    assert pyramids.sum() == pytest.approx(35**3, rel=1e-9)


def test_uniform_field_has_no_net_flux_inside(mesh: dict) -> None:
    points, (start, end) = mesh["points"], mesh["edges"].T
    difference = points[end] - points[start]
    couple = mesh["couples"] * 1e8 / np.linalg.norm(difference, axis=1)  # um
    flux = couple[:, None] * difference
    net, size = np.zeros_like(points), np.zeros_like(points)
    for node, sign in ((start, 1), (end, -1)):
        np.add.at(net, node, sign * flux)
        np.add.at(size, node, abs(flux))
    inside = np.all((points > TOL) & (points < 35 - TOL), axis=1)
    assert inside.sum() > 10_000
    assert np.max(abs(net[inside]) / size[inside]) < 1e-9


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


def test_voronoi_volume_inflation_stays_below_one_percent(mesh: dict) -> None:
    voronoi = mesh["voronoi_volume"]
    assert np.all(voronoi > 0)
    assert abs(voronoi.sum() / 35**3 - 1.0) < 0.01


def test_tetrahedra_preserve_exact_eight_fold_mirror_symmetry(mesh: dict) -> None:
    from scipy.spatial import cKDTree

    pts = mesh["points"]
    cells = mesh["cells"]
    tree = cKDTree(pts)
    tet_set = {tuple(sorted(row)) for row in cells.tolist()}
    for mirrored in (
        np.column_stack([pts[:, 0], 35.0 - pts[:, 1], pts[:, 2]]),
        np.column_stack([pts[:, 0], pts[:, 1], 35.0 - pts[:, 2]]),
        np.column_stack([pts[:, 0], pts[:, 2], pts[:, 1]]),
    ):
        dist, idx = tree.query(mirrored)
        assert float(dist.max()) < 1e-12
        for row in idx[cells].tolist():
            assert tuple(sorted(row)) in tet_set


def test_3d_lgad_mesh_is_registered_with_transfinite_code_hash() -> None:
    from raser.core.field import gmsh_mesh

    assert gmsh_mesh.is_registered("3D-LGAD.msh")
    gen = gmsh_mesh.registered_generator("3D-LGAD.msh")
    assert gen.dimension == 3
    assert gen.axes == ("z", "x", "y")
    assert gen.plugin is False
    inputs = gmsh_mesh.mesh_fingerprint_inputs("3D-LGAD.msh", device_json(NAME))
    assert "transfinite" in inputs["code_hashes"]
    assert inputs["spec_version"] == 1


def test_3d_lgad_generator_rejects_invalid_geometry(tmp_path: Path) -> None:
    from raser.core.field.gmsh_mesh import generate_mesh

    bad = device_json(NAME)
    bad["l_y"] = 40.0
    with pytest.raises(ValueError, match="square pixel"):
        generate_mesh("3D-LGAD.msh", bad, tmp_path / "bad.msh")

    bad_depth = device_json(NAME)
    bad_depth["trench_depth_um"] = 30.0
    with pytest.raises(ValueError, match="trench_depth_um"):
        generate_mesh("3D-LGAD.msh", bad_depth, tmp_path / "bad_depth.msh")


def _check_shared_faces(points: np.ndarray, cells: np.ndarray) -> None:
    """Every face inside the pixel belongs to two cells, every one on it to one."""
    faces = cells[:, [[1, 2, 3], [0, 2, 3], [0, 1, 3], [0, 1, 2]]].reshape(-1, 3)
    faces, count = np.unique(np.sort(faces, axis=1), axis=0, return_counts=True)
    outside = np.zeros(len(faces), dtype=bool)
    for axis in points.T:
        corner = axis[faces]
        for side in (corner.min(), corner.max()):
            outside |= np.all(np.abs(corner - side) < 1e-12, axis=1)
    np.testing.assert_array_equal(count, np.where(outside, 1, 2))


def test_cells_share_whole_faces(mesh: dict) -> None:
    _check_shared_faces(mesh["points"], mesh["cells"])


def test_file_does_not_depend_on_the_order_of_the_cells(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import gmsh

    from raser.core.field.gmsh_mesh import lgad_3d

    device, made = device_json(NAME), gmsh.algorithm.tetrahedralize
    lgad_3d.build_3d_lgad_mesh(device, device["mesh"]["gmsh_mesh"], tmp_path / "a")

    def backwards(points: np.ndarray) -> tuple:
        cells, added = made(points)
        return cells[::-1], added

    monkeypatch.setattr(gmsh.algorithm, "tetrahedralize", backwards)
    lgad_3d.build_3d_lgad_mesh(device, device["mesh"]["gmsh_mesh"], tmp_path / "b")
    assert (tmp_path / "a").read_bytes() == (tmp_path / "b").read_bytes()


def test_generator_refuses_cells_that_do_not_share_faces(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from raser.core.field.gmsh_mesh import lgad_3d

    whole, device = lgad_3d._delaunay, device_json(NAME)

    def torn(points: np.ndarray) -> np.ndarray:
        cells, (x, y, z) = whole(points), points.T
        inner = (x > 0.01) & (x < 34.9) & (y < 17.4) & (z > 0.01) & (y > z + 0.01)
        inner = np.flatnonzero(np.all(inner[cells], axis=1))
        # One cell is missing and another there twice: the number of faces is right.
        cells[inner[0]] = cells[inner[-1]]
        return cells

    monkeypatch.setattr(lgad_3d, "_delaunay", torn)
    with pytest.raises(ValueError, match="do not share whole faces"):
        lgad_3d.build_3d_lgad_mesh(
            device, device["mesh"]["gmsh_mesh"], tmp_path / "torn.msh"
        )


@pytest.mark.parametrize(
    "size",
    [
        # Rounding of these coordinates used to give Qhull cells without volume.
        {"l_z": 28.0, "trench_depth_um": 33.0},
        {"l_x": 31.5, "l_y": 31.5},
        # The ends of the range the generator states for its default segments.
        {"column_width_um": 0.6, "column_diffusion_um": 0.15},
        {"column_width_um": 0.1, "column_diffusion_um": 0.5},
        # Too large a shear before the triangulation gave these negative faces, and
        # too small a one cells that did not share whole faces.
        {"column_width_um": 0.1, "column_diffusion_um": 0.35},
        {"column_width_um": 0.6, "column_diffusion_um": 0.47},
        # Here the square of the shell radius rounds to less, and to more, than that of
        # the last radial node on it: no real root, and a layer 1e-8 um too high.
        {"column_width_um": 0.509, "column_diffusion_um": 0.5},
        {"column_width_um": 0.5, "column_diffusion_um": 0.36418},
        # Here equal nodes lie on both sides of a multiple of 1e-9 um and a half.
        {"column_width_um": 0.500000003, "column_diffusion_um": 0.5},
        {"column_width_um": 0.3, "column_diffusion_um": 0.1999999995},
    ],
)
def test_other_sizes_give_a_mesh_the_solver_takes(tmp_path: Path, size: dict) -> None:
    import devsim

    from raser.core.field.create_mesh import DevsimMesh
    from raser.core.field.gmsh_mesh import generate_mesh

    device, path = device_json(NAME) | size, tmp_path / "m.msh"
    keys = dict(device=NAME, region=NAME)
    generate_mesh("3D-LGAD.msh", device, path)
    device["mesh"]["gmsh_mesh"]["file"] = str(path)
    try:
        DevsimMesh(Detector(NAME, device), {"weightfield": True}).mesh_define(
            write=False
        )
        volume = devsim.get_node_model_values(**keys, name="TetrahedronVolume")
        pixel = device["l_x"] * device["l_y"] * device["trench_depth_um"]
        assert sum(volume) * 1e12 == pytest.approx(pixel, rel=1e-9)
        _check_shared_faces(
            np.column_stack(
                [devsim.get_node_model_values(**keys, name=axis) for axis in "xyz"]
            ),
            np.asarray(devsim.get_element_node_list(**keys)),
        )
    finally:
        if NAME in devsim.get_device_list():
            devsim.delete_device(device=NAME)
        if NAME in devsim.get_mesh_list():
            devsim.delete_mesh(mesh=NAME)


@pytest.mark.parametrize(
    "surface, segments",
    [
        # Corners on both sides, then corners outside but the centroid inside a chord.
        ("tip", {"n_shell_r": 8, "n_trans_r": 10, "n_polar": 6}),
        ("shell", {"n_half": 3}),
    ],
)
def test_generator_refuses_cells_across_a_doping_step(
    tmp_path: Path, surface: str, segments: dict
) -> None:
    from raser.core.field.gmsh_mesh import lgad_3d

    device = device_json(NAME)
    with pytest.raises(ValueError, match=f"across the {surface} surface"):
        lgad_3d.build_3d_lgad_mesh(
            device,
            device["mesh"]["gmsh_mesh"],
            tmp_path / "thin.msh",
            **segments,
        )


def test_generator_refuses_cells_across_the_upper_half_of_the_tip_sphere(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from raser.core.field.gmsh_mesh import lgad_3d

    delaunay = lgad_3d._delaunay

    def other_diagonals(points: np.ndarray) -> np.ndarray:
        # Turn the depth component of the small shear round: the bricks above the
        # centre of the sphere then have their diagonals across it.
        for sign, axis in ((1, [2.0, 1.0, 1.0]), (-1, [-2.0, 1.0, 1.0])):
            points = points + sign * 1e-8 * np.outer(points @ axis, axis)
        return delaunay(points)

    monkeypatch.setattr(lgad_3d, "_delaunay", other_diagonals)
    device = device_json(NAME)
    with pytest.raises(ValueError, match="across the tip surface"):
        lgad_3d.build_3d_lgad_mesh(
            device, device["mesh"]["gmsh_mesh"], tmp_path / "across.msh"
        )


@pytest.mark.parametrize(
    "value, message", [(True, "needs a 3D mesh"), ("yes", "must be true or false")]
)
def test_quadrature_of_a_2d_mesh_is_refused(value: object, message: str) -> None:
    from raser.core.field.create_mesh import DevsimMesh

    device = device_json("3d_column_series")
    device["mesh"]["gmsh_mesh"]["tetrahedral_quadrature"] = value
    detector = Detector("3d_column_series", device)
    with pytest.raises(ValueError, match=message):
        DevsimMesh(detector, {"weightfield": False}).mesh_define(write=False)


@pytest.mark.parametrize("beside", [0, 1e4])
def test_negative_voronoi_faces_are_refused(beside: float) -> None:
    # Two flat tetrahedra on one face: each circumcentre lies beyond the other cell.
    # A far larger cell elsewhere in the mesh must not hide them.
    import devsim

    from raser.core.field.create_mesh import _tetrahedral_quadrature

    name = "flat"
    corners: list[list[float]] = [[0, 0, 0], [1, 0, 0], [0, 1, 0]]
    corners += [[0.3, 0.3, 0.6], [0.3, 0.3, -0.6]]
    elements = [3, 0, 0, 1, 2, 3, 3, 0, 0, 2, 1, 4]
    if beside:
        regular = np.array([[1, 1, 1], [1, -1, -1], [-1, 1, -1], [-1, -1, 1]])
        corners += (beside * (regular + 2)).tolist()
        elements += [3, 0, 5, 6, 7, 8]
    devsim.create_gmsh_mesh(
        mesh=name,
        coordinates=[float(value) for corner in corners for value in corner],
        elements=elements,
        physical_names=[name],
    )
    devsim.add_gmsh_region(mesh=name, gmsh_name=name, region=name, material="Si")
    devsim.finalize_mesh(mesh=name)
    devsim.create_device(mesh=name, device=name)
    try:
        with pytest.raises(ValueError, match="negative Voronoi face"):
            _tetrahedral_quadrature(name, name, None)
    finally:
        devsim.delete_device(device=name)
        devsim.delete_mesh(mesh=name)
