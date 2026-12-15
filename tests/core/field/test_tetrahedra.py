"""Point and segment reads on unstructured potential meshes."""

import itertools
import pickle
from types import SimpleNamespace

import numpy as np
import pytest

from raser.core.field.devsim_field import DevsimField
from raser.core.field.gradient import OutOfMeshError
from raser.core.field.interpolation import interpolate_3d
from raser.core.field.tetrahedra import Tetrahedra, _prefer_inside


def _load(tmp_path, points, values, elements=None, *, axes=("z", "x", "y"), voltage=57):
    data = dict(points=np.array(points) / 1e4, values=values, metadata={"dimension": 3})
    if elements is not None:
        data["elements"] = elements
    path = tmp_path / f"Potential_{voltage}V.pkl"
    path.write_bytes(pickle.dumps(data))
    field = object.__new__(DevsimField)
    field.name, field.voltage, field.axes = "device", voltage, axes
    field.set_potential(path)
    return field


@pytest.mark.parametrize("stored", [False, True])
def test_node_values_and_affine_gradient_in_a_thin_cell(tmp_path, stored):
    # Coordinates in um, depth first. The entire cell fits inside a 0.1 um step.
    points = np.array([[0, 0, 0], [0.025, 0, 0], [0, 2, 0], [0, 0, 3]])
    values = 4 + points @ [-25.0, 1.5, -2.0]
    field = _load(tmp_path, points, values, [[1, 2, 3, 0]] if stored else None)
    np.testing.assert_array_equal(field.Potential(*field.potential_points.T), values)
    for z, x, y in points:
        assert field.get_potential(x, y, z) == 4 - 25 * z + 1.5 * x - 2 * y
    a, b = np.array([0.2, 0.1, 0.005]), np.array([0.4, 0.2, 0.01])
    ((low, high, vector, at_b),) = field.field_segments(a, b)
    assert (low, high) == (0, 1)
    assert vector == pytest.approx([-15000.0, 20000.0, 250000.0])
    assert at_b == pytest.approx(vector, rel=1e-12)
    assert field.get_e_field(*((a + b) / 2)) == pytest.approx(vector, rel=1e-12)
    assert field.get_potential(*a) - field.get_potential(*b) == pytest.approx(
        np.dot(vector, b - a) * 1e-4
    )
    if stored:
        assert np.isnan(field.get_potential(1.9, 2.9, 0.02))
    else:
        assert field.get_potential(1.9, 2.9, 0.02) == values[3]
    with pytest.raises(ValueError):
        field.get_potential(1, 1, 1)
    assert np.isnan(field.get_e_field(1.9, 2.9, 0.02)).all()
    with pytest.raises(OutOfMeshError):
        field.get_e_field(1, 1, 1)


def test_saved_diagonal_controls_interpolation_and_local_gain(tmp_path):
    # The tall pyramid's base is a square. Changing its diagonal changes the
    # piecewise affine field even though the five node values stay fixed.
    pts = [[0, 0, 0], [0, 2, 0], [0, 2, 2], [0, 0, 2], [3, 1, 1]]
    v = [0.0, 0.0, 4.0, 0.0, 0.0]
    f = _load(tmp_path, pts, v, [[0, 1, 2, 4], [0, 2, 3, 4]])
    g = _load(tmp_path, pts, v, [[0, 1, 3, 4], [1, 2, 3, 4]])
    assert f.get_potential(1, 1, 1.5) == pytest.approx(1)
    assert g.get_potential(1, 1, 1.5) == pytest.approx(0)
    start, stop = np.array([0.5, 1, 0.3]), np.array([1.5, 1, 0.3])
    pieces = list(f.field_segments(start, stop))
    assert np.array([p[:2] for p in pieces]) == pytest.approx(
        np.array([[0, 0.5], [0.5, 1]])
    )
    # the field is linear inside a cell: its value at the middle of a piece
    # is the mean of its two ends; the read in um rounds the midpoint apart
    means = [np.add(first, last) / 2 for _, _, first, last in pieces]
    for (lo, hi, *_), mean in zip(pieces, means):
        np.testing.assert_allclose(
            f.get_e_field(*(start + (stop - start) * (lo + hi) / 2)), mean, rtol=1e-12
        )
    assert not np.allclose(means[0], means[1])


def test_disjoint_tetrahedra_leave_a_gap(tmp_path):
    unit = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1]])
    pts = np.vstack([unit, unit + [2, 0, 0]])
    field = _load(tmp_path, pts, pts[:, 0], [[0, 1, 2, 3], [4, 5, 6, 7]])
    assert np.isnan(field.get_potential(0, 0, 1.5))
    for start, end in [(0, 3), (3, 0)]:
        parts = list(field.field_segments((0, 0, start), (0, 0, end)))
        np.testing.assert_allclose(
            [p[:2] for p in parts], [[0, 1 / 3], [2 / 3, 1]], rtol=0, atol=1e-14
        )
        np.testing.assert_allclose([p[2] for p in parts], [[0, 0, -1e4]] * 2)


@pytest.mark.parametrize(
    "bad",
    [
        [],
        [[0, 1, 2]],
        [[0, 1, 2, 3.0]],
        [[0, 1, 2, -1]],
        [[0, 1, 2, 4]],
        [[0, 1, 2, 2]],
        [[0, 1, 2, 3], [3, 1, 2, 0]],
    ],
)
def test_bad_connectivity_fails_at_load_even_for_a_constant(tmp_path, bad):
    with pytest.raises(ValueError, match="tetrahed|elements"):
        _load(tmp_path, [[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1]], [1.0] * 4, bad)


@pytest.mark.parametrize("elements", [None, [[0, 1, 2, 3]]])
def test_coplanar_cloud_is_not_a_volume(tmp_path, elements):
    with pytest.raises(ValueError, match="tetrahed"):
        _load(
            tmp_path,
            [[0, 0, 0], [1, 1, 0], [0, 0, 1], [1, 1, 1]],
            [0, 1, 2, 3],
            elements,
        )


def test_exact_node_read_cannot_mix_in_a_large_neighbour():
    points = np.array([[0.3, 0.2, 0.1], [1, 0, 0], [0, 1, 0], [0, 0, 1]])
    values = np.array([1.0, -1.0e19, 1.0e19, 1.0e19])
    at = interpolate_3d(dict(points=points, values=values))
    np.testing.assert_array_equal(at(*points.T), values)
    with pytest.raises(ValueError, match="conflicting"):
        interpolate_3d(
            dict(points=np.vstack([points, points[0]]), values=np.r_[values, 0])
        )


@pytest.mark.parametrize("swap", [False, True])
def test_nearby_tetrahedron_cannot_claim_nodes_or_interior_points(swap):
    d = 2.0**-34
    unit = np.vstack([np.zeros(3), np.eye(3)])
    points = np.vstack([unit, [-d, 0, 0] - unit])
    cells = [[0, 1, 2, 3], [4, 5, 6, 7]]
    if swap:
        cells.reverse()
    values = np.repeat([0.0, 1.0], 4)
    potential = interpolate_3d(dict(points=points, values=values, elements=cells))
    np.testing.assert_array_equal(potential(*points.T), values)
    for i, cell in enumerate(cells):
        for node in cell:
            assert potential.mesh.locate(points[node])[0] == i
        # Strictly inside, yet also within the other cell's tolerance.
        p = points[cell[0]] + (d / 8) * (points[cell[1:]] - points[cell[0]]).sum(axis=0)
        assert potential.mesh.locate(p)[0] == i
        assert potential(*p) == values[cell[0]]


def test_cell_tolerance_cannot_extend_scalar_queries_past_the_mesh_bounds():
    points = np.vstack([np.zeros(3), np.eye(3)])
    potential = interpolate_3d(
        dict(points=points, values=points[:, 1], elements=[[0, 1, 2, 3]])
    )
    assert potential(0, 0.25, 0.25) == 0.25
    with pytest.raises(ValueError, match="outside mesh bounds"):
        potential(-(2.0**-34), 0.25, 0.25)


@pytest.mark.parametrize("angle", range(1, 90))
def test_vertical_edges_and_faces_preserve_the_breakdown_column(tmp_path, angle):
    # The two triangles of a 0.25 um wide wall meet along its diagonal.
    x, y = 17.513231, 17.937153
    a = np.deg2rad(angle)
    u, v = 0.25 * np.cos(a), 0.25 * np.sin(a)
    points = np.array(
        [
            [x, y, 0],
            [x + u, y + v, 0],
            [x, y, 30],
            [x + u, y + v, 30],
            [x - v, y + u, 30],
        ]
    )
    field = _load(
        tmp_path,
        points,
        -40 * points[:, 2],
        [[0, 1, 3, 4], [0, 2, 3, 4]],
        axes=("x", "y", "z"),
        voltage=1200,
    )
    device = SimpleNamespace(
        material="Si", avalanche_model="vanOverstraeten", temperature=300.0
    )
    with pytest.raises(ValueError, match="breaks down"):
        field.check_breakdown(device)
    for fraction in (0, 0.5, 1):
        xy = x + fraction * u, y + fraction * v
        for start, stop in ((0, 30), (30, 0)):
            parts = list(field.field_segments((*xy, start), (*xy, stop)))
            assert sum(b - a for a, b, *_ in parts) == pytest.approx(
                1.0, rel=0, abs=1e-12
            )
            for _, _, *ends in parts:
                for vector in ends:
                    assert vector[2] == pytest.approx(4e5, rel=1e-12)


@pytest.mark.parametrize("wall,span", [(0.3, 0.7), (1.0, 2.5e-6)])
def test_hole_wall_accepts_one_ulp_but_not_the_gap(wall, span):
    unit = np.vstack([np.zeros(3), np.eye(3)])
    points = np.vstack([0.2 * unit, wall + span * unit])
    mesh = Tetrahedra(points, np.arange(8).reshape(2, 4))
    side = wall + span / 7
    point = (np.nextafter(wall, 0.0), side, side)
    cell, weights = mesh.locate(point)
    assert cell == 1
    assert -1e-10 <= weights[1] < 0
    assert mesh.locate((wall - span * 1e-6, side, side))[0] == -1


def test_three_small_negative_weights_do_not_exclude_a_vertex():
    points = np.vstack([np.zeros(3), np.eye(3)])
    mesh = Tetrahedra(points, np.array([[0, 1, 2, 3]]))
    cell, weights = mesh.locate((1 + 2.7e-10, -9e-11, -9e-11))
    assert cell == 0
    assert weights.min() >= -1e-10


def test_locate_caches_array_coordinates_by_value():
    points = np.vstack([np.zeros(3), np.eye(3)])
    mesh = Tetrahedra(points, np.array([[0, 1, 2, 3]]))
    point = np.full(3, 0.2)
    assert mesh.locate(point)[0] == 0
    assert mesh.locate(point.copy())[1] == pytest.approx([0.4, 0.2, 0.2, 0.2])
    point[0] = 0.9
    assert mesh.locate(point)[0] == -1


@pytest.mark.parametrize("tilt", [np.spacing(17.5), -1e-12])
def test_long_column_on_a_thin_wall_with_a_tilt_below_the_tolerance(tilt):
    # In um, the column spans 1000 cell heights. The wall leans by one ulp
    # or by 1e-12 um over the 0.03 um cell, either way the column stays on
    # the face inside the cell, however far below the cell it starts.
    x = 17.5
    points = np.array([[x, 0, 15], [x, 1, 15], [x + tilt, 0, 15.03], [x + 0.02, 0, 15]])
    mesh = Tetrahedra(points, np.array([[0, 1, 2, 3]]))
    start, stop = np.array([x, 0.25, 0]), np.array([x, 0.25, 30])
    for a, b in ((start, stop), (stop, start)):
        ((lo, hi, _),) = mesh.intervals(a, b)
        assert hi - lo == pytest.approx(0.75 * 0.03 / 30, abs=1e-13, rel=0)
        outside = np.array([4e-12, 0, 0])
        assert not list(mesh.intervals(a - outside, b - outside))


@pytest.mark.parametrize("swap", [False, True])
@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("d", [2.0**-34, 2.0**-42])
def test_shallow_crossing_splits_the_field_at_the_shared_face(swap, reverse, d):
    # In cm, the heights on either side of x = 0 differ by a factor of 128.
    # The opposite weight changes by less than the tolerance on one or both sides.
    points = [[0, 0, 0], [0, 1, 0], [0, 0, 1], [1 / 64, 0, 0], [-2, 0, 0]]
    cells = [[0, 1, 2, 3], [0, 1, 2, 4]]
    if swap:
        cells.reverse()
    potential = interpolate_3d(
        dict(points=points, values=[0, 0, 0, 1, 1], elements=cells)
    )
    start, end = np.array([-d, 0.25, 0.25]), np.array([d, 0.5, 0.25])
    drop = d / 2 - 64 * d
    if reverse:
        start, end = end, start
        drop = -drop
    parts = list(potential.segments(start, end))
    assert [(lo, hi) for lo, hi, *_ in parts] == [(0, 0.5), (0.5, 1)]
    means = [(first + last) / 2 for _, _, first, last in parts]
    for (lo, hi, *_), mean in zip(parts, means):
        midpoint = start + (hi + lo) / 2 * (end - start)
        cell, _ = potential.mesh.locate(midpoint)
        assert cell >= 0
        np.testing.assert_allclose(
            mean, -np.array(potential.cell_gradient(*midpoint)), rtol=1e-12
        )
    # The cell fields are 0.5 and -64 V/cm along x. Weighted by the cell
    # volumes, 2/6 and 1/384, the shared face recovers 0. The field is then
    # -x/4 on the side x < 0 and -4096 x on the side x > 0, so E_x at the
    # first and the last end of the halves is [d/4, 0] and [0, -4096 d]
    # forward; backward the halves and their ends both come reversed.
    expected = [[d / 4, 0], [0, -4096 * d]]
    if reverse:
        expected = [row[::-1] for row in expected[::-1]]
    ends = [[first[0], last[0]] for _, _, first, last in parts]
    # the face value cancels fields of 64 V/cm, to within their roundoff
    np.testing.assert_allclose(
        ends, expected, rtol=1e-9, atol=64 * float(np.finfo(float).eps) / 16
    )
    assert [np.sign(mean[0]) for mean in means] == [
        np.sign(sum(row)) for row in expected
    ]
    assert potential(*((start + end) / 2)) == 0
    assert potential(*start) - potential(*end) == drop


def test_column_covers_the_full_nearly_vertical_edge_of_the_3d_lgad_mesh():
    # Five cells incident on edge 114173--136038 of the 57 V mesh, in cm.
    # The x and y coordinates of its ends differ by one ulp.
    points = np.array(
        [
            [0.001804868035676798, 0.0016883165006090998, 0.0015156249990538671],
            [0.0017934956796754873, 0.001683850575757533, 0.0015156249997467655],
            [0.0018000000000000002, 0.001675, 0.001515625],
            [0.0017898198436706164, 0.001681030005245819, 0.001515625],
            [0.0017955532943807846, 0.0016811690422924158, 0.0015156249997467655],
            [0.0017955532943807844, 0.0016811690422924156, 0.00153125],
            [0.0017915244244546779, 0.0016780775791003554, 0.001515625],
        ]
    )
    cells = [[1, 5, 4, 0], [5, 0, 2, 4], [5, 3, 1, 4], [6, 2, 4, 5], [6, 4, 3, 5]]
    mesh = Tetrahedra(points, np.array(cells))
    x, y = points[4, :2]
    for a, b in ((0, 0.003), (0.003, 0)):
        parts = list(mesh.intervals(np.array([x, y, a]), np.array([x, y, b])))
        low, high = sorted((points[4:6, 2] - a) / (b - a))
        assert parts[0][0] == pytest.approx(low, rel=0, abs=1e-12)
        assert parts[-1][1] == pytest.approx(high, rel=0, abs=1e-12)
        for (_, hi, _), (lo, _, _) in zip(parts, parts[1:]):
            assert 0 <= lo - hi <= 1e-12


def test_a_strict_piece_across_two_covered_cells_is_counted_once():
    # Cells A and B meet at 0.5 and the strict piece C reaches over the seam.
    # Fractions 0.5 to 0.7 belong to C alone and must not be added again for B.
    covered = iter([(0.0, 0.5, "A"), (0.5, 0.7, "B")])
    strict = iter([(0.3, 0.7, "C")])
    parts = list(_prefer_inside(strict, covered))
    assert parts == [(0.0, 0.3, "A"), (0.3, 0.7, "C")]
    for (_, hi, _), (lo, _, _) in zip(parts, parts[1:]):
        assert lo == hi
    assert sum(hi - lo for lo, hi, _ in parts) == pytest.approx(0.7, rel=0, abs=1e-15)


def test_grazing_crossing_leaves_no_gap_in_either_direction():
    # y on the common face increases by d over 0.03 um in z. A column at
    # y = d/2 crosses it halfway up. The column integral treats a gap
    # above 1e-12 of the column as a hole.
    d = 1e-8
    points = np.array(
        [[0, 0, 11], [1, 0, 11], [0, d, 11.03], [0, -1, 11], [0, 2.5, 11]]
    )
    mesh = Tetrahedra(points, np.array([[0, 1, 2, 3], [2, 0, 1, 4]]))
    for a, b in ((0, 30), (30, 0)):
        start, stop = np.array([0.25, d / 2, a]), np.array([0.25, d / 2, b])
        left, right = mesh.intervals(start, stop)
        assert right[0] - left[1] <= 1e-12
        assert left[1] == pytest.approx((11.015 - a) / (b - a), abs=1e-14, rel=0)


@pytest.mark.parametrize(
    "points, cells",
    [
        (
            [
                [0.0017952802373403026, 0.0018089819089592912, 0.0007],
                [0.0017964977608229816, 0.001810568615160554, 0.0006999549831041358],
                [0.001796606086964528, 0.0018107097884208318, 0.0007039043687657233],
                [0.0017943046157261936, 0.001812475770673771, 0.0007039043688043487],
                [0.0017976401222386386, 0.0018071711040848447, 0.0007038005468073085],
            ],
            [[4, 2, 1, 0], [3, 0, 1, 2]],
        ),
        (
            [
                [0.00347202, 0.0007118750009035058, 0.00299202],
                [0.0034589900000000003, 0.0007118750005576574, 0.00299202],
                [0.0034589900000000003, 0.0007118750005401105, 0.0029954],
                [0.00347202, 0.0007365625, 0.00299202],
                [0.0034379799999999998, 0.0007338567360619503, 0.00299202],
            ],
            [[0, 3, 1, 2], [3, 4, 1, 2]],
        ),
    ],
)
def test_a_column_through_a_node_of_the_3d_lgad_mesh_leaves_no_gap(points, cells):
    # Two cells of the 57 V 3D-LGAD mesh in cm, sharing a face or an edge
    # in different local orders. Columns start at node positions, here at
    # node 1, and the column integral treats a gap above 1e-12 as a hole.
    points = np.array(points)
    mesh = Tetrahedra(points, np.array(cells))
    x, y = points[1, :2]
    # The column inside each cell from its barycentric coordinates, which are
    # affine along z: the extent of the union is the extent of the column.
    # The slivers make the inverse accurate to about 1e-8 of the column, a
    # lost cell would move an end by 1e-5.
    lows, highs = [], []
    for cell in cells:
        inverse = np.linalg.inv(np.vstack([points[cell].T, np.ones(4)]))
        offset, slope = inverse @ [x, y, 0, 1], inverse[:, 2]
        lows.append(max(-offset[slope > 0] / slope[slope > 0], default=-np.inf))
        highs.append(min(-offset[slope < 0] / slope[slope < 0], default=np.inf))
    low, high = min(lows), max(highs)
    assert np.isfinite([low, high]).all() and low < high
    for a, b in ((0, 30e-4), (30e-4, 0)):
        parts = list(mesh.intervals(np.array([x, y, a]), np.array([x, y, b])))
        assert parts
        first, last = sorted(((low - a) / (b - a), (high - a) / (b - a)))
        assert parts[0][0] == pytest.approx(first, rel=0, abs=1e-7)
        assert parts[-1][1] == pytest.approx(last, rel=0, abs=1e-7)
        for (_, hi, _), (lo, _, _) in zip(parts, parts[1:]):
            assert lo - hi <= 1e-12


# Two cells on either side of the plane z = 1 um, each region with its own
# copy of the three nodes of the plane, as a mesh is saved region by region.
_PLANE = np.array([[0, 0, 1], [2, 0, 1], [1, 2, 1], [1, 1, 0], [1, 1, 2]], float)
_ROWS = [0, 1, 2, 3, 0, 1, 2, 4]


def _parabola(points_um):
    # -25 (z - 1) - 15 (z - 1)^2 V: 250 kV/cm on the plane, 100 and 400 kV/cm
    # in the lower and upper cell
    z = points_um[:, 2] - 1
    return -25 * z - 15 * z**2


@pytest.mark.parametrize("materials, rows", [([0, 0], 5), ([0, 1], 8)])
def test_regions_of_one_material_share_their_nodes_and_no_others(materials, rows):
    from raser.core.field.save_milestone import _shared_nodes

    points = _PLANE[_ROWS] * 1e-4
    elements = np.arange(8).reshape(2, 4)
    values = _parabola(_PLANE[_ROWS])
    material = np.repeat(materials, 4)
    shared, cells, kept = _shared_nodes(points, elements, material, values)
    assert len(shared) == rows
    np.testing.assert_array_equal(shared[cells], points[elements])
    np.testing.assert_array_equal(kept[cells], values[elements])
    field = interpolate_3d(dict(points=shared, values=kept, elements=cells))
    below, above = (
        -field.cell_gradient(1e-4, 1e-4, (1 + dz) * 1e-4)[2] for dz in (-1e-8, 1e-8)
    )
    if rows == 5:
        # one silicon: the field is continuous through the plane
        assert below == pytest.approx(2.5e5, rel=1e-7)
        assert above == pytest.approx(2.5e5, rel=1e-7)
    else:
        # silicon and oxide: each side keeps the field of its own cell
        assert below == pytest.approx(1e5, rel=1e-12)
        assert above == pytest.approx(4e5, rel=1e-12)


def test_regions_of_one_material_with_different_potentials_are_refused():
    from raser.core.field.save_milestone import _shared_nodes

    points, cells = _PLANE[_ROWS] * 1e-4, np.arange(8).reshape(2, 4)
    values = _parabola(_PLANE[_ROWS])
    # copies equal to a solver's tolerance are one node, of the first value
    values[4] += 1e-12
    shared = _shared_nodes(points, cells, np.zeros(8), values)[2]
    np.testing.assert_array_equal(shared, values[:4].tolist() + [values[7]])
    values[4] += 1e-3
    with pytest.raises(ValueError, match="potentials 0.001 V apart at a shared node"):
        _shared_nodes(points, cells, np.zeros(8), values)


@pytest.mark.parametrize("order", list(itertools.permutations(range(3))))
def test_three_regions_of_one_material_are_compared_in_any_order(order):
    from raser.core.field.save_milestone import _shared_nodes

    # Three tetrahedra, one per region, round the edge from node 0 to node 1.
    # The middle copy of node 0 is the first in two of the orders: the other
    # two copies, 1.5e-9 V apart, still differ by more than 1e-9 V.
    points = np.array([[0, 0, 0], [0, 0, 1], [1, 0, 0], [0, 1, 0], [-1, -1, 0]], float) * 1e-4
    regions = np.array([[0, 1, 2, 3], [0, 1, 3, 4], [0, 1, 4, 2]])[list(order)]
    cells = np.arange(12).reshape(3, 4)
    for spread, refused in ((1.5e-9, True), (1e-9, False)):
        values = np.zeros((3, 4))
        values[:, 1] = -1
        values[:, 0] = np.array([0, spread / 2, -spread / 2])[list(order)]
        if refused:
            with pytest.raises(ValueError, match="potentials 1.5e-09 V apart at a shared node"):
                _shared_nodes(points[regions.ravel()], cells, np.zeros(12), values.ravel())
        else:
            shared, _, kept = _shared_nodes(points[regions.ravel()], cells, np.zeros(12), values.ravel())
            assert len(shared) == 5
            assert kept[1] == -1


def test_the_fields_saved_per_region_share_their_cells_but_not_the_potential(tmp_path):
    # The potential holds the five shared nodes, every other field the eight
    # rows of the regions: they read their own cells, all the same ones.
    per_region = dict(points=_PLANE[_ROWS] * 1e-4, elements=np.arange(8).reshape(2, 4))
    files = {}
    for name, data in {
        "Potential": dict(
            points=_PLANE * 1e-4,
            elements=np.array([[0, 1, 2, 3], [0, 1, 2, 4]]),
            values=_parabola(_PLANE),
        ),
        "NetDoping": dict(per_region, values=1e12 * (1 + _PLANE[_ROWS, 2])),
        "TrappingRate_p": dict(per_region, values=1e8 * (1 + _PLANE[_ROWS, 2])),
        "TrappingRate_n": dict(per_region, values=2e8 * (1 + _PLANE[_ROWS, 2])),
        "Conductive": dict(per_region, values=np.ones(8)),
    }.items():
        files[name] = tmp_path / f"{name}_57V.pkl"
        files[name].write_bytes(pickle.dumps(dict(data, metadata={"dimension": 3})))
    field = object.__new__(DevsimField)
    field.name, field.voltage, field.axes = "device", 57, ("x", "y", "z")
    field.set_potential(files["Potential"])
    field.set_doping(files["NetDoping"])
    field.set_trap_p(files["TrappingRate_p"])
    field.set_trap_n(files["TrappingRate_n"])
    field.set_conductive(files["Conductive"])
    weighting = tmp_path / "e" / "Potential_57V.pkl"
    weighting.parent.mkdir()
    weighting.write_bytes(
        pickle.dumps(
            dict(per_region, values=1 - _PLANE[_ROWS, 2] / 2, metadata={"dimension": 3})
        )
    )
    field.read_out_contact, field.pitch = [{"name": "e"}], {}
    field.set_w_p([str(weighting)])
    cells = field.Doping.locator
    assert cells is not field.Potential.locator
    assert len(cells.points) == 8 and len(field.Potential.locator.points) == 5
    assert field.TrappingRate_p.locator is cells
    assert field.TrappingRate_n.locator is cells
    assert field.conductive_cells is cells
    assert field.WeightingPotential[0].locator is cells
    assert field.WeightingPotential[0](*np.array([1, 1, 1.5]) * 1e-4) == pytest.approx(
        0.25
    )
    # each reads its own values, linear in z, on both sides of the plane
    for z in (0.5, 1.0, 1.5):
        assert field.get_doping(1, 1, z) == pytest.approx(1e12 * (1 + z))
        assert field.TrappingRate_p(*np.array([1, 1, z]) * 1e-4) == pytest.approx(
            1e8 * (1 + z)
        )
        assert field.TrappingRate_n(*np.array([1, 1, z]) * 1e-4) == pytest.approx(
            2e8 * (1 + z)
        )
    # reading a scalar never recovers its field
    assert "node_field" not in vars(field.Doping)
    assert field.get_e_field(1, 1, 1)[2] == pytest.approx(2.5e5, rel=1e-12)


def test_a_constant_field_on_a_piece_gives_one_object_for_both_ends():
    # One tetrahedron: the recovered field is its cell field, 100 kV/cm along z.
    potential = interpolate_3d(
        dict(
            points=np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1]], float) * 1e-4,
            values=[0.0, 0.0, 0.0, -10.0],
            elements=[[0, 1, 2, 3]],
        )
    )
    (_, _, left, right), = potential.segments(
        np.array([0.2, 0.2, 0.1]) * 1e-4, np.array([0.2, 0.2, 0.5]) * 1e-4
    )
    np.testing.assert_allclose(left, [0, 0, 1e5], rtol=1e-12, atol=1e-6)
    assert left is right


def test_an_end_on_an_interface_node_reads_the_copy_of_its_own_cell():
    # Two regions of two cells each meet on the plane z = 1 um, each with its
    # own copy of the plane nodes A, B and C. Below, the field averages 100
    # kV/cm, above 400 kV/cm; the y^2 term makes both regions non-constant.
    plane = [[0, 0, 1], [2, 0, 1], [1, 2, 1]]
    points = np.array(
        plane + [[1, 1, 0], [1, -1, 0]] + plane + [[1, 1, 2], [1, -1, 2]], float
    )
    cells = [[0, 1, 2, 3], [0, 1, 3, 4], [5, 6, 7, 8], [5, 6, 8, 9]]
    values = _parabola(points) + 5 * points[:, 1] ** 2
    potential = interpolate_3d(
        dict(points=points * 1e-4, values=values, elements=cells)
    )
    nodes = potential.node_field
    assert abs(nodes[0][2] - nodes[5][2]) > 1e5
    a, below, above = (np.array(p) * 1e-4 for p in ([0, 0, 1], [1, 1, 0], [1, 1, 2]))
    # each end on A reads the recovered field of the copy in its own cell
    for start, end, copy in ((below, a, 0), (a, above, 5)):
        pieces = list(potential.segments(start, end))
        assert pieces
        at_a = pieces[-1][3] if copy == 0 else pieces[0][2]
        np.testing.assert_array_equal(at_a, nodes[copy])
