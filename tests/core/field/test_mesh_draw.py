from __future__ import annotations

import json
from pathlib import Path

import devsim
import numpy as np
import pytest
from matplotlib.colors import AsinhNorm
from matplotlib.figure import Figure

from raser.core.device.build_device import Detector
from raser.core.device.draw import doping_profile
from raser.core.device.draw import strip_bands_um
from raser.core.field import mesh_draw
from raser.core.field.create_mesh import DevsimMesh
from raser.supports import figures

pytestmark = pytest.mark.devsim


def _write_minimal_3d_gmsh_device(tmp_path: Path) -> Path:
    """Write a tiny three-dimensional device and its gmsh mesh beside it.

    The mesh is two cubic cells along each axis, three nodes along each
    axis, every cell cut into six tetrahedra around the diagonal from its
    first corner to its last.  DEVSIM coordinates are (depth, x, y) in cm;
    the "top" and "bot" contacts are the faces at depth 0 and 2 um.
    """
    layers = (0.0, 1e-4, 2e-4)
    nodes = [(depth, x, y) for depth in layers for x in layers for y in layers]
    index = {
        (depth, x, y): depth * 9 + x * 3 + y + 1
        for depth in range(3)
        for x in range(3)
        for y in range(3)
    }
    kuhn = (
        (0, 1, 3, 7),
        (0, 1, 7, 5),
        (0, 2, 7, 3),
        (0, 2, 6, 7),
        (0, 4, 5, 7),
        (0, 4, 7, 6),
    )
    triangles: list[tuple[int, tuple[int, int, int]]] = []
    tetrahedra: list[tuple[int, ...]] = []
    for depth in range(2):
        for x in range(2):
            for y in range(2):
                corner = {
                    0: index[depth, x, y],
                    1: index[depth + 1, x, y],
                    2: index[depth, x + 1, y],
                    3: index[depth + 1, x + 1, y],
                    4: index[depth, x, y + 1],
                    5: index[depth + 1, x, y + 1],
                    6: index[depth, x + 1, y + 1],
                    7: index[depth + 1, x + 1, y + 1],
                }
                tetrahedra.extend(
                    tuple(corner[number] for number in tetra) for tetra in kuhn
                )
                if depth == 0:
                    triangles.append((1, (corner[0], corner[6], corner[2])))
                    triangles.append((1, (corner[0], corner[4], corner[6])))
                if depth == 1:
                    triangles.append((2, (corner[1], corner[3], corner[7])))
                    triangles.append((2, (corner[1], corner[7], corner[5])))

    lines = [
        "$MeshFormat",
        "2.2 0 8",
        "$EndMeshFormat",
        "$PhysicalNames",
        "3",
        '2 1 "top"',
        '2 2 "bot"',
        '3 3 "tiny_3d"',
        "$EndPhysicalNames",
        "$Nodes",
        str(len(nodes)),
    ]
    lines.extend(
        f"{number} {depth!r} {x!r} {y!r}"
        for number, (depth, x, y) in enumerate(nodes, start=1)
    )
    lines.append("$EndNodes")
    elements: list[tuple[int, int, tuple[int, ...]]] = [
        (2, tag, corners) for tag, corners in triangles
    ]
    elements.extend((4, 3, tetra) for tetra in tetrahedra)
    lines.extend(["$Elements", str(len(elements))])
    lines.extend(
        " ".join(str(value) for value in (number, kind, 2, tag, tag, *corners))
        for number, (kind, tag, corners) in enumerate(elements, start=1)
    )
    lines.append("$EndElements")
    (tmp_path / "tiny_3d.msh").write_text("\n".join(lines) + "\n", encoding="ascii")

    device = {
        "det_name": "tiny_3d",
        "det_model": "lgadpixel",
        "electrodes": "pixel",
        "material": "Si",
        "default_dimension": 3,
        "l_x": 2,
        "l_y": 2,
        "l_z": 2,
        "p_x": 2,
        "p_y": 2,
        "x_ele_num": 1,
        "y_ele_num": 1,
        "doping": {
            "Donors": "1e16*step(1e-4-x)",
            "Acceptors": "1e15*step(x-1e-4)",
        },
        "bias": {"electrode": "bot", "voltage": -10.0},
        "temperature": 300.0,
        "area_factor": 1,
        "read_out_contact": [{"name": "top", "x_span": 0, "y_span": 0}],
        "mesh": {
            "gmsh_mesh": {
                "file": "tiny_3d.msh",
                "region": [
                    {"region": "tiny_3d", "material": "Silicon", "gmsh_name": "tiny_3d"}
                ],
                "contact": [
                    {
                        "name": "top",
                        "region": "tiny_3d",
                        "material": "metal",
                        "gmsh_name": "top",
                    },
                    {
                        "name": "bot",
                        "region": "tiny_3d",
                        "material": "metal",
                        "gmsh_name": "bot",
                    },
                ],
            }
        },
    }
    path = tmp_path / "tiny_3d.json"
    path.write_text(json.dumps(device), encoding="utf-8")
    return path


def _node_count(device):
    """The number of nodes devsim gives the mesh of a device."""
    DevsimMesh(device, {"weightfield": False}).mesh_define(write=False)
    try:
        return len(
            devsim.get_node_model_values(
                device=device.device, region=device.region, name="x"
            )
        )
    finally:
        devsim.delete_device(device=device.device)
        devsim.delete_mesh(mesh=device.device)


def _faces(elements):
    """The sorted faces of every tetrahedron and how many tetrahedra hold each."""
    corners = [[0, 1, 2], [0, 1, 3], [0, 2, 3], [1, 2, 3]]
    faces = np.sort(np.asarray(elements)[:, corners].reshape(-1, 3), axis=1)
    unique, counts = np.unique(faces, axis=0, return_counts=True)
    return unique, counts


def test_the_net_doping_of_the_one_dimensional_pin_changes_sign_at_its_junction():
    device = Detector("HPK-Si-PiN")
    depth_um, donors, acceptors = doping_profile(device)
    junction_um = float(depth_um[np.flatnonzero(donors < acceptors)[0]])

    data = mesh_draw.mesh_of(Detector("HPK-Si-PiN"))
    depth = data["points"][:, data["axes"].index("z")]

    assert np.all(data["net"][depth < junction_um] > 0)
    assert np.all(data["net"][depth > junction_um] < 0)
    assert len(data["net"]) == _node_count(device)


def test_a_one_dimensional_mesh_draws_its_net_doping_and_no_mesh_figure(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("MPLBACKEND", "Agg")
    data = mesh_draw.mesh_of(Detector("HPK-Si-PiN"))

    drawn = mesh_draw.mesh_figures(data, tmp_path, "HPK-Si-PiN")

    assert [path.name for path in drawn] == ["mesh_doping.png"]
    assert sorted(path.name for path in tmp_path.iterdir()) == [
        "mesh_doping.pdf",
        "mesh_doping.png",
    ]
    with pytest.raises(ValueError, match="one-dimensional mesh has no mesh figure"):
        mesh_draw.mesh(data, tmp_path, "HPK-Si-PiN")


def test_runtime_profile_and_mesh_scatter_keep_devsim_concentrations(
    tmp_path, monkeypatch
):
    import matplotlib.pyplot as plt

    device = Detector("HPK-Si-PiN")
    saved: dict[str, Figure] = {}
    monkeypatch.setattr(
        figures, "save", lambda fig, folder, name: saved.setdefault(name, fig)
    )
    mesh = DevsimMesh(device, {"weightfield": False})
    mesh.mesh_define(write=False)
    try:
        mesh.drawDoping(tmp_path)
        profile = saved["doping"].axes[0]
        assert profile.get_ylim() == pytest.approx((1e11, 10**19.5))
        for index, field in enumerate(("Donors", "Acceptors")):
            values = devsim.get_node_model_values(
                device=device.device, region=device.region, name=field
            )
            np.testing.assert_array_equal(profile.lines[index].get_ydata(), values)
        axis, bar = saved["mesh_doping"].axes
        assert axis.get_yscale() == "asinh"
        expected = devsim.get_node_model_values(
            device=device.device, region=device.region, name="NetDoping"
        )
        scatter = axis.collections[0]
        np.testing.assert_array_equal(np.asarray(scatter.get_offsets())[:, 1], expected)
        colors = scatter.get_array()
        assert colors is not None
        np.testing.assert_array_equal(colors, expected)
        assert axis.get_ylim()[0] < min(expected) < max(expected) < axis.get_ylim()[1]
        assert isinstance(scatter.norm, AsinhNorm)
        assert scatter.norm.linear_width == 1e11
        np.testing.assert_array_equal(axis.get_yticks(), bar.get_yticks())
    finally:
        devsim.delete_device(device=device.device)
        devsim.delete_mesh(mesh=device.device)
        for fig in saved.values():
            plt.close(fig)


def test_the_two_dimensional_strip_has_donors_under_the_strip_band():
    device = Detector("ITk-Si-strip")
    ((start, end),) = strip_bands_um(device)

    data = mesh_draw.mesh_of(Detector("ITk-Si-strip"))
    axes = data["axes"]
    depth = data["points"][:, axes.index("z")]
    across = data["points"][:, axes.index("x")]
    elements = data["elements"]

    assert elements.shape[1] == 3
    assert elements.min() >= 0
    assert elements.max() < len(data["points"])

    surface = np.isclose(depth, 0.0)
    lateral = across[surface]
    margin = float(np.median(np.diff(np.sort(lateral))))
    inside = surface.copy()
    inside[surface] = (lateral > start + margin) & (lateral < end - margin)
    outside = surface.copy()
    outside[surface] = (lateral < start - margin) | (lateral > end + margin)

    assert inside.any()
    assert outside.any()
    assert np.all(data["net"][inside] > 0)
    assert np.all(data["net"][outside] < 0)


def test_the_surface_of_the_tetrahedral_mesh_is_its_single_faces(tmp_path: Path):
    data = mesh_draw.mesh_of(Detector(str(_write_minimal_3d_gmsh_device(tmp_path))))
    facets = mesh_draw.surface_facets(data["elements"])
    unique, counts = _faces(data["elements"])
    held = {tuple(face): int(count) for face, count in zip(unique, counts)}

    assert 0 < len(facets) < len(unique)
    assert all(held[tuple(facet)] == 1 for facet in facets)


def _tensor_tetrahedral_mesh(y_layers=(0.0, 1.0, 2.0)):
    x_layers = (0.0, 1.0, 2.0)
    z_layers = (0.0, 1.0, 2.0)
    points = np.array(
        [[z, x, y] for z in z_layers for y in y_layers for x in x_layers], dtype=float
    )
    index = {
        (ix, iy, iz): iz * len(y_layers) * len(x_layers) + iy * len(x_layers) + ix
        for iz in range(len(z_layers))
        for iy in range(len(y_layers))
        for ix in range(len(x_layers))
    }
    elements = []
    for iz in range(len(z_layers) - 1):
        for iy in range(len(y_layers) - 1):
            for ix in range(len(x_layers) - 1):
                v = [
                    index[ix, iy, iz],
                    index[ix + 1, iy, iz],
                    index[ix, iy + 1, iz],
                    index[ix + 1, iy + 1, iz],
                    index[ix, iy, iz + 1],
                    index[ix + 1, iy, iz + 1],
                    index[ix, iy + 1, iz + 1],
                    index[ix + 1, iy + 1, iz + 1],
                ]
                elements.extend(
                    [
                        [v[0], v[1], v[3], v[7]],
                        [v[0], v[1], v[5], v[7]],
                        [v[0], v[2], v[3], v[7]],
                        [v[0], v[2], v[6], v[7]],
                        [v[0], v[4], v[5], v[7]],
                        [v[0], v[4], v[6], v[7]],
                    ]
                )
    net = 10.0 ** (1.0 + points[:, 0])
    return {
        "dimension": 3,
        "points": points,
        "elements": np.array(elements),
        "net": net,
        "axes": ("z", "x", "y"),
    }


def test_mesh_doping_raster_is_face_interpolation_and_constant_across_x(monkeypatch):
    saved: dict[str, Figure] = {}
    monkeypatch.setattr(
        figures,
        "save",
        lambda figure, folder, name, *suffixes: saved.setdefault(name, figure),
    )
    data = _tensor_tetrahedral_mesh()
    mesh_draw.mesh_doping(data, ".", "tensor")
    axis = saved["mesh_doping"].axes[0]
    raster = np.ma.asarray(axis.images[0].get_array())
    _, _, depth_high, depth_low = axis.images[0].get_extent()
    depth_spacing = (depth_high - depth_low) / raster.shape[0]
    depth = depth_low + depth_spacing * (np.arange(raster.shape[0]) + 0.5)
    assert isinstance(axis.images[0].norm, AsinhNorm)
    interpolated = np.interp(depth, [0, 1, 2], [10, 100, 1000])
    expected = np.broadcast_to(interpolated[:, None], raster.shape)
    assert np.ma.filled(raster, np.nan) == pytest.approx(expected, abs=1e-12)
    for row in np.ma.filled(raster, np.nan):
        assert np.ptp(row) == pytest.approx(0.0, abs=1e-12)
    for node_depth in (0.0, 1.0, 2.0):
        rows = np.flatnonzero(np.isclose(depth, node_depth, atol=1e-12, rtol=0.0))
        assert len(rows)
        assert np.ma.filled(raster, np.nan)[rows, 0] == pytest.approx(
            10 ** (1.0 + node_depth), abs=1e-12
        )


def test_mesh_doping_2d_raster_interpolates_net_concentration_and_draws_zero_crossing(
    monkeypatch,
):
    saved: dict[str, Figure] = {}
    monkeypatch.setattr(
        figures,
        "save",
        lambda figure, folder, name, *suffixes: saved.setdefault(name, figure),
    )
    lateral, depth = np.meshgrid(np.arange(3.0), np.arange(3.0))
    points = np.column_stack((depth.ravel(), lateral.ravel()))
    elements = []
    for row in range(2):
        for column in range(2):
            lower_left = row * 3 + column
            elements.extend(
                [
                    [lower_left, lower_left + 1, lower_left + 4],
                    [lower_left, lower_left + 4, lower_left + 3],
                ]
            )
    data = {
        "dimension": 2,
        "points": points,
        "elements": np.asarray(elements),
        "net": np.where(
            depth.ravel() == 0.0,
            1e16,
            np.where(depth.ravel() == 2.0, -1e16, 0.0),
        ),
        "axes": ("z", "x"),
    }

    mesh_draw.mesh_doping(data, ".", "two-dimensional")

    axis = saved["mesh_doping"].axes[0]
    raster = np.ma.filled(np.ma.asarray(axis.images[0].get_array()), np.nan)
    _, _, depth_high, depth_low = axis.images[0].get_extent()
    depth_spacing = (depth_high - depth_low) / raster.shape[0]
    image_depth = depth_low + depth_spacing * (np.arange(raster.shape[0]) + 0.5)
    assert isinstance(axis.images[0].norm, AsinhNorm)
    expected = 1e16 * (1.0 - image_depth)
    assert raster == pytest.approx(
        np.broadcast_to(expected[:, None], raster.shape), abs=1e-12
    )
    for row in raster:
        assert np.ptp(row) == pytest.approx(0.0, abs=1e-12)
    zero_rows = np.flatnonzero(np.isclose(image_depth, 1.0, atol=1e-12, rtol=0.0))
    assert len(zero_rows)
    assert np.max(np.abs(raster[zero_rows])) == 0.0


def test_mesh_doping_2d_rows_are_finer_than_the_flattest_triangle(monkeypatch):
    saved: dict[str, Figure] = {}
    monkeypatch.setattr(
        figures,
        "save",
        lambda figure, folder, name, *suffixes: saved.setdefault(name, figure),
    )
    flattest = 0.01
    lateral, depth = np.meshgrid(np.arange(3.0), np.array([0.0, flattest, 1.0]))
    points = np.column_stack((depth.ravel(), lateral.ravel()))
    elements = []
    for row in range(2):
        for column in range(2):
            lower_left = row * 3 + column
            elements.extend(
                [
                    [lower_left, lower_left + 1, lower_left + 4],
                    [lower_left, lower_left + 4, lower_left + 3],
                ]
            )
    data = {
        "dimension": 2,
        "points": points,
        "elements": np.asarray(elements),
        "net": 10.0 ** (16.0 - depth.ravel()),
        "axes": ("z", "x"),
    }

    mesh_draw.mesh_doping(data, ".", "two-dimensional")

    axis = saved["mesh_doping"].axes[0]
    rows = np.ma.asarray(axis.images[0].get_array()).shape[0]
    _, _, depth_high, depth_low = axis.images[0].get_extent()
    row_spacing = (depth_high - depth_low) / rows
    assert row_spacing / (flattest / 2) <= 1.0 + 1e-9


def test_mesh_doping_uses_the_node_layer_nearest_middle_y(monkeypatch):
    saved: dict[str, Figure] = {}
    monkeypatch.setattr(
        figures,
        "save",
        lambda figure, folder, name, *suffixes: saved.setdefault(name, figure),
    )
    data = _tensor_tetrahedral_mesh((0.0, 1.0, 3.0, 10.0))
    mesh_draw.mesh_doping(data, ".", "tensor")
    axis = saved["mesh_doping"].axes[0]
    assert axis.texts[0].get_text() == "nodes at y = 3 um"
    faces = mesh_draw.faces_on_plane(data["points"], data["elements"], 2, 3.0)
    assert np.all(data["points"][faces, 2] == pytest.approx(3.0, abs=1e-12))


def test_mesh_doping_rejects_a_layer_without_a_tetrahedron_face():
    data = {
        "dimension": 3,
        "points": np.array([[0, 0, 0], [1, 1, 1], [2, 3, 2], [3, 10, 3]], float),
        "elements": np.array([[0, 1, 2, 3]]),
        "net": np.ones(4),
        "axes": ("z", "x", "y"),
    }
    with pytest.raises(ValueError, match="no tetrahedron face"):
        mesh_draw.mesh_doping(data, ".", "one_tetrahedron")


def test_mesh_doping_2d_grid_beyond_the_pixel_limit_is_an_error(monkeypatch):
    lateral, depth = np.meshgrid(np.arange(3.0), np.array([0.0, 0.01, 1.0]))
    triangles = []
    for row in range(2):
        for column in range(2):
            lower_left = row * 3 + column
            triangles.extend(
                [
                    [lower_left, lower_left + 1, lower_left + 4],
                    [lower_left, lower_left + 4, lower_left + 3],
                ]
            )
    values = 10.0 ** (16.0 - depth.ravel())
    regions = [(lateral.ravel(), depth.ravel(), triangles, values)]

    monkeypatch.setattr(mesh_draw, "RASTER_PIXEL_LIMIT", 2000)
    image = mesh_draw._draw_regions_on_grid(Figure().subplots(), regions, AsinhNorm())
    assert np.ma.asarray(image.get_array()).shape == (201, 5)

    # Past the limit both axes are coarsened by sqrt(1000 / 1005) to fit it.
    monkeypatch.setattr(mesh_draw, "RASTER_PIXEL_LIMIT", 1000)
    image = mesh_draw._draw_regions_on_grid(Figure().subplots(), regions, AsinhNorm())
    grid = np.ma.asarray(image.get_array())
    assert grid.shape == (200, 4)
    assert grid.size <= 1000
    # The coarser grid still follows the doping falling with depth.
    column = grid[:, 2]
    assert np.all(np.diff(np.ma.getdata(column)) < 0)


def test_mesh_of_cleans_up_devsim_when_doping_fails(tmp_path: Path) -> None:
    content = json.loads(
        (
            Path(__file__).resolve().parents[3]
            / "src"
            / "raser"
            / "components"
            / "device"
            / "HPK-Si-PiN.json"
        ).read_text(encoding="utf-8")
    )
    content["det_name"] = "broken_doping_pin"
    content["mesh"]["1D_mesh"]["region"][0]["region"] = "broken_doping_pin"
    for contact in content["mesh"]["1D_mesh"]["contact"]:
        contact["region"] = "broken_doping_pin"
    content["doping"]["Donors"] = "1/("
    device_path = tmp_path / "broken_doping_pin.json"
    device_path.write_text(json.dumps(content), encoding="utf-8")

    with pytest.raises(Exception):
        mesh_draw.mesh_of(Detector(str(device_path)))

    assert list(devsim.get_device_list()) == []
    assert list(devsim.get_mesh_list()) == []


def test_mesh_of_preserves_preexisting_devsim_device_and_mesh() -> None:
    device = Detector("HPK-Si-PiN")
    DevsimMesh(device, {"weightfield": False}).mesh_define(write=False)
    try:
        with pytest.raises(Exception, match="already exists"):
            mesh_draw.mesh_of(Detector("HPK-Si-PiN"))

        assert "HPK-Si-PiN" in devsim.get_device_list()
        assert "HPK-Si-PiN" in devsim.get_mesh_list()
    finally:
        if "HPK-Si-PiN" in devsim.get_device_list():
            devsim.delete_device(device="HPK-Si-PiN")
        if "HPK-Si-PiN" in devsim.get_mesh_list():
            devsim.delete_mesh(mesh="HPK-Si-PiN")


def test_mesh_of_reads_multiregion_hemt_and_draws_each_region(monkeypatch) -> None:
    import matplotlib.pyplot as plt

    data = mesh_draw.mesh_of(Detector("AlGaN_GaN_HEMT_TRANSPORT_V1"))

    assert [block["region"] for block in data["regions"]] == [
        "AlGaN_barrier",
        "GaN_buffer",
    ]
    assert len(data["points"]) == sum(len(block["points"]) for block in data["regions"])
    assert len(data["elements"]) == sum(
        len(block["elements"]) for block in data["regions"]
    )
    assert np.all(np.isfinite(data["net"]))
    assert list(devsim.get_device_list()) == []
    assert list(devsim.get_mesh_list()) == []

    # Verify per-region interpolation across a shared interface with a doping jump.
    saved: dict[str, Figure] = {}
    monkeypatch.setattr(
        figures,
        "save",
        lambda figure, folder, name, *suffixes: saved.setdefault(name, figure),
    )
    r0_pts = np.array([[0.0, 0.0], [1.0, 0.0], [0.0, 1.0], [1.0, 1.0]])
    r1_pts = np.array([[0.0, 1.0], [1.0, 1.0], [0.0, 2.0], [1.0, 2.0]])
    tris = np.array([[0, 1, 3], [0, 3, 2]])
    synthetic_multi = {
        "dimension": 2,
        "points": np.concatenate([r0_pts, r1_pts]),
        "elements": np.concatenate([tris, tris + len(r0_pts)]),
        "net": np.concatenate([np.zeros(4), np.full(4, 1e15)]),
        "axes": ("z", "x"),
        "regions": [
            {
                "region": "AlGaN_barrier",
                "points": r0_pts,
                "elements": tris,
                "net": np.zeros(4),
            },
            {
                "region": "GaN_buffer",
                "points": r1_pts,
                "elements": tris,
                "net": np.full(4, 1e15),
            },
        ],
    }
    mesh_draw.mesh(synthetic_multi, ".", "hemt_mini")
    mesh_draw.mesh_doping(synthetic_multi, ".", "hemt_mini")
    try:
        raster = np.ma.asarray(saved["mesh_doping"].axes[0].images[0].get_array())
        assert raster.count() == raster.size
        assert float(raster.min()) == pytest.approx(0.0, abs=1e-12)
        assert float(raster.max()) == pytest.approx(1e15, abs=1e-12)
    finally:
        for fig in saved.values():
            plt.close(fig)


def test_lateral_2d_mesh_draws_xy_plane(monkeypatch) -> None:
    import matplotlib.pyplot as plt

    from raser.core.device.geometry import mesh_axes

    axes = mesh_axes(Detector("3d_column_series"))
    assert axes == ("x", "y")

    saved: dict[str, Figure] = {}
    monkeypatch.setattr(
        figures,
        "save",
        lambda figure, folder, name, *suffixes: saved.setdefault(name, figure),
    )
    data = {
        "dimension": 2,
        "points": np.array([[0.0, 0.0], [50.0, 0.0], [50.0, 50.0], [0.0, 50.0]]),
        "elements": np.array([[0, 1, 2], [0, 2, 3]]),
        "net": np.array([1e19, 1e19, -1e19, 1e19]),
        "axes": axes,
    }
    mesh_draw.mesh(data, ".", "3d_column_series")
    mesh_draw.mesh_doping(data, ".", "3d_column_series")
    try:
        for name in ("mesh", "mesh_doping"):
            axis = saved[name].axes[0]
            assert axis.get_xlim() == pytest.approx((0.0, 50.0))
            assert axis.get_ylim() == pytest.approx((0.0, 50.0))
            assert axis.get_xlabel() == figures.label("x", "um")
            assert axis.get_ylabel() == figures.label("y", "um")
        raster = np.ma.asarray(saved["mesh_doping"].axes[0].images[0].get_array())
        assert raster.count() == raster.size
        assert float(raster[0, 0]) == pytest.approx(1e19, abs=1e-9)
        assert float(raster[-1, -1]) == pytest.approx(-1e19, abs=1e-9)
    finally:
        for fig in saved.values():
            plt.close(fig)


def test_mesh_doping_rejects_non_finite_net_doping() -> None:
    import matplotlib.pyplot as plt

    before = list(plt.get_fignums())
    bad_2d = {
        "dimension": 2,
        "points": np.array([[0.0, 0.0], [1.0, 0.0], [0.0, 1.0]]),
        "elements": np.array([[0, 1, 2]]),
        "net": np.array([1e12, np.nan, 1e14]),
        "axes": ("z", "x"),
    }
    with pytest.raises(ValueError, match="bad_2d.*NetDoping.*finite"):
        mesh_draw.mesh_doping(bad_2d, ".", "bad_2d")
    assert list(plt.get_fignums()) == before

    bad_1d = {
        "dimension": 1,
        "points": np.array([[0.0], [1.0]]),
        "elements": np.array([[0, 1]]),
        "net": np.array([1e12, np.inf]),
        "axes": ("z",),
    }
    with pytest.raises(ValueError, match="bad_1d.*NetDoping.*finite"):
        mesh_draw.mesh_doping(bad_1d, ".", "bad_1d")
    assert list(plt.get_fignums()) == before


def test_draw_regions_on_grid_checks_pixel_limit_before_triangulation(
    monkeypatch,
) -> None:
    lateral, depth = np.meshgrid(np.arange(3.0), np.array([0.0, 0.01, 1.0]))
    triangles = [
        [0, 1, 4],
        [0, 4, 3],
        [1, 2, 5],
        [1, 5, 4],
        [3, 4, 7],
        [3, 7, 6],
        [4, 5, 8],
        [4, 8, 7],
    ]
    values = 10.0 ** (16.0 - depth.ravel())

    monkeypatch.setattr(mesh_draw, "RASTER_PIXEL_LIMIT", 1000)
    image = mesh_draw._draw_regions_on_grid(
        Figure().subplots(),
        [(lateral.ravel(), depth.ravel(), triangles, values)],
        AsinhNorm(),
    )
    assert np.ma.asarray(image.get_array()).shape == (200, 4)


def test_draw_regions_on_grid_row_blocks_match_single_block_output(monkeypatch) -> None:
    h = np.array([0.0, 2.0, 0.0, 2.0, 1.0])
    v = np.array([0.0, 0.0, 2.0, 2.0, 1.0])
    tris = np.array([[0, 1, 4], [1, 3, 4], [3, 2, 4], [2, 0, 4]])
    vals = np.array([1.0, 2.0, 3.0, 4.0, 2.5])
    regions = [(h, v, tris, vals)]

    monkeypatch.setattr(mesh_draw, "_RASTER_BLOCK_PIXELS", 10**6)
    img_full = mesh_draw._draw_regions_on_grid(
        Figure().subplots(), regions, AsinhNorm()
    ).get_array()

    monkeypatch.setattr(mesh_draw, "_RASTER_BLOCK_PIXELS", 8)
    img_blocked = mesh_draw._draw_regions_on_grid(
        Figure().subplots(), regions, AsinhNorm()
    ).get_array()

    assert np.array_equal(np.ma.getmaskarray(img_full), np.ma.getmaskarray(img_blocked))
    assert np.allclose(np.ma.getdata(img_full)[~np.ma.getmaskarray(img_full)], np.ma.getdata(img_blocked)[~np.ma.getmaskarray(img_blocked)])


def test_a_slice_near_a_node_drops_its_sliver_and_the_section_draws() -> None:
    # One tetrahedron whose apex sits 1e-9 um below the cut plane z = 1:
    # the cut leaves a sliver 1e-9 um across, which used to ask for a grid
    # of ~1e10 pixels per axis and raise.
    points = np.array(
        [
            [0.0, 0.0, 0.0],
            [10.0, 0.0, 0.0],
            [0.0, 10.0, 0.0],
            [5.0, 5.0, 2.0],
            [0.0, 0.0, 1.0 - 1e-9],
            [10.0, 0.0, 2.0],
        ]
    )
    elements = np.array([[0, 1, 2, 3], [0, 1, 4, 5]])
    values = np.array([1e15, 2e15, 3e15, 4e15, 5e15, 6e15])
    h, v, tris, sliced = mesh_draw.slice_tetrahedra_on_plane(points, elements, values, 2, 1.0, 0, 1)
    assert len(tris) >= 1
    widths = np.ptp(np.asarray(h)[np.asarray(tris)], axis=1)
    assert widths.min() > 1e-6
    image = mesh_draw._draw_regions_on_grid(
        Figure().subplots(), [(h, v, tris, sliced)], AsinhNorm(), invert_vertical=False
    )
    grid = np.ma.asarray(image.get_array())
    assert grid.size <= mesh_draw.RASTER_PIXEL_LIMIT
    assert grid.count() > 0
