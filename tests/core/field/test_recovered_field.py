"""The recovered field of unstructured tetrahedral potentials."""

from itertools import permutations
import math
import pickle
from types import SimpleNamespace

import numpy as np
import pytest
from scipy.spatial import Delaunay

from raser.core.field.devsim_field import DevsimField
from raser.core.field.interpolation import _node_fields, interpolate_3d


def _block(low, high, n, rng):
    """Nodes on the faces and inside a box and its tetrahedra, in cm."""
    axes = [np.linspace(a, b, n) for a, b in zip(low, high)]
    grid = np.stack(np.meshgrid(*axes, indexing="ij"), -1).reshape(-1, 3)
    spacing = (np.asarray(high) - np.asarray(low)) / (n - 1)
    inside = np.all((grid > low) & (grid < high), axis=1)
    # Jitter interior nodes so the cells are irregular.
    grid[inside] += rng.uniform(-0.3, 0.3, (inside.sum(), 3)) * spacing
    cells = Delaunay(grid).simplices
    # Drop the flat slivers Delaunay leaves on the coplanar box faces.
    corner = grid[cells]
    volume = np.abs(np.linalg.det(corner[:, :3] - corner[:, 3:]))
    return grid, cells[volume > 1e-6 * volume.max()]


def _field(points, elements, values):
    return interpolate_3d({"points": points, "values": values, "elements": elements})


def test_a_linear_potential_gives_its_exact_field_everywhere():
    rng = np.random.default_rng(7)
    points, elements = _block((0, 0, 0), (1e-3, 2e-3, 3e-3), 6, rng)
    slope = np.array([3.0e4, -1.5e4, 2.0e5])  # V/cm
    field = _field(points, elements, 5.0 + points @ slope)
    for place in rng.uniform((0, 0, 0), (1e-3, 2e-3, 3e-3), (200, 3)):
        np.testing.assert_allclose(field.cell_gradient(*place), slope, rtol=1e-9)
    pieces = list(
        field.segments(np.array([1e-4, 2e-4, 0]), np.array([9e-4, 1.8e-3, 3e-3]))
    )
    assert sum(b - a for a, b, *_ in pieces) == pytest.approx(1)
    for _, _, *ends in pieces:
        np.testing.assert_allclose(ends, [-slope, -slope], rtol=1e-9)


def test_the_field_has_no_step_across_a_shared_face():
    rng = np.random.default_rng(11)
    points, elements = _block((0, 0, 0), (1e-3, 1e-3, 1e-3), 6, rng)
    values = 1e7 * (points[:, 0] ** 2 + 2 * points[:, 1] * points[:, 2])
    field = _field(points, elements, values)
    # The line crosses many faces; the cell gradients jump at each one.
    line = np.linspace((1e-4, 3e-4, 2e-4), (9e-4, 7e-4, 8e-4), 4001)
    recovered = np.array([field.cell_gradient(*p) for p in line])
    cells = np.array([field.field[field.locator.locate(p)[0]] for p in line])
    step = np.linalg.norm(line[1] - line[0])
    curvature = 2e7 * 2  # largest second derivative of the potential, V/cm^2
    assert np.abs(np.diff(cells, axis=0)).max() > 100 * curvature * step
    assert np.abs(np.diff(recovered, axis=0)).max() < 10 * curvature * step


def test_each_region_recovers_its_own_field_at_an_interface():
    # Two regions meet at x = 1e-3 cm and each keeps its own copy of the
    # interface nodes, as a TCAD mesh stores them. The potential is
    # continuous, the field along x is 2e3 V/cm on one side, 5e2 on the other.
    rng = np.random.default_rng(3)
    left, left_cells = _block((0, 0, 0), (1e-3, 1e-3, 1e-3), 5, rng)
    right, right_cells = _block((1e-3, 0, 0), (2e-3, 1e-3, 1e-3), 5, rng)
    points = np.concatenate([left, right])
    elements = np.concatenate([left_cells, right_cells + len(left)])
    x = points[:, 0]
    values = np.where(
        np.arange(len(points)) < len(left), -2e3 * x, -2.0 - 5e2 * (x - 1e-3)
    )
    field = _field(points, elements, values)
    for offset, expected in ((-1e-9, 2e3), (1e-9, 5e2)):
        for y, z in rng.uniform(0, 1e-3, (20, 2)):
            gradient = field.cell_gradient(1e-3 + offset, y, z)
            np.testing.assert_allclose(
                gradient, (-expected, 0, 0), rtol=1e-9, atol=1e-9
            )
    start, end = np.array([2e-4, 4e-4, 6e-4]), np.array([1.8e-3, 6e-4, 4e-4])
    pieces = list(field.segments(start, end))
    for first, last, *ends in pieces:
        middle = start + (first + last) / 2 * (end - start)
        expected = 2e3 if middle[0] < 1e-3 else 5e2
        np.testing.assert_allclose(ends, [(expected, 0, 0)] * 2, rtol=1e-9, atol=1e-9)
        # The pieces carry the same field a point read gives.
        np.testing.assert_allclose(
            np.mean(ends, axis=0), -np.array(field.cell_gradient(*middle)), rtol=1e-12
        )


_CORNERS = (
    np.vstack([np.zeros(3), np.eye(3)]) * 1e-4
)  # one tetrahedron of 1 um sides, in cm


@pytest.mark.parametrize("dtype", [np.int32, np.uint32, np.int64, np.uint64])
def test_cells_stored_in_any_integer_type_give_the_same_field(dtype):
    elements = np.array([[0, 1, 2, 3]], dtype=dtype)
    field = _field(_CORNERS, elements, [0.0, 1.0, 2.0, 3.0])
    gradient = np.array([1e4, 2e4, 3e4])  # V/cm
    assert field(*_CORNERS[3]) == pytest.approx(3.0)
    np.testing.assert_allclose(
        field.cell_gradient(*(_CORNERS.mean(axis=0))), gradient, rtol=1e-12
    )
    np.testing.assert_allclose(field.node_field, np.tile(-gradient, (4, 1)), rtol=1e-12)
    ((first, last, *ends),) = field.segments(_CORNERS[0] + 1e-6, _CORNERS.mean(axis=0))
    assert (first, last) == (0.0, 1.0)
    for end in ends:
        np.testing.assert_allclose(end, -gradient, rtol=1e-12)


@pytest.mark.parametrize("dtype", [np.int32, np.uint32, np.int64, np.uint64])
def test_cells_of_any_integer_type_that_name_a_missing_node_are_refused(dtype):
    with pytest.raises(ValueError, match="out of bounds"):
        _field(_CORNERS, np.array([[0, 1, 2, 4]], dtype=dtype), [0.0, 1.0, 2.0, 3.0])


def test_a_cell_too_small_to_have_a_volume_is_refused():
    # 1e-108 cm sides: the volume, 1e-325 cm^3, is below the smallest float
    with pytest.raises(ValueError, match="no finite, nonzero volume"):
        _field(
            _CORNERS * 1e-104, np.array([[0, 1, 2, 3]]), [0.0, 1.0, 2.0, 3.0]
        ).node_field


def test_a_node_of_no_cell_does_not_stop_the_field_of_the_others():
    points = np.vstack([_CORNERS, _CORNERS[1]])  # a copy of a node, in no cell
    field = _field(points, np.array([[0, 1, 2, 3]]), [0.0, 1.0, 2.0, 3.0, 1.0])
    np.testing.assert_allclose(
        field.node_field[:4], np.tile([-1e4, -2e4, -3e4], (4, 1))
    )
    assert np.isnan(field.node_field[4]).all()


def _analytic_opposing_column_mesh():
    """Analytic 4-cell reference mesh (not a measured device): two 600 kV/cm
    opposing cells meet at node 0 = (0, 0, h) with exact zero recovered field."""
    h, m = 2.0**-13, 725 / 256  # cm
    points = h * np.array(
        [
            [0, 0, 1],
            [2, 4, 1],
            [1, 1, 1],
            [0, 0, 0],
            [0, 0, 2],
            [-1, -1, 1],
            [-16, -16, m],
        ],
        dtype=float,
    )
    values = 6e5 * h * np.array([0, 0, 0, 1, -1, 0, 3], dtype=float)
    return points, values


def _check_column_breakdown(tmp_path, points, values, cells, axes, tag):
    order = [("x", "y", "z").index(axis) for axis in axes]
    field = object.__new__(DevsimField)
    field.name, field.voltage, field.axes = "device", 57.0, axes
    path = tmp_path / f"Potential_{tag}.pkl"
    path.write_bytes(
        pickle.dumps(
            {
                "points": points[:, order],
                "values": values,
                "elements": cells,
                "metadata": {"dimension": 3},
            }
        )
    )
    field.set_potential(path)
    return field


def test_nodal_recovery_is_invariant_under_axis_and_vertex_permutations(tmp_path):
    points, base_values = _analytic_opposing_column_mesh()
    device = SimpleNamespace(
        material="Si", temperature=300.0, avalanche_model="vanOverstraeten"
    )
    second_orders = ([1, 4, 0, 2], [1, 0, 2, 4])
    # Exact 0 ULP, U[4] -/+1 ULP, and U[6] -/+1 ULP against rational reference.
    cases = [
        ("zero", None, 0, 0.0, False),
        ("u4_minus", 4, -1, 2.409241906846832e-11, True),
        ("u4_plus", 4, 1, -2.409241906846832e-11, False),
        ("u6_minus", 6, -1, 4.818483813693664e-11, True),
        ("u6_plus", 6, 1, -4.818483813693664e-11, False),
    ]
    for label, idx, pert, want_ez, should_break in cases:
        values = base_values.copy()
        if idx is not None:
            values[idx] = np.nextafter(values[idx], math.copysign(math.inf, pert))
        integrals = []
        for axes in permutations(("x", "y", "z")):
            z_col = axes.index("z")
            for second in second_orders:
                cells = np.array([[1, 0, 3, 2], second, [0, 1, 3, 5], [0, 5, 6, 1]])
                field = _check_column_breakdown(
                    tmp_path,
                    points,
                    values,
                    cells,
                    axes,
                    f"{label}_{''.join(axes)}_{second[1]}",
                )
                assert float(field.Potential.node_field[0, z_col]) == want_ez
                if should_break:
                    with pytest.raises(ValueError, match="breakdown integral is 1.646"):
                        field.check_breakdown(device)
                else:
                    integrals.append(field.check_breakdown(device))
        if not should_break:
            assert len(set(integrals)) == 1
            assert integrals[0] == pytest.approx(0.39025641160533014, rel=1e-12)


@pytest.mark.parametrize(
    "xy_scale",
    [(0.8192, 0.8192), (1.0, 0.8192), (1.2, 1.3)],
)
def test_nodal_recovery_non_binary_spacing_survives_node_reordering(tmp_path, xy_scale):
    points, base_values = _analytic_opposing_column_mesh()
    scaled = points.copy()
    scaled[:, 0] *= xy_scale[0]
    scaled[:, 1] *= xy_scale[1]
    base_cells = np.array([[1, 0, 3, 2], [1, 4, 0, 2], [0, 1, 3, 5], [0, 5, 6, 1]])
    device = SimpleNamespace(
        material="Si", temperature=300.0, avalanche_model="vanOverstraeten"
    )
    # Include the [0, 2, 3, 4, 1, 6, 5] row reordering plus all 6 axis orders.
    row_orders = [
        [0, 1, 2, 3, 4, 5, 6],
        [0, 2, 3, 4, 1, 6, 5],
        [6, 5, 4, 3, 2, 1, 0],
    ]
    for pert, want_ez, should_break in (
        (0, 0.0, False),
        (-1, 2.409241906846832e-11, True),
        (1, -2.409241906846832e-11, False),
    ):
        values = base_values.copy()
        if pert:
            values[4] = np.nextafter(values[4], math.copysign(math.inf, pert))
        for r_idx, row_order in enumerate(row_orders):
            row_arr = np.array(row_order)
            inv = np.argsort(row_arr)
            p_perm = scaled[row_arr]
            v_perm = values[row_arr]
            c_perm = inv[base_cells]
            node0 = int(inv[0])
            for axes in permutations(("x", "y", "z")):
                field = _check_column_breakdown(
                    tmp_path,
                    p_perm,
                    v_perm,
                    c_perm,
                    axes,
                    f"s{xy_scale[0]}_{xy_scale[1]}_{pert}_{r_idx}_{''.join(axes)}",
                )
                assert (
                    float(field.Potential.node_field[node0, axes.index("z")]) == want_ez
                )
                if should_break:
                    with pytest.raises(ValueError, match="breakdown integral is 1.646"):
                        field.check_breakdown(device)
                else:
                    assert field.check_breakdown(device) == pytest.approx(
                        0.39025641160533014, rel=1e-12
                    )


@pytest.mark.parametrize("weak_field", [1e-12, -5e-11, 1e-10, 1e-6])
def test_nodal_recovery_preserves_weak_true_fields_without_zeroing(weak_field):
    points, _ = _analytic_opposing_column_mesh()
    cells = np.array([[1, 0, 3, 2], [1, 4, 0, 2], [0, 1, 3, 5], [0, 5, 6, 1]])
    values = -weak_field * points[:, 2]
    recovered = []
    for axes in permutations(("x", "y", "z")):
        order = [("x", "y", "z").index(axis) for axis in axes]
        field = _field(points[:, order], cells, values)
        recovered.append(float(field.node_field[0, axes.index("z")]))
    assert len(set(recovered)) == 1
    assert recovered[0] == pytest.approx(weak_field, rel=1e-14, abs=0.0)


def test_nodal_recovery_preserves_weak_perturbation_superposed_on_strong_opposing_field():
    points, base_values = _analytic_opposing_column_mesh()
    cells = np.array([[1, 0, 3, 2], [1, 0, 2, 4], [0, 1, 3, 5], [0, 5, 6, 1]])
    weak = 1e-8  # V/cm superposed on 6e5 V/cm opposing cells
    values = base_values - weak * points[:, 2]
    recovered = []
    for axes in permutations(("x", "y", "z")):
        order = [("x", "y", "z").index(axis) for axis in axes]
        field = _field(points[:, order], cells, values)
        recovered.append(float(field.node_field[0, axes.index("z")]))
    assert len(set(recovered)) == 1
    assert recovered[0] == pytest.approx(weak, rel=1e-2)


def test_nodal_recovery_handles_large_finite_fields_without_fsum_overflow():
    points = np.vstack([np.eye(3), np.zeros(3), [0.0, 0.0, -1.0]])
    cells = np.array([[0, 1, 2, 3], [0, 1, 4, 3]])
    field = _field(points, cells, -1e308 * points[:, 2])
    np.testing.assert_allclose(field.node_field, np.tile([0.0, 0.0, 1e308], (5, 1)))
    # Truly non-finite result raises domain ValueError, never OverflowError.
    huge_mesh = SimpleNamespace(points=points * 0.5, simplices=cells)
    with pytest.raises(ValueError, match="not finite at a node"):
        _node_fields(huge_mesh, -1e308 * points[:, 2])


def test_node_recovery_preserves_weak_component_beside_strong_orthogonal_field():
    """Single tetrahedron with strong orthogonal Ex (-81920 V/cm) and exact weak
    Ez = +2^-52 / 2^-13 = +1.8189894035458565e-12 V/cm must recover Ez bit-exact
    across all 24 vertex permutations."""
    from fractions import Fraction
    from itertools import permutations

    h = 2.0**-13
    pts = h * np.array(
        [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.5, 0.0, 1.0], [0.0, 0.0, 0.0]]
    )
    u = np.array([10.0, 0.0, 5.0, 2.0**-51])
    expected_ez = float((Fraction(u[3]) / 2) / Fraction(h))
    for order in permutations(range(4)):
        r = np.array(order)
        field = interpolate_3d(
            {
                "points": pts[r],
                "values": u[r],
                "elements": np.argsort(r)[[0, 1, 2, 3]][None, :],
            }
        )
        assert float(field.node_field[0, 2]) == expected_ez


def test_node_recovery_avoids_underflow_at_tiny_valid_scale():
    """At 1e-105 cm scale (6V ~ 1e-315), weak Ez must not underflow to zero
    while 1e-108 cm still raises the zero-volume ValueError."""
    q = 1e-105 * np.vstack([np.eye(3), np.zeros(3)])
    for ez in (1e-12, 1e-15, 1e-6):
        field = interpolate_3d(
            {
                "points": q,
                "values": -q[:, 2] * ez,
                "elements": np.array([[0, 1, 2, 3]]),
            }
        )
        assert float(field.node_field[0, 2]) == pytest.approx(ez, rel=1e-12, abs=0.0)

    q_degenerate = 1e-108 * np.vstack([np.eye(3), np.zeros(3)])
    with pytest.raises(ValueError, match="no finite, nonzero volume"):
        _ = interpolate_3d(
            {
                "points": q_degenerate,
                "values": -q_degenerate[:, 2],
                "elements": np.array([[0, 1, 2, 3]]),
            }
        ).node_field


def test_transverse_field_within_cell_cancellation_never_flips_breakdown(tmp_path):
    """Analytic 4-tetrahedron reference mesh (not a measured device) with exact
    U = 16384*x on the central two cells (exact central Ez = 0, Ex = -16384 V/cm):
    permuting node rows across lateral extents 48/64/96 must keep central Ez = 0
    and never flip check_breakdown from ~0.588 / 0.537 / 0.487 to breakdown."""
    from test_breakdown import _device, _tetrahedral_field

    h = 2.0**-13
    tri = [[-1.226, -0.932], [1.41, -0.712], [0.342, 1.368]]
    expected_integrals = {
        48.0: 0.5879567297979702,
        64.0: 0.5369576618593326,
        96.0: 0.48701742103925033,
    }
    bad_perm = np.array([4, 5, 2, 6, 3, 8, 7, 0, 1])
    for span, expected in expected_integrals.items():
        pts = (
            np.r_[
                [[0.0, 0.0, 0.0]],
                [[x, y, z] for z in (-1.0, 1.0) for x, y in tri],
                [[span, 0.0, -2.0], [span, 0.0, 2.0]],
            ]
            * h
        )
        cells = np.array([[0, 1, 2, 3], [0, 4, 5, 6], [1, 2, 3, 7], [4, 5, 6, 8]])
        det = np.linalg.det(pts[cells[:, :3]] - pts[cells[:, 3:]])
        neg = det < 0
        cells[neg] = cells[neg][:, [0, 1, 3, 2]]
        u = pts[:, 0] * (2.0**14)
        u[-2:] += h * 600000.0 * 2.0 * np.array([1.0, -1.0])

        for tag, r in (("identity", np.arange(9)), ("repro_perm", bad_perm)):
            inv = np.argsort(r)
            out_dir = tmp_path / f"span_{int(span)}_{tag}"
            out_dir.mkdir()
            field = _tetrahedral_field(
                out_dir, pts[r], u[r], inv[cells], ("x", "y", "z")
            )
            assert float(field.Potential.node_field[inv[0], 2]) == 0.0
            got = field.check_breakdown(_device())
            assert got == pytest.approx(expected, rel=1e-11, abs=0.0)


def test_node_recovery_verifies_cancelling_nonzero_volume_across_all_24_orders():
    """Sliver tetrahedra whose float64 cross/dot determinant cancels to zero on
    some vertex orderings (exact 6V = 2^-99 and 2^-84 cm^3, well above float64
    underflow) must recover exact fields across all 24 permutations."""
    from itertools import permutations

    # Case A: exact 6V = 2^-99 cm^3, U = -z -> E = (0, 0, 1)
    e1 = 2.0**-30
    p1 = np.array(
        [[0.0, 0.0, 0.0], [1.0, 1.0, 1.0], [1.0 + e1, 1.0, 1.0], [1.0, 1.0 + e1, 1.0]]
    ) * (2.0**-13)
    for r in permutations(range(4)):
        f = interpolate_3d(
            {"points": p1, "values": -p1[:, 2], "elements": np.array([r])}
        )
        assert tuple(f.node_field[0].tolist()) == (0.0, 0.0, 1.0)

    # Case B & C: exact 6V = 2^-84 cm^3 (scale 2^-10) and 2^-984 cm^3 (scale 2^-310),
    # U = x -> E = (-1, 0, 0) across all 24 permutations.
    e2 = 2.0**-27
    base_b = np.array(
        [[0.0, 0.0, 0.0], [1.0, 1.0, 1.0], [1.0, 1.0 + e2, 1.0], [1.0, 1.0, 1.0 + e2]]
    )
    for scale in (2.0**-10, 2.0**-310):
        p2 = base_b * scale
        for r in permutations(range(4)):
            order = list(r)
            f = interpolate_3d(
                {
                    "points": p2[order],
                    "values": p2[order, 0],
                    "elements": np.array([[0, 1, 2, 3]]),
                }
            )
            assert tuple(f.node_field[0].tolist()) == (-1.0, 0.0, 0.0)


def test_node_recovery_refuses_exact_overflow_boundary_for_all_orders():
    """When exact Ex = -2^1024 (just past float64 max), all vertex orderings
    must raise ValueError rather than rounding down to -DBL_MAX on some orders."""
    from fractions import Fraction
    from itertools import permutations
    from types import SimpleNamespace

    from raser.core.field.interpolation import _node_fields

    x, y, z = 0.7339478949073572, 0.41066416974973136, 0.45750208082248345
    u = 1.3194130920216046e308
    assert Fraction(u) / Fraction(x) == 2**1024
    pts = np.array([[0.0, 0.0, 0.0], [0.0, y, 0.0], [x, 0.0, 0.0], [0.0, 0.0, z]])
    vals = np.array([0.0, 0.0, u, 0.0])
    for r in permutations(range(4)):
        order = list(r)
        with pytest.raises(ValueError, match="not finite|non-finite"):
            _ = interpolate_3d(
                {
                    "points": pts[order],
                    "values": vals[order],
                    "elements": np.array([[0, 1, 2, 3]]),
                }
            ).node_field
        mesh = SimpleNamespace(points=pts[order], simplices=np.array([[0, 1, 2, 3]]))
        with pytest.raises(ValueError, match="not finite"):
            _node_fields(mesh, vals[order])
