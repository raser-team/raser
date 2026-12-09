"""The mesh of a device and the net doping on its nodes, as the field stage
builds them before it solves, drawn without solving.

The mesh is the one the ``mesh`` section of the device file describes and
``DevsimMesh`` builds; the doping is the ``NetDoping`` model on its nodes.
"""

from typing import cast

import devsim
import matplotlib.pyplot
import matplotlib.tri
import numpy as np
from mpl_toolkits.mplot3d.art3d import Poly3DCollection
from mpl_toolkits.mplot3d.axes3d import Axes3D

from raser.core.device.build_device import Detector
from raser.core.field.create_mesh import DevsimMesh
from raser.core.field.create_mesh import mesh_axes
from raser.supports import figures
from raser.supports.paths import work_root

# The four triangular faces of a tetrahedron, by the indices of its nodes.
_TETRAHEDRON_FACES = np.array([[0, 1, 2], [0, 1, 3], [0, 2, 3], [1, 2, 3]])
# Grid points per smallest extent of a triangle along each axis of a doping
# image, so the thinnest triangle still spans whole image cells.
RASTER_SAMPLES_PER_SPACING = 2
# The most pixels a doping image may take; a mesh with a triangle so small
# that the image would need more is an error rather than a coarser image.
RASTER_PIXEL_LIMIT = 5e7


def _axis_label(physical):
    """The axis title [um] of a physical axis, "Depth" for the depth "z"."""
    return figures.label("Depth" if physical == "z" else physical, "um")


def _planar_axes(axes):
    """The (horizontal_col, vertical_col, horizontal_name, vertical_name,
    invert_vertical) of a two-dimensional mesh."""
    if set(axes) == {"x", "z"}:
        return axes.index("x"), axes.index("z"), "x", "z", True
    if set(axes) == {"x", "y"}:
        return axes.index("x"), axes.index("y"), "x", "y", False
    raise ValueError(f"unsupported 2D mesh axes {axes!r}")


def _section_axes(axis, horizontal, vertical, h_name="x", v_name="z", *, invert_vertical=True):
    """Lay out a 2D section: horizontal across, vertical down from 0 for depth
    ("z") or up from 0 for lateral ("y"), limited to its drawn extent."""
    axis.set_aspect("equal")
    axis.set_xlim(float(np.min(horizontal)), float(np.max(horizontal)))
    low, high = float(np.min(vertical)), float(np.max(vertical))
    axis.set_ylim((high, low) if invert_vertical else (low, high))
    axis.set_xlabel(_axis_label(h_name))
    axis.set_ylabel(_axis_label(v_name))


def _signed_log(net):
    """sign(net) log10(max(|net|, 1)) of the net doping, its unit dropped."""
    net = np.asarray(net, dtype=float)
    return np.sign(net) * np.log10(np.maximum(np.abs(net), 1.0))


def _limits(axis, points):
    """Set each range of a three-dimensional axis to the extent [um] of one
    column of points."""
    setters = (axis.set_xlim, axis.set_ylim, axis.set_zlim)
    for index, setter in enumerate(setters):
        low, high = float(points[:, index].min()), float(points[:, index].max())
        setter(low, high)


def mesh_of(device_name):
    """The mesh of a device and the net doping on its nodes, built as the
    field stage builds them, without solving.

    Parameters
    ----------
    device_name : str
        Name or path of the device, as ``Detector`` takes it.

    Returns
    -------
    dict
        "dimension" : int
            1, 2 or 3.
        "points" : ndarray of float, shape (nodes, dimension)
            The devsim coordinates x, y, z of the region's nodes, in um.
        "elements" : ndarray of int, shape (elements, dimension + 1)
            The node indices of each element.
        "net" : ndarray of float, shape (nodes,)
            The net doping N_D - N_A on the nodes, in cm^-3.
        "axes" : tuple of str
            The physical axis of each column of ``points``, from ``mesh_axes``.

    Raises
    ------
    SystemExit
        When the device reads its mesh from a Sentaurus TDR file, or its mesh
        section has no mesh kind that RASER builds for its dimension.
    """
    my_d = Detector(device_name)
    mesh_section = my_d.device_dict.get("mesh")
    if not isinstance(mesh_section, dict):
        mesh_section = {}
    if mesh_section.get("mesher") == "sde":
        raise SystemExit(
            f'{my_d.det_name}: its mesh is "mesher": "sde", read from a Sentaurus TDR file; '
            "RASER builds no mesh of it to draw"
        )
    dimension = my_d.dimension
    if dimension not in (1, 2, 3):
        raise SystemExit(
            f"{my_d.det_name}: its dimension is {dimension}, which RASER builds no mesh of to draw"
        )
    mesh_kinds = {
        1: {"1D_mesh"},
        2: {"gmsh_mesh", "2D_mesh"},
        3: {"gmsh_mesh"},
    }[dimension]
    if not any(mesh_section.get(kind) for kind in mesh_kinds):
        listed = ", ".join(f'"{key}"' for key in mesh_section) or '"<none>"'
        raise SystemExit(
            f'{my_d.det_name}: its mesh is {listed}, which RASER does not build; '
            "RASER draws no mesh of this kind"
        )
    had_device = my_d.device in devsim.get_device_list()
    had_mesh = my_d.device in devsim.get_mesh_list()
    region_blocks = []
    try:
        DevsimMesh(my_d, {"weightfield": False, "ac-weightfield": False}).mesh_define(
            write=False
        )
        regions = [
            r
            for r in devsim.get_region_list(device=my_d.device)
            if "NetDoping" in devsim.get_node_model_list(device=my_d.device, region=r)
        ]
        if not regions:
            raise ValueError(
                f"{my_d.det_name}: no region on device {my_d.device!r} has a NetDoping model"
            )
        offset = 0
        combined_elements = []
        for region in regions:
            r_points = np.column_stack(
                [
                    np.array(
                        devsim.get_node_model_values(
                            device=my_d.device, region=region, name=name
                        )
                    )
                    * 1e-2
                    / figures.UNIT["um"]
                    for name in ("x", "y", "z")[: my_d.dimension]
                ]
            )
            r_elements = np.array(
                devsim.get_element_node_list(device=my_d.device, region=region),
                dtype=int,
            )
            r_net = np.array(
                devsim.get_node_model_values(
                    device=my_d.device, region=region, name="NetDoping"
                )
            )
            region_blocks.append(
                {"region": region, "points": r_points, "elements": r_elements, "net": r_net}
            )
            combined_elements.append(r_elements + offset)
            offset += len(r_points)
        points = np.concatenate([b["points"] for b in region_blocks], axis=0)
        elements = np.concatenate(combined_elements, axis=0)
        net = np.concatenate([b["net"] for b in region_blocks], axis=0)
    finally:
        if not had_device and my_d.device in devsim.get_device_list():
            devsim.delete_device(device=my_d.device)
        if not had_mesh and my_d.device in devsim.get_mesh_list():
            devsim.delete_mesh(mesh=my_d.device)
    return {
        "dimension": my_d.dimension,
        "points": points,
        "elements": elements,
        "net": net,
        "axes": mesh_axes(my_d),
        "regions": region_blocks,
    }


def surface_facets(elements):
    """The triangular faces of tetrahedra that belong to exactly one
    tetrahedron: the surface of a tetrahedral mesh.

    Parameters
    ----------
    elements : array_like of int, shape (tetrahedra, 4)
        The node indices of each tetrahedron.

    Returns
    -------
    ndarray of int, shape (facets, 3)
        The node indices of each surface triangle, its three indices sorted.
    """
    elements = np.asarray(elements, dtype=int)
    if elements.ndim != 2 or elements.shape[1] != 4:
        raise ValueError(
            f"elements {elements.shape} are not tetrahedra: they must be (M, 4)"
        )
    faces = np.sort(elements[:, _TETRAHEDRON_FACES].reshape(-1, 3), axis=1)
    unique, counts = np.unique(faces, axis=0, return_counts=True)
    return unique[counts == 1]


def faces_on_plane(points, elements, normal_axis, position):
    """The triangular tetrahedron faces whose nodes all lie on a plane.

    Parameters
    ----------
    points : array_like of float, shape (nodes, 3)
    elements : array_like of int, shape (tetrahedra, 4)
    normal_axis : int
        The column of points normal to the plane.
    position : float
        The plane position in that column.

    Returns
    -------
    ndarray of int, shape (faces, 3)
        The node indices of the unique triangular faces on the plane, each
        face's indices sorted.
    """
    points = np.asarray(points, dtype=float)
    elements = np.asarray(elements, dtype=int)
    faces = elements[:, _TETRAHEDRON_FACES].reshape(-1, 3)
    on_plane = np.all(points[faces, normal_axis] == position, axis=1)
    faces = faces[on_plane]
    if not len(faces):
        return np.empty((0, 3), dtype=int)
    return np.unique(np.sort(faces, axis=1), axis=0)


def _mesh_regions(mesh_data):
    """Per-region meshes of mesh_data, defaulting to the combined single block."""
    return mesh_data.get("regions") or [mesh_data]


def _draw_regions_on_grid(axis, regions, limit, *, invert_vertical=True):
    """Draw node values over one or more triangular regions onto a shared regular
    grid finer than the smallest triangle; raise ValueError past RASTER_PIXEL_LIMIT."""
    prepared = []
    min_h, min_v, x0, x1, d0, d1 = np.inf, np.inf, np.inf, -np.inf, np.inf, -np.inf
    for horizontal, vertical, triangles, values in regions:
        h, v = np.asarray(horizontal, dtype=float), np.asarray(vertical, dtype=float)
        tris, vals = np.asarray(triangles), np.asarray(values, dtype=float)
        if not (np.all(np.isfinite(h)) and np.all(np.isfinite(v))):
            raise ValueError("mesh coordinates must be finite to draw the doping image")
        if not np.all(np.isfinite(vals)):
            raise ValueError("mesh doping values must be finite to draw the doping image")
        pos_h = (eh := np.ptp(h[tris], axis=1))[eh > 0]
        pos_v = (ev := np.ptp(v[tris], axis=1))[ev > 0]
        if not len(pos_h) or not len(pos_v):
            raise ValueError("mesh triangles have zero extent along an axis")
        min_h, min_v = min(min_h, float(pos_h.min())), min(min_v, float(pos_v.min()))
        x0, x1 = min(x0, float(h.min())), max(x1, float(h.max()))
        d0, d1 = min(d0, float(v.min())), max(d1, float(v.max()))
        prepared.append((h, v, tris, vals))
    lateral_ratio = (x1 - x0) / (min_h / RASTER_SAMPLES_PER_SPACING)
    depth_ratio = (d1 - d0) / (min_v / RASTER_SAMPLES_PER_SPACING)
    if not (np.isfinite(lateral_ratio) and np.isfinite(depth_ratio)):
        raise ValueError(
            f"the regular grid finer than the smallest triangle overflows the pixel limit "
            f"{RASTER_PIXEL_LIMIT:g}; the narrowest triangle spans {min_h:g} um across "
            f"and the flattest {min_v:g} um in depth"
        )
    columns, rows = int(np.ceil(lateral_ratio)) + 1, int(np.ceil(depth_ratio)) + 1
    if rows * columns > RASTER_PIXEL_LIMIT:
        raise ValueError(
            f"the regular grid finer than the smallest triangle needs {rows}×{columns} "
            f"pixels, more than {RASTER_PIXEL_LIMIT:g}; the narrowest triangle spans "
            f"{min_h:g} um across and the flattest {min_v:g} um in depth"
        )
    lateral_grid, depth_grid = np.linspace(x0, x1, columns), np.linspace(d0, d1, rows)
    dx, dd = lateral_grid[1] - lateral_grid[0], depth_grid[1] - depth_grid[0]
    if len(prepared) == 1:
        h, v, tris, vals = prepared[0]
        grid = matplotlib.tri.LinearTriInterpolator(
            matplotlib.tri.Triangulation(h, v, tris), vals
        )(*np.meshgrid(lateral_grid, depth_grid))
    else:
        grid = np.ma.masked_all((rows, columns), dtype=float)
        for h, v, tris, vals in prepared:
            c0 = max(0, int(np.searchsorted(lateral_grid, h.min(), side="left")) - 1)
            c1 = min(columns, int(np.searchsorted(lateral_grid, h.max(), side="right")) + 1)
            r0 = max(0, int(np.searchsorted(depth_grid, v.min(), side="left")) - 1)
            r1 = min(rows, int(np.searchsorted(depth_grid, v.max(), side="right")) + 1)
            part = matplotlib.tri.LinearTriInterpolator(
                matplotlib.tri.Triangulation(h, v, tris), vals
            )(*np.meshgrid(lateral_grid[c0:c1], depth_grid[r0:r1]))
            valid = ~np.ma.getmaskarray(part)
            grid[r0:r1, c0:c1][valid] = np.ma.getdata(part)[valid]
    extent = (
        (x0 - dx / 2, x1 + dx / 2, d1 + dd / 2, d0 - dd / 2)
        if invert_vertical
        else (x0 - dx / 2, x1 + dx / 2, d0 - dd / 2, d1 + dd / 2)
    )
    return axis.imshow(
        grid,
        interpolation="nearest",
        origin="upper" if invert_vertical else "lower",
        extent=extent,
        aspect="auto",
        cmap="RdBu_r",
        vmin=-limit,
        vmax=limit,
    )


def _draw_on_grid(axis, lateral, depth, triangles, values, limit, *, invert_vertical=True):
    """Draw values on the nodes of triangles onto axis as an image on a regular
    grid finer than the smallest triangle; return the image."""
    return _draw_regions_on_grid(
        axis, [(lateral, depth, triangles, values)], limit, invert_vertical=invert_vertical
    )


def mesh(mesh_data, folder, name):
    """Draw the mesh of a device into folder/mesh.png, and return that path.

    Parameters
    ----------
    mesh_data : dict
        The result of ``mesh_of``.
    folder : str or pathlib.Path
        Where the figure is written.
    name : str
        The device name in the title.

    A one-dimensional mesh is drawn as one marker per node, at its depth [um]
    and its distance to the next node [um]; a two-dimensional one as its
    triangles; a three-dimensional one as the surface triangles, its faces
    that belong to one tetrahedron.
    """
    points = np.asarray(mesh_data["points"], dtype=float)
    elements = np.asarray(mesh_data["elements"], dtype=int)
    axes = tuple(mesh_data["axes"])
    title = name
    note = f"{len(points)} nodes, {len(elements)} elements"

    if mesh_data["dimension"] == 1:
        depth = points[:, 0]
        figure, axis = figures.new()
        axis.plot(
            depth[:-1],
            np.diff(depth),
            color=figures.TOTAL,
            marker="o",
            markersize=2,
            linewidth=0.6,
        )
        axis.set_xlabel(_axis_label(axes[0]))
        axis.set_ylabel(figures.label("Distance to the next node", "um"))
        axis.set_title(title)
        figures.in_frame_note(axis, note)
    elif mesh_data["dimension"] == 2:
        h_col, v_col, h_name, v_name, invert_v = _planar_axes(axes)
        figure, axis = figures.new()
        for block in _mesh_regions(mesh_data):
            block_points = np.asarray(block["points"], dtype=float)
            block_elements = np.asarray(block["elements"], dtype=int)
            triangulation = matplotlib.tri.Triangulation(
                block_points[:, h_col], block_points[:, v_col], block_elements
            )
            axis.triplot(triangulation, color=figures.TOTAL, linewidth=0.4)
        _section_axes(
            axis,
            points[:, h_col],
            points[:, v_col],
            h_name,
            v_name,
            invert_vertical=invert_v,
        )
        axis.set_title(title)
        figures.in_frame_note(axis, note)
    else:
        facets = surface_facets(elements)
        matplotlib.rcParams.update(figures.STYLE)
        figure = matplotlib.pyplot.figure(
            figsize=(figures.WIDTH_INCHES, figures.HEIGHT_INCHES)
        )
        axis3d = cast(Axes3D, figure.add_subplot(projection="3d"))
        axis3d.add_collection3d(
            Poly3DCollection(
                points[facets],
                facecolors="#cfe0ee",
                edgecolors="0.35",
                linewidths=0.2,
            )
        )
        _limits(axis3d, points)
        axis3d.set_xlabel(_axis_label(axes[0]))
        axis3d.set_ylabel(_axis_label(axes[1]))
        axis3d.set_zlabel(_axis_label(axes[2]))
        axis3d.set_title(title)
        figures.in_frame_note(axis3d, note, three_dimensional=True)
    return figures.save(figure, folder, "mesh")


def mesh_doping(mesh_data, folder, name):
    """Draw the net doping on the mesh nodes into folder/mesh_doping.png, and return that path.

    Parameters
    ----------
    mesh_data : dict
        The result of ``mesh_of``.
    folder : str or pathlib.Path
        Where the figure is written.
    name : str
        The device name in the title.

    Each node is coloured by sign(N_D - N_A) log10|N_D - N_A| on a symmetric
    scale: a scatter against the depth in one dimension; in two and three the
    values linearly interpolated over triangles onto a regular grid with
    RASTER_SAMPLES_PER_SPACING points per smallest extent of a triangle along
    each axis, the mesh's
    own triangles in two and, in three, its tetrahedron faces on the node
    layer nearest the middle of the y range.
    """
    points = np.asarray(mesh_data["points"], dtype=float)
    elements = np.asarray(mesh_data["elements"], dtype=int)
    axes = tuple(mesh_data["axes"])
    net = np.asarray(mesh_data["net"], dtype=float)
    if not net.size:
        raise ValueError(f"{name}: NetDoping has no values")
    if not np.all(np.isfinite(net)):
        raise ValueError(f"{name}: NetDoping values must be finite")
    signed = _signed_log(net)
    limit = float(np.abs(signed).max())
    label = "sign(N_D - N_A) log10|N_D - N_A|"
    title = name

    if mesh_data["dimension"] == 1:
        figure, axis = figures.new()
        drawn = axis.scatter(
            points[:, 0],
            signed,
            c=signed,
            cmap="RdBu_r",
            vmin=-limit,
            vmax=limit,
            s=12,
        )
        axis.set_xlabel(_axis_label(axes[0]))
        axis.set_ylabel(label)
        axis.set_title(title)
        figure.colorbar(drawn, ax=axis).set_label(label)
    elif mesh_data["dimension"] == 2:
        h_col, v_col, h_name, v_name, invert_v = _planar_axes(axes)
        region_inputs = [
            (
                np.asarray(block["points"], dtype=float)[:, h_col],
                np.asarray(block["points"], dtype=float)[:, v_col],
                np.asarray(block["elements"], dtype=int),
                _signed_log(block["net"]),
            )
            for block in _mesh_regions(mesh_data)
        ]
        figure, axis = figures.new()
        try:
            drawn = _draw_regions_on_grid(
                axis, region_inputs, limit, invert_vertical=invert_v
            )
            _section_axes(
                axis,
                points[:, h_col],
                points[:, v_col],
                h_name,
                v_name,
                invert_vertical=invert_v,
            )
            axis.set_title(title)
            figure.colorbar(drawn, ax=axis).set_label(label)
        except Exception:
            matplotlib.pyplot.close(figure)
            raise
    else:
        normal = axes.index("y")
        middle = 0.5 * (points[:, normal].min() + points[:, normal].max())
        layers = np.unique(points[:, normal])
        layer = min(layers, key=lambda value: (abs(value - middle), value))
        triangles = faces_on_plane(points, elements, normal, layer)
        if not len(triangles):
            raise ValueError(
                f"{name}: no tetrahedron face lies on the node layer y = "
                f"{layer:.4g} um, the one nearest the middle of y"
            )
        node_indices, triangles = np.unique(triangles, return_inverse=True)
        triangles = triangles.reshape(-1, 3)
        lateral = points[node_indices, axes.index("x")]
        depth = points[node_indices, axes.index("z")]
        figure, axis = figures.new()
        try:
            drawn = _draw_on_grid(
                axis, lateral, depth, triangles, signed[node_indices], limit
            )
            _section_axes(axis, lateral, depth)
            axis.set_title(title)
            figures.in_frame_note(axis, f"nodes at y = {layer:.4g} um")
            figure.colorbar(drawn, ax=axis).set_label(label)
        except Exception:
            matplotlib.pyplot.close(figure)
            raise
    return figures.save(figure, folder, "mesh_doping")


def draw(device_name):
    """Draw the mesh and the net doping of a device into
    work/<device>/plots/, and return the two paths."""
    my_d = Detector(device_name)
    mesh_data = mesh_of(device_name)
    folder = work_root() / my_d.det_name / "plots"
    return [
        mesh(mesh_data, folder, my_d.det_name),
        mesh_doping(mesh_data, folder, my_d.det_name),
    ]
