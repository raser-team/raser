"""Structured transfinite Gmsh meshes converted to conforming MSH 2.2 simplices.

DEVSIM expects triangular (2D) or tetrahedral (3D) simplices in MSH 2.2.
Gmsh's native `setTransfiniteSurface` / `setTransfiniteVolume` triangulation
uses fixed diagonals that create obtuse triangles on flared O-grid blocks and
non-Kuhn tetrahedral splits that inflate DEVSIM's unsigned Voronoi
`NodeVolume` by +33% even on an orthogonal cube.

This module bridges Gmsh's structured `Recombine` quads/hexahedra to DEVSIM:
- 2D quadrilaterals are split along the diagonal minimizing the maximum
  interior angle (local Delaunay choice), preserving exact mirror symmetry on
  symmetric blocks.
- 3D hexahedra are split via Dompierre et al. (IMR 1999) canonical global-ID
  subdivision (5 or 6 positively oriented tetrahedra, zero Steiner points),
  guaranteeing conforming shared-face diagonals across arbitrarily oriented
  multi-block seams and exact Kuhn 6-tet splits on lexicographically ordered
  orthogonal blocks.
"""

from __future__ import annotations

import itertools
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

import numpy as np

# Right-handed Hex8 unit cube vertices in Gmsh element-type-5 order:
# bottom (k=0): 0(0,0,0), 1(1,0,0), 2(1,1,0), 3(0,1,0)
# top    (k=1): 4(0,0,1), 5(1,0,1), 6(1,1,1), 7(0,1,1)
_UNIT_CUBE = np.array(
    [
        [0.0, 0.0, 0.0],
        [1.0, 0.0, 0.0],
        [1.0, 1.0, 0.0],
        [0.0, 1.0, 0.0],
        [0.0, 0.0, 1.0],
        [1.0, 0.0, 1.0],
        [1.0, 1.0, 1.0],
        [0.0, 1.0, 1.0],
    ],
    dtype=float,
)


def _cube_rotations_by_min() -> dict[int, tuple[tuple[int, ...], ...]]:
    """All 24 orientation-preserving cube rotations grouped by which vertex
    moves to local slot 0 (3 cyclic axis rotations per vertex)."""
    centered = _UNIT_CUBE - 0.5
    unique: set[tuple[int, ...]] = set()
    for axes in itertools.permutations((0, 1, 2)):
        for signs in itertools.product((-1.0, 1.0), repeat=3):
            rot = np.zeros((3, 3), dtype=float)
            for row, (col, sign) in enumerate(zip(axes, signs, strict=True)):
                rot[row, col] = sign
            if round(float(np.linalg.det(rot))) != 1:
                continue
            moved = centered @ rot.T
            mapping = tuple(
                int(np.argmin(np.linalg.norm(centered - point, axis=1)))
                for point in moved
            )
            unique.add(mapping)
    grouped: dict[int, list[tuple[int, ...]]] = {v: [] for v in range(8)}
    for mapping in sorted(unique):
        grouped[mapping[0]].append(mapping)
    return {v: tuple(rots) for v, rots in grouped.items()}


_ROTS_FOR_MIN = _cube_rotations_by_min()

# Canonical Dompierre (1999) Table 1 cases for a right-handed Hex8 whose
# smallest global node ID sits at local vertex 0. The key (top, right, back)
# marks whether each of the three opposite-face canonical diagonals touches
# local vertex 6. All listed tetrahedra have positive orientation on _UNIT_CUBE.
_DOMPIERRE_CASES: dict[tuple[int, int, int], tuple[tuple[int, int, int, int], ...]] = {
    (0, 0, 0): (
        (0, 1, 2, 5),
        (0, 2, 3, 7),
        (0, 4, 5, 7),
        (2, 7, 5, 6),
        (0, 2, 7, 5),
    ),
    (1, 0, 0): (
        (0, 1, 2, 5),
        (0, 2, 3, 7),
        (0, 2, 4, 5),
        (0, 2, 7, 4),
        (2, 5, 6, 4),
        (2, 6, 7, 4),
    ),
    (1, 1, 0): (
        (0, 2, 3, 7),
        (0, 1, 2, 6),
        (0, 2, 7, 6),
        (0, 7, 4, 6),
        (0, 4, 5, 6),
        (0, 5, 1, 6),
    ),
    (1, 1, 1): (
        (0, 1, 2, 6),
        (0, 2, 3, 6),
        (0, 3, 7, 6),
        (0, 7, 4, 6),
        (0, 4, 5, 6),
        (0, 5, 1, 6),
    ),
}

_GMSH_SIMPLEX_TYPE = {1: 1, 2: 2, 3: 4}


def _signed_area_2d(p0: np.ndarray, p1: np.ndarray, p2: np.ndarray) -> float:
    return 0.5 * float(
        (p1[0] - p0[0]) * (p2[1] - p0[1]) - (p1[1] - p0[1]) * (p2[0] - p0[0])
    )


def _min_cosine_2d(p0: np.ndarray, p1: np.ndarray, p2: np.ndarray) -> float:
    """Minimum cosine of a 2D triangle's three angles (smaller = larger max angle)."""
    e01 = float(np.hypot(p1[0] - p0[0], p1[1] - p0[1]))
    e12 = float(np.hypot(p2[0] - p1[0], p2[1] - p1[1]))
    e20 = float(np.hypot(p0[0] - p2[0], p0[1] - p2[1]))
    if e01 <= 0.0 or e12 <= 0.0 or e20 <= 0.0:
        return -2.0
    c0 = (e01 * e01 + e20 * e20 - e12 * e12) / (2.0 * e01 * e20)
    c1 = (e01 * e01 + e12 * e12 - e20 * e20) / (2.0 * e01 * e12)
    c2 = (e12 * e12 + e20 * e20 - e01 * e01) / (2.0 * e12 * e20)
    return float(min(max(-1.0, c0), max(-1.0, c1), max(-1.0, c2)))


def split_quads_optimal_diagonal(
    points: np.ndarray,
    quads: np.ndarray,
    *,
    tie_tol: float = 1e-7,
    tie_breaker: Callable[[np.ndarray, int, int, int, int], bool] | None = None,
) -> np.ndarray:
    """Split 2D cyclic quadrilaterals into positively oriented triangles by
    choosing the diagonal that minimizes the maximum interior angle.

    When both diagonals tie within `tie_tol`, calls `tie_breaker(pts2, q0, q1,
    q2, q3)` if provided (`True` selects diagonal `(q0, q2)`, `False` selects
    `(q1, q3)`), otherwise keeps diagonal `(q0, q2)`.
    """
    pts = np.asarray(points, dtype=float)
    qs = np.asarray(quads, dtype=np.intp)
    if qs.size == 0:
        return np.empty((0, 3), dtype=np.intp)
    if qs.ndim != 2 or qs.shape[1] != 4:
        raise ValueError(f"quads must have shape (M, 4), got {qs.shape}")
    if pts.ndim != 2 or pts.shape[1] < 2:
        raise ValueError(f"points must have shape (N, >=2), got {pts.shape}")

    pts2 = pts[:, :2]
    tris = np.empty((len(qs) * 2, 3), dtype=np.intp)
    for row, quad in enumerate(qs):
        q0, q1, q2, q3 = int(quad[0]), int(quad[1]), int(quad[2]), int(quad[3])
        if len({q0, q1, q2, q3}) != 4:
            raise ValueError(f"quad {row} has repeated vertices: {quad.tolist()}")
        p0, p1, p2, p3 = pts2[q0], pts2[q1], pts2[q2], pts2[q3]
        area_a0 = _signed_area_2d(p0, p1, p2)
        area_a1 = _signed_area_2d(p0, p2, p3)
        area_b0 = _signed_area_2d(p0, p1, p3)
        area_b1 = _signed_area_2d(p1, p2, p3)

        valid_a = (area_a0 > 0.0 and area_a1 > 0.0) or (area_a0 < 0.0 and area_a1 < 0.0)
        valid_b = (area_b0 > 0.0 and area_b1 > 0.0) or (area_b0 < 0.0 and area_b1 < 0.0)
        if not valid_a and not valid_b:
            raise ValueError(
                f"quad {row} ({quad.tolist()}) is degenerate or self-intersecting"
            )

        if valid_a and valid_b:
            score_a = min(_min_cosine_2d(p0, p1, p2), _min_cosine_2d(p0, p2, p3))
            score_b = min(_min_cosine_2d(p0, p1, p3), _min_cosine_2d(p1, p2, p3))
            if abs(score_a - score_b) <= tie_tol:
                use_a = (
                    True
                    if tie_breaker is None
                    else bool(tie_breaker(pts2, q0, q1, q2, q3))
                )
            else:
                use_a = score_a > score_b
        else:
            use_a = valid_a

        if use_a:
            pair = (
                ((q0, q1, q2), (q0, q2, q3))
                if area_a0 > 0.0
                else ((q0, q2, q1), (q0, q3, q2))
            )
        else:
            pair = (
                ((q0, q1, q3), (q1, q2, q3))
                if area_b0 > 0.0
                else ((q0, q3, q1), (q1, q3, q2))
            )
        tris[2 * row] = pair[0]
        tris[2 * row + 1] = pair[1]
    return tris


def split_quad_by_min_vertex(
    quad: Sequence[int],
) -> tuple[tuple[int, int, int], tuple[int, int, int]]:
    """Split a cyclic 3D quadrilateral face along the diagonal touching its
    smallest global vertex ID (Dompierre's conforming face rule)."""
    if len(quad) != 4 or len(set(quad)) != 4:
        raise ValueError(f"expected 4 distinct quad vertices, got {list(quad)}")
    q = tuple(int(v) for v in quad)
    pivot = min(range(4), key=q.__getitem__)
    rot = q[pivot:] + q[:pivot]
    return (rot[0], rot[1], rot[2]), (rot[0], rot[2], rot[3])


def split_quads_by_min_vertex(quads: np.ndarray) -> np.ndarray:
    """Vectorized wrapper around `split_quad_by_min_vertex` for shape (M, 4)."""
    qs = np.asarray(quads, dtype=np.intp)
    if qs.size == 0:
        return np.empty((0, 3), dtype=np.intp)
    if qs.ndim != 2 or qs.shape[1] != 4:
        raise ValueError(f"quads must have shape (M, 4), got {qs.shape}")
    out = np.empty((len(qs) * 2, 3), dtype=np.intp)
    for row, quad in enumerate(qs):
        t0, t1 = split_quad_by_min_vertex(quad.tolist())
        out[2 * row] = t0
        out[2 * row + 1] = t1
    return out


def _hex_orientation(points: np.ndarray, hex_nodes: Sequence[int]) -> float:
    """Signed volume proxy at corner 0 of a Hex8: det([v1-v0, v3-v0, v4-v0])."""
    p0 = points[hex_nodes[0]]
    mat = np.stack(
        [
            points[hex_nodes[1]] - p0,
            points[hex_nodes[3]] - p0,
            points[hex_nodes[4]] - p0,
        ],
        axis=0,
    )
    return float(np.linalg.det(mat))


def split_hexahedra_dompierre(points: np.ndarray, hexes: np.ndarray) -> np.ndarray:
    """Subdivide 3D Hex8 elements into conforming positively oriented
    tetrahedra (5 or 6 per hexahedron) using Dompierre et al. (IMR 1999).

    Every quadrilateral face is split along the diagonal touching its smallest
    global vertex ID, guaranteeing conforming shared-face triangulations across
    multi-block seams without Steiner points.
    """
    pts = np.asarray(points, dtype=float)
    hs = np.asarray(hexes, dtype=np.intp)
    if hs.size == 0:
        return np.empty((0, 4), dtype=np.intp)
    if hs.ndim != 2 or hs.shape[1] != 8:
        raise ValueError(f"hexes must have shape (M, 8), got {hs.shape}")
    if pts.ndim != 2 or pts.shape[1] != 3:
        raise ValueError(f"points must have shape (N, 3), got {pts.shape}")

    tets: list[tuple[int, int, int, int]] = []
    for row, cell in enumerate(hs):
        nodes = [int(v) for v in cell]
        if len(set(nodes)) != 8:
            raise ValueError(f"hexahedron {row} has repeated vertices: {nodes}")
        # Ensure local right-handed Hex8 orientation before rotating.
        if _hex_orientation(pts, nodes) < 0.0:
            nodes = [
                nodes[0],
                nodes[3],
                nodes[2],
                nodes[1],
                nodes[4],
                nodes[7],
                nodes[6],
                nodes[5],
            ]

        v_min = min(range(8), key=nodes.__getitem__)
        chosen: tuple[tuple[int, int, int, int], ...] | None = None
        g_rot: list[int] = []
        for rot in _ROTS_FOR_MIN[v_min]:
            g = [nodes[idx] for idx in rot]
            key = (
                int(min(g[4], g[6]) < min(g[5], g[7])),
                int(min(g[1], g[6]) < min(g[2], g[5])),
                int(min(g[3], g[6]) < min(g[2], g[7])),
            )
            if key in _DOMPIERRE_CASES:
                chosen = _DOMPIERRE_CASES[key]
                g_rot = g
                break
        if chosen is None:  # pragma: no cover - proven exhaustive over all 8! cases
            raise RuntimeError(f"hexahedron {row} did not match any Dompierre case")

        for a, b, c, d in chosen:
            tet = (g_rot[a], g_rot[b], g_rot[c], g_rot[d])
            p0 = pts[tet[0]]
            vol6 = float(
                np.linalg.det(
                    np.stack([pts[tet[1]] - p0, pts[tet[2]] - p0, pts[tet[3]] - p0])
                )
            )
            if not np.isfinite(vol6) or vol6 <= 0.0:
                raise ValueError(
                    f"hexahedron {row} is folded or degenerate: tetrahedron {tet} has 6*V={vol6}"
                )
            tets.append(tet)
    return np.asarray(tets, dtype=np.intp)


def _cluster_axis_1d(values: np.ndarray, tol: float) -> np.ndarray:
    """Assign 1D coordinates separated by at most `tol` to the same sorted
    plane index using gap clustering (immune to half-step rounding boundaries)."""
    order = np.argsort(values, kind="mergesort")
    sorted_vals = values[order]
    jumps = np.empty(len(values), dtype=np.intp)
    jumps[0] = 0
    if len(values) > 1:
        jumps[1:] = np.cumsum(np.diff(sorted_vals) > tol)
    labels = np.empty(len(values), dtype=np.intp)
    labels[order] = jumps
    return labels


def lexicographic_node_order(
    points: np.ndarray,
    *,
    rtol: float = 1e-7,
) -> tuple[np.ndarray, np.ndarray]:
    """Return `(sorted_points, old_to_new)` ordering 3D nodes lexicographically
    by gap-clustered `(x, y, z)` plane indices.

    Clustering consecutive sorted coordinates within `rtol * span` absorbs
    Gmsh's ~1e-9 progression rounding jitter across opposite edges without
    introducing half-step `round()` boundary artifacts, so every axis-aligned
    structured hexahedron selects Dompierre's `(1, 1, 1)` Kuhn 6-tet split and
    preserves exact Voronoi `NodeVolume` (`signed == unsigned`) in DEVSIM.
    """
    pts = np.asarray(points, dtype=float)
    if pts.ndim != 2 or pts.shape[1] != 3:
        raise ValueError(f"points must have shape (N, 3), got {pts.shape}")
    if len(pts) == 0:
        return pts.copy(), np.empty(0, dtype=np.intp)
    span = float(np.max(np.ptp(pts, axis=0)))
    tol = rtol * span if span > 0.0 else 0.0
    cx = _cluster_axis_1d(pts[:, 0], tol)
    cy = _cluster_axis_1d(pts[:, 1], tol)
    cz = _cluster_axis_1d(pts[:, 2], tol)
    order = np.lexsort((cz, cy, cx))
    old_to_new = np.empty(len(pts), dtype=np.intp)
    old_to_new[order] = np.arange(len(pts), dtype=np.intp)
    return pts[order], old_to_new


def _simplex_sizes(points: np.ndarray, elements: np.ndarray, dim: int) -> np.ndarray:
    corners = points[elements]
    edges = corners[:, 1:] - corners[:, :1]
    if dim == 1:
        return np.linalg.norm(edges[:, 0], axis=1)
    if dim == 2:
        return 0.5 * np.linalg.norm(np.cross(edges[:, 0], edges[:, 1]), axis=1)
    if dim == 3:
        return (
            np.abs(
                np.einsum("ij,ij->i", edges[:, 0], np.cross(edges[:, 1], edges[:, 2]))
            )
            / 6.0
        )
    raise ValueError(f"unsupported simplex dimension: {dim}")


def write_msh22(
    output_path: str | Path,
    points: np.ndarray,
    groups: Sequence[tuple[int, str, np.ndarray]],
) -> None:
    """Write a Gmsh MSH 2.2 ASCII file of simplices (1D lines, 2D triangles,
    3D tetrahedra) with physical groups `(dim, name, elements_0based)`.

    Validates finite coordinates, non-empty nodes/elements, and strictly
    positive simplex sizes before writing.
    """
    pts = np.asarray(points, dtype=float)
    if pts.ndim != 2 or pts.shape[1] != 3 or len(pts) == 0:
        raise ValueError(f"points must be non-empty (N, 3), got {pts.shape}")
    if not np.isfinite(pts).all():
        raise ValueError("mesh node coordinates must all be finite")

    cleaned: list[tuple[int, int, str, np.ndarray]] = []
    seen_names: set[tuple[int, str]] = set()
    total_elements = 0
    for pg_id, (dim, name, elems) in enumerate(groups, start=1):
        if dim not in _GMSH_SIMPLEX_TYPE:
            raise ValueError(f"physical group {name!r} has unsupported dim {dim}")
        if (dim, name) in seen_names:
            raise ValueError(f"duplicate physical group ({dim}, {name!r})")
        seen_names.add((dim, name))
        arr = np.asarray(elems, dtype=np.intp)
        expected_cols = dim + 1
        if arr.ndim != 2 or arr.shape[1] != expected_cols or len(arr) == 0:
            raise ValueError(
                f"physical group {name!r} (dim {dim}) must be non-empty (M, {expected_cols}), got {arr.shape}"
            )
        if arr.min() < 0 or arr.max() >= len(pts):
            raise ValueError(f"physical group {name!r} has out-of-range node indices")
        sizes = _simplex_sizes(pts, arr, dim)
        if not np.isfinite(sizes).all() or not (sizes > 0.0).all():
            bad = int((~(sizes > 0.0)).sum())
            raise ValueError(
                f"physical group {name!r} (dim {dim}) has {bad} degenerate simplices"
            )
        cleaned.append((pg_id, dim, name, arr))
        total_elements += len(arr)

    if total_elements == 0:
        raise ValueError("cannot write an MSH 2.2 mesh with zero elements")

    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="ascii") as handle:
        handle.write("$MeshFormat\n2.2 0 8\n$EndMeshFormat\n")
        handle.write(f"$PhysicalNames\n{len(cleaned)}\n")
        for pg_id, dim, name, _ in cleaned:
            handle.write(f'{dim} {pg_id} "{name}"\n')
        handle.write("$EndPhysicalNames\n")
        handle.write(f"$Nodes\n{len(pts)}\n")
        for node_id, (x, y, z) in enumerate(pts, start=1):
            handle.write(f"{node_id} {x:.17g} {y:.17g} {z:.17g}\n")
        handle.write("$EndNodes\n")
        handle.write(f"$Elements\n{total_elements}\n")
        elem_id = 1
        for pg_id, dim, _, arr in cleaned:
            gmsh_type = _GMSH_SIMPLEX_TYPE[dim]
            for row in (arr + 1).tolist():
                nodes_str = " ".join(str(n) for n in row)
                handle.write(f"{elem_id} {gmsh_type} 2 {pg_id} {pg_id} {nodes_str}\n")
                elem_id += 1
        handle.write("$EndElements\n")


def max_triangle_angle_deg(points: np.ndarray, triangles: np.ndarray) -> float:
    """Maximum interior angle (degrees) across 2D triangles `(M, 3)`."""
    pts = np.asarray(points, dtype=float)[:, :2]
    tris = np.asarray(triangles, dtype=np.intp)
    if len(tris) == 0:
        return 0.0
    p0, p1, p2 = pts[tris[:, 0]], pts[tris[:, 1]], pts[tris[:, 2]]
    a = np.linalg.norm(p1 - p2, axis=1)
    b = np.linalg.norm(p0 - p2, axis=1)
    c = np.linalg.norm(p0 - p1, axis=1)
    cosines = np.column_stack(
        [
            np.clip((b * b + c * c - a * a) / (2.0 * b * c), -1.0, 1.0),
            np.clip((a * a + c * c - b * b) / (2.0 * a * c), -1.0, 1.0),
            np.clip((a * a + b * b - c * c) / (2.0 * a * b), -1.0, 1.0),
        ]
    )
    return float(np.degrees(np.arccos(cosines)).max())


def _check_3d_contact_faces_conform(
    groups: Sequence[tuple[int, str, np.ndarray]],
) -> None:
    """Verify every 2D contact triangle is a face of at least one 3D tetrahedron."""
    tet_faces: set[tuple[int, int, int]] = set()
    for dim, _, arr in groups:
        if dim != 3:
            continue
        for a, b, c, d in arr.tolist():
            tet_faces.add(tuple(sorted((a, b, c))))  # type: ignore[arg-type]
            tet_faces.add(tuple(sorted((a, b, d))))  # type: ignore[arg-type]
            tet_faces.add(tuple(sorted((a, c, d))))  # type: ignore[arg-type]
            tet_faces.add(tuple(sorted((b, c, d))))  # type: ignore[arg-type]
    for dim, name, arr in groups:
        if dim != 2:
            continue
        missing = sum(
            1 for a, b, c in arr.tolist() if tuple(sorted((a, b, c))) not in tet_faces
        )
        if missing:
            raise ValueError(
                f"3D surface physical group {name!r} has {missing} triangles that "
                "do not conform to any volume tetrahedron face"
            )


def export_recombined_msh22(
    output_path: str | Path,
    dimension: int,
    *,
    sort_3d_nodes: bool = True,
    quad_tie_breaker: Callable[[np.ndarray, int, int, int, int], bool] | None = None,
    max_2d_angle_deg: float | None = None,
) -> None:
    """Export the active Gmsh model's recombined transfinite mesh to MSH 2.2
    simplices (2D triangles or 3D tetrahedra) plus lower-dimension contact
    simplices, preserving all declared physical groups.

    Must be called after `gmsh.model.mesh.generate(dimension)` inside an active
    Gmsh session. Rejects unsupported element types (such as un-recombined
    prisms or pyramids in 3D), mixed 3D hexahedra/tetrahedra, non-conforming
    3D contact triangles, and optionally 2D triangles exceeding
    `max_2d_angle_deg`.
    """
    if dimension not in (2, 3):
        raise ValueError(f"dimension must be 2 or 3, got {dimension}")

    import gmsh

    node_tags, coords, _ = gmsh.model.mesh.getNodes()
    if len(node_tags) == 0:
        raise ValueError("active Gmsh model has no generated nodes")
    tags = np.asarray(node_tags, dtype=np.intp)
    pts = np.asarray(coords, dtype=float).reshape(-1, 3)
    tag_to_idx = np.full(int(tags.max()) + 1, -1, dtype=np.intp)
    tag_to_idx[tags] = np.arange(len(tags), dtype=np.intp)

    # Collect raw elements per declared physical group of dim and dim - 1.
    raw_groups: list[tuple[int, str, dict[int, list[np.ndarray]]]] = []
    allowed_types: Mapping[int, set[int]] = (
        {1: {1}, 2: {2, 3}} if dimension == 2 else {2: {2, 3}, 3: {4, 5}}
    )
    for pg_dim, pg_tag in gmsh.model.getPhysicalGroups():
        if pg_dim not in allowed_types:
            continue
        name = gmsh.model.getPhysicalName(pg_dim, pg_tag)
        by_type: dict[int, list[np.ndarray]] = {}
        for entity in gmsh.model.getEntitiesForPhysicalGroup(pg_dim, pg_tag):
            etypes, _, enodes = gmsh.model.mesh.getElements(pg_dim, entity)
            for etype, nodes_flat in zip(etypes, enodes, strict=True):
                et = int(etype)
                if et not in allowed_types[pg_dim]:
                    prop = gmsh.model.mesh.getElementProperties(et)[0]
                    raise ValueError(
                        f"physical group {name!r} (dim {pg_dim}) contains unsupported "
                        f"element type {et} ({prop}); expected recombined simplices/quads/hexes"
                    )
                n_per = gmsh.model.mesh.getElementProperties(et)[3]
                mapped = tag_to_idx[np.asarray(nodes_flat, dtype=np.intp)].reshape(
                    -1, n_per
                )
                by_type.setdefault(et, []).append(mapped)
        raw_groups.append((int(pg_dim), name, by_type))

    if not raw_groups:
        raise ValueError(
            f"active Gmsh model has no physical groups of dimension {dimension} or {dimension - 1}"
        )

    if dimension == 3:
        has_hexes = any(
            5 in by_type for pg_dim, _, by_type in raw_groups if pg_dim == 3
        )
        has_tets = any(4 in by_type for pg_dim, _, by_type in raw_groups if pg_dim == 3)
        if has_hexes and has_tets:
            raise ValueError(
                "3D export cannot mix hexahedra and tetrahedra because shared "
                "quad-face diagonals are not guaranteed to conform"
            )

    # Compact to only nodes referenced by physical groups so orphan helper points
    # (such as circle centers in Gmsh geo) are never written to MSH 2.2.
    used_chunks = [
        arr.ravel()
        for _, _, by_type in raw_groups
        for chunks in by_type.values()
        for arr in chunks
    ]
    used_nodes = np.unique(np.concatenate(used_chunks))
    pts = pts[used_nodes]
    remap = np.full(int(tag_to_idx.max()) + 1, -1, dtype=np.intp)
    remap[used_nodes] = np.arange(len(used_nodes), dtype=np.intp)

    if dimension == 3 and sort_3d_nodes:
        pts, lex_map = lexicographic_node_order(pts)
        remap[used_nodes] = lex_map[remap[used_nodes]]

    out_groups: list[tuple[int, str, np.ndarray]] = []
    for pg_dim, name, by_type in raw_groups:
        parts: list[np.ndarray] = []
        if pg_dim == 1:
            if 1 in by_type:
                parts.append(remap[np.vstack(by_type[1])])
        elif pg_dim == 2:
            if 2 in by_type:
                parts.append(remap[np.vstack(by_type[2])])
            if 3 in by_type:
                quads = remap[np.vstack(by_type[3])]
                if dimension == 2:
                    parts.append(
                        split_quads_optimal_diagonal(
                            pts, quads, tie_breaker=quad_tie_breaker
                        )
                    )
                else:
                    # 3D contact surface quads must match Dompierre's volume faces.
                    parts.append(split_quads_by_min_vertex(quads))
        elif pg_dim == 3:
            if 4 in by_type:
                parts.append(remap[np.vstack(by_type[4])])
            if 5 in by_type:
                hexes = remap[np.vstack(by_type[5])]
                parts.append(split_hexahedra_dompierre(pts, hexes))
        if not parts:
            raise ValueError(f"physical group {name!r} (dim {pg_dim}) has no elements")
        out_groups.append((pg_dim, name, np.vstack(parts)))

    if dimension == 2 and max_2d_angle_deg is not None:
        for pg_dim, name, arr in out_groups:
            if pg_dim == 2:
                worst = max_triangle_angle_deg(pts, arr)
                if worst > max_2d_angle_deg:
                    raise ValueError(
                        f"2D physical group {name!r} has maximum triangle angle "
                        f"{worst:.2f} deg exceeding limit {max_2d_angle_deg:.2f} deg"
                    )
    if dimension == 3:
        _check_3d_contact_faces_conform(out_groups)

    write_msh22(output_path, pts, out_groups)
