"""Structured 2D transfinite O-grid Gmsh mesh of a periodic column-electrode cell:
a rectangle with the read-out column at its center and four quarter ground
columns on its corners, cut out as circles and wrapped by conformal diffusion
shells. Lengths in the output MSH 2.2 file are cm; device keys are in um.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from raser.core.field.gmsh_mesh import transfinite
from raser.core.field.gmsh_mesh.validator import initialize

if TYPE_CHECKING:
    import numpy as np

filename = "3d_column_series.msh"
spec_version = 2
dimension = 2
unit = "cm"
axes = ("x", "y")
plugin = True
geometry_keys = (
    "column_cell_x_um",
    "column_cell_y_um",
    "column_radius_um",
    "column_diffusion_um",
    "readout_column_x_um",
    "readout_column_y_um",
    "ground_columns_um",
)
shared_sources = (("transfinite", Path(transfinite.__file__ or "")),)

# Structured O-grid discretization per 45-deg (or quadrant-half) wedge:
# 10 arc segments per sector -> 80 around a full circle (max angle = 92.25 deg
# on square cells), 4 layers across the doped shell, 22 graded bulk layers.
_N_ARC = 10
_N_SHELL = 4
_N_BULK = 22
_PROG_BULK = 1.08
_TOL_UM = 1e-9
_MIN_DIFFUSION_UM = 1e-3
_MAX_ANGLE_DEG = 95.0


def _validate_periodic_cell(geometry: dict) -> tuple[float, float, float, float]:
    """Validate that `geometry` describes a square periodic column cell with
    the readout column at `(W/2, W/2)` and ground columns on all four corners."""
    width = float(geometry["column_cell_x_um"])
    height = float(geometry["column_cell_y_um"])
    radius = float(geometry["column_radius_um"])
    diffusion = float(geometry["column_diffusion_um"])
    rx = float(geometry["readout_column_x_um"])
    ry = float(geometry["readout_column_y_um"])
    if not all(math.isfinite(v) for v in (width, height, radius, diffusion, rx, ry)):
        raise ValueError("column cell dimensions and coordinates must be finite")
    if width <= 0.0 or height <= 0.0 or radius <= 0.0 or diffusion < 0.0:
        raise ValueError(
            "column_cell_x_um, column_cell_y_um, column_radius_um must be positive "
            "and column_diffusion_um must be non-negative"
        )
    if abs(width - height) > _TOL_UM:
        raise ValueError(
            f"3d_column_series transfinite O-grid requires a square cell "
            f"(column_cell_x_um == column_cell_y_um), got {width:g} x {height:g} um"
        )
    if 0.0 < diffusion < _MIN_DIFFUSION_UM:
        raise ValueError(
            f"column_diffusion_um must be 0 or at least {_MIN_DIFFUSION_UM:g} um, "
            f"got {diffusion:g} um"
        )
    hx, hy = width / 2.0, height / 2.0
    if abs(rx - hx) > _TOL_UM or abs(ry - hy) > _TOL_UM:
        raise ValueError(
            f"3d_column_series transfinite O-grid requires readout column at cell "
            f"center ({hx:g}, {hy:g}) um, got ({rx:g}, {ry:g}) um"
        )
    raw_ground = geometry["ground_columns_um"]
    if not isinstance(raw_ground, list) or len(raw_ground) != 4:
        raise ValueError(
            "3d_column_series transfinite O-grid requires exactly four corner "
            f"ground columns, got {raw_ground!r}"
        )
    expected_corners = [(0.0, 0.0), (0.0, height), (width, 0.0), (width, height)]
    matched: set[int] = set()
    for entry in raw_ground:
        if not isinstance(entry, (list, tuple)) or len(entry) != 2:
            raise ValueError(f"invalid ground column coordinate: {entry!r}")
        gx, gy = float(entry[0]), float(entry[1])
        if not (math.isfinite(gx) and math.isfinite(gy)):
            raise ValueError(f"ground column coordinate must be finite: {entry!r}")
        found = next(
            (
                idx
                for idx, (ex, ey) in enumerate(expected_corners)
                if abs(gx - ex) <= _TOL_UM and abs(gy - ey) <= _TOL_UM
            ),
            None,
        )
        if found is None or found in matched:
            raise ValueError(
                "3d_column_series transfinite O-grid requires ground columns on all "
                f"four cell corners {expected_corners}, got {raw_ground!r}"
            )
        matched.add(found)

    shell = radius + diffusion
    # Shortest distance from a column center to the quadrant midline joining
    # (W/2, 0) and (0, W/2) is (W/2) / sqrt(2). Keeping shell below 50% of this
    # clearance prevents obtuse bulk triangles that inflate DEVSIM NodeVolume.
    midline_clearance = hx / math.sqrt(2.0)
    if shell >= 0.5 * midline_clearance:
        raise ValueError(
            f"column radius + diffusion ({shell:g} um) must be below 50% of the "
            f"quadrant midline clearance ({0.5 * midline_clearance:g} um) on a "
            f"{width:g} x {height:g} um cell"
        )
    return width, height, radius, diffusion


def _square_cell_tie_breaker(
    width: float,
) -> Callable[[np.ndarray, int, int, int, int], bool]:
    """8-fold mirror-invariant tie breaker for isosceles-trapezoid quads around
    the five column centers of a square `width x width` cell (in cm).

    Connects the inner corner closer to a cardinal axis (larger |cos 2*theta|)
    to the outer corner closer to a 45-deg diagonal (smaller |cos 2*theta|),
    preserving exact mirror symmetry across x = W/2, y = W/2, and x = y.
    """
    half = width / 2.0
    centers = ((half, half), (0.0, 0.0), (0.0, width), (width, 0.0), (width, width))

    def _score_pair(pts: np.ndarray, a: int, b: int, cx: float, cy: float) -> float:
        dx0, dy0 = float(pts[a, 0] - cx), float(pts[a, 1] - cy)
        dx1, dy1 = float(pts[b, 0] - cx), float(pts[b, 1] - cy)
        r0 = math.hypot(dx0, dy0)
        r1 = math.hypot(dx1, dy1)
        c2_0 = abs((dx0 * dx0 - dy0 * dy0) / (r0 * r0)) if r0 > 0.0 else 0.0
        c2_1 = abs((dx1 * dx1 - dy1 * dy1) / (r1 * r1)) if r1 > 0.0 else 0.0
        # Larger when smaller-r vertex has larger |cos 2*theta| (cardinal) and
        # larger-r vertex has smaller |cos 2*theta| (diagonal).
        return (r1 - r0) * (c2_0 - c2_1)

    def _pick_a(pts: np.ndarray, q0: int, q1: int, q2: int, q3: int) -> bool:
        mx = 0.25 * float(pts[q0, 0] + pts[q1, 0] + pts[q2, 0] + pts[q3, 0])
        my = 0.25 * float(pts[q0, 1] + pts[q1, 1] + pts[q2, 1] + pts[q3, 1])
        cx, cy = min(centers, key=lambda c: (mx - c[0]) ** 2 + (my - c[1]) ** 2)
        return _score_pair(pts, q0, q2, cx, cy) >= _score_pair(pts, q1, q3, cx, cy)

    return _pick_a


def generate(geometry: dict, gmsh_mesh: dict, output_path: Path) -> None:
    """Write the 2D transfinite O-grid mesh of the column cell into `output_path`
    as MSH 2.2 simplices, with physical groups `bulk`, `readout`, and `ground`."""
    width_um, height_um, radius_um, diffusion_um = _validate_periodic_cell(geometry)

    # gmsh is an optional dependency: load only when a mesh is generated.
    import gmsh

    um = 1e-4
    width = width_um * um
    height = height_um * um
    hx, hy = width / 2.0, height / 2.0
    radius = radius_um * um
    shell = (radius_um + diffusion_um) * um
    diag_len = math.hypot(hx, hy)
    ux, uy = hx / diag_len, hy / diag_len

    region_name = gmsh_mesh["region"][0]["gmsh_name"]
    contact_names = {c["name"]: c["gmsh_name"] for c in gmsh_mesh["contact"]}
    readout_name = contact_names.get("readout", "readout")
    ground_name = contact_names.get("ground", "ground")

    initialize(gmsh)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("cell")
        geo = gmsh.model.geo

        pts: dict[tuple[int, int], int] = {}

        def pt(x: float, y: float) -> int:
            key = (round(x * 1e11), round(y * 1e11))
            if key not in pts:
                pts[key] = geo.addPoint(x, y, 0.0)
            return pts[key]

        lines: dict[tuple[int, int], int] = {}

        def line(p1: int, p2: int, n_nodes: int, prog: float = 1.0) -> int:
            if (p1, p2) in lines:
                return lines[(p1, p2)]
            if (p2, p1) in lines:
                return -lines[(p2, p1)]
            tag = geo.addLine(p1, p2)
            geo.mesh.setTransfiniteCurve(tag, n_nodes, "Progression", prog)
            lines[(p1, p2)] = tag
            return tag

        arcs: dict[tuple[int, int, int], int] = {}

        def arc(p1: int, pc: int, p2: int, n_nodes: int) -> int:
            if (p1, pc, p2) in arcs:
                return arcs[(p1, pc, p2)]
            if (p2, pc, p1) in arcs:
                return -arcs[(p2, pc, p1)]
            tag = geo.addCircleArc(p1, pc, p2)
            geo.mesh.setTransfiniteCurve(tag, n_nodes)
            arcs[(p1, pc, p2)] = tag
            return tag

        surfaces: list[int] = []
        readout_curves: list[int] = []
        ground_curves: list[int] = []

        def add_quad_surface(
            c_in: int, r1: int, c_out: int, r0: int, corners: list[int]
        ) -> None:
            loop = geo.addCurveLoop([c_in, r1, -c_out, -r0])
            surf = geo.addPlaneSurface([loop])
            geo.mesh.setTransfiniteSurface(surf, "Left", corners)
            geo.mesh.setRecombine(2, surf)
            surfaces.append(surf)

        def add_wedge(
            cx: float,
            cy: float,
            ax: float,
            ay: float,
            dx: float,
            dy: float,
            ox0: float,
            oy0: float,
            ox1: float,
            oy1: float,
            role: str,
        ) -> None:
            pc = pt(cx, cy)
            p_r0 = pt(cx + radius * ax, cy + radius * ay)
            p_r1 = pt(cx + radius * dx, cy + radius * dy)
            p_o0 = pt(ox0, oy0)
            p_o1 = pt(ox1, oy1)

            c_r = arc(p_r0, pc, p_r1, _N_ARC + 1)
            c_o = line(p_o0, p_o1, _N_ARC + 1, 1.0)
            (readout_curves if role == "readout" else ground_curves).append(abs(c_r))

            if diffusion_um > 0.0:
                p_s0 = pt(cx + shell * ax, cy + shell * ay)
                p_s1 = pt(cx + shell * dx, cy + shell * dy)
                c_s = arc(p_s0, pc, p_s1, _N_ARC + 1)
                r_sh0 = line(p_r0, p_s0, _N_SHELL + 1, 1.0)
                r_sh1 = line(p_r1, p_s1, _N_SHELL + 1, 1.0)
                r_bk0 = line(p_s0, p_o0, _N_BULK + 1, _PROG_BULK)
                r_bk1 = line(p_s1, p_o1, _N_BULK + 1, _PROG_BULK)
                add_quad_surface(c_r, r_sh1, c_s, r_sh0, [p_r0, p_r1, p_s1, p_s0])
                add_quad_surface(c_s, r_bk1, c_o, r_bk0, [p_s0, p_s1, p_o1, p_o0])
            else:
                r_bk0 = line(p_r0, p_o0, _N_BULK + 1, _PROG_BULK)
                r_bk1 = line(p_r1, p_o1, _N_BULK + 1, _PROG_BULK)
                add_quad_surface(c_r, r_bk1, c_o, r_bk0, [p_r0, p_r1, p_o1, p_o0])

        for sx in (-1, 1):
            for sy in (-1, 1):
                gx = 0.0 if sx == -1 else width
                gy = 0.0 if sy == -1 else height
                mx = hx + sx * hx / 2.0
                my = hy + sy * hy / 2.0
                ex_x, ex_y = hx, gy
                ey_x, ey_y = gx, hy
                cdx, cdy = -sx * ux, -sy * uy
                rdx, rdy = sx * ux, sy * uy

                add_wedge(gx, gy, -sx, 0.0, cdx, cdy, ex_x, ex_y, mx, my, "ground")
                add_wedge(gx, gy, 0.0, -sy, cdx, cdy, ey_x, ey_y, mx, my, "ground")
                add_wedge(hx, hy, 0.0, sy, rdx, rdy, ex_x, ex_y, mx, my, "readout")
                add_wedge(hx, hy, sx, 0.0, rdx, rdy, ey_x, ey_y, mx, my, "readout")

        geo.synchronize()
        gmsh.model.addPhysicalGroup(2, surfaces, name=region_name)
        gmsh.model.addPhysicalGroup(1, readout_curves, name=readout_name)
        gmsh.model.addPhysicalGroup(1, ground_curves, name=ground_name)
        gmsh.model.mesh.generate(2)
        transfinite.export_recombined_msh22(
            Path(output_path),
            dimension=2,
            quad_tie_breaker=_square_cell_tie_breaker(width),
            max_2d_angle_deg=_MAX_ANGLE_DEG,
        )
    finally:
        gmsh.finalize()
