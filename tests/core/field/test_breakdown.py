"""Breakdown integrals of fields of more dimensions: where they are taken,
what is cached, and how a column whose field changes sign is split."""

import itertools
import math
import pickle
from fractions import Fraction
from types import SimpleNamespace

import numpy as np
import pytest

from raser.core.current.cal_current import CalCurrent
from raser.core.current.cal_current import _ionization
from raser.core.field import devsim_field
from raser.core.field.devsim_field import DevsimField
from raser.core.field.devsim_field import _breakdown_along
from raser.core.field.interpolation import interpolate_2d
from raser.core.field.interpolation import interpolate_3d
from raser.core.model.material import Material

COEFFICIENT = Material("Si", avalanche_model="vanOverstraeten").cal_coefficient


def _device(**changes):
    device = dict(material="Si", avalanche_model="vanOverstraeten", temperature=300.0)
    device.update(changes)
    return SimpleNamespace(**device)


def _regular_field(fields_v_per_cm, depth_um=1.0):
    """A field of more dimensions stored on a regular mesh along x and z,
    with one field in each depth interval and no change along x."""
    depths = np.linspace(0.0, depth_um * 1e-4, len(fields_v_per_cm) + 1)
    potential = np.concatenate(
        [[0.0], -np.cumsum(np.asarray(fields_v_per_cm, dtype=float) * np.diff(depths))]
    )
    lateral = np.array([0.0, 50.0 * 1e-4])
    field = object.__new__(DevsimField)
    field.name, field.voltage, field.axes = "device", 100.0, ("x", "z")
    field.potential_points = np.array([[x, z] for x in lateral for z in depths])
    field.potential_values = np.tile(potential, len(lateral))
    field.Potential = lambda x, z: float(np.interp(z, depths, potential))
    return field


class _BrokenField:
    """A field of more dimensions that breaks down before any carrier drifts."""

    axes = ("x", "z")

    def __init__(self):
        self.checks = 0

    def check_breakdown(self, my_d):
        self.checks += 1
        raise ValueError("device breaks down at 100.0 V")


def test_breakdown_is_checked_before_any_carrier_drifts(monkeypatch):
    drifts = []

    def drift_all(self, *args, **kwargs):
        drifts.append(1)
        return None

    monkeypatch.setattr(CalCurrent, "drift_all", drift_all)
    field = _BrokenField()

    with pytest.raises(ValueError, match="breaks down"):
        CalCurrent(
            _device(has_avalanche=True), field, [1.0], [[50.0, 50.0, 25.0, 0.0]],
            diffusion=False,
        )

    assert field.checks == 1
    assert drifts == []


def _count_breakdown_along(monkeypatch):
    calls = []
    integrate = devsim_field._breakdown_along

    def counted(*args):
        calls.append(args)
        return integrate(*args)

    monkeypatch.setattr(devsim_field, "_breakdown_along", counted)
    return calls


def test_the_breakdown_integral_is_cached_for_the_same_device_model(monkeypatch):
    field = _regular_field([2.2e5])
    calls = _count_breakdown_along(monkeypatch)

    first = field.check_breakdown(_device())
    per_column = len(calls)
    assert first < 1
    assert per_column == 2  # one line per lateral coordinate of the mesh

    assert field.check_breakdown(_device()) == first
    assert len(calls) == per_column

    # a change of temperature is another key: the coefficients change, so
    # the integral is taken again rather than the cached one returned
    warmer = field.check_breakdown(_device(temperature=400.0))
    assert len(calls) > per_column
    assert warmer != first


def test_a_breakdown_failure_is_cached_for_the_same_device_model(monkeypatch):
    field = _regular_field([5.0e5], depth_um=3.0)
    calls = _count_breakdown_along(monkeypatch)

    with pytest.raises(ValueError, match="breaks down at 100.0 V"):
        field.check_breakdown(_device())
    failed = len(calls)
    assert failed == 2

    with pytest.raises(ValueError, match="breaks down at 100.0 V"):
        field.check_breakdown(_device())
    assert len(calls) == failed

    with pytest.raises(ValueError, match="breaks down at 100.0 V"):
        field.check_breakdown(_device(avalanche_model="Okuto"))
    assert len(calls) > failed


def test_a_column_whose_field_changes_sign_is_integrated_run_by_run():
    # 1.9 um at 3e5 V/cm forwards, then 1.9 um at 3e5 V/cm backwards: each
    # run alone is below breakdown, while chaining both through one
    # direction would multiply the second run's holes by the first's growth
    depths = np.array([0.0, 1.9, 3.8]) * 1e-4
    potential = np.array([0.0, -3.0e5 * 1.9e-4, 0.0])
    field, log_gain, det = _breakdown_along(depths, potential, COEFFICIENT, 300.0)

    forward = _breakdown_along(depths[:2], potential[:2], COEFFICIENT, 300.0)[2]
    backward = _breakdown_along(depths[1:], potential[1:], COEFFICIENT, 300.0)[2]

    assert field.tolist() == pytest.approx([3.0e5, -3.0e5])
    assert log_gain.shape == (len(depths) - 1, 2)
    assert 0.0 < forward < 1.0 and 0.0 < backward < 1.0
    assert det == pytest.approx(max(forward, backward), rel=1e-12)

    stored = _regular_field([3.0e5, -3.0e5], depth_um=3.8)
    assert stored.check_breakdown(_device()) == pytest.approx(det, rel=1e-12)


def test_a_zero_field_interval_separates_the_runs_it_lies_between():
    depths = np.array([0.0, 1.9, 3.8, 5.7]) * 1e-4
    potential = np.array([0.0, -3.0e5 * 1.9e-4, -3.0e5 * 1.9e-4, -6.0e5 * 1.9e-4])
    field, log_gain, det = _breakdown_along(depths, potential, COEFFICIENT, 300.0)

    first = _breakdown_along(depths[:2], potential[:2], COEFFICIENT, 300.0)[2]
    second = _breakdown_along(depths[2:], potential[2:], COEFFICIENT, 300.0)[2]

    assert field.tolist() == pytest.approx([3.0e5, 0.0, 3.0e5])
    # a pair made where the field is zero does not drift and has no gain
    assert log_gain[1].tolist() == [0.0, 0.0]
    assert det == pytest.approx(max(first, second), rel=1e-12)

    stored = _regular_field([3.0e5, 0.0, 3.0e5], depth_um=5.7)
    assert stored.check_breakdown(_device()) == pytest.approx(det, rel=1e-12)


def test_zero_hole_ionization_behind_a_large_growth_still_breaks_down():
    # 6e5 V/cm over 200 um, then 1e5 V/cm over 200 um, where the hole
    # ionization coefficient is zero: 0 * inf must not hide the breakdown
    depths = np.array([0.0, 200.0, 400.0]) * 1e-4
    potential = np.array(
        [0.0, -6.0e5 * 200.0e-4, -6.0e5 * 200.0e-4 - 1.0e5 * 200.0e-4]
    )
    _, _, det = _breakdown_along(depths, potential, COEFFICIENT, 300.0)

    assert det == math.inf
    stored = _regular_field([6.0e5, 1.0e5], depth_um=400.0)
    with pytest.raises(ValueError, match="breaks down at 100.0 V"):
        stored.check_breakdown(_device())


def _layered_cells(count, triangles, layers):
    """Tetrahedra that fill the prisms of a lateral triangulation of `count`
    nodes between consecutive node planes: every cell lies in one layer.
    Each prism is split by the order of its node numbers, so neighbours
    share the diagonals of their common faces."""
    cells = []
    for layer in range(layers - 1):
        low, high = layer * count, (layer + 1) * count
        for i, j, k in np.sort(triangles, axis=1):
            cells += [
                [low + i, low + j, low + k, high + i],
                [low + j, low + k, high + i, high + j],
                [low + k, high + i, high + j, high + k],
            ]
    return np.array(cells)


def _irregular_3d_field(thin_layer, *, span_um=300.0, count=4, shift_um=(0.1, 0.2)):
    """A potential on node planes whose lateral nodes are shifted from one
    plane to the next, so it is not a regular tensor grid, with layered
    tetrahedra between the planes; `thin_layer` adds a 100 V drop across
    the 0.5 um between 200 and 200.5 um: "two cells" puts a node plane at
    200.25 um inside it, "one cell" leaves it one cell thick."""
    depth_um = [0.0, 100.0, 200.0, 200.5, 250.0, 300.0]
    if thin_layer == "two cells":
        depth_um.insert(3, 200.25)
    lateral = np.linspace(0.0, span_um, count)
    grid = np.array([(x, y) for x in lateral for y in lateral])
    corners = [
        (count * i + j, count * (i + 1) + j, count * i + j + 1, count * (i + 1) + j + 1)
        for i in range(count - 1)
        for j in range(count - 1)
    ]
    triangles = [t for a, b, c, d in corners for t in ((a, b, d), (a, d, c))]
    points = (
        np.array(
            [
                [x + shift_um[0] * layer, y + shift_um[1] * layer, depth]
                for layer, depth in enumerate(depth_um)
                for x, y in grid
            ]
        )
        * 1e-4
    )
    values = -1.0e4 * points[:, 2]
    if thin_layer:
        values -= 100.0 * np.clip((points[:, 2] - 200.0e-4) / 0.5e-4, 0.0, 1.0)

    field = object.__new__(DevsimField)
    field.name, field.voltage, field.axes = "device", 100.0, ("x", "y", "z")
    field.potential_points = points
    field.potential_values = values
    field.Potential = interpolate_3d(
        {
            "points": points,
            "values": values,
            "elements": _layered_cells(len(grid), triangles, len(depth_um)),
        }
    )
    return field


def _column_inside_and_outside(field, low_um, high_um):
    """The breakdown integral, from its pieces inside the depths [low_um,
    high_um] alone and from those outside it alone, of every column that
    lies in the mesh from top to bottom: there the widths that check_breakdown
    integrates add up to the depth of each piece."""
    depths = np.unique(field.potential_points[:, 2])
    inside: list[float] = []
    outside: list[float] = []
    for _, fields, widths in field._tetrahedral_columns(2, [0, 1], depths):
        if not np.isclose(widths.sum(), depths[-1] - depths[0], rtol=1e-12, atol=0):
            continue
        tops = depths[0] + np.cumsum(widths)
        bottoms = tops - widths
        within = (bottoms >= low_um * 1e-4 - 1e-12) & (tops <= high_um * 1e-4 + 1e-12)
        # the pieces end on the faces of the layer and fill it
        assert np.all(
            within
            | (tops <= low_um * 1e-4 + 1e-12)
            | (bottoms >= high_um * 1e-4 - 1e-12)
        )
        assert widths[within].sum() == pytest.approx(
            (high_um - low_um) * 1e-4, rel=1e-9
        )
        for chosen, integrals in ((within, inside), (~within, outside)):
            integrals.append(
                devsim_field._breakdown_intervals(
                    fields[chosen], widths[chosen], COEFFICIENT, 300.0
                )[2]
            )
    return np.array(inside), np.array(outside)


@pytest.mark.parametrize(
    "span_um, count, shift_um", [(300.0, 4, (0.1, 0.2)), (2.0, 11, (0.02, 0.03))]
)
def test_a_thin_gain_layer_resolved_by_two_cells_breaks_down_inside_it(
    span_um, count, shift_um
):
    field = _irregular_3d_field(
        "two cells", span_um=span_um, count=count, shift_um=shift_um
    )
    potential = field.Potential
    points = field.potential_points
    middle = np.flatnonzero(points[:, 2] == 200.25 * 1e-4)
    assert len(middle) == count * count
    # every cell around a node of the middle plane lies inside the layer
    around = potential.locator.simplices[
        np.isin(potential.locator.simplices, middle).any(axis=1)
    ]
    assert np.all(
        (points[around, 2] >= 200.0 * 1e-4) & (points[around, 2] <= 200.5 * 1e-4)
    )
    # 100 V over 0.5 um on top of 1e4 V/cm: those nodes recover the layer's field
    np.testing.assert_allclose(
        potential.node_field[middle],
        [[0.0, 0.0, 2.01e6]] * len(middle),
        rtol=1e-9,
        atol=1e-3,
    )
    inside, outside = _column_inside_and_outside(field, 200.0, 200.5)
    # the layer alone breaks down in every column, the rest of it does not
    assert len(inside) >= (count - 2) ** 2
    assert np.all(inside >= 1)
    assert np.all(outside < 1e-6)
    with pytest.raises(ValueError, match="breaks down"):
        field.check_breakdown(_device())


def test_a_gain_layer_one_cell_thick_is_diluted_by_its_neighbours():
    # The known limit of the volume-weighted recovery: both faces of the
    # layer are nodes shared with cells 100 and 50 um thick, so the field
    # recovered there is close to theirs, and the layer does not break down.
    field = _irregular_3d_field("one cell")
    potential = field.Potential
    assert np.max(potential.field[:, 2]) == pytest.approx(2.01e6, rel=1e-9)
    faces = np.isin(field.potential_points[:, 2], [200.0 * 1e-4, 200.5 * 1e-4])
    peak = np.max(potential.node_field[faces, 2])
    assert 1.0e4 < peak < 0.05 * 2.01e6
    assert field.check_breakdown(_device()) < 1e-6


@pytest.mark.parametrize("tilt", [0.0, 1.0])
def test_a_uniform_axial_field_on_an_irregular_mesh(tilt):
    field = _irregular_3d_field(thin_layer=False)
    points = field.potential_points
    values = -1.0e4 * (points[:, 2] + tilt * points[:, :2].sum(axis=1))
    field.potential_values = values
    field.Potential = interpolate_3d({"points": points, "values": values})
    assert field.Potential.cell_gradient(0.01, 0.01, 0.01) == pytest.approx(
        (-tilt * 1e4, -tilt * 1e4, -1e4)
    )
    assert field.check_breakdown(_device()) < 1.0e-40


def test_a_thin_gain_layer_with_over_256_layers_breaks_down():
    # 270 z-layers x 20 points/layer = 5400 points, exceeding 256 unique z
    # values, with 0.05 um lateral spacing (< 0.5 um minimum z step) so all
    # 16 nearest Euclidean neighbours of every node lie in the same z plane.
    depth_um = np.concatenate(
        [np.linspace(0.0, 200.0, 201), [200.5], np.linspace(201.5, 268.5, 68)]
    )
    xs = np.linspace(0.0, 0.15, 4)
    ys = np.linspace(0.0, 0.20, 5)
    gx, gy = np.meshgrid(xs, ys, indexing="ij")
    base_x = gx.ravel()
    base_y = gy.ravel()
    parity = (np.arange(len(depth_um)) % 2)[:, None]
    px = (base_x[None, :] + 0.002 * parity).ravel()
    py = (base_y[None, :] + 0.003 * parity).ravel()
    pz = np.repeat(depth_um, len(base_x))
    points = np.column_stack([px, py, pz]) * 1e-4
    values = -1.0e4 * points[:, 2]
    values[points[:, 2] >= 200.5e-4] -= 100.0

    field = object.__new__(DevsimField)
    field.name, field.voltage, field.axes = "device", 100.0, ("x", "y", "z")
    field.potential_points = points
    field.potential_values = values
    field.Potential = interpolate_3d({"points": points, "values": values})

    # The 100 V step is concentrated in the 0.5 um cells.
    assert np.max(np.abs(field.Potential.field[:, 2])) > 1.5e6
    with pytest.raises(ValueError, match="breaks down"):
        field.check_breakdown(_device())


def test_breakdown_cache_is_isolated_between_field_instances(monkeypatch):
    first = _regular_field([2.2e5])
    second = _regular_field([2.2e5])
    calls = _count_breakdown_along(monkeypatch)

    value_first = first.check_breakdown(_device())
    assert len(calls) == 2

    value_second = second.check_breakdown(_device())
    assert value_second == value_first
    assert len(calls) == 4


def test_a_non_finite_column_potential_failure_is_cached(monkeypatch):
    depths = np.array([0.0, 0.5, 1.0]) * 1e-4
    lateral = np.array([0.0, 50.0 * 1e-4])
    # Irregular 2D cloud (missing one node so columns look up via Potential)
    points = np.array([[x, z] for x in lateral for z in depths][:-1])
    values = -1.0e4 * points[:, 1]
    lookups = []

    def bad_potential(x, z):
        lookups.append((x, z))
        if x > 0.0 and z > 0.6e-4:
            return math.nan
        return -1.0e4 * z

    field = object.__new__(DevsimField)
    field.name, field.voltage, field.axes = "device", 100.0, ("x", "z")
    field.potential_points = points
    field.potential_values = values
    field.Potential = bad_potential

    with pytest.raises(ValueError, match="not defined along the column"):
        field.check_breakdown(_device())
    first_lookups = len(lookups)
    assert first_lookups > 0

    with pytest.raises(ValueError, match="not defined along the column"):
        field.check_breakdown(_device())
    assert len(lookups) == first_lookups

    with pytest.raises(ValueError, match="not defined along the column"):
        field.check_breakdown(_device(temperature=400.0))
    assert len(lookups) > first_lookups


def _planar(nodes_um, fields_v_per_cm):
    """A one-dimensional field with one field in each interval between the nodes."""
    nodes = np.array(nodes_um) * 1e-4
    potential = np.concatenate([[0.0], -np.cumsum(np.array(fields_v_per_cm) * np.diff(nodes))])
    field = object.__new__(DevsimField)
    field.name, field.voltage, field.axes = "device", 100.0, ("z",)
    field.potential_points = nodes.reshape(-1, 1)
    field.get_potential = lambda x, y, z: float(np.interp(z * 1e-4, nodes, potential))
    return field


def test_both_faces_of_a_mirrored_column_have_the_gain_of_one_run():
    # 1.9 um at 3e5 V/cm, then its mirror: the electrons of each run leave by
    # the outer face, so a hole made at either outer face crosses one run only
    field = _planar([0.0, 1.9, 3.8], [3.0e5, -3.0e5])
    device = SimpleNamespace(**vars(_device()), l_x=100.0, l_y=100.0)
    electrons, holes = COEFFICIENT(3.0e5, -1, 300.0), COEFFICIENT(3.0e5, +1, 300.0)
    run = holes * math.expm1((electrons - holes) * 1.9e-4) / (electrons - holes)
    one_run = run / (1 - run)

    # a pair made at the middle sends its electron across a whole run
    middle = math.exp((electrons - holes) * 1.9e-4) / (1 - run) - 1
    assert one_run == pytest.approx(9.978, rel=1e-3)
    assert field.planar_gain_at(device, 0.0) == pytest.approx(one_run, rel=1e-9)
    assert field.planar_gain_at(device, 3.8) == pytest.approx(one_run, rel=1e-9)
    # the bulk of the run that holds the peak field ends at the sign change,
    # where a pair sends its electron across the whole run
    assert field.planar_gain(device) == pytest.approx(middle, rel=1e-9)
    assert field.planar_gain_at(device, 1.9) == pytest.approx(middle, rel=1e-9)


def test_a_missing_corner_does_not_create_false_breakdown():
    # At 1e5 V/cm over 10 um the longest columns stay below breakdown.
    lateral, depth = np.arange(4) * 5.0e-6, 1.0e-3
    points = np.array(list(itertools.product(lateral, lateral, [0.0, depth])))[:-1]
    values = -1.0e5 * points[:, 2]
    field = object.__new__(DevsimField)
    field.name, field.voltage, field.axes = "device", 100.0, ("x", "y", "z")
    field.potential_points, field.potential_values = points, values
    field.Potential = interpolate_3d({"points": points, "values": values})
    grid = np.linspace(0.0, depth, 30)
    column = [field.Potential(lateral[1], lateral[1], z) for z in grid]

    # Smooth van Overstraeten below 1.75e5 V/cm gives a tiny non-zero integral
    # (~1.9e-6 << 1) at 1e5 V/cm over 10 um (was exact 0.0 with the 1.75e5 cut).
    raw_integral = _breakdown_along(points[:2, 2], values[:2], COEFFICIENT, 300.0)[2]
    assert 0.0 < raw_integral < 1e-5
    assert _breakdown_along(grid, np.array(column), COEFFICIENT, 300.0)[
        2
    ] == pytest.approx(raw_integral)
    assert field.check_breakdown(_device()) == pytest.approx(
        raw_integral, rel=1e-9, abs=0
    )


def _stored_column_between_grid_columns():
    # 2 x 2 grid columns at x = 0, 100 um and a stored column at x = 10 um,
    # y = 0, with +3e5, -1e4, +3e5 V/cm at x = 0 and 1e5 V/cm at x = 100 um.
    # The depths are shifted by up to 7.5 nm so that no five nodes share a
    # sphere: the Delaunay cells, and the volumes that weigh the recovered
    # field, are then the same in any axis order.
    depths, xs, ys = (
        np.linspace(0.0, 5.7e-4, 4),
        np.array([0.0, 1.0e-3, 1.0e-2]),
        [0.0, 2.0e-3],
    )
    left = -np.concatenate([[0.0], np.cumsum(np.diff(depths) * [3.0e5, -1.0e4, 3.0e5])])
    rows = []
    for i, x in enumerate(xs):
        for j, y in enumerate(ys):
            if (x, y) == (xs[1], ys[1]):
                continue
            for k, depth in enumerate(depths):
                z = depth + 1.0e-6 * ((7 * i + 3 * j + 5 * k) % 4) / 4
                potential = (1 - x / xs[-1]) * np.interp(z, depths, left)
                rows.append((x, y, z, potential - x / xs[-1] * 1.0e5 * z))
    nodes = np.array(rows)
    return nodes[:, :3], nodes[:, 3]


def test_the_intermediate_column_gives_one_integral_in_either_axis_order():
    points, values = _stored_column_between_grid_columns()
    field = object.__new__(DevsimField)
    field.name, field.voltage, field.axes = "device", 100.0, ("x", "y", "z")
    field.potential_points, field.potential_values = points, values
    field.Potential = interpolate_3d({"points": points, "values": values})
    integral = field.check_breakdown(_device())

    field.axes = ("z", "x", "y")
    field.potential_points = points[:, [2, 0, 1]]
    field.Potential = interpolate_3d(
        {"points": field.potential_points, "values": values}, axes=field.axes
    )
    field._breakdown_cache.clear()
    assert 0 < integral < 1
    assert field.check_breakdown(_device()) == pytest.approx(integral, rel=1e-12)


def _recovered_node_fields(points, cells, values):
    """The volume-weighted mean of the cell fields at every node, one cell
    at a time, apart from the vectorised recovery of the interpolator."""
    total, weight = np.zeros_like(points), np.zeros(len(points))
    for cell in cells:
        edges = points[cell[1:]] - points[cell[0]]
        gradient = np.linalg.solve(edges, values[cell[1:]] - values[cell[0]])
        volume = abs(np.linalg.det(edges)) / 6
        total[cell] -= volume * gradient
        weight[cell] += volume
    return total / weight[:, None]


@pytest.mark.parametrize("axes", [("x", "y", "z"), ("z", "x", "y")])
def test_the_intermediate_column_is_the_largest_and_is_integrated(axes, caplog):
    # Four corner columns 100 um apart and one at (37, 41) um, off their
    # grid, joined by layered tetrahedra. 1e5 V/cm everywhere, and 40 V more
    # across 2 to 3 um at the intermediate column alone: its integral is the
    # largest, 16 times that of any corner column.
    lateral = np.array([[0, 0], [100, 0], [0, 100], [100, 100], [37, 41]], dtype=float)
    depths = np.array([0, 1, 2, 2.5, 3, 4, 10.0])
    points = np.array([[x, y, z] for z in depths for x, y in lateral]) * 1e-4
    cells = _layered_cells(5, [(4, 0, 1), (4, 1, 3), (4, 3, 2), (4, 2, 0)], len(depths))
    values = -1.0e5 * points[:, 2]
    intermediate = np.arange(len(points)) % 5 == 4
    values[intermediate] -= 40.0 * np.clip(
        (points[intermediate, 2] - 2e-4) / 1e-4, 0, 1
    )

    # Every column runs along vertical edges, where the recovered field is
    # linear between the two nodes; it keeps its sign along each column.
    nodes = _recovered_node_fields(points, cells, values)[:, 2].reshape(len(depths), 5)
    assert np.all(nodes > 0)
    expected = [
        devsim_field._breakdown_intervals(
            (column[1:] + column[:-1]) / 2, np.diff(depths) * 1e-4, COEFFICIENT, 300.0
        )[2]
        for column in nodes.T
    ]
    assert expected[4] > 16 * max(expected[:4])

    order = [("x", "y", "z").index(axis) for axis in axes]
    field = object.__new__(DevsimField)
    field.name, field.voltage, field.axes = "device", 100.0, axes
    field.potential_points, field.potential_values = points[:, order], values
    field.Potential = interpolate_3d(
        {"points": points[:, order], "values": values, "elements": cells}, axes=axes
    )
    caplog.set_level("INFO", logger=devsim_field.__name__)
    assert field.check_breakdown(_device()) == pytest.approx(expected[4], rel=1e-9)
    assert caplog.messages[-1].endswith("at x = 37 um, y = 41 um")


def test_every_column_of_an_irregular_2d_field_is_integrated():
    # 201 columns at 1e5 V/cm over 10 um, one node missing from column 10;
    # only column 100 has a 150 V drop across its first 3 um
    lateral, depths = np.arange(201) * 1.0e-4, np.array([0.0, 3.0, 10.0]) * 1.0e-4
    points = np.array([
        (x, z) for i, x in enumerate(lateral) for k, z in enumerate(depths) if (i, k) != (10, 1)
    ])
    values = -1.0e5 * points[:, 1]
    values[(points[:, 0] == lateral[100]) & (points[:, 1] == depths[1])] = -150.0
    field = object.__new__(DevsimField)
    field.name, field.voltage, field.axes = "device", 100.0, ("x", "z")
    field.potential_points, field.potential_values = points, values
    field.Potential = interpolate_2d({"points": points, "values": values})

    with pytest.raises(ValueError, match="breaks down at 100.0 V.* at x = 100 um"):
        field.check_breakdown(_device())


@pytest.mark.parametrize("first, second", [(1.0e5, 5.0e5), (5.0e5, 1.0e5)])
def test_a_reloaded_potential_is_checked_again(tmp_path, first, second):
    # 3 um at a field below breakdown and at one beyond it
    points = np.array(list(itertools.product([0.0, 1.0e-3], [0.0, 3.0e-4])))
    files = {}
    for strength in (first, second):
        files[strength] = tmp_path / "{:g}.pkl".format(strength)
        files[strength].write_bytes(pickle.dumps(
            {"points": points, "values": -strength * points[:, 1], "metadata": {"dimension": 2}}
        ))
    field = _regular_field([0.0])

    for strength in (first, second):
        field.set_potential(files[strength])
        if strength > 2.0e5:
            with pytest.raises(ValueError, match="breaks down at 100.0 V"):
                field.check_breakdown(_device())
        else:
            # Smooth van Overstraeten at 1e5 V/cm over 3 um gives ~5.6e-7 << 1
            # (was exact 0.0 before removing the 1.75e5 V/cm cut).
            expected_low = _breakdown_along(
                np.array([0.0, 3.0e-4]), np.array([0.0, -strength * 3.0e-4]), COEFFICIENT, 300.0
            )[2]
            assert field.check_breakdown(_device()) == pytest.approx(expected_low, rel=1e-9, abs=0.0)
            assert expected_low < 1e-5


def test_a_breakdown_integral_that_is_not_a_number_is_a_failure():
    field = _regular_field([3.0e5], depth_um=3.0)
    device = _device(temperature=math.nan)

    _, _, det = _breakdown_along(np.array([0.0, 3.0e-4]), np.array([0.0, -90.0]), COEFFICIENT, math.nan)
    assert math.isnan(det)
    with pytest.raises(ValueError, match="not a number at x = 0 um"):
        field.check_breakdown(device)
    assert list(field._breakdown_cache.values())[0][1] is None


@pytest.mark.parametrize("axes", [("x", "y", "z"), ("z", "x", "y")])
def test_a_column_is_split_where_its_field_changes_sign_inside_a_cell(tmp_path, axes):
    # The column at x = y = 1 um runs from the node (1, 1, 0) up through one
    # tetrahedron, whose recovered E_z rises from -600 to 600 kV/cm and is
    # zero at z = 5 um, and leaves the tetrahedron above it at z = 10 + 10/101
    # um. Averaged over the first cell the field would be zero; split at 5 um
    # it is -300 and 300 kV/cm, and the upper half runs on into the cell above.
    points = (
        np.array([[0, 0, 10], [2, 0, 10], [1, 2, 10], [1, 1, 0], [51, 1, 20]]) * 1e-4
    )
    cells = np.array([[0, 1, 2, 3], [0, 1, 2, 4]])
    values = np.array([0.0, 0.0, 0.0, -600.0, -1800.0])
    order = [("x", "y", "z").index(axis) for axis in axes]
    field = object.__new__(DevsimField)
    field.name, field.voltage, field.axes = "device", 100.0, axes
    stored = {"points": points[:, order], "values": values, "elements": cells}
    path = tmp_path / "Potential_100V.pkl"
    path.write_bytes(pickle.dumps({**stored, "metadata": {"dimension": 3}}))
    field.set_potential(path)

    def e_z(z_um):
        return field.get_e_field(1.0, 1.0, z_um)[2]

    top = 10 + 10 / 101
    assert [e_z(0), e_z(5), e_z(10)] == pytest.approx([-6e5, 0, 6e5], abs=1e-6)
    expected = devsim_field._breakdown_intervals(
        np.array([-3e5, 3e5, (e_z(10) + e_z(top)) / 2]),
        np.array([5, 5, top - 10]) * 1e-4,
        COEFFICIENT,
        300.0,
    )[2]
    assert expected > 1
    with pytest.raises(ValueError, match=f"is {expected:.4g} at x = 1 um, y = 1 um,"):
        field.check_breakdown(_device())


@pytest.mark.parametrize("axes", list(itertools.permutations(("x", "y", "z"))))
def test_a_column_is_split_where_its_field_touches_zero_at_a_node(tmp_path, axes):
    # The column at x = y = 0 runs from (0, 0, 0) to (0, 0, 2h) through two
    # tetrahedra that meet at the node (0, 0, h). Every component of the
    # recovered field is zero at that node, and E_z falls from 600 kV/cm to 0
    # in the lower cell and rises back to 600 kV/cm in the upper one: both
    # means are 300 kV/cm, of one sign. The zero at the node separates the two
    # runs; integrated on as one run the column would break down.
    h = 2.0**-13  # cm
    points = h * np.array(
        [[0, 0, 1], [1, 0, 1], [0, 1, 1], [0, 0, 0], [0, 0, 2], [0, -1, 1], [0, -16, 2]], float
    )
    cells = np.array([[0, 1, 2, 3], [0, 1, 2, 4], [0, 1, 3, 5], [0, 1, 5, 6]])
    values = 6e5 * h * np.array([0, 0, 0, 1, -1, 0, 3], float)
    order = [("x", "y", "z").index(axis) for axis in axes]
    field = object.__new__(DevsimField)
    field.name, field.voltage, field.axes = "device", 57.0, axes
    stored = {"points": points[:, order], "values": values, "elements": cells}
    path = tmp_path / "Potential_57V.pkl"
    path.write_bytes(pickle.dumps({**stored, "metadata": {"dimension": 3}}))
    field.set_potential(path)

    np.testing.assert_array_equal(field.get_e_field(0.0, 0.0, h * 1e4), [0, 0, 0])
    joined = devsim_field._breakdown_intervals(
        np.array([3e5, 3e5]), np.array([h, h]), COEFFICIENT, 300.0
    )[2]
    apart = devsim_field._breakdown_intervals(
        np.array([3e5, 0.0, 3e5]), np.array([h, 0.0, h]), COEFFICIENT, 300.0
    )[2]
    assert joined == pytest.approx(1.6455673722802293, rel=1e-12)
    assert apart == pytest.approx(0.3902564116053301, rel=1e-12)
    assert field.check_breakdown(_device()) == pytest.approx(apart, rel=1e-12)


@pytest.mark.parametrize("first", [[1, 0, 3, 2], [1, 3, 2, 0]])
@pytest.mark.parametrize("axes", list(itertools.permutations(("x", "y", "z"))))
def test_an_even_reordering_of_a_cell_keeps_the_zero_at_its_node(tmp_path, axes, first):
    # The column of the test above, sheared sideways so that the lower cell
    # meets the node (0, 0, h) at a general angle. Both orders of the first
    # cell recover the same field, exactly zero at that node; an end of a piece
    # on it reads the node, as a point query does, so the column still splits
    # there. A roundoff weight on a far node of 600 kV/cm would leave
    # 1.3e-10 V/cm and join the two runs into a breakdown.
    h = 2.0**-13  # cm
    points = h * np.array(
        [
            [0, 0, 1],
            [1, 2, 1],
            [3, 1, 1],
            [0, 0, 0],
            [0, 0, 2],
            [-3, -1, 1],
            [-48, -16, 2],
        ],
        float,
    )
    cells = np.array([first, [1, 4, 0, 2], [0, 1, 3, 5], [0, 5, 6, 1]])
    assert np.all(np.linalg.det(points[cells[:, 1:]] - points[cells[:, :1]]) > 0)
    values = 6e5 * h * np.array([0, 0, 0, 1, -1, 0, 3], float)
    order = [("x", "y", "z").index(axis) for axis in axes]
    field = object.__new__(DevsimField)
    field.name, field.voltage, field.axes = "device", 57.0, axes
    stored = {"points": points[:, order], "values": values, "elements": cells}
    path = tmp_path / "Potential_57V.pkl"
    path.write_bytes(pickle.dumps({**stored, "metadata": {"dimension": 3}}))
    field.set_potential(path)

    assert field.get_e_field(0.0, 0.0, h * 1e4) == (0.0, 0.0, 0.0)
    lower, upper = field.field_segments(points[3] * 1e4, points[4] * 1e4)
    assert lower[1] == upper[0] == 0.5
    assert tuple(lower[3]) == tuple(upper[2]) == (0.0, 0.0, 0.0)
    depth = axes.index("z")
    lateral = [i for i in range(3) if i != depth]
    (widths,) = [
        w
        for column, _, w in field._tetrahedral_columns(
            depth, lateral, np.unique(points[:, 2])
        )
        if not column.any()
    ]
    assert widths.sum() == 2 * h
    assert field.check_breakdown(_device()) == pytest.approx(
        0.39025641160533014, rel=1e-12
    )


def _at(pieces, fraction):
    """The fields at `fraction` of every piece that ends there."""
    return {
        tuple(at_low if low == fraction else at_high)
        for low, high, at_low, at_high in pieces
        if fraction in (low, high)
    }


def _tetrahedral_field(tmp_path, points, values, cells, axes):
    """A field on stored tetrahedra, with points given in x, y, z order."""
    order = [("x", "y", "z").index(axis) for axis in axes]
    field = object.__new__(DevsimField)
    field.name, field.voltage, field.axes = "device", 57.0, axes
    stored = {"points": points[:, order], "values": values, "elements": cells}
    path = tmp_path / "Potential_57V.pkl"
    path.write_bytes(pickle.dumps({**stored, "metadata": {"dimension": 3}}))
    field.set_potential(path)
    return field


def _long_column(tmp_path, axes, second):
    """The column at x = y = 0 crosses the node (0, 0, h) between two cells
    of 600 kV/cm at their far ends. A node at the depth m h = 725/256 h
    stretches every column to that depth: rebuilt from the fraction 256/725
    of the column, the node lies one ulp below h."""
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
        ]
    )
    cells = np.array([[1, 0, 3, 2], second, [0, 1, 3, 5], [0, 5, 6, 1]])
    assert np.all(np.linalg.det(points[cells[:, 1:]] - points[cells[:, :1]]) > 0)
    values = 6e5 * h * np.array([0, 0, 0, 1, -1, 0, 3], float)
    field = _tetrahedral_field(tmp_path, points, values, cells, axes)
    return field, points, h, m


@pytest.mark.parametrize("second", [[1, 4, 0, 2], [1, 0, 2, 4]])
@pytest.mark.parametrize("axes", list(itertools.permutations(("x", "y", "z"))))
def test_a_long_column_reads_the_node_it_crosses(tmp_path, axes, second):
    # Matched by its fraction along the column, an end on the node reads the
    # node, as a point query does, on the short and on the long column; read
    # at the place rebuilt from the fraction, the long column missed it.
    field, points, h, m = _long_column(tmp_path, axes, second)
    node = field.get_e_field(0.0, 0.0, h * 1e4)
    for top in (points[4], np.array([0.0, 0.0, m * h])):
        lower, upper = field.field_segments(points[3] * 1e4, top * 1e4)
        assert lower[1] == upper[0]
        assert tuple(lower[3]) == tuple(upper[2]) == node


@pytest.mark.parametrize("second", [[1, 4, 0, 2], [1, 0, 2, 4]])
@pytest.mark.parametrize("axes", [("x", "y", "z"), ("z", "x", "y")])
def test_a_long_column_splits_at_the_zero_of_its_node(tmp_path, axes, second):
    # In these axis orders the recovered field at the node is exactly zero
    # on macOS and on Linux (in some other orders it keeps a roundoff of
    # 1e-9 V/cm, there or elsewhere). Read at the rebuilt place, one order of
    # the upper cell left 2.7e-10 and 6.66e-11 V/cm on the two sides of the
    # node and joined
    # the two runs into a breakdown integral of 1.646.
    field, points, h, m = _long_column(tmp_path, axes, second)
    assert np.all(field.Potential.node_field[0] == 0)
    assert field.get_e_field(0.0, 0.0, h * 1e4) == (0.0, 0.0, 0.0)
    depth = axes.index("z")
    lateral = [i for i in range(3) if i != depth]
    ((fields, widths),) = [
        (e, w)
        for column, e, w in field._tetrahedral_columns(
            depth, lateral, np.unique(points[:, 2])
        )
        if not column.any()
    ]
    assert np.count_nonzero(fields == 0) == 1
    assert np.all(fields[fields != 0] > 0)
    assert widths.sum() == pytest.approx(2 * h, rel=4 * np.finfo(float).eps, abs=0.0)
    assert field.check_breakdown(_device()) == pytest.approx(
        0.39025641160533014, rel=1e-12
    )


def _mirrored_cells(tmp_path, axes, order):
    """Two tetrahedra that meet only at the node v = (3, 5, 7) h and mirror
    each other through it. The potential is even about v, so the field is
    (200, -100, 300) kV/cm in one cell and its negative in the other, and the
    recovered field at v is exactly zero."""
    h = 2.0**-13  # cm
    v = h * np.array([3.0, 5.0, 7.0])
    sides = h * np.array([[4, 0, 1], [0, 4, 1], [1, 1, 4]], float)
    points = np.vstack([v, v + sides, v - sides])
    values = np.concatenate(
        [[0.0], -sides @ [2e5, -1e5, 3e5], -sides @ [2e5, -1e5, 3e5]]
    )
    cells = np.array([[0, 1, 2, 3], [0, 4, 5, 6]])[:, order]
    field = _tetrahedral_field(tmp_path, points, values, cells, axes)
    assert np.all(field.Potential.node_field[0] == 0)
    return field, v, sides.sum(axis=0)


@pytest.mark.parametrize("order", [[0, 1, 2, 3], [0, 2, 1, 3]])
@pytest.mark.parametrize("axes", [("x", "y", "z"), ("z", "x", "y")])
def test_an_oblique_segment_reads_the_zero_at_a_node_it_crosses(tmp_path, axes, order):
    # The segment runs exactly through v along a direction that changes all
    # three coordinates. Rebuilt from its fraction 37/58, the crossing lies
    # 5.4e-20 cm off v; read there, both ends on v kept 1e-11 V/cm.
    field, v, direction = _mirrored_cells(tmp_path, axes, order)
    start, end = v - 37 / 64 * direction, v + 21 / 64 * direction
    assert np.any(start + 37 / 58 * (end - start) != v)
    lower, upper = field.field_segments(start * 1e4, end * 1e4)
    assert lower[1] == upper[0]
    assert lower[1] == pytest.approx(37 / 58, rel=4 * np.finfo(float).eps, abs=0.0)
    assert tuple(lower[3]) == tuple(upper[2]) == (0.0, 0.0, 0.0)


@pytest.mark.parametrize("order", [[0, 1, 2, 3], [0, 2, 1, 3]])
@pytest.mark.parametrize("axes", [("x", "y", "z"), ("z", "x", "y")])
def test_a_segment_that_passes_beside_a_node_reads_its_own_field(tmp_path, axes, order):
    # The same segment moved 1e-9 h sideways misses v: its two pieces end
    # beside v, where the field is that of the place, not the zero at v.
    field, v, direction = _mirrored_cells(tmp_path, axes, order)
    side = 1e-9 * 2.0**-13 * np.array([1.0, -1.0, 0.0])
    start, end = v - 37 / 64 * direction + side, v + 21 / 64 * direction + side
    lower, upper = field.field_segments(start * 1e4, end * 1e4)
    for fraction, vector in ((lower[1], lower[3]), (upper[0], upper[2])):
        place = (start + fraction * (end - start)) * 1e4
        assert np.linalg.norm(vector) > 1e-5
        assert vector == pytest.approx(field.get_e_field(*place), rel=1e-6)


def _beside_cells(tmp_path, shift):
    """Two tetrahedra meeting on the face of nodes 0, 2 and 3, moved by
    (shift, shift, 0) cm. The recovered field is zero on that face,
    (600, -600, 0) kV/cm at node 1 and (-600, 600, 0) kV/cm at node 4; the
    segment from s to t crosses
    the edge from node 0 to node 1 at p, at the weight 1e-9 of node 1."""
    b, c = np.array([1.0, -1.0, 0.0]), np.array([1.0, 1.0, 0.0])
    h = 1e9 * 2.0**-50  # cm
    v = np.array([shift, shift, 0.0])
    points = v + h * np.array([[0, 0, 0], b, c, [0, 0, 1], -b])
    values = -1.2e6 * h * np.array([0.0, 1, 0, 0, 1])
    cells = np.array([[0, 1, 2, 3], [0, 4, 3, 2]])
    field = _tetrahedral_field(tmp_path, points, values, cells, ("x", "y", "z"))
    assert np.array_equal(field.potential_points, points)
    p = v + 1e-9 * h * b
    return field, v, p, h * c / 4


@pytest.mark.parametrize("shift", [0.0, 0.75, -0.75])
def test_a_segment_beside_a_node_reads_its_field_wherever_the_mesh_lies(
    tmp_path, shift
):
    # The crossing p lies 2**-50 cm beside node 0 on each moving axis. Moved
    # 0.75 cm, a tolerance scaled by the coordinates took node 0 for p and
    # read its zero instead of the 6e-4 V/cm that a point query reads at p.
    field, v, p, half = _beside_cells(tmp_path, shift)
    point = field.get_e_field(*(p * 1e4))
    assert point[0] == pytest.approx(6e-4, rel=1e-12)
    s, t = p - half, p + half
    assert np.array_equal((s + t) / 2, p)
    for start, end, at in ((s, t, 0.5), (t, s, 0.5), (p, t, 0.0), (t, p, 1.0)):
        ((low, high, first, last),) = field.field_segments(start * 1e4, end * 1e4)
        assert at in (low, high)
        assert tuple(first if low == at else last) == point
    # through node 0 itself the same segment reads its zero
    assert field.get_e_field(*(v * 1e4)) == (0.0, 0.0, 0.0)
    for start, end in ((v - half, v + half), (v + half, v - half)):
        ((low, high, first, last),) = field.field_segments(start * 1e4, end * 1e4)
        assert 0.5 in (low, high)
        assert tuple(first if low == 0.5 else last) == (0.0, 0.0, 0.0)


@pytest.mark.parametrize("first", [[0, 1, 2, 3], [1, 3, 2, 0]])
def test_an_end_on_a_node_reads_it_before_a_node_at_the_same_fraction(tmp_path, first):
    # From node 1 to node 2, node 0 lies at the same fraction 0 as node 1
    # within roundoff. The end on node 1 equals it exactly and reads it,
    # whatever place node 1 has among the vertices of its cell.
    h, u = 2.0**-13, 2.0**-49  # cm
    points = h * np.array(
        [
            [1.0, 1, 0],
            [1 + u, 1 - u, 0],
            [1 + 2 * u, 1, 0],
            [1, 1, u],
            [1 - u, 1 + u, 0],
        ]
    )
    values = 6e5 * h * np.array([0, u, 0, 0, u])
    cells = np.array([first, [0, 4, 3, 2]])
    field = _tetrahedral_field(tmp_path, points, values, cells, ("x", "y", "z"))
    assert np.array_equal(field.potential_points, points)
    node = field.get_e_field(*(points[1] * 1e4))
    assert node == (0.0, 6e5, 0.0)
    ((low, _, start, _),) = field.field_segments(points[1] * 1e4, points[2] * 1e4)
    ((_, high, _, end),) = field.field_segments(points[2] * 1e4, points[1] * 1e4)
    assert (low, high) == (0.0, 1.0)
    assert tuple(start) == tuple(end) == node


@pytest.mark.parametrize(
    "place, inside", [((0.25, 0.25, 0.25), True), ((0, 0, 0), True), ((2, 2, 2), False)]
)
def test_a_still_segment_reads_its_place_without_a_division(tmp_path, place, inside):
    # A segment that starts and ends at one place has no length to divide
    # by: under strict floating point it reads the field of its cell there.
    points = 1e-4 * np.eye(4, 3)  # cm
    cells = np.array([[3, 0, 1, 2]])
    values = np.array([0.0, 0, -10, 0])
    field = _tetrahedral_field(tmp_path, points, values, cells, ("x", "y", "z"))
    at = np.array(place, float) * 1e-4  # cm
    with np.errstate(divide="raise", invalid="raise"):
        pieces = list(field.Potential.segments(at, at))
        segments = list(field.field_segments(place, place))
    if not inside:
        assert pieces == [] and segments == []
        return
    ((low, high, first, last),) = pieces
    assert (low, high) == (0.0, 1.0)
    assert first is last
    assert tuple(first) == (0.0, 0.0, 1e5)
    ((low, high, first, last),) = segments
    assert (low, high) == (0.0, 1.0)
    assert tuple(first) == tuple(last) == (0.0, 0.0, 1e5)


def _edge_cells(tmp_path, h, w, first):
    """Two tetrahedra meeting on the face of nodes 0, 1 and 3, with the edge
    from node 0 at the origin to node 2 at (0, w, 0) cm. The recovered field
    is zero at nodes 0, 1 and 3 and (0, 600, 0) kV/cm at node 2."""
    points = np.array([[0, 0, 0], [h, 0, 0], [0, w, 0], [0, 0, h], [0, -w, 0]])
    values = -6e5 * w * np.array([0.0, 0, 1, 0, 1])
    cells = np.array([first, [1, 4, 3, 0]])
    assert np.all(np.linalg.det(points[cells[:, 1:]] - points[cells[:, :1]]) > 0)
    field = _tetrahedral_field(tmp_path, points, values, cells, ("x", "y", "z"))
    assert np.array_equal(field.potential_points, points)
    return field


@pytest.mark.parametrize("first", [[0, 1, 2, 3], [1, 3, 2, 0]])
@pytest.mark.parametrize(
    "h, w, y, expected",
    [
        # p lies d beside node 0 on its edge to node 2, at the weight 1e-9 of
        # node 2; a tolerance on the cross product took node 0 for p
        (1e9 * 2.0**-53, 1e9 * 2.0**-53, 2.0**-53, 6e-4),
        # p is the middle of the edge, nodes 0 and 2 match it equally well
        # and either was read by the order of the vertices of the cell
        (2.0**-44, 2.0**-52, 2.0**-53, 3e5),
        # p is a quarter of the way along the edge, read as node 0
        (2.0**-44, 2.0**-52, 2.0**-54, 1.5e5),
    ],
)
def test_a_segment_through_an_edge_reads_the_place_and_no_vertex_beside_it(
    tmp_path, h, w, y, expected, first
):
    # The segment crosses the edge at p = (0, y, 0) cm, halfway along; it
    # passes beside node 0, off the line by a single roundoff of its offsets.
    field = _edge_cells(tmp_path, h, w, first)
    p = np.array([0.0, y, 0.0])
    s, t = np.array([-0.125, -y, 0.0]), np.array([0.125, 3 * y, 0.0])
    assert np.array_equal(s + (t - s) / 2, p) and np.array_equal(t + (s - t) / 2, p)
    point = field.get_e_field(*(p * 1e4))
    assert point[1] == pytest.approx(expected, rel=1e-12)
    for start, end in ((s, t), (t, s)):
        ((low, high, at_low, at_high),) = field.field_segments(start * 1e4, end * 1e4)
        assert 0.5 in (low, high)
        assert tuple(at_low if low == 0.5 else at_high) == point
        ((low, high, at_low, at_high),) = field.Potential.segments(start, end)
        assert 0.5 in (low, high)
        assert tuple(at_low if low == 0.5 else at_high) == point


def test_a_segment_that_ends_on_a_node_reads_it_both_ways(tmp_path):
    # From inside the cells to the node v of zero field, 8 um away from the
    # others. Rebuilt as start + 1 * (stop - start), the end lay one ulp
    # below v and read -1.0e-11 V/cm there; the given end reads the node.
    v, inside = np.array([0.0, 1.0, 0.0]), np.array([2.0, 3.0, 1.0])  # um
    points = (
        v + 8 * np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1], [0, -1, 0]])
    ) / 1e4
    values = -480.0 * np.array([0.0, 0, 1, 0, 1])
    cells = np.array([[1, 3, 2, 0], [1, 4, 3, 0]])
    field = _tetrahedral_field(tmp_path, points, values, cells, ("x", "y", "z"))
    assert field.get_e_field(*v) == (0.0, 0.0, 0.0)
    ((_, high, _, at_end),) = field.field_segments(inside, v)
    ((low, _, at_start, _),) = field.field_segments(v, inside)
    assert (high, low) == (1.0, 0.0)
    assert tuple(at_end) == tuple(at_start) == (0.0, 0.0, 0.0)
    ((_, high, _, at_end),) = field.Potential.segments(inside / 1e4, v / 1e4)
    assert high == 1.0 and tuple(at_end) == (0.0, 0.0, 0.0)


@pytest.mark.parametrize("first", [[0, 1, 2, 3], [1, 3, 2, 0]])
@pytest.mark.parametrize("size", ["one cell", "two ulps", "fifty ulps"])
def test_the_middle_of_a_segment_reads_the_point_and_no_vertex_one_ulp_away(
    tmp_path, size, first
):
    # From s to t in um, the middle is p; in cm, q = p / 1e4 is the exact
    # middle as well. Node 0 lies one ulp below q, with zero field. Rebuilt as
    # start + 0.5 * (stop - start), the middle lay one ulp above q, reading
    # twice the field, or on node 0, reading zero.
    s, t, p = np.array([[-1.0, -2.0, 0.0], [1.0, 4.0, 0.0], [0.0, 1.0, 0.0]])  # um
    q = p / 1e4
    v = q.copy()
    v[1] = np.nextafter(q[1], 0.0)
    h = {"one cell": 2.0**-13, "two ulps": 1e9 * (q[1] - v[1]), "fifty ulps": 2.0**-44}[
        size
    ]
    points = v + h * np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1], [0, -1, 0]])
    values = -6e5 * h * np.array([0.0, 0, 1, 0, 1])
    field = _tetrahedral_field(
        tmp_path, points, values, np.array([first, [1, 4, 3, 0]]), ("x", "y", "z")
    )
    assert np.array_equal(field.potential_points, points)
    assert np.array_equal(field.Potential.node_field[0], np.zeros(3))
    point = field.get_e_field(*p)
    assert point[1] > 0.0
    for start, end in ((s, t), (t, s)):
        assert np.array_equal(start + 0.5 * (end - start), p)
        ((low, high, at_low, at_high),) = field.field_segments(start, end)
        assert 0.5 in (low, high)
        assert tuple(at_low if low == 0.5 else at_high) == point
        ((low, high, at_low, at_high),) = field.Potential.segments(
            start / 1e4, end / 1e4
        )
        assert 0.5 in (low, high)
        assert tuple(at_low if low == 0.5 else at_high) == point


def test_a_segment_through_a_node_in_um_reads_it_both_ways(tmp_path):
    # Eight cells around the node v of zero field. In um the path crosses v at
    # its middle; in cm it passes 1.1e-19 cm beside it, and start + 0.5 *
    # (stop - start) lay one ulp beside v one way and on it the other.
    v = np.array([7.0, 7.0, 7.0])  # um
    points = (v + 6 * np.vstack([np.zeros(3), np.eye(3), -np.eye(3)])) / 1e4
    cells = np.array(
        [
            [x, y, z, 0] if ((x > 3) + (y > 3) + (z > 3)) % 2 else [x, z, y, 0]
            for x, y, z in itertools.product((1, 4), (2, 5), (3, 6))
        ]
    )
    assert np.all(np.linalg.det(points[cells[:, 1:]] - points[cells[:, :1]]) > 0)
    values = -360.0 * np.array([0.0, 0, 1, 0, 0, 1, 0])
    field = _tetrahedral_field(tmp_path, points, values, cells, ("x", "y", "z"))
    assert field.get_e_field(*v) == (0.0, 0.0, 0.0)
    s, t = v - [0.5, 4.0, 0.5], v + [0.5, 4.0, 0.5]
    assert not np.array_equal(s / 1e4 + 0.5 * (t / 1e4 - s / 1e4), v / 1e4)
    for start, end in ((s, t), (t, s)):
        assert np.array_equal(start + 0.5 * (end - start), v)
        (_, middle, _, before), (again, _, after, _) = field.field_segments(start, end)
        assert middle == again == 0.5
        ((_, high, _, to_v),) = field.field_segments(start, v)
        ((low, _, from_v, _),) = field.field_segments(v, end)
        assert (high, low) == (1.0, 0.0)
        assert (
            tuple(before)
            == tuple(after)
            == tuple(to_v)
            == tuple(from_v)
            == (0.0, 0.0, 0.0)
        )
        (_, middle, _, before), (again, _, after, _) = field.Potential.segments(
            start / 1e4, end / 1e4
        )
        assert middle == again == 0.5
        assert tuple(before) == tuple(after) == (0.0, 0.0, 0.0)


@pytest.mark.parametrize("first", [[0, 1, 2, 3], [1, 3, 2, 0]])
@pytest.mark.parametrize("size", ["one cell", "two ulps", "fifty ulps"])
def test_the_middle_in_um_reads_the_point_and_not_a_vertex_the_path_in_cm_crosses(
    tmp_path, size, first
):
    # From s to t in um, the middle is p, at q = p / 1e4 cm. In cm the rounded
    # ends have their middle one ulp below q, on node 0 of zero field: the
    # path in cm crosses node 0, the path in um passes it.
    s, t, p = np.array([[-1.0, -8.0, 0.0], [1.0, 10.0, 0.0], [0.0, 1.0, 0.0]])  # um
    q = p / 1e4
    v = q.copy()
    v[1] = np.nextafter(q[1], 0.0)
    for ends, middle in (((s, t), p), ((s / 1e4, t / 1e4), v)):
        assert all(
            Fraction(a) + Fraction(b) == 2 * Fraction(m)
            for a, b, m in zip(*ends, middle)
        )
    h = {"one cell": 2.0**-13, "two ulps": 1e9 * (q[1] - v[1]), "fifty ulps": 2.0**-44}[
        size
    ]
    points = v + h * np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1], [0, -1, 0]])
    values = -6e5 * h * np.array([0.0, 0, 1, 0, 1])
    field = _tetrahedral_field(
        tmp_path, points, values, np.array([first, [1, 4, 3, 0]]), ("x", "y", "z")
    )
    assert np.array_equal(field.potential_points, points)
    assert np.array_equal(field.Potential.node_field[0], np.zeros(3))
    point = field.get_e_field(*p)
    assert point[1] > 0.0
    for start, end, split, at_p in ((s, t, (p, t), 0.0), (t, s, (t, p), 1.0)):
        assert np.array_equal(start + 0.5 * (end - start), p)
        assert _at(field.field_segments(start, end), 0.5) == {point}
        assert _at(field.field_segments(*split), at_p) == {point}
        # the path in cm is another path: it reads node 0 it crosses
        assert _at(field.Potential.segments(start / 1e4, end / 1e4), 0.5) == {
            (0.0, 0.0, 0.0)
        }


@pytest.mark.parametrize("width", ["one cell", "four ulps"])
def test_a_periodic_segment_reads_a_point_inside_its_pitch_as_a_point_query(
    tmp_path, width
):
    # Four strips at a pitch of 11 um; the path in um has its middle p at
    # 35.5 um, which a point query folds to q = 2.5 um of the stored strip.
    # Moved back three pitches, 35.5 um lies 4 ulps above q, on node 0 of zero
    # field. Across the cut at 33 um, each piece keeps its own side.
    pitch = 11e-4  # cm
    s, t, p = np.array([[-1.0, 35.75, 0.0], [1.0, 35.25, 0.0], [0.0, 35.5, 0.0]])
    v = 35.5 / 1e4 - 3 * pitch
    q = 35.5 / 1e4 % pitch
    assert q == 2.5 / 1e4 < v
    w = {"one cell": 2.0**-13, "four ulps": 1e9 * (v - q)}[width]
    h = 2.0**-10
    points = np.array(
        [
            [0, v, 0],
            [h, v, 0],
            [0, v + w, 0],
            [0, v, h],
            [0, v - w, 0],
            [0, pitch, 0],
            [0, 0, 0],
        ]
    )
    values = -np.array([0.0, 0, 6e5 * w, 0, 6e5 * w, 150, 150])
    cells = np.array([[0, 1, 2, 3], [1, 4, 3, 0], [1, 2, 3, 5], [1, 3, 4, 6]])
    assert np.all(np.linalg.det(points[cells[:, 1:]] - points[cells[:, :1]]) > 0)
    field = _tetrahedral_field(tmp_path, points, values, cells, ("x", "y", "z"))
    field.read_out_contact = [{"name": "strip"}]
    field.bounds, field.pitch, field.electrode_counts = (
        {"y": (0, 44)},
        {"y": 11},
        {"y": 4},
    )
    field.set_potential(tmp_path / "Potential_57V.pkl")
    node_field = field.Potential.node_field
    assert np.array_equal(node_field[0], np.zeros(3))
    assert field.placement.to_section(*p) == (0.0, q, 0.0)
    point = field.get_e_field(*p)
    assert point[1] < 0.0
    for start, end in ((s, t), (t, s)):
        assert np.array_equal(start + 0.5 * (end - start), p)
        assert _at(field.field_segments(start, end), 0.5) == {point}
        a, b = (x / 1e4 - [0.0, 3 * pitch, 0.0] for x in (start, end))
        assert _at(field.Potential.segments(a, b), 0.5) == {point}
    for start, end in (
        ((0.0, 32.0, 0.0), (0.0, 34.0, 0.0)),
        ((0.0, 34.0, 0.0), (0.0, 32.0, 0.0)),
    ):
        below, above = field.field_segments(start, end)
        assert below[1] == above[0] == 0.5
        top, bottom = (
            (below[3], above[2]) if start[1] < end[1] else (above[2], below[3])
        )
        # the two sides differ by far more than roundoff: neither end jumps
        assert top == pytest.approx(node_field[5], rel=1e-12)
        assert bottom == pytest.approx(node_field[6], rel=1e-12, abs=1e-9)


@pytest.mark.parametrize("second", [[1, 4, 0, 2], [1, 0, 2, 4]])
@pytest.mark.parametrize("axes", list(itertools.permutations(("x", "y", "z"))))
def test_a_piece_of_a_long_column_reads_the_node_its_path_in_um_crosses(
    tmp_path, axes, second
):
    # From 25/128 to 175/128 um the path crosses the node at h = 625/512 um at
    # 7/8 exactly. The path in cm crosses it too, at a fraction 1e-16 off 7/8:
    # that fraction rebuilt on the path in um lands one ulp off the node.
    field, points, h, m = _long_column(tmp_path, axes, second)
    node = field.get_e_field(0.0, 0.0, h * 1e4)
    s, t = np.array([[0.0, 0.0, 25 / 128], [0.0, 0.0, 175 / 128]])
    for start, end, at in ((s, t, Fraction(7, 8)), (t, s, Fraction(1, 8))):
        assert Fraction(start[2]) + at * Fraction(end[2] - start[2]) == Fraction(
            h * 1e4
        )
        lower, upper = field.field_segments(start, end)
        assert lower[1] == upper[0]
        assert tuple(lower[3]) == tuple(upper[2]) == node


@pytest.mark.parametrize("placed", ["x at 14 um", "z mirrored"])
@pytest.mark.parametrize("axes", [("x", "y", "z"), ("z", "x", "y")])
def test_a_placed_piece_of_a_long_column_reads_the_node_it_crosses(
    tmp_path, axes, placed
):
    # The same column 14 um along x, an axis the path does not move along and
    # that 1e4 does not divide into a binary fraction; or with its depth
    # mirrored, u = 2 h - z: the path in um still crosses the node at 7/8.
    field, points, h, m = _long_column(tmp_path, axes, [1, 0, 2, 4])
    x = 0.0
    if placed == "x at 14 um":
        x = 14.0
        moved = points + [x / 1e4, 0.0, 0.0]
        order = [("x", "y", "z").index(axis) for axis in axes]
        stored = pickle.loads((tmp_path / "Potential_57V.pkl").read_bytes())
        stored["points"] = moved[:, order]
        (tmp_path / "Potential_57V.pkl").write_bytes(pickle.dumps(stored))
        field.set_potential(tmp_path / "Potential_57V.pkl")
        assert field.placement.to_section(x, 0.0, 0.0)[axes.index("x")] == moved[0, 0]
    else:
        origin = tuple(2 * h if axis == "z" else 0.0 for axis in axes)
        field.placement = devsim_field.Placement(
            axes, origin_cm=origin, mirrored=("z",)
        )
    node = field.get_e_field(x, 0.0, h * 1e4)
    s, t = np.array([[x, 0.0, 25 / 128], [x, 0.0, 175 / 128]])
    for start, end, at in ((s, t, 7 / 8), (t, s, 1 / 8)):
        lower, upper = field.field_segments(start, end)
        assert lower[1] == upper[0]
        assert tuple(lower[3]) == tuple(upper[2]) == node


def _periodic_strip(tmp_path, v, w, top):
    """Four strips at a pitch of 11 um along y over 44 um. Node 0 at y = v
    cm and nodes 2 and 4 w above and below it; node 5, at the top of the
    stored strip, has a potential of -top V."""
    pitch, h = 11e-4, 2.0**-10  # cm
    points = np.array(
        [
            [0, v, 0],
            [h, v, 0],
            [0, v + w, 0],
            [0, v, h],
            [0, v - w, 0],
            [0, pitch, 0],
            [0, 0, 0],
        ]
    )
    values = -np.array([0.0, 0, 6e5 * w, 0, 6e5 * w, top, 150])
    cells = np.array([[0, 1, 2, 3], [1, 4, 3, 0], [1, 2, 3, 5], [1, 3, 4, 6]])
    assert np.all(np.linalg.det(points[cells[:, 1:]] - points[cells[:, :1]]) > 0)
    field = _tetrahedral_field(tmp_path, points, values, cells, ("x", "y", "z"))
    field.read_out_contact = [{"name": "strip"}]
    field.bounds, field.pitch, field.electrode_counts = (
        {"y": (0, 44)},
        {"y": 11},
        {"y": 4},
    )
    field.set_potential(tmp_path / "Potential_57V.pkl")
    assert np.array_equal(field.potential_points, points)
    return field


@pytest.mark.parametrize("top", [150.0, -150.0])
@pytest.mark.parametrize("width", ["one cell", "four ulps"])
def test_a_path_that_keeps_its_periodic_coordinate_reads_the_cell_of_a_point_query(
    tmp_path, width, top
):
    # At y = 35.5 um a point query folds to q = 2.5 um, in cell 1 below
    # node 0. Moved back three pitches, 35.5 um lies 4 ulps above q, on the
    # face of cell 0: found there, an end folded to q read cell 0 outside it,
    # by a weight of -1e-9 on a far node, and the sign of node 5 with it.
    pitch = 11e-4
    v, q = 35.5 / 1e4 - 3 * pitch, 35.5 / 1e4 % pitch
    w = {"one cell": 2.0**-13, "four ulps": 1e9 * (v - q)}[width]
    field = _periodic_strip(tmp_path, v, w, top)
    assert not field.Potential.node_field[0].any()
    s, t, p = np.array([[-1.0, 35.5, 0.0], [1.0, 35.5, 0.0], [0.0, 35.5, 0.0]])
    assert field.placement.to_section(*p) == (0.0, q, 0.0)
    point = field.get_e_field(*p)
    assert point[1] < 0.0
    for start, end, at in ((s, t, 0.5), (t, s, 0.5), (p, t, 0.0), (t, p, 1.0)):
        assert _at(field.field_segments(start, end), at) == {point}
    ((low, high, first, last),) = field.field_segments(p, p)
    assert tuple(first) == tuple(last) == point
    if width == "one cell":
        return
    # placed outside its cell by more than the tolerance of a weight, the
    # place reads the cell a point query there finds, not cell 0 extrapolated
    a, b = (x / 1e4 - [0.0, 3 * pitch, 0.0] for x in (s, t))
    pieces = field.Potential.segments(
        a, b, place_at=lambda at: np.array([at * 2e-4 - 1e-4, q, 0.0])
    )
    assert _at(pieces, 0.5) == {point}


@pytest.mark.parametrize("top", [150.0, -150.0])
def test_a_periodic_path_through_a_node_reads_it(tmp_path, top):
    # Node 0 at q, where a point query folds y = 35.5 um: a path along x at
    # that y crosses it at its middle and reads its zero field.
    pitch = 11e-4
    q = 35.5 / 1e4 % pitch
    field = _periodic_strip(tmp_path, q, 2.0**-13, top)
    s, t, p = np.array([[-1.0, 35.5, 0.0], [1.0, 35.5, 0.0], [0.0, 35.5, 0.0]])
    assert field.get_e_field(*p) == (0.0, 0.0, 0.0)
    for start, end in ((s, t), (t, s)):
        assert _at(field.field_segments(start, end), 0.5) == {(0.0, 0.0, 0.0)}


def test_a_still_segment_reads_the_point_query_off_a_period(tmp_path):
    field, points, h, m = _long_column(tmp_path, ("x", "y", "z"), [1, 0, 2, 4])
    inside = points[[1, 0, 3, 2]].mean(axis=0) * 1e4
    for p in (np.array([0.0, 0.0, h * 1e4]), inside):
        ((low, high, first, last),) = field.field_segments(p, p)
        assert tuple(first) == tuple(last) == field.get_e_field(*p)


@pytest.mark.parametrize("first", [[0, 1, 2, 3], [1, 3, 2, 0]])
@pytest.mark.parametrize("size", ["one cell", "two ulps", "fifty ulps"])
def test_a_moved_path_beside_a_vertex_reads_the_point_and_not_the_vertex(
    tmp_path, size, first
):
    # The path beside node 0 of the test above, 14 um along x: the vertex
    # lies off the path in um by any exact inverse of the placement.
    s, t, p = np.array([[13.0, -8.0, 0.0], [15.0, 10.0, 0.0], [14.0, 1.0, 0.0]])
    q = p / 1e4
    v = q.copy()
    v[1] = np.nextafter(q[1], 0.0)
    h = {"one cell": 2.0**-13, "two ulps": 1e9 * (q[1] - v[1]), "fifty ulps": 2.0**-44}[
        size
    ]
    points = v + h * np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1], [0, -1, 0]])
    values = -6e5 * h * np.array([0.0, 0, 1, 0, 1])
    field = _tetrahedral_field(
        tmp_path, points, values, np.array([first, [1, 4, 3, 0]]), ("x", "y", "z")
    )
    assert np.array_equal(field.Potential.node_field[0], np.zeros(3))
    point = field.get_e_field(*p)
    assert point[1] > 0.0
    for start, end in ((s, t), (t, s)):
        assert np.array_equal(start + 0.5 * (end - start), p)
        assert _at(field.field_segments(start, end), 0.5) == {point}


@pytest.mark.parametrize("top", [150.0, -150.0])
@pytest.mark.parametrize("width", ["one cell", "four ulps"])
def test_a_path_across_a_cut_of_one_period_keeps_the_other_folded(tmp_path, width, top):
    # Periodic along x at 9.765625 um too: from 9 to 10.5 um along x at
    # y = 35.5 um, the path crosses the cut at 9.765625 um. Both of its
    # pieces keep y folded to q, in the cell a point query there reads.
    pitch = 11e-4
    v, q = 35.5 / 1e4 - 3 * pitch, 35.5 / 1e4 % pitch
    w = {"one cell": 2.0**-13, "four ulps": 1e9 * (v - q)}[width]
    field = _periodic_strip(tmp_path, v, w, top)
    field.bounds = {"x": (0, 39.0625), "y": (0, 44)}
    field.pitch = {"x": 9.765625, "y": 11}
    field.electrode_counts = {"x": 4, "y": 4}
    field.set_potential(tmp_path / "Potential_57V.pkl")
    assert [repeat.axis for repeat in field.placement.repeats] == ["x", "y"]
    s, t, cut = np.array([[9.0, 35.5, 0.0], [10.5, 35.5, 0.0], [9.765625, 35.5, 0.0]])
    for start, end, exact in ((s, t, 0.765625 / 1.5), (t, s, 0.734375 / 1.5)):
        pieces = list(field.field_segments(start, end))
        assert (pieces[0][0], pieces[-1][1]) == (0.0, 1.0)
        assert tuple(pieces[0][2]) == field.get_e_field(*start)
        assert tuple(pieces[-1][3]) == field.get_e_field(*end)
        # the piece on the side of the cut a point query folds it to, from
        # x = 0 of the cell, reads there what that point query reads
        upward = start[0] < end[0]
        k = min(
            range(len(pieces)), key=lambda k: abs(pieces[k][0 if upward else 1] - exact)
        )
        assert pieces[k][0 if upward else 1] == pytest.approx(exact, rel=1e-12)
        assert tuple(pieces[k][2 if upward else 3]) == field.get_e_field(*cut)


def _prism(tmp_path, pitches):
    """Six cells over three cuts of y at 0, 3 and 11 um of the triangle
    x, z >= 0, x + z <= 10 um, repeated along `pitches` [um]. The potential is
    -30 x V, x in um, and 150 V lower at y = 3 um: E_x is 300 kV/cm, and E_y
    is +500 kV/cm below y = 3 um and -187.5 kV/cm above it, so a node at
    y = 0 and one at y = 11 um recover different fields."""
    points = np.array(
        [[x, y, z] for y in (0.0, 3.0, 11.0) for x, z in ((0, 0), (10, 0), (0, 10))]
    )
    values = -30 * points[:, 0] - 150 * (points[:, 1] == 3)
    cells = np.array([np.arange(i, i + 4) for i in range(6)])
    for cell in cells:
        if np.linalg.det(points[cell[1:]] - points[cell[0]]) < 0:
            cell[[1, 2]] = cell[[2, 1]]
    assert np.all(np.linalg.det(points[cells[:, 1:]] - points[cells[:, :1]]) > 0)
    field = _tetrahedral_field(tmp_path, points / 1e4, values, cells, ("x", "y", "z"))
    field.read_out_contact = [{"name": "strip"}]
    field.bounds = {axis: (0, 4 * pitch) for axis, pitch in pitches.items()}
    field.pitch = dict(pitches)
    field.electrode_counts = dict.fromkeys(pitches, 4)
    field.set_potential(tmp_path / "Potential_57V.pkl")
    return field


def _ionization_along(pieces, move, sign):
    """The ionization integral of the pieces of a path moved by `move` [um]."""
    return sum(
        (high - low)
        * _ionization(COEFFICIENT, sign, 300.0, first, last, move, (0, 0, 0))[1]
        for low, high, first, last in pieces
    )


@pytest.mark.parametrize("y", [np.nextafter(33.0, 0.0), 33.0, np.nextafter(33.0, 44.0)])
def test_a_path_along_a_periodic_cut_reads_the_copy_of_a_point_query(tmp_path, y):
    # At y = 33 um, y / pitch is 3.0 but a point query folds y to
    # 0.0010999999999999998 cm, the top of the stored cell, where E_y is
    # -187.5 kV/cm. A path that keeps y crosses no cut along y: moved back
    # three pitches, it read the bottom, +500 kV/cm, and the hole ionization
    # along it rose from 0.81 to 3.71.
    field = _prism(tmp_path, {"y": 11})
    s, t = np.array([[1.0, y, 1.0], [3.0, y, 1.0]])
    for start, end, sign in ((s, t, 1), (t, s, -1), (s, s, 1)):
        (piece,) = field.field_segments(start, end)
        low, high, first, last = piece
        assert (low, high) == (0.0, 1.0)
        assert tuple(first) == field.get_e_field(*start)
        assert tuple(last) == field.get_e_field(*end)
        point = [(0.0, 1.0, field.get_e_field(*start), field.get_e_field(*end))]
        assert _ionization_along([piece], end - start, sign) == pytest.approx(
            _ionization_along(point, end - start, sign), rel=1e-12, abs=0.0
        )
        expected = -187500.0 if y <= 33.0 else 500000.0
        assert first[1] == pytest.approx(expected, rel=1e-12)
    (piece,) = field.field_segments(s, t)
    (back,) = field.field_segments(t, s)
    if y == 33.0:
        # holes along +x and electrons along -x, as a point query reads them
        assert _ionization_along([piece], t - s, 1) == pytest.approx(
            0.8100941206794371, rel=1e-12
        )
        assert _ionization_along([back], s - t, -1) == pytest.approx(
            3.584249144211474, rel=1e-12
        )


@pytest.mark.parametrize("top", [150.0, -150.0])
@pytest.mark.parametrize("width", ["one cell", "four ulps"])
def test_a_still_segment_on_a_periodic_cut_reads_the_point_query(tmp_path, width, top):
    # At y = 33 um a point query folds to node 5 at the top of the stored
    # strip, not to y = 0 three pitches back.
    pitch = 11e-4
    v, q = 35.5 / 1e4 - 3 * pitch, 35.5 / 1e4 % pitch
    w = {"one cell": 2.0**-13, "four ulps": 1e9 * (v - q)}[width]
    field = _periodic_strip(tmp_path, v, w, top)
    p = (0.0, 33.0, 0.0)
    ((low, high, first, last),) = field.field_segments(p, p)
    assert tuple(first) == tuple(last) == field.get_e_field(*p)


def test_a_path_across_a_periodic_cut_keeps_the_limit_of_each_side(tmp_path):
    # From 32 to 34 um along y the path crosses the cut at 33 um: the piece
    # below it ends at the top of the cell, the piece above starts at its
    # bottom, each reading its own side.
    field = _prism(tmp_path, {"y": 11})
    s, t = np.array([[1.0, 32.0, 1.0], [1.0, 34.0, 1.0]])
    for start, end in ((s, t), (t, s)):
        pieces = list(field.field_segments(start, end))
        assert (pieces[0][0], pieces[-1][1]) == (0.0, 1.0)
        assert tuple(pieces[0][2]) == field.get_e_field(*start)
        assert tuple(pieces[-1][3]) == field.get_e_field(*end)
        ((below, above),) = [
            (a[3], b[2]) if start[1] < end[1] else (b[2], a[3])
            for a, b in zip(pieces, pieces[1:])
            if a[1] == b[0] == 0.5
        ]
        assert below[1] == pytest.approx(-187500.0, rel=1e-12)
        assert above[1] == pytest.approx(500000.0, rel=1e-12)


def test_a_path_across_a_cut_of_x_keeps_y_on_a_cut_folded(tmp_path):
    # Periodic along x at 10 um too: from 8 to 12 um along x at y = 33 um the
    # path crosses the cut of x only, and every piece keeps y where a point
    # query folds it, at the top of the cell.
    field = _prism(tmp_path, {"x": 10, "y": 11})
    assert [repeat.axis for repeat in field.placement.repeats] == ["x", "y"]
    s, t = np.array([[8.0, 33.0, 1.0], [12.0, 33.0, 1.0]])
    for start, end in ((s, t), (t, s)):
        pieces = list(field.field_segments(start, end))
        assert len(pieces) == 2
        assert tuple(pieces[0][2]) == field.get_e_field(*start)
        assert tuple(pieces[-1][3]) == field.get_e_field(*end)
        for _, _, first, last in pieces:
            assert first[1] == pytest.approx(-187500.0, rel=1e-12)
            assert last[1] == pytest.approx(-187500.0, rel=1e-12)


@pytest.mark.parametrize("moved", [False, True])
@pytest.mark.parametrize("mirror", [False, True])
def test_an_oblique_path_through_a_node_reads_it_after_an_inexact_inverse(
    tmp_path, moved, mirror
):
    # Eight cells around the node of zero field at (14, h, 1) um. Both in um
    # and in cm the path crosses it at 1/5 forward and 4/5 back; 14 / 1e4
    # times 10000 is not 14, so only the path in cm finds it again.
    h = 2.0**-14  # cm
    center = np.array([0.0 if moved else 14 / 1e4, h, 1 / 1e4])
    points = center + 2.0**-11 * np.vstack([np.zeros(3), np.eye(3), -np.eye(3)])
    cells = np.array(
        [
            [x, y, z, 0] if ((x > 3) + (y > 3) + (z > 3)) % 2 else [x, z, y, 0]
            for x, y, z in itertools.product((1, 4), (2, 5), (3, 6))
        ]
    )
    assert np.all(np.linalg.det(points[cells[:, 1:]] - points[cells[:, :1]]) > 0)
    values = -6e5 * np.abs(points[:, 1] - center[1])
    field = _tetrahedral_field(tmp_path, points, values, cells, ("x", "y", "z"))
    field.placement = devsim_field.Placement(
        ("x", "y", "z"),
        reference_um=(14.0 if moved else 0.0, 0.0, 0.0),
        origin_cm=(0.0, 2 * h if mirror else 0.0, 0.0),
        mirrored=("y",) if mirror else (),
    )
    p = np.array([14.0, h * 1e4, 1.0])
    assert np.array_equal(field.placement.to_section(*p), center)
    point = field.get_e_field(*p)
    assert point == (0.0, 0.0, 0.0)
    d = np.array([0.375, p[1] * 0.75, 0.0])
    s, t = p - d, p + 4 * d
    for start, end, at in ((s, t, Fraction(1, 5)), (t, s, Fraction(4, 5))):
        in_cm = [np.array(field.placement.to_section(*x)) for x in (start, end)]
        for u, v, w in ((start, end, p), (*in_cm, center)):
            assert all(
                Fraction(a) + at * (Fraction(b) - Fraction(a)) == Fraction(c)
                for a, b, c in zip(u, v, w)
            )
        lower, upper = field.field_segments(start, end)
        assert lower[1] == upper[0] == float(at)
        assert np.asarray(lower[3]).tobytes() == np.asarray(point).tobytes()
        assert np.asarray(upper[2]).tobytes() == np.asarray(point).tobytes()
