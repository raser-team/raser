from __future__ import annotations

import numpy as np
import pytest
from scipy.interpolate import LinearNDInterpolator
from scipy.interpolate import interp1d

from raser.core.field.gradient import STEP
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
    with pytest.raises(ValueError, match="outside the mesh"):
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
