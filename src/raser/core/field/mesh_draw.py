"""The mesh of a device and the net doping on its nodes, as the field stage
builds them before it solves, drawn without solving.

The mesh is the one the ``mesh`` section of the device file describes and
``DevsimMesh`` builds; the doping is the ``NetDoping`` model on its nodes.
"""

import pickle
from pathlib import Path
from typing import Any, cast

import matplotlib.pyplot
import matplotlib.tri
import numpy as np
from matplotlib.ticker import LogFormatterMathtext
from mpl_toolkits.mplot3d.art3d import Poly3DCollection
from mpl_toolkits.mplot3d.axes3d import Axes3D

from raser.core.device.draw import NET_DOPING_LABEL, front_implant_limit, net_doping_colorbar, net_doping_norm
from raser.core.device.draw import plot_doping_profile
from raser.core.device.geometry import mesh_axes
from raser.core.field.assets import written_whole
from raser.core.field.devsim_draw import doping_boundaries, _um
from raser.core.field.devsim_draw import _axis_label
from raser.core.field.reading import Reading
from raser.supports import figures


# The four triangular faces of a tetrahedron, by the indices of its nodes.
_TETRAHEDRON_FACES = np.array([[0, 1, 2], [0, 1, 3], [0, 2, 3], [1, 2, 3]])
# Grid points per smallest extent of a triangle along each axis of a doping
# image, so the thinnest triangle still spans whole image cells.
RASTER_SAMPLES_PER_SPACING = 2
# The most pixels a doping image may take; a mesh with a triangle so small
# that the image would need more is an error rather than a coarser image.
RASTER_PIXEL_LIMIT = 5e7
# Target pixels interpolated per row block (at least one full row; wide grids bound to one row).
_RASTER_BLOCK_PIXELS = 262_144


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


def _limits(axis, points):
    """Set each range of a three-dimensional axis to the extent [um] of one
    column of points."""
    setters = (axis.set_xlim, axis.set_ylim, axis.set_zlim)
    for index, setter in enumerate(setters):
        low, high = float(points[:, index].min()), float(points[:, index].max())
        setter(low, high)


def _figure_axes(my_d):
    """The device axis of each mesh coordinate, as the figures lay it out:
    mesh_axes, except for the layered two-dimensional mesh of a HEMT
    ("hemt_physics"), whose solver and own figures read its first coordinate
    as the position across the surface and its second as the depth."""
    if my_d.dimension == 2 and "hemt_physics" in my_d.device_dict:
        return ("x", "z")
    return mesh_axes(my_d)


def _mesh_line_width(figure, horizontal, vertical, triangles):
    """Line width [pt] that keeps the triangles of a dense mesh apart: a third
    of the median of their smaller drawn extent, from 0.1 pt to the 0.4 pt of
    a mesh whose triangles are wide enough."""
    width_pt, height_pt = figure.get_size_inches() * 72
    scale = min(width_pt / np.ptp(horizontal), height_pt / np.ptp(vertical))
    extent = np.minimum(
        np.ptp(horizontal[triangles], axis=1), np.ptp(vertical[triangles], axis=1)
    )
    return float(np.clip(np.median(extent) * scale / 3, 0.1, 0.4))


def mesh_data_from_devsim(my_d):
    """Extract mesh coordinates, elements, and NetDoping from an already-built
    DEVSIM device `my_d.device` without creating or deleting it, and without
    recording extra reads on a `Reading` wrapper."""
    # devsim is an optional dependency; load only when reading from a DEVSIM device.
    import devsim

    raw = my_d
    while isinstance(raw, Reading):
        raw = raw._d
    my_d = raw

    regions = [
        r
        for r in devsim.get_region_list(device=my_d.device)
        if "NetDoping" in devsim.get_node_model_list(device=my_d.device, region=r)
    ]
    if not regions:
        raise ValueError(
            f"{my_d.det_name}: no region on device {my_d.device!r} has a NetDoping model"
        )
    region_blocks = []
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
    data = {
        "dimension": my_d.dimension,
        "points": points,
        "elements": elements,
        "net": net,
        "axes": _figure_axes(my_d),
        "regions": region_blocks,
    }
    if my_d.dimension == 3 and my_d.device_dict["mesh"]["gmsh_mesh"].get("tetrahedral_quadrature"):
        # Each centroid model is repeated at the six edges of its tetrahedron.
        def density(name):
            values = devsim.get_element_model_values(
                device=my_d.device, region=regions[0], name=name
            )
            return np.asarray(values).reshape(len(elements), 6)[:, 0]

        data["cell_net"] = density("Cell_Donors") - density("Cell_Acceptors")
    return data


def mesh_data_from_msh(msh_path, dimension, axes, region_gmsh_names=None):
    """Extract pure mesh coordinates [um] and elements of `dimension` from a Gmsh
    MSH 2.2 file without doping or DEVSIM."""
    # gmsh is an optional dependency; load only when reading a .msh file.
    import gmsh

    from raser.core.field.gmsh_mesh.validator import initialize

    msh_path = Path(msh_path)
    dimension = int(dimension)
    if dimension not in (1, 2, 3):
        raise ValueError(f"{msh_path}: unsupported mesh dimension {dimension}")
    initialize(gmsh)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.open(str(msh_path))
        tags, coordinates, _ = gmsh.model.mesh.getNodes()
        if len(tags) == 0:
            raise ValueError(f"{msh_path}: the mesh has no nodes")
        tag_array = np.asarray(tags, dtype=int)
        all_points = np.asarray(coordinates, dtype=float).reshape(-1, 3)
        index = np.full(int(tag_array.max()) + 1, -1, dtype=int)
        index[tag_array] = np.arange(len(tag_array), dtype=int)

        if region_gmsh_names:
            wanted = list(dict.fromkeys(region_gmsh_names))
            wanted_set = set(wanted)
            by_name: dict[str, list[int]] = {name: [] for name in wanted}
            for dim, tag in gmsh.model.getPhysicalGroups(dimension):
                phys_name = gmsh.model.getPhysicalName(dim, tag)
                if phys_name in wanted_set:
                    by_name[phys_name].extend(
                        gmsh.model.getEntitiesForPhysicalGroup(dim, tag)
                    )
            missing = [name for name in wanted if not by_name[name]]
            if missing:
                raise ValueError(
                    f"{msh_path}: missing physical group(s) of dimension {dimension}: "
                    f"{', '.join(missing)}"
                )
            entities = [entity for name in wanted for entity in by_name[name]]
            entities_by_name = by_name
        else:
            entities = [tag for _, tag in gmsh.model.getEntities(dimension)]
            entities_by_name = None

        chunks = []
        matched_names: set[str] = set()
        for entity in entities:
            kinds, _, node_tags_list = gmsh.model.mesh.getElements(dimension, entity)
            entity_had = False
            for kind, node_tags in zip(kinds, node_tags_list):
                _, elem_dim, _, count, _, corners = (
                    gmsh.model.mesh.getElementProperties(kind)
                )
                if elem_dim != dimension or corners != dimension + 1:
                    continue
                nodes_of = np.asarray(node_tags, dtype=int).reshape(-1, count)[
                    :, :corners
                ]
                if len(nodes_of):
                    chunks.append(index[nodes_of])
                    entity_had = True
            if entity_had and entities_by_name is not None:
                for phys_name, group_entities in entities_by_name.items():
                    if entity in group_entities:
                        matched_names.add(phys_name)
        if entities_by_name is not None:
            empty_names = [
                name for name in entities_by_name if name not in matched_names
            ]
            if empty_names:
                raise ValueError(
                    f"{msh_path}: physical group(s) have no simplex elements of "
                    f"dimension {dimension}: {', '.join(empty_names)}"
                )
        if not chunks:
            raise ValueError(
                f"{msh_path}: no simplex elements of dimension {dimension} found"
            )
        raw_elements = np.concatenate(chunks, axis=0)
    finally:
        gmsh.finalize()

    used, remapped = np.unique(raw_elements, return_inverse=True)
    points_um = all_points[used, :dimension] * (1e-2 / figures.UNIT["um"])
    elements = remapped.reshape(-1, dimension + 1)
    if dimension == 2:
        tri_pts = points_um[elements]
        e1 = tri_pts[:, 1] - tri_pts[:, 0]
        e2 = tri_pts[:, 2] - tri_pts[:, 0]
        twice_area = np.abs(e1[:, 0] * e2[:, 1] - e1[:, 1] * e2[:, 0])
        if np.any(twice_area <= 0.0):
            raise ValueError(
                f"{msh_path}: mesh contains degenerate zero-area triangle(s)"
            )
    elif dimension == 3:
        tet_pts = points_um[elements]
        edges = tet_pts[:, 1:] - tet_pts[:, :1]
        six_vol = np.abs(np.linalg.det(edges))
        if np.any(six_vol <= 0.0):
            raise ValueError(
                f"{msh_path}: mesh contains degenerate zero-volume tetrahedron(s)"
            )
    return {
        "dimension": dimension,
        "points": points_um,
        "elements": elements,
        "axes": tuple(axes),
    }


def check_drawable(my_d):
    """Validate that `my_d` has a mesh RASER builds to draw; raise SystemExit otherwise."""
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
            f"{my_d.det_name}: its mesh is {listed}, which RASER does not build; "
            "RASER draws no mesh of this kind"
        )


def mesh_of(my_d):
    """The mesh of a device and the net doping on its nodes, built as the
    field stage builds them, without solving.

    Parameters
    ----------
    my_d : Detector
        The device, with the files it names made ready for this run as
        ``Detector`` takes them: the Gmsh mesh the field stage made or found.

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
        "cell_net" : optional ndarray of float, shape (elements,)
            Net doping in cm^-3 at tetrahedron centroids used by quadrature.
        "axes" : tuple of str
            The physical axis of each column of ``points``, from ``_figure_axes``.

    Raises
    ------
    SystemExit
        When the device reads its mesh from a Sentaurus TDR file, or its mesh
        section has no mesh kind that RASER builds for its dimension.
    """
    # devsim is optional, and create_mesh calls draw_devsim at runtime.
    import devsim

    from raser.core.field.create_mesh import DevsimMesh

    check_drawable(my_d)
    had_device = my_d.device in devsim.get_device_list()
    had_mesh = my_d.device in devsim.get_mesh_list()
    try:
        DevsimMesh(my_d, {"weightfield": False}).mesh_define(
            write=False
        )
        return mesh_data_from_devsim(my_d)
    finally:
        if not had_device and my_d.device in devsim.get_device_list():
            devsim.delete_device(device=my_d.device)
        if not had_mesh and my_d.device in devsim.get_mesh_list():
            devsim.delete_mesh(mesh=my_d.device)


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


def _draw_regions_on_grid(axis, regions, norm, *, invert_vertical=True):
    """Draw node values over one or more triangular regions onto a shared regular
    grid finer than the smallest triangle, coarsened to fit RASTER_PIXEL_LIMIT."""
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
    # RASTER_SAMPLES_PER_SPACING points per smallest extent of a triangle along
    # each axis; a grid that would pass RASTER_PIXEL_LIMIT is coarsened by the
    # same factor along both axes to fit it, and triangles finer than its step
    # are drawn by the pixels that fall in them.
    side = np.sqrt(RASTER_PIXEL_LIMIT)
    lateral_ratio = (x1 - x0) / (min_h / RASTER_SAMPLES_PER_SPACING)
    depth_ratio = (d1 - d0) / (min_v / RASTER_SAMPLES_PER_SPACING)
    columns = float(np.ceil(lateral_ratio)) + 1 if np.isfinite(lateral_ratio) else side
    rows = float(np.ceil(depth_ratio)) + 1 if np.isfinite(depth_ratio) else side
    if rows * columns > RASTER_PIXEL_LIMIT:
        shrink = np.sqrt(RASTER_PIXEL_LIMIT / (rows * columns))
        columns, rows = columns * shrink, rows * shrink
    columns, rows = max(int(columns), 2), max(int(rows), 2)
    lateral_grid, depth_grid = np.linspace(x0, x1, columns), np.linspace(d0, d1, rows)
    dx, dd = lateral_grid[1] - lateral_grid[0], depth_grid[1] - depth_grid[0]
    grid = np.ma.masked_all((rows, columns), dtype=float)
    for h, v, tris, vals in prepared:
        c0 = max(0, int(np.searchsorted(lateral_grid, h.min(), side="left")) - 1)
        c1 = min(columns, int(np.searchsorted(lateral_grid, h.max(), side="right")) + 1)
        r0 = max(0, int(np.searchsorted(depth_grid, v.min(), side="left")) - 1)
        r1 = min(rows, int(np.searchsorted(depth_grid, v.max(), side="right")) + 1)
        interpolator = matplotlib.tri.LinearTriInterpolator(
            matplotlib.tri.Triangulation(h, v, tris), vals
        )
        block = max(1, _RASTER_BLOCK_PIXELS // max(c1 - c0, 1))
        for start in range(r0, r1, block):
            stop = min(r1, start + block)
            part = interpolator(*np.meshgrid(lateral_grid[c0:c1], depth_grid[start:stop]))
            valid = ~np.ma.getmaskarray(part)
            grid[start:stop, c0:c1][valid] = np.ma.getdata(part)[valid]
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
        norm=norm,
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

    A two-dimensional mesh is drawn as its triangles; a three-dimensional one
    as the surface triangles, its faces that belong to one tetrahedron. A
    one-dimensional mesh has no such figure: mesh_doping marks its nodes.
    """
    if mesh_data["dimension"] == 1:
        raise ValueError(f"{name}: a one-dimensional mesh has no mesh figure")
    points = np.asarray(mesh_data["points"], dtype=float)
    elements = np.asarray(mesh_data["elements"], dtype=int)
    axes = tuple(mesh_data["axes"])
    title = name
    note = f"{len(points)} nodes, {len(elements)} elements"

    if mesh_data["dimension"] == 2:
        h_col, v_col, h_name, v_name, invert_v = _planar_axes(axes)
        figure, axis = figures.new()
        line_width = _mesh_line_width(figure, points[:, h_col], points[:, v_col], elements)
        for block in _mesh_regions(mesh_data):
            block_points = np.asarray(block["points"], dtype=float)
            block_elements = np.asarray(block["elements"], dtype=int)
            triangulation = matplotlib.tri.Triangulation(
                block_points[:, h_col], block_points[:, v_col], block_elements
            )
            axis.triplot(triangulation, color=figures.TOTAL, linewidth=line_width)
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

    With cell_net the central slice is flat-shaded per tetrahedron.
    Otherwise each node is coloured by N_D - N_A [cm^-3] on a symmetric asinh
    scale: a scatter against the depth in one dimension; in two and three the
    values linearly interpolated over triangles onto a regular grid with
    RASTER_SAMPLES_PER_SPACING points per smallest extent of a triangle along
    each axis (coarsened alike along both to fit RASTER_PIXEL_LIMIT), the mesh's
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
    norm = net_doping_norm(net)

    if mesh_data["dimension"] == 1:
        figure, axis = figures.new()
        drawn = axis.scatter(points[:, 0], net, c=net, cmap="RdBu_r", norm=norm, s=12)
        axis.set_yscale("asinh", linear_width=norm.linear_width)
        # Leave space for markers at either extreme of the colour scale.
        axis.set_ylim(norm.inverse([-0.025, 1.025]))
        axis.set_xlabel(_axis_label(axes[0]))
        axis.set_ylabel(NET_DOPING_LABEL)
        axis.set_title(name)
        axis.set_yticks(net_doping_colorbar(figure, axis, drawn))
        axis.yaxis.set_major_formatter(LogFormatterMathtext())
        axis.yaxis.set_minor_locator(matplotlib.ticker.NullLocator())
    elif mesh_data["dimension"] == 2:
        h_col, v_col, h_name, v_name, invert_v = _planar_axes(axes)
        region_inputs = [
            (
                np.asarray(block["points"], dtype=float)[:, h_col],
                np.asarray(block["points"], dtype=float)[:, v_col],
                np.asarray(block["elements"], dtype=int),
                block["net"],
            )
            for block in _mesh_regions(mesh_data)
        ]
        return _doping_section(region_inputs, norm, folder, name, invert_v)
    else:
        normal = axes.index("y")
        h_idx = axes.index("x")
        v_idx = axes.index("z")
        y_vals = points[:, normal]
        y_span = float(y_vals.max() - y_vals.min())
        y_tol = 1e-12 * max(1.0, y_span)
        middle = 0.5 * (y_vals.min() + y_vals.max())
        if "cell_net" in mesh_data:
            cell_net = np.asarray(mesh_data["cell_net"], dtype=float)
            if cell_net.shape != (len(elements),) or not np.isfinite(cell_net).all():
                raise ValueError(f"{name}: expected one finite concentration per tetrahedron")
            lateral, depth, triangles, face_net = slice_tetrahedra_on_plane(
                points, elements, net, normal, middle, h_idx, v_idx, cell_values=cell_net
            )
            if not len(triangles):
                raise ValueError(f"{name}: empty doping section at y = {middle} um")
            figure, axis = figures.new()
            drawn = axis.tripcolor(
                lateral, depth, triangles, facecolors=face_net, shading="flat",
                cmap="RdBu_r", norm=net_doping_norm(cell_net), rasterized=True,
                edgecolors="none", antialiased=False,
            )
            _section_axes(axis, lateral, depth)
            axis.set_title(name)
            figures.in_frame_note(axis, f"cell doping at y = {middle:.4g} um")
            net_doping_colorbar(figure, axis, drawn)
            return figures.save(figure, folder, "mesh_doping")
        layers = np.unique(y_vals)
        layer = min(layers, key=lambda value: (abs(value - middle), value))
        triangles = faces_on_plane(points, elements, normal, layer)
        tet_y = y_vals[elements]
        has_straddling = bool(
            len(elements)
            and np.any(
                (tet_y.min(axis=1) < layer - y_tol)
                & (tet_y.max(axis=1) > layer + y_tol)
            )
        )
        if len(triangles) and not has_straddling:
            node_indices, triangles = np.unique(triangles, return_inverse=True)
            triangles = triangles.reshape(-1, 3)
            lateral = points[node_indices, h_idx]
            depth = points[node_indices, v_idx]
            slice_values = net[node_indices]
            slice_note = f"nodes at y = {layer:.4g} um"
        else:
            slice_y = layer if len(triangles) else middle
            lateral, depth, triangles, slice_values = slice_tetrahedra_on_plane(
                points, elements, net, normal, slice_y, h_idx, v_idx
            )
            if not len(triangles):
                raise ValueError(
                    f"{name}: no tetrahedron face lies on the node layer y = "
                    f"{layer:.4g} um, and slicing y = {slice_y:.4g} um produced no "
                    "non-degenerate 2D cross-section"
                )
            slice_note = f"slice at y = {slice_y:.4g} um"
        return _doping_section(
            [(lateral, depth, triangles, slice_values)], norm, folder, name, True, slice_note
        )
    return figures.save(figure, folder, "mesh_doping")


def _doping_section(regions, norm, folder, name, depth_axis, note=None):
    horizontal, vertical, net = (np.concatenate([r[i] for r in regions]) for i in (0, 1, 3))
    end = front_implant_limit(vertical, net) if depth_axis else None
    if end is None:
        figure, axis = figures.new()
        panels = axis
    else:
        figure, panels = figures.new(1, 2)
        axis, detail = panels
    try:
        drawn = _draw_regions_on_grid(axis, regions, norm, invert_vertical=depth_axis)
        _section_axes(axis, horizontal, vertical, v_name="z" if depth_axis else "y",
                      invert_vertical=depth_axis)
        axis.set_title(name)
        if note:
            figures.in_frame_note(axis, note)
        if end is not None:
            # Reuse just the front rows of the physical interpolation. Keep
            # their pixel edges, including the half cell above the surface.
            grid = drawn.get_array()
            left, right, bottom, top = drawn.get_extent()
            step = (bottom - top) / len(grid)
            count = int(np.ceil((end - top) / step))
            detail.imshow(grid[:count], origin="upper", interpolation="nearest",
                          extent=(left, right, top + count * step, top),
                          aspect="auto", cmap=drawn.cmap, norm=norm)
            detail.set(xlim=axis.get_xlim(), ylim=(end, vertical.min()), title="Front implants",
                       xlabel=axis.get_xlabel(), ylabel=axis.get_ylabel())
        net_doping_colorbar(figure, panels, drawn)
        return figures.save(figure, folder, "mesh_doping")
    except Exception:
        matplotlib.pyplot.close(figure)
        raise


def slice_tetrahedra_on_plane(
    points, elements, values, normal_axis, position, h_axis, v_axis, *, cell_values=None
):
    """Intersect 3D tetrahedra with `points[:, normal_axis] == position` and
    linearly interpolate `values` on the cut edges. With `cell_values`,
    instead return one value per triangle from its parent tetrahedron.

    Returns `(lateral, depth, triangles, sliced_values)` with edge-key vertex
    deduplication, skipping zero-area / zero-extent degenerate cuts."""
    points = np.asarray(points, dtype=float)
    elements = np.asarray(elements, dtype=int)
    values = np.asarray(values, dtype=float)
    if not len(elements):
        return (
            np.empty(0, dtype=float),
            np.empty(0, dtype=float),
            np.empty((0, 3), dtype=int),
            np.empty(0, dtype=float),
        )
    coord = points[:, normal_axis]
    span = float(coord.max() - coord.min())
    tol = 1e-12 * max(1.0, span)
    diff = coord - float(position)
    plane_span = max(float(np.ptp(points[:, h_axis])), float(np.ptp(points[:, v_axis])), 1e-300)
    sliver_length = 1e-9 * plane_span
    sliver_area2 = sliver_length * plane_span

    vertex_map: dict[tuple[Any, ...], int] = {}
    out_h: list[float] = []
    out_v: list[float] = []
    out_val: list[float] = []
    out_tris: list[tuple[int, int, int]] = []
    face_values = []
    seen_tris: set[tuple[int, int, int]] = set()

    def add_vertex(key: tuple[Any, ...], h: float, v: float, val: float) -> int:
        idx = vertex_map.get(key)
        if idx is None:
            idx = len(out_h)
            vertex_map[key] = idx
            out_h.append(h)
            out_v.append(v)
            out_val.append(val)
        return idx

    def emit_tri(i0: int, i1: int, i2: int) -> None:
        if i0 == i1 or i1 == i2 or i0 == i2:
            return
        a, b, c = sorted((i0, i1, i2))
        tri_key = (a, b, c)
        if tri_key in seen_tris:
            return
        h0, h1, h2 = out_h[i0], out_h[i1], out_h[i2]
        v0, v1, v2 = out_v[i0], out_v[i1], out_v[i2]
        area2 = abs((h1 - h0) * (v2 - v0) - (h2 - h0) * (v1 - v0))
        # A cut through a tetrahedron near one of its nodes leaves a sliver
        # (seen down to 1e-9 um wide on the 3D-LGAD mesh): it is dropped,
        # its area being below a 1e-9 relative part of the plane's extent.
        if (
            area2 > sliver_area2
            and (max(h0, h1, h2) - min(h0, h1, h2) > sliver_length)
            and (max(v0, v1, v2) - min(v0, v1, v2) > sliver_length)
        ):
            seen_tris.add(tri_key)
            out_tris.append((i0, i1, i2))
            if cell_values is not None:
                face_values.append(cell_values[cell])

    for cell, tet in enumerate(elements):
        d = diff[tet]
        neg = [int(v) for v, dv in zip(tet, d) if dv < -tol]
        pos = [int(v) for v, dv in zip(tet, d) if dv > tol]
        on = [int(v) for v, dv in zip(tet, d) if abs(dv) <= tol]
        if len(on) == 3:
            ids = [
                add_vertex(
                    ("v", v),
                    float(points[v, h_axis]),
                    float(points[v, v_axis]),
                    float(values[v]),
                )
                for v in on
            ]
            emit_tri(ids[0], ids[1], ids[2])
            continue
        if not neg or not pos:
            continue
        pts_ids: list[int] = [
            add_vertex(
                ("v", v),
                float(points[v, h_axis]),
                float(points[v, v_axis]),
                float(values[v]),
            )
            for v in on
        ]
        for a in neg:
            da = float(diff[a])
            for b in pos:
                db = float(diff[b])
                t = -da / (db - da)
                key = ("e", a, b) if a < b else ("e", b, a)
                h = float(
                    points[a, h_axis] + t * (points[b, h_axis] - points[a, h_axis])
                )
                v = float(
                    points[a, v_axis] + t * (points[b, v_axis] - points[a, v_axis])
                )
                val = float(values[a] + t * (values[b] - values[a]))
                pts_ids.append(add_vertex(key, h, v, val))
        if len(pts_ids) == 3:
            emit_tri(pts_ids[0], pts_ids[1], pts_ids[2])
        elif len(pts_ids) == 4:
            ch = 0.25 * sum(out_h[i] for i in pts_ids)
            cv = 0.25 * sum(out_v[i] for i in pts_ids)
            ordered = sorted(
                pts_ids, key=lambda i: float(np.arctan2(out_v[i] - cv, out_h[i] - ch))
            )
            emit_tri(ordered[0], ordered[1], ordered[2])
            emit_tri(ordered[0], ordered[2], ordered[3])

    if not out_tris:
        return (
            np.empty(0, dtype=float),
            np.empty(0, dtype=float),
            np.empty((0, 3), dtype=int),
            np.empty(0, dtype=float),
        )
    return (
        np.asarray(out_h, dtype=float),
        np.asarray(out_v, dtype=float),
        np.asarray(out_tris, dtype=int),
        np.asarray(out_val if cell_values is None else face_values, dtype=float),
    )


def save_and_draw(data, name, folder):
    """Persist mesh coordinates, region connectivity and raw concentrations."""
    file = Path(folder).parent / "mesh.pkl"
    with written_whole(file, "wb") as stream:
        pickle.dump({**data, "name": name}, stream)
    return draw_saved(file, folder)


def draw_saved(file, folder):
    """Draw the original mesh and doping without a live DEVSIM device."""
    with file.open("rb") as stream:
        data = pickle.load(stream)
    if "profile" in data:
        x, donors, acceptors = data["profile"]
        depth = _um(x)
        figure, axis = figures.new()
        plot_doping_profile(axis, depth, donors, acceptors)
        for boundary in doping_boundaries(depth, donors - acceptors):
            axis.axvline(boundary, color="0.5", linestyle="--", linewidth=0.8)
        figures.save(figure, folder, "doping")
    return mesh_figures(data, folder, data["name"])


def mesh_figures(mesh_data, folder, name):
    """Draw mesh.png and mesh_doping.png of a two- or three-dimensional mesh,
    and mesh_doping.png alone of a one-dimensional one, into `folder`;
    return the png paths drawn."""
    folder = Path(folder)
    drawn = [] if mesh_data["dimension"] == 1 else [mesh(mesh_data, folder, name)]
    return [*drawn, mesh_doping(mesh_data, folder, name)]


def draw_devsim(my_d, folder):
    """Draw the mesh figures of an already-built DEVSIM device into `folder`,
    returning their png paths without recording Reading reads."""
    raw = my_d
    while isinstance(raw, Reading):
        raw = raw._d
    return mesh_figures(mesh_data_from_devsim(raw), folder, raw.det_name)


def draw_msh(msh_path, folder, my_d):
    """Draw only the pure Gmsh mesh (mesh.png, no doping) of `msh_path` into
    `folder`, returning the png path."""
    gmsh_cfg = (my_d.device_dict.get("mesh") or {}).get("gmsh_mesh") or {}
    region_names = [
        entry["gmsh_name"]
        for entry in gmsh_cfg.get("region", ())
        if isinstance(entry, dict) and entry.get("gmsh_name")
    ]
    mesh_data = mesh_data_from_msh(
        msh_path,
        my_d.dimension,
        mesh_axes(my_d),
        region_gmsh_names=region_names or None,
    )
    return mesh(mesh_data, Path(folder), my_d.det_name)


def draw(my_d, folder):
    """Draw the mesh figures of the device `my_d`, as mesh_of takes it, into
    `folder`, and return their paths."""
    return mesh_figures(mesh_of(my_d), folder, my_d.det_name)
