from __future__ import annotations

import numpy as np
import pytest
from scipy.interpolate import LinearNDInterpolator
from scipy.interpolate import interp1d

from raser.core.field.gradient import MIN_STEP
from raser.core.field.gradient import STEP
from raser.core.field.gradient import OutOfMeshError
from raser.core.field.gradient import gradient

DEPTH = 50.0e-4  # cm


def _potential(z: float) -> float:
    """A depleted pad: the field falls linearly from 4e4 V/cm at z = 0 to
    2e4 V/cm at the far end. Known only inside the mesh, as a solved field is."""
    inside = interp1d([0.0, DEPTH], [0.0, 0.0])  # raises outside the mesh
    return float(inside(z)) - 4.0e4 * z + 2.0e4 * z * z / DEPTH


@pytest.mark.parametrize(
    "z", [0.0, STEP / 4, STEP / 2, DEPTH / 2, DEPTH - STEP / 4, DEPTH]
)
def test_the_field_is_found_everywhere_in_the_mesh_its_ends_included(z: float) -> None:
    (slope,) = gradient(_potential, [z], [(0.0, DEPTH)])

    field = 4.0e4 - 4.0e4 * z / DEPTH
    assert -slope == pytest.approx(field, abs=4.0e4 * STEP / DEPTH)


def test_each_coordinate_keeps_to_its_own_ends() -> None:
    def potential(z: float, x: float) -> float:
        assert 0.0 <= z <= 1.0 and 2.0 <= x <= 3.0
        return 5.0 * z - 7.0 * x

    assert gradient(potential, [1.0, 2.0], [(0.0, 1.0), (2.0, 3.0)]) == pytest.approx(
        (5.0, -7.0)
    )


@pytest.mark.parametrize("z", [-STEP / 4, DEPTH + STEP / 4])
def test_a_point_outside_the_mesh_has_no_field(z: float) -> None:
    with pytest.raises(OutOfMeshError, match="outside the mesh"):
        gradient(lambda z: 0.0, [z], [(0.0, DEPTH)])


ROUNDED = 2.4e-16  # cm


@pytest.mark.parametrize(
    ("x", "outside"),
    [
        (0.0, -ROUNDED),
        (STEP / 4, -ROUNDED),
        (DEPTH, DEPTH + ROUNDED),
        (DEPTH - STEP / 4, DEPTH + ROUNDED),
    ],
)
def test_the_field_is_found_at_an_edge_whose_nodes_are_rounded(
    x: float, outside: float
) -> None:
    # a solved mesh of x and z whose x edges end in two nodes rounded out by
    # 2.4e-16 cm, as Gmsh leaves the nodes where an edge meets a column; in
    # between the nodes are on the edge. The box of the mesh reaches the
    # rounded nodes, and near the ends of an edge that place is outside the
    # mesh
    along = np.linspace(0.0, DEPTH, 62)
    nodes = np.asarray(
        [(edge, z) for edge in (-ROUNDED, DEPTH + ROUNDED) for z in (0.0, DEPTH)]
        + [(edge, z) for edge in (0.0, DEPTH) for z in along[1:-1]]
        + [(DEPTH / 2, z) for z in along]
    )
    potential = LinearNDInterpolator(nodes, -3.0e4 * nodes[:, 0])  # 3e4 V/cm along x
    ranges = [(nodes[:, 0].min(), nodes[:, 0].max()), (0.0, DEPTH)]
    z = 0.02 * DEPTH
    assert np.isnan(potential(outside, z))

    e_x, e_z = gradient(potential, [x, z], ranges)

    assert -e_x == pytest.approx(3.0e4, rel=1e-6)
    assert e_z == pytest.approx(0.0, abs=1e-6)


def test_every_axis_is_checked_before_the_function_is_called() -> None:
    # a quantity read by an interpolator raises its own error for a point
    # outside; an axis farther out must still be answered by the mesh check
    calls = []

    def potential(x: float, y: float, z: float) -> float:
        calls.append((x, y, z))
        assert 0.0 <= z <= 1.0, "the data of z cannot be read outside its mesh"
        return x + y + z

    with pytest.raises(OutOfMeshError, match="outside the mesh"):
        gradient(potential, [0.5, 0.5, -0.5], [(0.0, 1.0), (0.0, 1.0), (0.0, 1.0)])
    assert calls == []


def test_ranges_given_as_a_single_use_iterator_are_checked_and_differentiated() -> None:
    assert gradient(lambda z: 2 * z, [0.5], iter([(0.0, 1.0)])) == pytest.approx((2.0,))

    with pytest.raises(OutOfMeshError, match="outside the mesh"):
        gradient(lambda z: 2 * z, [1.5], iter([(0.0, 1.0)]))

    with pytest.raises(ValueError, match="coordinates"):
        gradient(lambda z: 2 * z, [0.5, 0.5], iter([(0.0, 1.0)]))


@pytest.mark.parametrize(("low", "high"), [(1.0, 1.0), (2.0, 1.0)])
def test_a_mesh_without_span_has_no_field(low: float, high: float) -> None:
    with pytest.raises(ValueError, match="has no span along axis 0"):
        gradient(lambda z: 0.0, [(low + high) / 2], [(low, high)])


def _at_the_far_end(distance: float) -> float:
    """The field `distance` below the far end of a mesh of one coordinate,
    whose potential falls by 3e4 V/cm and which reads NaN anywhere under a
    hair below the place, as the edge of a solved mesh does."""
    hair = 1.0e-13
    place = 1.0 - distance

    def potential(z: float) -> float:
        if z < place - hair:
            return float("nan")
        return 3.0e4 * (1.0 - z)

    (field,) = gradient(potential, [place], [(0.0, 1.0)])
    return field


def test_a_one_sided_step_shorter_than_a_thousandth_of_STEP_is_not_taken() -> None:
    # the place is 1e-12 cm below the far end, and below it the mesh has no
    # value: the difference would be taken over that 1e-12 cm, dividing rounding
    assert np.isnan(_at_the_far_end(1.0e-12))


def test_a_one_sided_step_of_a_thousandth_of_STEP_is_still_taken() -> None:
    # 1e-8 cm (MIN_STEP = 1e-3 * STEP) below the far end still takes the step
    assert _at_the_far_end(MIN_STEP) == pytest.approx(-3.0e4)


def _at_the_near_end(distance: float) -> float:
    """The field `distance` above the near end of a mesh of one coordinate,
    whose potential falls by 3e4 V/cm and which reads NaN anywhere above a
    hair above the place."""
    hair = 1.0e-13
    place = distance

    def potential(z: float) -> float:
        if z > place + hair:
            return float("nan")
        return 3.0e4 * (1.0 - z)

    (field,) = gradient(potential, [place], [(0.0, 1.0)])
    return field


def test_a_one_sided_step_shorter_than_MIN_STEP_at_the_near_end_is_not_taken() -> None:
    # when above_value is NaN and point - below < MIN_STEP, keep NaN
    assert np.isnan(_at_the_near_end(1.0e-12))


def test_a_point_whose_both_sides_are_nan_keeps_nan() -> None:
    def potential(z: float) -> float:
        return 0.0 if z == 0.5 else float("nan")

    (field,) = gradient(potential, [0.5], [(0.0, 1.0)])
    assert np.isnan(field)
