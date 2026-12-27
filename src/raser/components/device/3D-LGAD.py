"""O-grid + spherical-tip Delaunay mesh generator for the square ``3D-LGAD`` pixel.

Coordinates in the exported MSH 2.2 file follow DEVSIM's 3D convention:
``(x, y, z) = (depth, pixel_x, pixel_y)`` in cm, while all geometry keys in the
device definition are in micrometres.

``raser field`` makes the mesh itself. Run as a script, this file writes one
beside it, or to ``--output``, to look at without a solve.
"""

from __future__ import annotations

import argparse
import itertools
import json
import math
from pathlib import Path

import numpy as np

from raser.core.field.gmsh_mesh import generate_mesh, transfinite
from raser.core.field.gmsh_mesh.validator import initialize

geometry_keys = (
    "l_x",
    "l_y",
    "l_z",
    "trench_width_um",
    "column_width_um",
    "column_depth_um",
    "column_diffusion_um",
    "trench_depth_um",
)
spec_version = 1
dimension = 3
unit = "cm"
axes = ("z", "x", "y")
plugin = False
shared_sources = (("transfinite", Path(transfinite.__file__)),)

# Default structured discretization counts (32-segment column rim = 99.36% disk area).
_N_HALF = 4
_N_COL_R = 2
# Radial steps shrink towards the outer face of the shell from both sides: at 50 V
# only the outer 40 nm of the shell are depleted along the shaft, and the field
# peaks on that face below the tip.
_N_SHELL_R = 6
_PROG_SHELL = 1.55
_N_TRANS_R = 8
_PROG_TRANS = 1.48
_N_POLAR = 5
_N_TRENCH = 1
_N_EPI_HALF = 2
_PROG_EPI = 2.5
_N_SHAFT_TOP = 5
_N_SHAFT_BOT = 8
_PROG_SHAFT = 1.45
_N_GAP_HALF = 2
_PROG_GAP = 1.25
_N_SUB = 3
_PROG_SUB = 1.7
_CORE_BULGE = 0.15


def _finite_number(geometry: dict, key: str) -> float:
    raw = geometry[key]
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise ValueError(f"{key} must be a finite number, got {raw!r}")
    val = float(raw)
    if not math.isfinite(val):
        raise ValueError(f"{key} must be finite, got {raw!r}")
    return val


def _graded_1d(x0: float, x1: float, n: int, prog: float = 1.0) -> np.ndarray:
    if abs(prog - 1.0) < 1e-12:
        return np.linspace(x0, x1, n + 1)
    steps = prog ** np.arange(n, dtype=float)
    s = np.concatenate([[0.0], np.cumsum(steps) / steps.sum()])
    return x0 + (x1 - x0) * s


def _bump_1d(x0: float, x1: float, n_half: int, prog: float) -> np.ndarray:
    xm = 0.5 * (x0 + x1)
    left = _graded_1d(x0, xm, n_half, prog)
    right = x0 + x1 - left[::-1]
    return np.concatenate([left[:-1], right])


def _make_core_and_quadrants(
    r_inner: float,
    bulge: float,
    n_half: int,
) -> tuple[np.ndarray, list[np.ndarray]]:
    u = np.linspace(-1.0, 1.0, 2 * n_half + 1)
    uu, vv = np.meshgrid(u, u, indexing="ij")
    cy = r_inner * uu * (1.0 + bulge * (1.0 - vv * vv))
    cz = r_inner * vv * (1.0 + bulge * (1.0 - uu * uu))
    core = np.stack([cy, cz], axis=-1)
    edges = [
        core[-1, :, :],
        core[::-1, -1, :],
        core[0, ::-1, :],
        core[:, 0, :],
    ]
    return core, edges


def _project_disk_to_sphere_cap(
    pts2: np.ndarray,
    r_disk: float,
    r_sphere: float,
    x_center: float,
    phi_c: float,
) -> np.ndarray:
    y = pts2[..., 0]
    z = pts2[..., 1]
    r = np.hypot(y, z)
    theta_max = 0.5 * math.pi - phi_c
    theta_p = np.clip(r / r_disk, 0.0, 1.0) * theta_max
    x = x_center + r_sphere * np.cos(theta_p)
    safe_r = np.where(r > 1e-15, r, 1.0)
    scale = np.where(r > 1e-15, (r_sphere * np.sin(theta_p)) / safe_r, 0.0)
    return np.stack([x, y * scale, z * scale], axis=-1)


def _lerp_3d_layers(
    p_start: np.ndarray, p_end: np.ndarray, s_vals: np.ndarray
) -> np.ndarray:
    s = s_vals[:, None, None, None]
    return p_start[None, :, :, :] * (1.0 - s) + p_end[None, :, :, :] * s


def _extrude_2d_block(g2: np.ndarray, xs: np.ndarray) -> np.ndarray:
    nu, nv, _ = g2.shape
    g3 = np.empty((len(xs), nu, nv, 3), dtype=float)
    g3[:, :, :, 0] = xs[:, None, None]
    g3[:, :, :, 1:] = g2[None, :, :, :]
    return g3


def _quadrant_unit_circles(n_half: int) -> list[np.ndarray]:
    """Exact D4-symmetric unit circle arcs for quadrants E, N, W, S."""
    # Build [0, pi/4] once and mirror to guarantee exact 8-fold coordinate identity.
    th_pos = np.linspace(0.0, math.pi / 4.0, n_half + 1)
    c_pos = np.cos(th_pos)
    s_pos = np.sin(th_pos)
    c_e = np.concatenate([c_pos[::-1][:-1], c_pos])
    s_e = np.concatenate([-s_pos[::-1][:-1], s_pos])
    return [
        np.stack([c_e, s_e], axis=-1),  # E: [-pi/4, +pi/4]
        np.stack([-s_e, c_e], axis=-1),  # N: [+pi/4, +3pi/4]
        np.stack([-c_e, -s_e], axis=-1),  # W: [+3pi/4, +5pi/4]
        np.stack([s_e, -c_e], axis=-1),  # S: [+5pi/4, +7pi/4]
    ]


def _resolve_gmsh_names(gmsh_mesh: dict) -> tuple[str, str, str]:
    regions = gmsh_mesh.get("region")
    if not isinstance(regions, list) or len(regions) != 1:
        raise ValueError(
            "3D-LGAD.msh requires exactly one entry in mesh.gmsh_mesh.region"
        )
    region_name = str(regions[0]["gmsh_name"])
    contacts = gmsh_mesh.get("contact")
    if not isinstance(contacts, list):
        raise ValueError("mesh.gmsh_mesh.contact must be a non-empty list")
    by_name: dict[str, str] = {}
    for entry in contacts:
        cname = entry.get("name")
        gname = entry.get("gmsh_name")
        if cname is not None and gname is not None:
            by_name[str(cname)] = str(gname)
    for required in ("center", "trench"):
        if required not in by_name:
            raise ValueError(
                f"3D-LGAD.msh requires contact {required!r} in mesh.gmsh_mesh.contact"
            )
    return region_name, by_name["center"], by_name["trench"]


def _ranks(points: np.ndarray, tol: float) -> np.ndarray:
    """The rank of each coordinate on its axis; steps up to ``tol`` do not count.

    Rounding instead would part equal points that lie beside a rounding limit.
    """
    order = np.argsort(points, axis=0)
    values = np.take_along_axis(points, order, axis=0)
    ranks = np.empty(points.shape, dtype=np.int64)
    steps = np.diff(values, axis=0, prepend=values[:1]) > tol
    np.put_along_axis(ranks, order, np.cumsum(steps, axis=0), axis=0)
    return ranks


def _delaunay(points: np.ndarray) -> np.ndarray:
    """The Delaunay cells of the points, by the exact predicates of Gmsh.

    Qhull merges facets that are coplanar to its precision and may split them
    differently for the two cells beside a face.
    """
    # gmsh is an optional dependency: load only when a mesh is generated.
    import gmsh

    initialize(gmsh)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.option.setNumber("Mesh.RandomFactor3D", 0)  # points stay where they are
        cells, _ = gmsh.algorithm.tetrahedralize(points.ravel())
    finally:
        gmsh.finalize()
    # Gmsh returns the same cells in another order each time.
    return np.unique(np.sort(cells.astype(int).reshape(-1, 4) - 1, axis=1), axis=0)


def build_3d_lgad_mesh(
    geometry: dict,
    gmsh_mesh: dict,
    output_path: Path,
    *,
    n_half: int = _N_HALF,
    n_col_r: int = _N_COL_R,
    n_shell_r: int = _N_SHELL_R,
    prog_shell: float = _PROG_SHELL,
    n_trans_r: int = _N_TRANS_R,
    prog_trans: float = _PROG_TRANS,
    n_polar: int = _N_POLAR,
    n_epi_half: int = _N_EPI_HALF,
    prog_epi: float = _PROG_EPI,
) -> None:
    """Build and export the 3D-LGAD O-grid + spherical-tip MSH 2.2 mesh."""
    side = _finite_number(geometry, "l_x")
    side_y = _finite_number(geometry, "l_y")
    epi = _finite_number(geometry, "l_z")
    trench_w = _finite_number(geometry, "trench_width_um")
    col_w = _finite_number(geometry, "column_width_um")
    length = _finite_number(geometry, "column_depth_um")
    diff = _finite_number(geometry, "column_diffusion_um")
    bottom = _finite_number(geometry, "trench_depth_um")

    half = side / 2.0
    width = trench_w / 2.0
    radius = col_w / 2.0
    shell = radius + diff
    equator = length - radius

    if (
        abs(side_y - side) > 1e-9
        or width <= 0.0
        or not (0.0 < radius < shell < half - width)
    ):
        raise ValueError(
            "the column, diffusion shell and trench must fit a square pixel"
        )
    if not (shell < equator and equator + shell < epi):
        raise ValueError(
            "column_depth_um must leave the tip and shell inside the epitaxy"
        )
    if not bottom > epi:
        raise ValueError("trench_depth_um must exceed l_z")

    max_s_box = min(half - width, epi - equator)
    s_box = min(shell + 1.25, 0.5 * (shell + max_s_box))
    if not (shell + 1e-6 < s_box < max_s_box - 1e-6):
        raise ValueError(
            "insufficient clearance around the diffusion shell for the O-grid box"
        )

    region_name, center_gmsh, trench_gmsh = _resolve_gmsh_names(gmsh_mesh)

    r_inner = 0.48 * radius
    phi_c = math.pi / 4.0
    core2d, core_edges = _make_core_and_quadrants(r_inner, _CORE_BULGE, n_half)
    q_units = _quadrant_unit_circles(n_half)
    # Radial lines from the shell to the box.
    t_param = np.tan(np.linspace(-math.pi / 4.0, math.pi / 4.0, 2 * n_half + 1))
    box_edges_2d = [
        np.stack([np.full_like(t_param, s_box), s_box * t_param], axis=-1),
        np.stack([-s_box * t_param, np.full_like(t_param, s_box)], axis=-1),
        np.stack([np.full_like(t_param, -s_box), -s_box * t_param], axis=-1),
        np.stack([s_box * t_param, np.full_like(t_param, -s_box)], axis=-1),
    ]

    s_col = _graded_1d(0.0, 1.0, n_col_r, 1.0)
    s_shell = _graded_1d(1.0, 0.0, n_shell_r, prog_shell)[::-1]
    s_trans = _graded_1d(0.0, 1.0, n_trans_r, prog_trans)

    col_2d: list[np.ndarray] = []
    sh_2d: list[np.ndarray] = []
    tr_2d: list[np.ndarray] = []
    for q in range(4):
        c_col = radius * q_units[q]
        c_sh = shell * q_units[q]
        col_2d.append(
            core_edges[q][:, None, :] * (1.0 - s_col[None, :, None])
            + c_col[:, None, :] * s_col[None, :, None]
        )
        sh_2d.append(
            c_col[:, None, :] * (1.0 - s_shell[None, :, None])
            + c_sh[:, None, :] * s_shell[None, :, None]
        )
        tr_2d.append(
            c_sh[:, None, :] * (1.0 - s_trans[None, :, None])
            + box_edges_2d[q][:, None, :] * s_trans[None, :, None]
        )

    b_inner = 0.7 * s_box
    core_bot_2d, core_bot_edges = _make_core_and_quadrants(b_inner, _CORE_BULGE, n_half)
    ring_bot_2d = [
        core_bot_edges[q][:, None, :] * (1.0 - s_col[None, :, None])
        + box_edges_2d[q][:, None, :] * s_col[None, :, None]
        for q in range(4)
    ]

    # The upper half of the tip sphere passes through one radial node of the shell at
    # each of these depths, so that diagonal faces of the cells follow it.
    x_cap = np.append(
        equator - np.sqrt(shell**2 - (radius + diff * s_shell[:-1]) ** 2), equator
    )
    # Smooth axial grading: fine near x=0 and smoothly compressed toward the sphere.
    x_mid = 0.5 * x_cap[0]
    xa_top = _graded_1d(0.0, x_mid, _N_SHAFT_TOP, _PROG_SHAFT)
    xa_bot = x_cap[0] - _graded_1d(0.0, x_mid, _N_SHAFT_BOT, _PROG_SHAFT)[::-1]
    x_zone_a = np.concatenate([xa_top[:-1], xa_bot[:-1], x_cap])

    x_box_bot = equator + s_box
    x_zone_b = _graded_1d(equator, x_box_bot, n_polar, 1.25)
    x_col_tip = _graded_1d(equator, length, n_polar, 1.0)
    phi_vals = _graded_1d(0.0, phi_c, n_polar, 1.0)
    x_zone_c = _bump_1d(x_box_bot, epi, _N_GAP_HALF, _PROG_GAP)
    x_zone_d = _graded_1d(epi, bottom, _N_SUB, _PROG_SUB)

    blocks3d: list[np.ndarray] = []

    # Zone A: upper shaft [0, equator]
    blocks3d.append(_extrude_2d_block(core2d, x_zone_a))
    for q in range(4):
        blocks3d.append(_extrude_2d_block(col_2d[q], x_zone_a))
        blocks3d.append(_extrude_2d_block(sh_2d[q], x_zone_a))
        blocks3d.append(_extrude_2d_block(tr_2d[q], x_zone_a))

    # Zone B: half-cubed-sphere around column tip [equator, equator + s_box]
    blocks3d.append(_extrude_2d_block(core2d, x_col_tip))
    for q in range(4):
        blocks3d.append(_extrude_2d_block(col_2d[q], x_col_tip))

    core_col_bot = np.concatenate(
        [np.full(core2d.shape[:2] + (1,), length), core2d], axis=-1
    )
    core_sph_cap = _project_disk_to_sphere_cap(core2d, radius, shell, equator, phi_c)
    blocks3d.append(_lerp_3d_layers(core_col_bot, core_sph_cap, s_shell))

    col_sph_caps: list[np.ndarray] = []
    for q in range(4):
        g_col_bot = np.concatenate(
            [np.full(col_2d[q].shape[:2] + (1,), length), col_2d[q]], axis=-1
        )
        g_sph_cap = _project_disk_to_sphere_cap(
            col_2d[q], radius, shell, equator, phi_c
        )
        col_sph_caps.append(g_sph_cap)
        blocks3d.append(_lerp_3d_layers(g_col_bot, g_sph_cap, s_shell))

    sph_belts: list[np.ndarray] = []
    for q in range(4):
        u_q = q_units[q]
        cos_th = u_q[:, 0][None, :]
        sin_th = u_q[:, 1][None, :]
        p_in = np.stack(
            [
                np.broadcast_to(x_col_tip[:, None], (len(x_col_tip), len(u_q))),
                np.broadcast_to(radius * cos_th, (len(x_col_tip), len(u_q))),
                np.broadcast_to(radius * sin_th, (len(x_col_tip), len(u_q))),
            ],
            axis=-1,
        )
        p_out = np.stack(
            [
                np.broadcast_to(
                    (equator + shell * np.sin(phi_vals))[:, None],
                    (len(phi_vals), len(u_q)),
                ),
                (shell * np.cos(phi_vals))[:, None] * cos_th,
                (shell * np.cos(phi_vals))[:, None] * sin_th,
            ],
            axis=-1,
        )
        sph_belts.append(p_out)
        blocks3d.append(
            p_in[:, :, None, :] * (1.0 - s_shell[None, None, :, None])
            + p_out[:, :, None, :] * s_shell[None, None, :, None]
        )

    for q in range(4):
        p_in = sph_belts[q]
        be = box_edges_2d[q]
        p_out = np.empty((len(x_zone_b), len(be), 3), dtype=float)
        p_out[:, :, 0] = x_zone_b[:, None]
        p_out[:, :, 1:] = be[None, :, :]
        blocks3d.append(
            p_in[:, :, None, :] * (1.0 - s_trans[None, None, :, None])
            + p_out[:, :, None, :] * s_trans[None, None, :, None]
        )

    core_box_bot = np.concatenate(
        [np.full(core_bot_2d.shape[:2] + (1,), x_box_bot), core_bot_2d], axis=-1
    )
    blocks3d.append(_lerp_3d_layers(core_sph_cap, core_box_bot, s_trans))
    for q in range(4):
        g_ring_bot = np.concatenate(
            [np.full(ring_bot_2d[q].shape[:2] + (1,), x_box_bot), ring_bot_2d[q]],
            axis=-1,
        )
        blocks3d.append(_lerp_3d_layers(col_sph_caps[q], g_ring_bot, s_trans))

    # Zones C & D: epitaxy gap [x_box_bot, epi] and p+ substrate [epi, bottom]
    for xs_zone in (x_zone_c, x_zone_d):
        blocks3d.append(_extrude_2d_block(core_bot_2d, xs_zone))
        for q in range(4):
            blocks3d.append(_extrude_2d_block(ring_bot_2d[q], xs_zone))

    # Outer 24 Cartesian blocks (exact D4-symmetric reflection of positive half)
    x_all = np.concatenate([x_zone_a[:-1], x_zone_b[:-1], x_zone_c[:-1], x_zone_d])
    seg_epi_pos = _bump_1d(s_box, half - width, n_epi_half, prog_epi)
    seg_tr_pos = _graded_1d(half - width, half, _N_TRENCH, 1.0)
    segs = [
        -seg_tr_pos[::-1],
        -seg_epi_pos[::-1],
        s_box * t_param,
        seg_epi_pos,
        seg_tr_pos,
    ]
    for iy, ys in enumerate(segs):
        for iz, zs in enumerate(segs):
            if iy == 2 and iz == 2:
                continue
            xx, yy, zz = np.meshgrid(x_all, ys, zs, indexing="ij")
            blocks3d.append(np.stack([xx, yy, zz], axis=-1))

    # Delaunay cells of one octant, y >= z >= 0. The eight corners of a brick lie on
    # one sphere; a small shear gives all of them the same diagonal. A strain of 1e-5
    # also changes cells that are Delaunay without it; 1e-9 is as small as the steps
    # that count as none and leaves cells without volume.
    tol = 1e-9
    nodes = np.concatenate([g.reshape(-1, 3) for g in blocks3d])
    nodes = nodes[(nodes[:, 2] > -tol) & (nodes[:, 1] > nodes[:, 2] - tol)]
    nodes = nodes[np.unique(_ranks(nodes, tol), axis=0, return_index=True)[1]]
    axis = np.array([2.0, 1.0, 1.0])
    cells = _delaunay(nodes - 1e-8 * np.outer(nodes @ axis, axis))

    # A cell has the doping at its centroid, so neither its corners nor its centroid
    # may lie on both sides of a material interface. Near a curved face this needs
    # radial steps above radius * angle**2, with the angle from the centre to the
    # corner of a surface patch: refine both directions together.
    corners = nodes[cells]
    corners = np.concatenate([corners, corners.mean(axis=1, keepdims=True)], axis=1)
    depth, y, z = corners.transpose(2, 0, 1)
    radial = np.hypot(y, z)
    column = np.maximum(radial - radius, depth - length)
    # Just above the centre of the tip sphere the shell outside it is thinner than
    # the sphere bulges over the faces: there a centroid may lie inside the sphere,
    # and the cell has the doping of the tip.
    sphere = np.maximum(np.hypot(radial, depth - equator) - shell, -column)[:, :4]
    for name, outside in (
        ("column", column),
        ("tip", sphere),
        ("shell", np.hypot(radial, np.maximum(depth - equator, 0.0)) - shell),
        ("substrate", depth - epi),
        ("trench", y - (half - width)),
    ):
        if np.any((outside.min(axis=1) < -tol) & (outside.max(axis=1) > tol)):
            raise ValueError(
                f"3D-LGAD.msh has cells across the {name} surface: the layers beside "
                "it are too thin for the steps along it. The default ones suit "
                "column_width_um from 0.1 to 0.6 with column_diffusion_um from 0.15 "
                "to 0.5"
            )

    # Mirror the octant into the other seven and join them at their common faces.
    images = [
        nodes[:, [0, *order]] * [1.0, sy, sz]
        for order in ((1, 2), (2, 1))
        for sy in (1.0, -1.0)
        for sz in (1.0, -1.0)
    ]
    cells = np.concatenate([cells + i * len(nodes) for i in range(len(images))])
    points = np.concatenate(images)
    _, first, index = np.unique(
        _ranks(points, tol), axis=0, return_index=True, return_inverse=True
    )
    points, cells = points[first], index.reshape(-1)[cells]

    faces = cells[:, list(itertools.combinations(range(4), 3))].reshape(-1, 3)
    depth, y, z = np.abs(points[faces]).transpose(2, 0, 1)
    front, back = (np.all(np.abs(depth - x) < tol, axis=1) for x in (0.0, bottom))
    sides = (np.all(half - x < tol, axis=1) for x in (y, z))
    # Two cells share each face inside the pixel, and one cell has each on its surface.
    surface = np.any([front, back, *sides], axis=0)
    _, first, count = np.unique(
        np.sort(faces, axis=1), axis=0, return_index=True, return_counts=True
    )
    if np.any(count != np.where(surface[first], 1, 2)):
        raise ValueError("3D-LGAD.msh has cells that do not share whole faces")
    column = np.all(np.hypot(y, z) < radius + tol, axis=1)
    ring = np.all(np.maximum(y, z) > half - width - tol, axis=1)
    transfinite.write_msh22(
        output_path,
        (points + [0.0, half, half]) * 1e-4,
        [
            (3, region_name, cells),
            (2, center_gmsh, faces[front & column]),
            (2, trench_gmsh, faces[back | (front & ring)]),
        ],
    )


def generate(geometry: dict, gmsh_mesh: dict, output_path: Path) -> None:
    """Registered MeshGenerator entry point for ``3D-LGAD.msh``."""
    build_3d_lgad_mesh(geometry, gmsh_mesh, output_path)


if __name__ == "__main__":
    here = Path(__file__).with_suffix(".msh")
    parser = argparse.ArgumentParser(description="Write the 3D-LGAD mesh.")
    parser.add_argument("--output", type=Path, default=here)
    output = parser.parse_args().output
    device = json.loads(here.with_suffix(".json").read_text())
    print(generate_mesh(here.name, device, output)["nodes"], "nodes,", output)
