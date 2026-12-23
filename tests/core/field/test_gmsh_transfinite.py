"""Unit and DEVSIM physical-invariant tests for structured transfinite mesh export."""

from __future__ import annotations

import itertools
from pathlib import Path

import numpy as np
import pytest

from raser.core.field.gmsh_mesh.transfinite import (
    export_recombined_msh22,
    lexicographic_node_order,
    split_hexahedra_dompierre,
    split_quad_by_min_vertex,
    split_quads_by_min_vertex,
    split_quads_optimal_diagonal,
    write_msh22,
)
from raser.core.field.gmsh_mesh.validator import initialize, validate_msh


def _max_triangle_angle_deg(points: np.ndarray, tris: np.ndarray) -> float:
    p0, p1, p2 = points[tris[:, 0], :2], points[tris[:, 1], :2], points[tris[:, 2], :2]
    a = np.linalg.norm(p1 - p2, axis=1)
    b = np.linalg.norm(p0 - p2, axis=1)
    c = np.linalg.norm(p0 - p1, axis=1)
    cos_a = np.clip((b * b + c * c - a * a) / (2 * b * c), -1.0, 1.0)
    cos_b = np.clip((a * a + c * c - b * b) / (2 * a * c), -1.0, 1.0)
    cos_c = np.clip((a * a + b * b - c * c) / (2 * a * b), -1.0, 1.0)
    return float(np.degrees(np.arccos(np.column_stack([cos_a, cos_b, cos_c]))).max())


def test_split_quads_optimal_diagonal_picks_acute_split_on_sheared_trapezoid() -> None:
    # A sheared 45-deg wedge quad: long diagonal (0,2) gives 135 deg obtuse angle,
    # while short diagonal (1,3) stays <= 90 deg.
    pts = np.array(
        [
            [0.0, 0.0],
            [1.0, 0.0],
            [2.0, 1.0],
            [1.0, 1.0],
        ],
        dtype=float,
    )
    tris = split_quads_optimal_diagonal(pts, np.array([[0, 1, 2, 3]]))
    assert tris.shape == (2, 3)
    assert _max_triangle_angle_deg(pts, tris) == pytest.approx(90.0, abs=1e-9)
    # Positive orientation for both output triangles.
    areas = 0.5 * (
        (pts[tris[:, 1], 0] - pts[tris[:, 0], 0])
        * (pts[tris[:, 2], 1] - pts[tris[:, 0], 1])
        - (pts[tris[:, 1], 1] - pts[tris[:, 0], 1])
        * (pts[tris[:, 2], 0] - pts[tris[:, 0], 0])
    )
    assert np.all(areas > 0)
    assert areas.sum() == pytest.approx(1.0)


def test_split_quads_optimal_diagonal_preserves_mirror_symmetry_on_ties() -> None:
    # Two mirror-image rectangles across x = 0 with mirrored vertex windings.
    pts = np.array(
        [
            [0.0, 0.0],
            [1.0, 0.0],
            [1.0, 2.0],
            [0.0, 2.0],
            [-1.0, 0.0],
            [-1.0, 2.0],
        ],
        dtype=float,
    )
    right = split_quads_optimal_diagonal(pts, np.array([[0, 1, 2, 3]]))
    left = split_quads_optimal_diagonal(pts, np.array([[0, 4, 5, 3]]))
    # Diagonal on right connects 0-2; mirrored diagonal on left connects 0-5.
    right_edges = {
        frozenset(e) for t in right for e in ((t[0], t[1]), (t[1], t[2]), (t[2], t[0]))
    }
    left_edges = {
        frozenset(e) for t in left for e in ((t[0], t[1]), (t[1], t[2]), (t[2], t[0]))
    }
    assert frozenset({0, 2}) in right_edges
    assert frozenset({0, 5}) in left_edges


def test_split_hexahedra_dompierre_is_conforming_across_rotated_seams() -> None:
    # Two adjacent unit cubes along +x sharing face x = 1, with the second cube's
    # local Hex8 axes intentionally rotated and flipped relative to the first.
    pts = np.array(
        [
            [0, 0, 0],
            [1, 0, 0],
            [1, 1, 0],
            [0, 1, 0],
            [0, 0, 1],
            [1, 0, 1],
            [1, 1, 1],
            [0, 1, 1],
            [2, 0, 0],
            [2, 1, 0],
            [2, 1, 1],
            [2, 0, 1],
        ],
        dtype=float,
    )
    hex0 = [0, 1, 2, 3, 4, 5, 6, 7]
    # Rotate hex1 so its local bottom face is the top face z=1 and axes permute.
    hex1 = [5, 11, 10, 6, 1, 8, 9, 2]
    # Test multiple arbitrary node ID permutations to exercise all 4 Dompierre cases.
    rng = np.random.default_rng(42)
    for _ in range(30):
        perm = rng.permutation(len(pts))
        inv = np.empty_like(perm)
        inv[perm] = np.arange(len(pts))
        p_perm = pts[perm]
        h_perm = np.array(
            [[inv[v] for v in hex0], [inv[v] for v in hex1]], dtype=np.intp
        )
        tets = split_hexahedra_dompierre(p_perm, h_perm)

        # Positive signed volume summing to exact total volume 2.0.
        verts = p_perm[tets]
        vols = np.linalg.det(verts[:, 1:] - verts[:, :1]) / 6.0
        assert np.all(vols > 0)
        assert vols.sum() == pytest.approx(2.0, rel=1e-12)

        # Shared face (1, 2, 6, 5) must cancel internally (each triangle appears twice).
        face_counts: dict[frozenset[int], int] = {}
        for t in tets:
            for tri in (
                (t[0], t[1], t[2]),
                (t[0], t[1], t[3]),
                (t[0], t[2], t[3]),
                (t[1], t[2], t[3]),
            ):
                key = frozenset(tri)
                face_counts[key] = face_counts.get(key, 0) + 1
        assert all(c in (1, 2) for c in face_counts.values())
        shared_tris = split_quad_by_min_vertex([inv[1], inv[2], inv[6], inv[5]])
        for tri in shared_tris:
            assert face_counts[frozenset(tri)] == 2


def test_split_hexahedra_dompierre_handles_all_four_canonical_cases() -> None:
    cube = np.array(
        [
            [0, 0, 0],
            [1, 0, 0],
            [1, 1, 0],
            [0, 1, 0],
            [0, 0, 1],
            [1, 0, 1],
            [1, 1, 1],
            [0, 1, 1],
        ],
        dtype=float,
    )
    # Four concrete global node labelings hitting Dompierre n = 0, 1, 2, 3.
    tet_counts = set()
    for perm in itertools.islice(itertools.permutations(range(8)), 0, 40320, 97):
        inv = [0] * 8
        for i, gid in enumerate(perm):
            inv[gid] = i
        p_perm = cube[list(inv)]
        tets = split_hexahedra_dompierre(p_perm, np.array([perm], dtype=np.intp))
        tet_counts.add(len(tets))
        verts = p_perm[tets]
        vols = np.linalg.det(verts[:, 1:] - verts[:, :1]) / 6.0
        assert np.all(vols > 0)
        assert vols.sum() == pytest.approx(1.0, rel=1e-12)
    assert tet_counts == {5, 6}


def test_transfinite_rejects_degenerate_and_invalid_inputs(tmp_path: Path) -> None:
    pts = np.array([[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [2.0, 0.0, 0.0]])
    with pytest.raises(ValueError, match="degenerate"):
        write_msh22(tmp_path / "bad.msh", pts, [(2, "bulk", np.array([[0, 1, 2]]))])

    with pytest.raises(ValueError, match="4 distinct"):
        split_quad_by_min_vertex([0, 1, 1, 2])

    with pytest.raises(ValueError, match="repeated vertices"):
        split_quads_optimal_diagonal(pts[:, :2], np.array([[0, 1, 1, 2]]))

    with pytest.raises(ValueError, match="shape"):
        split_quads_by_min_vertex(np.array([[0, 1, 2]]))


@pytest.mark.devsim
def test_export_recombined_3d_graded_box_conserves_devsim_node_volume(
    tmp_path: Path,
) -> None:
    """End-to-end Gmsh Recombine 3D graded transfinite box -> Dompierre/Kuhn
    MSH 2.2 -> DEVSIM: exact signed == unsigned Voronoi NodeVolume and zero
    negative EdgeCouple (unlike Gmsh's native setTransfiniteVolume +33% inflation)."""
    gmsh = pytest.importorskip("gmsh")
    import devsim

    msh_path = tmp_path / "graded_box.msh"
    side = 1e-3  # 10 um in cm
    initialize(gmsh)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("graded_box")
        geo = gmsh.model.geo
        p = [
            geo.addPoint(0, 0, 0),
            geo.addPoint(side, 0, 0),
            geo.addPoint(side, side, 0),
            geo.addPoint(0, side, 0),
            geo.addPoint(0, 0, side),
            geo.addPoint(side, 0, side),
            geo.addPoint(side, side, side),
            geo.addPoint(0, side, side),
        ]
        e = [
            geo.addLine(p[0], p[1]),
            geo.addLine(p[1], p[2]),
            geo.addLine(p[2], p[3]),
            geo.addLine(p[3], p[0]),
            geo.addLine(p[4], p[5]),
            geo.addLine(p[5], p[6]),
            geo.addLine(p[6], p[7]),
            geo.addLine(p[7], p[4]),
            geo.addLine(p[0], p[4]),
            geo.addLine(p[1], p[5]),
            geo.addLine(p[2], p[6]),
            geo.addLine(p[3], p[7]),
        ]
        for ei in (e[0], e[4]):
            geo.mesh.setTransfiniteCurve(ei, 6, "Progression", 1.5)
        for ei in (e[2], e[6]):
            geo.mesh.setTransfiniteCurve(ei, 6, "Progression", 1.0 / 1.5)
        for ei in (e[1], e[3], e[5], e[7], e[8], e[9], e[10], e[11]):
            geo.mesh.setTransfiniteCurve(ei, 5)
        faces = [
            geo.addPlaneSurface([geo.addCurveLoop([e[0], e[1], e[2], e[3]])]),
            geo.addPlaneSurface([geo.addCurveLoop([e[4], e[5], e[6], e[7]])]),
            geo.addPlaneSurface([geo.addCurveLoop([e[0], e[9], -e[4], -e[8]])]),
            geo.addPlaneSurface([geo.addCurveLoop([e[1], e[10], -e[5], -e[9]])]),
            geo.addPlaneSurface([geo.addCurveLoop([e[2], e[11], -e[6], -e[10]])]),
            geo.addPlaneSurface([geo.addCurveLoop([e[3], e[8], -e[7], -e[11]])]),
        ]
        for face in faces:
            geo.mesh.setTransfiniteSurface(face)
            geo.mesh.setRecombine(2, face)
        vol = geo.addVolume([geo.addSurfaceLoop(faces)])
        geo.mesh.setTransfiniteVolume(vol)
        geo.mesh.setRecombine(3, vol)
        geo.synchronize()
        gmsh.model.addPhysicalGroup(3, [vol], name="bulk")
        gmsh.model.addPhysicalGroup(2, [faces[0]], name="bot")
        gmsh.model.addPhysicalGroup(2, [faces[1]], name="top")
        gmsh.model.mesh.generate(3)
        export_recombined_msh22(msh_path, dimension=3)
    finally:
        gmsh.finalize()

    gmsh_cfg = {
        "region": [{"gmsh_name": "bulk"}],
        "contact": [{"gmsh_name": "bot"}, {"gmsh_name": "top"}],
    }
    summary = validate_msh(msh_path, gmsh_cfg, dimension=3)
    assert summary["nodes"] == 6 * 5 * 5
    assert summary["physical_groups"]["bulk"]["elements"] == 5 * 4 * 4 * 6

    devsim.create_gmsh_mesh(mesh="tf3d", file=str(msh_path))
    devsim.add_gmsh_region(
        mesh="tf3d", gmsh_name="bulk", region="r", material="Silicon"
    )
    devsim.add_gmsh_contact(
        mesh="tf3d", gmsh_name="bot", name="bot", region="r", material="metal"
    )
    devsim.add_gmsh_contact(
        mesh="tf3d", gmsh_name="top", name="top", region="r", material="metal"
    )
    devsim.finalize_mesh(mesh="tf3d")
    devsim.create_device(mesh="tf3d", device="tf3d")
    try:
        ec = np.asarray(
            devsim.get_edge_model_values(device="tf3d", region="r", name="EdgeCouple")
        )
        nv = np.asarray(
            devsim.get_node_model_values(device="tf3d", region="r", name="NodeVolume")
        )
        assert np.all(ec >= 0.0)
        assert nv.sum() == pytest.approx(side**3, rel=1e-9)
    finally:
        devsim.delete_device(device="tf3d")
        devsim.delete_mesh(mesh="tf3d")


def test_lexicographic_node_order_is_bijection() -> None:
    pts = np.array([[1.0, 2.0, 3.0], [0.0, 2.0, 1.0], [0.0, 1.0, 5.0]])
    sorted_pts, old_to_new = lexicographic_node_order(pts)
    assert sorted_pts.tolist() == [[0.0, 1.0, 5.0], [0.0, 2.0, 1.0], [1.0, 2.0, 3.0]]
    for old_i, new_i in enumerate(old_to_new):
        np.testing.assert_allclose(sorted_pts[new_i], pts[old_i])


def test_lexicographic_node_order_gap_clustering_immune_to_half_step_jitter() -> None:
    # 257 planes at i / 256 (exact binary fractions that hit .5 under round())
    # with 1e-12 jitter across two copies per plane must never split a plane.
    rng = np.random.default_rng(7)
    base_x = np.linspace(0.0, 1.0, 257)
    pts = np.column_stack(
        [
            np.repeat(base_x, 2) + rng.uniform(-1e-12, 1e-12, 257 * 2),
            np.tile([0.0, 1.0], 257),
            np.zeros(257 * 2),
        ]
    )
    sorted_pts, _ = lexicographic_node_order(pts)
    # Within every plane pair, y=0 must precede y=1.
    for plane in range(257):
        assert sorted_pts[2 * plane, 1] == 0.0
        assert sorted_pts[2 * plane + 1, 1] == 1.0


def test_split_hexahedra_dompierre_rejects_folded_hexahedron() -> None:
    pts = np.array(
        [
            [0.0, 0.0, 0.0],
            [1.0, 0.0, 0.0],
            [1.0, 1.0, 0.0],
            [0.0, 1.0, 0.0],
            [0.0, 0.0, 1.0],
            [1.0, 0.0, 1.0],
            [-0.026, 1.103, 0.664],  # folded inward so one Dompierre tet inverts
            [0.0, 1.0, 1.0],
        ],
        dtype=float,
    )
    with pytest.raises(ValueError, match="folded or degenerate"):
        split_hexahedra_dompierre(pts, np.array([[0, 1, 2, 3, 4, 5, 6, 7]]))


def test_export_recombined_3d_rejects_nonconforming_contact_triangle(
    tmp_path: Path,
) -> None:
    gmsh = pytest.importorskip("gmsh")
    initialize(gmsh)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("bad_contact")
        vol = gmsh.model.addDiscreteEntity(3)
        surf = gmsh.model.addDiscreteEntity(2)
        coords = [
            0,
            0,
            0,
            1,
            0,
            0,
            1,
            1,
            0,
            0,
            1,
            0,
            0,
            0,
            1,
            1,
            0,
            1,
            1,
            1,
            1,
            0,
            1,
            1,
        ]
        gmsh.model.mesh.addNodes(3, vol, list(range(1, 9)), coords)
        # Single Hex8 whose bottom face (1,2,3,4) splits along canonical diagonal 1-3.
        gmsh.model.mesh.addElementsByType(vol, 5, [1], [1, 2, 3, 4, 5, 6, 7, 8])
        # Contact surface uses the WRONG diagonal 2-4 -> does not match any tet face.
        gmsh.model.mesh.addElementsByType(surf, 2, [2, 3], [1, 2, 4, 2, 3, 4])
        gmsh.model.addPhysicalGroup(3, [vol], name="bulk")
        gmsh.model.addPhysicalGroup(2, [surf], name="bot")
        with pytest.raises(
            ValueError, match="do not conform to any volume tetrahedron face"
        ):
            export_recombined_msh22(tmp_path / "bad.msh", dimension=3)
    finally:
        gmsh.finalize()


def test_export_recombined_3d_rejects_mixed_hex_and_tet(tmp_path: Path) -> None:
    gmsh = pytest.importorskip("gmsh")
    initialize(gmsh)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("mixed_3d")
        vol = gmsh.model.addDiscreteEntity(3)
        coords = [
            0,
            0,
            0,
            1,
            0,
            0,
            1,
            1,
            0,
            0,
            1,
            0,
            0,
            0,
            1,
            1,
            0,
            1,
            1,
            1,
            1,
            0,
            1,
            1,
            2,
            0,
            0,
        ]
        gmsh.model.mesh.addNodes(3, vol, list(range(1, 10)), coords)
        gmsh.model.mesh.addElementsByType(vol, 5, [1], [1, 2, 3, 4, 5, 6, 7, 8])
        gmsh.model.mesh.addElementsByType(vol, 4, [2], [2, 9, 3, 6])
        gmsh.model.addPhysicalGroup(3, [vol], name="bulk")
        with pytest.raises(ValueError, match="cannot mix hexahedra and tetrahedra"):
            export_recombined_msh22(tmp_path / "mixed.msh", dimension=3)
    finally:
        gmsh.finalize()
