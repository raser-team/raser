"""Transfinite radial half-section, in DEVSIM (depth, lateral) coordinates."""

import math
from pathlib import Path
from typing import Any

from ...device import outer_edge

filename = "CNM-Run9088-S1M-2.msh"
geometry_keys = ("det_name", "l_x", "l_z", "outer_edge_section")
spec_version = 1
dimension = 2
unit = "cm"
axes = ("z", "x")
plugin = False


def generate(geometry: dict, gmsh_mesh: dict, output_path: Path) -> None:
    write_section(outer_edge.mesh_geometry(geometry), output_path, 1.0)


def _lateral_spacing_for(mid_um: float, spec: dict[str, Any]) -> float:
    """Select target lateral mesh spacing [um] by radial zone."""
    sp = spec["lateral_spacing_um"]
    gain_hw = spec["gain_half_width_um"]
    gr_in, gr_out = spec["guard_ring_implant_um"]
    if mid_um < gain_hw - 30.0:
        return sp["core_um"]
    if mid_um < gr_in + 10.0:
        return sp["edge_fine_um"]
    if mid_um < gr_out + 40.0:
        return sp["guard_ring_um"]
    return sp["outer_um"]


def write_section(spec: dict[str, Any], output_path: Path, scale: float) -> None:
    import gmsh

    if gmsh.isInitialized():
        raise RuntimeError("Gmsh is already initialized")
    lateral = outer_edge.lateral_marks(spec)
    depths = spec["depths_um"]
    depth_spacing = spec["depth_spacing_um"]

    gmsh.initialize(readConfigFiles=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add(spec["det_name"])
        geo = gmsh.model.geo

        points: dict[tuple[int, int], int] = {}
        edges: dict[tuple[tuple[int, int], tuple[int, int]], int] = {}
        for row, z_um in enumerate(depths):
            for col, r_um in enumerate(lateral):
                points[row, col] = geo.addPoint(z_um * 1e-4, r_um * 1e-4, 0.0)

        def line_entity(
            start: tuple[int, int], end: tuple[int, int], spacing_um: float
        ) -> int:
            if (start, end) not in edges:
                curve = geo.addLine(points[start], points[end])
                r0, c0 = start
                r1, c1 = end
                length_um = abs(depths[r1] - depths[r0]) + abs(
                    lateral[c1] - lateral[c0]
                )
                n_nodes = 1 + max(1, math.ceil(length_um * scale / spacing_um))
                geo.mesh.setTransfiniteCurve(curve, n_nodes)
                edges[start, end] = curve
            return edges[start, end]

        groups_2d: dict[str, list[int]] = {"silicon": []}
        groups_1d: dict[str, list[int]] = {}
        n_rows = len(depth_spacing)
        n_cols = len(lateral) - 1

        for col, (left_um, right_um) in enumerate(
            zip(lateral[:-1], lateral[1:], strict=True)
        ):
            mid_um = 0.5 * (left_um + right_um)
            lat_step = _lateral_spacing_for(mid_um, spec)
            top_group = outer_edge.classify_top_segment(mid_um, spec)
            for row, z_step in enumerate(depth_spacing):
                top = line_entity((row, col), (row, col + 1), lat_step)
                right_e = line_entity((row, col + 1), (row + 1, col + 1), z_step)
                bottom = line_entity((row + 1, col), (row + 1, col + 1), lat_step)
                left_e = line_entity((row, col), (row + 1, col), z_step)
                loop = geo.addCurveLoop([top, right_e, -bottom, -left_e])
                surface = geo.addPlaneSurface([loop])
                geo.mesh.setTransfiniteSurface(surface)
                groups_2d["silicon"].append(surface)
                if row == 0:
                    groups_1d.setdefault(top_group, []).append(top)
                if row == n_rows - 1:
                    groups_1d.setdefault("back", []).append(bottom)
                if col == 0:
                    groups_1d.setdefault("symmetry_axis", []).append(left_e)
                if col == n_cols - 1:
                    groups_1d.setdefault("cut_edge", []).append(right_e)

        geo.synchronize()
        for name, entities in groups_2d.items():
            gmsh.model.addPhysicalGroup(2, entities, name=name)
        for name, entities in sorted(groups_1d.items()):
            gmsh.model.addPhysicalGroup(1, entities, name=name)

        gmsh.option.setNumber("Mesh.MshFileVersion", 2.2)
        gmsh.model.mesh.generate(2)
        gmsh.write(str(output_path))
    finally:
        gmsh.finalize()
