"""The lookups of a solved field read the value at the position they are asked for."""

import json
import pickle
import re
from itertools import permutations, product
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np
import pytest
from scipy.interpolate import LinearNDInterpolator, RegularGridInterpolator, interp1d
from scipy.spatial import Delaunay, QhullError

from raser.core.field import devsim_field as devsim_field_module
from raser.core.field import interpolation as interpolation_module
from raser.core.field.devsim_field import DevsimField
from raser.core.field.gradient import OutOfMeshError, gradient
from raser.core.field.interpolation import (
    SolverTriangles,
    interpolate_1d,
    interpolate_2d,
    interpolate_2d_on_hull,
    interpolate_3d,
)


def _axis_um() -> np.ndarray:
    """0 to 50 um, 0.001 um apart from 24.9 to 25.2 um and 0.1 um elsewhere."""
    coarse = np.arange(0.0, 50.0 + 1e-9, 0.1)
    fine = np.arange(24.9, 25.2 + 1e-9, 0.001)
    return np.unique(np.round(np.concatenate([coarse, fine]), 9))


def _solved(folder: Path, z_um: np.ndarray) -> None:
    """A one-dimensional field at 57 V whose quantities turn sharply at 25 um."""
    z_cm = z_um * 1e-4
    shape = np.where(z_cm >= 25e-4, 1.0 + 1e5 * (z_cm - 25e-4), 1.0)
    stored = {
        "Potential_57V.pkl": 1e10 * (z_cm - 25e-4) ** 2,
        "NetDoping_0V.pkl": 1e12 * shape,
        "TrappingRate_p_57V.pkl": 2e8 * shape,
        "TrappingRate_n_57V.pkl": 1e8 * shape,
        "weightingfield/top/Potential_57V.pkl": np.clip(
            0.5 + 1e5 * (z_cm - 25e-4), 0.0, 1.0
        ),
        "Conductive_57V.pkl": np.zeros(len(z_um)),
    }
    for name, values in stored.items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(
            pickle.dumps(
                {"points": z_cm, "values": values, "metadata": {"dimension": 1}}
            )
        )
    (folder / "node.json").write_text(json.dumps({"axes": ["z"]}))


def _field(folder: Path) -> DevsimField:
    return DevsimField("device", 57, [{"name": "top"}], field_directory=folder)


def _read(field: DevsimField, method: str, z_um: float) -> float:
    value = (
        getattr(field, method)(0.0, 0.0, z_um, 0)
        if method == "get_w_p"
        else getattr(field, method)(0.0, 0.0, z_um)
    )
    return value[2] if method.startswith("get_e_field") else value


# The old lookups handed back, for a whole cell 0.05 um deep, the value first read in it.
@pytest.mark.parametrize(
    "read", ["get_e_field", "get_doping", "get_trap_e", "get_trap_h", "get_w_p"]
)
def test_a_lookup_reads_its_own_position_after_another_in_the_same_micrometre_was_read(
    tmp_path: Path, read: str
) -> None:
    _solved(tmp_path, _axis_um())

    fresh = _field(tmp_path)
    alone_near = _read(fresh, read, 25.01)

    after = _field(tmp_path)
    _read(after, read, 25.04)
    near = _read(after, read, 25.01)

    assert near == pytest.approx(alone_near, rel=1e-12, abs=0)

    alone_far = _read(fresh, read, 25.04)
    assert abs(alone_far - alone_near) > 0.2 * abs(alone_near)


QUANTITIES = ["get_doping", "get_trap_e", "get_trap_h"]


def _solved_2d_triangle(
    folder: Path,
    nodes_um: tuple = ((0.0, 0.0), (100.0, 0.0), (0.0, 100.0)),
    axes: tuple[str, str] = ("z", "x"),
    values: tuple | None = None,
    potential_per_x_cm: float | None = None,
) -> None:
    """A two-dimensional field at 57 V on nodes given in um along `axes` and
    saved in cm. By default the convex hull is the triangle (0, 0), (100, 0),
    (0, 100) um: the position (80, 80) um lies outside the hull though inside
    the ends of both axes. `values` replaces the doping and both trapping
    rates on the nodes. With `potential_per_x_cm` the potential grows only along x."""
    points = np.array(nodes_um, dtype=float) * 1e-4
    stored = {
        "Potential_57V.pkl": 57.0 * points[:, 0] / 0.01,
        "NetDoping_0V.pkl": 1e12 + points[:, 0] * 1e15,
        "TrappingRate_p_57V.pkl": 2e8 + points[:, 1] * 1e10,
        "TrappingRate_n_57V.pkl": 1e8 + points[:, 1] * 1e10,
        "weightingfield/top/Potential_57V.pkl": points[:, 0] / 0.01,
        "Conductive_57V.pkl": np.zeros(len(points)),
    }
    if values is not None:
        for name in stored:
            if name.startswith(("NetDoping", "TrappingRate")):
                stored[name] = np.array(values, dtype=float)
    if potential_per_x_cm is not None:
        stored["Potential_57V.pkl"] = potential_per_x_cm * points[:, axes.index("x")]
    for name, column in stored.items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(
            pickle.dumps(
                {"points": points, "values": column, "metadata": {"dimension": 2}}
            )
        )
    (folder / "node.json").write_text(json.dumps({"axes": list(axes)}))


def _solved_3d(
    folder: Path,
    uniform: bool,
    axis_um: tuple[float, ...] = (0.0, 50.0, 100.0),
) -> None:
    """A three-dimensional field at 57 V on a 3 x 3 x 3 grid along each axis
    from `axis_um`; the doping and the trapping rates are all equal when
    `uniform`, so that the interpolator of each is a constant."""
    axis = np.asarray(axis_um, dtype=float) * 1e-4
    points = np.array([(x, y, z) for x in axis for y in axis for z in axis])
    shape = np.full(len(points), 3.0e8) if uniform else 1e8 + 1e12 * points[:, 2]
    stored = {
        "Potential_57V.pkl": 57.0 * points[:, 2] / axis[-1],
        "NetDoping_0V.pkl": 1e12 + 0.0 * points[:, 0]
        if uniform
        else 1e12 + 1e15 * points[:, 2],
        "TrappingRate_p_57V.pkl": shape,
        "TrappingRate_n_57V.pkl": shape,
        "weightingfield/top/Potential_57V.pkl": points[:, 2] / axis[-1],
        "Conductive_57V.pkl": np.zeros(len(points)),
    }
    for name, values in stored.items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(
            pickle.dumps(
                {"points": points, "values": values, "metadata": {"dimension": 3}}
            )
        )
    (folder / "node.json").write_text(json.dumps({"axes": ["x", "y", "z"]}))


def _solved_2d_cell(folder: Path) -> None:
    """A two-dimensional 25 um pitch mesh on [3, 28] um along x and
    [0, 50] um along z for testing periodic folding onto the boundary."""
    z_axis = np.array([0.0, 25.0, 50.0]) * 1e-4
    x_axis = np.array([3.0, 15.5, 28.0]) * 1e-4
    x_axis[-1] = np.nextafter(x_axis[0] + 25e-4, -np.inf)
    points = np.array([(z, x) for z in z_axis for x in x_axis])
    stored = {
        "Potential_57V.pkl": 57.0 * points[:, 0] / 50e-4,
        "NetDoping_0V.pkl": 1e12 + 1e15 * points[:, 0] + 1e14 * np.abs(points[:, 1]),
        "TrappingRate_p_57V.pkl": 2e8
        + 1e10 * points[:, 0]
        + 1e9 * np.abs(points[:, 1]),
        "TrappingRate_n_57V.pkl": 1e8
        + 1e10 * points[:, 0]
        + 1e9 * np.abs(points[:, 1]),
        "weightingfield/top/Potential_57V.pkl": points[:, 0] / 50e-4,
        "Conductive_57V.pkl": np.zeros(len(points)),
    }
    for name, values in stored.items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        metadata = {"dimension": 2}
        if name.startswith("weightingfield/"):
            metadata["cells_either_side"] = 0
            nodes = points - (0, x_axis[0])
        else:
            nodes = points
        path.write_bytes(
            pickle.dumps({"points": nodes, "values": values, "metadata": metadata})
        )
    (folder / "node.json").write_text(json.dumps({"axes": ["z", "x"]}))


@pytest.mark.parametrize("quantity", QUANTITIES)
def test_a_1d_lookup_outside_its_mesh_warns_and_returns_zero(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, quantity: str
) -> None:
    _solved(tmp_path, _axis_um())
    field = _field(tmp_path)

    assert getattr(field, quantity)(0.0, 0.0, 50.1) == 0.0
    assert re.search(
        r"device at 57 V.*outside its mesh along z.*0 to 50 um", caplog.text
    )


@pytest.mark.parametrize("quantity", QUANTITIES)
def test_a_2d_lookup_outside_the_convex_hull_warns_and_returns_zero(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, quantity: str
) -> None:
    _solved_2d_triangle(tmp_path)
    field = _field(tmp_path)

    # inside the ends of both axes, outside the triangle of the nodes: the
    # interpolator answers NaN there, which the lookup turns into an error
    assert getattr(field, quantity)(80.0, 0.0, 80.0) == 0.0
    assert re.search(r"device at 57 V.*80, 0, 80 um.*not a finite number", caplog.text)


@pytest.mark.parametrize("quantity", QUANTITIES)
def test_a_3d_lookup_outside_its_mesh_warns_and_returns_zero(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, quantity: str
) -> None:
    _solved_3d(tmp_path, uniform=False)
    field = _field(tmp_path)

    assert getattr(field, quantity)(50.0, 50.0, 100.1) == 0.0
    assert re.search(r"outside its mesh along z.*0 to 100 um", caplog.text)


@pytest.mark.parametrize("quantity", QUANTITIES)
def test_a_3d_lookup_of_a_uniform_quantity_outside_its_mesh_warns_and_returns_zero(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, quantity: str
) -> None:
    # the interpolator of a quantity that is all equal is a constant, which
    # would answer any position: the lookup checks the mesh itself
    _solved_3d(tmp_path, uniform=True)
    field = _field(tmp_path)

    assert getattr(field, quantity)(50.0, 50.0, 100.1) == 0.0
    assert re.search(r"outside its mesh along z.*0 to 100 um", caplog.text)


@pytest.mark.parametrize("quantity", QUANTITIES)
@pytest.mark.parametrize("where", [float("nan"), float("inf"), float("-inf")])
def test_a_lookup_at_a_non_finite_coordinate_warns_and_returns_zero(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, quantity: str, where: float
) -> None:
    _solved(tmp_path, _axis_um())
    field = _field(tmp_path)

    assert getattr(field, quantity)(0.0, 0.0, where) == 0.0
    assert re.search(r"device at 57 V.*is not finite", caplog.text)


def test_1d_and_3d_lookups_at_nonzero_endpoints_return_finite_values(
    tmp_path: Path,
) -> None:
    # 3.0 / 1e4 < 3.0 * 1e-4 in IEEE 754 float64; both endpoints must still succeed.
    assert 3.0 / 1e4 < 3.0 * 1e-4

    folder_1d = tmp_path / "1d"
    _solved(folder_1d, np.linspace(3.0, 53.0, 51))
    field_1d = _field(folder_1d)
    assert field_1d.get_doping(0.0, 0.0, 3.0) == pytest.approx(1.0e12, rel=1e-12)
    assert field_1d.get_trap_e(0.0, 0.0, 3.0) == pytest.approx(1.0e8, rel=1e-12)
    assert field_1d.get_trap_h(0.0, 0.0, 3.0) == pytest.approx(2.0e8, rel=1e-12)
    assert field_1d.get_doping(0.0, 0.0, 53.0) == pytest.approx(2.81e14, rel=1e-12)
    assert field_1d.get_trap_e(0.0, 0.0, 53.0) == pytest.approx(2.81e10, rel=1e-12)
    assert field_1d.get_trap_h(0.0, 0.0, 53.0) == pytest.approx(5.62e10, rel=1e-12)

    folder_3d = tmp_path / "3d"
    _solved_3d(folder_3d, uniform=False, axis_um=(3.0, 28.0, 53.0))
    field_3d = _field(folder_3d)
    assert field_3d.get_doping(3.0, 3.0, 3.0) == pytest.approx(1.3e12, rel=1e-12)
    assert field_3d.get_trap_e(3.0, 3.0, 3.0) == pytest.approx(4.0e8, rel=1e-12)
    assert field_3d.get_trap_h(3.0, 3.0, 3.0) == pytest.approx(4.0e8, rel=1e-12)
    assert field_3d.get_doping(53.0, 53.0, 53.0) == pytest.approx(6.3e12, rel=1e-12)
    assert field_3d.get_trap_e(53.0, 53.0, 53.0) == pytest.approx(5.4e9, rel=1e-12)
    assert field_3d.get_trap_h(53.0, 53.0, 53.0) == pytest.approx(5.4e9, rel=1e-12)


def test_folded_2d_lookup_at_periodic_boundary_does_not_fail(tmp_path: Path) -> None:
    _solved_2d_cell(tmp_path)
    field = DevsimField(
        "device",
        57,
        [{"name": "top"}],
        bounds={"x": (3.0, 103.0), "z": (0.0, 50.0)},
        field_directory=tmp_path,
        pitch={"x": 25.0},
        electrode_counts={"x": 4},
    )

    folded = field._in_the_cell(3.0 / 1e4, 0.0, 25.0 / 1e4)
    assert folded[1] > field.doping_ranges[1][1]

    assert field.get_doping(3.0, 0.0, 25.0) == pytest.approx(3.78e12, rel=1e-12)
    assert field.get_trap_e(3.0, 0.0, 25.0) == pytest.approx(1.278e8, rel=1e-12)
    assert field.get_trap_h(3.0, 0.0, 25.0) == pytest.approx(2.278e8, rel=1e-12)


def test_2d_and_3d_lookups_inside_mesh_return_expected_values(tmp_path: Path) -> None:
    folder_2d = tmp_path / "2d"
    _solved_2d_triangle(folder_2d)
    field_2d = _field(folder_2d)
    assert field_2d.get_doping(20.0, 0.0, 30.0) == pytest.approx(4.0e12, rel=1e-12)
    assert field_2d.get_trap_e(20.0, 0.0, 30.0) == pytest.approx(1.2e8, rel=1e-12)
    assert field_2d.get_trap_h(20.0, 0.0, 30.0) == pytest.approx(2.2e8, rel=1e-12)

    folder_3d = tmp_path / "3d"
    _solved_3d(folder_3d, uniform=False)
    field_3d = _field(folder_3d)
    assert field_3d.get_doping(25.0, 50.0, 40.0) == pytest.approx(5.0e12, rel=1e-12)
    assert field_3d.get_trap_e(25.0, 50.0, 40.0) == pytest.approx(4.1e9, rel=1e-12)
    assert field_3d.get_trap_h(25.0, 50.0, 40.0) == pytest.approx(4.1e9, rel=1e-12)


@pytest.mark.parametrize("uniform", [False, True])
@pytest.mark.parametrize("z_um", [100.000001, 100.001])
@pytest.mark.parametrize("quantity", QUANTITIES)
def test_a_3d_lookup_slightly_outside_its_mesh_warns_and_returns_zero(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    uniform: bool,
    z_um: float,
    quantity: str,
) -> None:
    _solved_3d(tmp_path, uniform=uniform)
    field = _field(tmp_path)

    assert getattr(field, quantity)(50.0, 50.0, z_um) == 0.0
    assert re.search(r"outside its mesh along z.*0 to 100 um", caplog.text)


def _in_axes(nodes_xz: tuple, axes: tuple[str, str]) -> tuple:
    """Nodes given as (x, z) in um, written in the order of `axes`."""
    return nodes_xz if axes == ("x", "z") else tuple((z, x) for x, z in nodes_xz)


# 55 / 1e4 is one ulp below 55 * 1e-4: the lookup at the node (55, 55) um of
# this thin triangle rounds just off its hull, where two hull edges meet. The
# old hull edge value 1e19 + 1 * (1000 - 1e19) lost the node value 1000 to 0.
# Listing the nodes in reverse turns the hull edges round.
@pytest.mark.parametrize("order", [(0, 1, 2), (2, 1, 0)])
@pytest.mark.parametrize("axes", [("x", "z"), ("z", "x")])
@pytest.mark.parametrize("ends, node", [(1e19, 1000.0), (1000.0, 1e19)])
@pytest.mark.parametrize("quantity", QUANTITIES)
def test_a_2d_lookup_rounded_off_the_hull_at_a_node_reads_that_node_exactly(
    tmp_path: Path,
    order: tuple[int, int, int],
    axes: tuple[str, str],
    ends: float,
    node: float,
    quantity: str,
) -> None:
    nodes_xz = ((50.0, 60.001), (55.0, 55.0), (60.0, 50.001))
    values = (ends, node, ends)
    _solved_2d_triangle(
        tmp_path,
        _in_axes(tuple(nodes_xz[i] for i in order), axes),
        axes,
        values=tuple(values[i] for i in order),
    )
    field = _field(tmp_path)

    assert getattr(field, quantity)(55.0, 0.0, 55.0) == node


# The hull edges (0, 0)-(0.01, -0.010000000001) cm and (0, 0)-(-0.01, 0.02) cm
# differ by 5.0e-49 cm^2 in exact squared distance, but float64 rounds their
# distances equal. Choosing between them by node number read 0.0 from the node
# (0, 0) instead of the 0.0005 of the exact nearest edge in three of the six
# node orders; rational arithmetic must pick the same edge every time.
_NEAR_TIE_NODES_XZ_CM = ((0.0, 0.0), (0.01, -0.010000000001), (-0.01, 0.02))
_NEAR_TIE_VALUES = (0.0, 1e19, 0.0)
_NEAR_TIE_QUERY_UM = (-1e-10, 0.0, -1e-10)


def _solved_2d_cm(
    folder: Path, nodes_cm: tuple, axes: tuple[str, str], values: tuple
) -> None:
    """A two-dimensional field at 57 V whose nodes are already saved in cm."""
    points = np.asarray(nodes_cm, dtype=float)
    column = np.array(values, dtype=float)
    stored = {
        "Potential_57V.pkl": np.zeros(len(points)),
        "NetDoping_0V.pkl": column,
        "TrappingRate_p_57V.pkl": column,
        "TrappingRate_n_57V.pkl": column,
        "weightingfield/top/Potential_57V.pkl": np.zeros(len(points)),
        "Conductive_57V.pkl": np.zeros(len(points)),
    }
    for name, data in stored.items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(
            pickle.dumps(
                {"points": points, "values": data, "metadata": {"dimension": 2}}
            )
        )
    (folder / "node.json").write_text(json.dumps({"axes": list(axes)}))


@pytest.mark.parametrize(
    "shift_cm, expected",
    [(0.0, 0.00050000037949929), (0.03125, 0.0004999467616096435)],
)
@pytest.mark.parametrize("quantity", QUANTITIES)
def test_a_2d_lookup_where_float64_distances_tie_takes_the_exact_nearest_hull_edge(
    tmp_path: Path, shift_cm: float, expected: float, quantity: str
) -> None:
    nodes_xz = np.asarray(_NEAR_TIE_NODES_XZ_CM) + shift_cm
    query = tuple(coordinate + shift_cm * 1e4 for coordinate in _NEAR_TIE_QUERY_UM)
    hexes = set()
    for order in permutations(range(3)):
        folder = tmp_path / "".join(map(str, order))
        _solved_2d_cm(
            folder,
            tuple(tuple(nodes_xz[index]) for index in order),
            ("x", "z"),
            tuple(_NEAR_TIE_VALUES[index] for index in order),
        )
        value = getattr(_field(folder), quantity)(*query)
        assert value == pytest.approx(expected, rel=1e-12, abs=0)
        hexes.add(value.hex())
    assert len(hexes) == 1


# A direct hull query at an extreme finite position overflows the projection
# distance to infinity; it must return the NaN of interpolate_2d, not index an
# empty array.
def test_a_direct_hull_lookup_at_extreme_finite_coordinates_returns_nan() -> None:
    data = {"points": ((0.0, 0.0), (2.0, 2.0), (1.0, 3.0)), "values": (1.0, 2.0, 3.0)}
    largest = np.finfo(np.float64).max

    assert np.isnan(interpolate_2d_on_hull(data)(largest, -largest))
    assert np.isnan(interpolate_2d(data)(largest, -largest))


def test_direct_hull_lookup_keeps_nan_on_the_nearest_edge():
    # Approach the edge between the second and fourth nodes from outside.
    # The nearby edge between the first and second nodes has only finite values.
    points = np.array([(0.0, 0.0), (0.01, 0.0), (0.0, 0.01), (0.011, 0.011)])
    along = np.array([0.001, 0.011]) / np.hypot(0.001, 0.011)
    outward = np.array([along[1], -along[0]])
    place = points[1] + 5e-15 * along + 1e-15 * outward
    at = interpolate_2d_on_hull({"points": points, "values": [1.0, 2.0, 3.0, np.nan]})
    assert np.isnan(at(*place))


# The long edge (3, 4)-(53, 55) um of this thin triangle, saved in cm, rounds
# partly off the hull: none of 1001 points along it is refused.
@pytest.mark.parametrize("axes", [("x", "z"), ("z", "x")])
@pytest.mark.parametrize("linear", [False, True])
@pytest.mark.parametrize("quantity", QUANTITIES)
def test_2d_lookups_along_the_long_edge_of_a_thin_triangle_are_read(
    tmp_path: Path, axes: tuple[str, str], linear: bool, quantity: str
) -> None:
    nodes_xz = ((3.0, 4.0), (53.0, 55.0), (53.001, 55.0))
    values = [1e12 + 1e15 * z * 1e-4 if linear else 7e14 for _, z in nodes_xz]
    _solved_2d_triangle(tmp_path, _in_axes(nodes_xz, axes), axes, values=tuple(values))
    field = _field(tmp_path)
    read = getattr(field, quantity)

    # an end inside the triangle keeps the barycentric rounding of SciPy
    rounding = 1e-15 if linear else 0.0
    assert read(3.0, 0.0, 4.0) == pytest.approx(values[0], rel=rounding, abs=0)
    assert read(53.0, 0.0, 55.0) == pytest.approx(values[1], rel=rounding, abs=0)
    for n in range(1001):
        x, z = (3000 + 50 * n) / 1000, (4000 + 51 * n) / 1000
        expected = 1e12 + 1e15 * z * 1e-4 if linear else 7e14
        assert read(x, 0.0, z) == pytest.approx(expected, rel=1e-9, abs=0)


# (5e-11, 0, 50) um lies inside the triangle (0, 0), (100, 0), (0, 1e-4) um in
# (z, x), 5e-15 cm from its hull edge x = 0: it keeps the value 5e12 of the
# triangle, not the value 0 on that edge.
@pytest.mark.parametrize("quantity", QUANTITIES)
def test_a_2d_lookup_inside_a_triangle_near_the_hull_keeps_its_linear_value(
    tmp_path: Path, quantity: str
) -> None:
    _solved_2d_triangle(
        tmp_path, ((0.0, 0.0), (100.0, 0.0), (0.0, 1e-4)), values=(0.0, 0.0, 1e19)
    )
    field = _field(tmp_path)

    value = getattr(field, quantity)(5e-11, 0.0, 50.0)
    assert value == pytest.approx(5e12, rel=1e-9, abs=0)


@pytest.mark.parametrize("quantity", QUANTITIES)
@pytest.mark.parametrize("where", [float("nan"), float("inf"), float("-inf")])
def test_a_2d_lookup_at_a_non_finite_coordinate_warns_and_returns_zero(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, quantity: str, where: float
) -> None:
    _solved_2d_triangle(tmp_path)
    field = _field(tmp_path)

    assert getattr(field, quantity)(20.0, 0.0, where) == 0.0
    assert re.search(r"device at 57 V.*is not finite", caplog.text)


# Both finite-difference samples miss this triangle near its sharp corner.
def test_the_electric_field_in_a_sharp_corner_uses_the_triangle_slope(
    tmp_path: Path,
) -> None:
    _solved_2d_triangle(
        tmp_path, ((0.0, 0.0), (100.0, 100.0), (200.0, 100.0)), potential_per_x_cm=1e5
    )
    field = _field(tmp_path)

    e_x, e_y, e_z = field.get_e_field(1e-10, 0.0, 1.5e-10)

    assert (e_x, e_y, e_z) == pytest.approx((-1e5, 0.0, 0.0))


def test_scalar_1d_interpolation_matches_scipy_and_keeps_array_access():
    nodes = [0.85, 0.0, 0.3, 1.0, 0.7]
    values = np.cos(nodes)
    fast = interpolate_1d({"points": nodes, "values": values})
    reference = interp1d(nodes, values)
    queries = np.linspace(0.0, 1.0, 101)
    np.testing.assert_array_equal(fast.x, reference.x)
    np.testing.assert_array_equal(fast.y, reference.y)
    np.testing.assert_array_equal(fast(queries), reference(queries))
    np.testing.assert_allclose(
        [fast(float(q)) for q in queries], reference(queries), atol=1e-12, rtol=0
    )
    with pytest.raises(ValueError):
        fast(1.001)


@pytest.mark.parametrize("mesh", ["coplanar", "mixed", "irregular"])
def test_scalar_2d_interpolation_matches_scipy(mesh):
    rng = np.random.default_rng(8084)
    points = np.array(list(product([0.0, 0.25, 0.5, 1.0], [0.0, 0.5, 1.0])))
    if mesh == "irregular":
        points = np.concatenate((points, rng.random((40, 2))))
    x, y = points.T
    values = x**2 + 2 * y if mesh == "coplanar" else np.cos(2 * x - y)
    triangles = Delaunay(points)
    fast = interpolate_2d({"points": points, "values": values}, triangles=triangles)
    reference = LinearNDInterpolator(triangles, values)
    queries = np.concatenate((points, rng.random((400, 2)), [[0.4, 1.2]]))
    expected = reference(queries)
    np.testing.assert_allclose(
        [fast(*map(float, q)) for q in queries], expected, atol=1e-12, rtol=0
    )
    np.testing.assert_allclose(fast(*queries.T), expected, atol=0, rtol=0)


@pytest.mark.parametrize("nonuniform", [False, True])
def test_scalar_3d_interpolation_matches_scipy(nonuniform):
    rng = np.random.default_rng(901)
    xs = np.array([0.0, 0.125, 0.5, 1.0] if nonuniform else [0.0, 0.25, 0.5, 0.75, 1.0])
    ys, zs = np.linspace(0.0, 1.0, 6), np.linspace(0.0, 1.0, 7)
    points = np.array(list(product(xs, ys, zs)))
    grid = rng.uniform(-1.0, 1.0, (len(xs), len(ys), len(zs)))
    ref = RegularGridInterpolator((xs, ys, zs), grid)
    fast = interpolate_3d({"points": points, "values": grid.ravel()})
    queries = np.concatenate((points, rng.random((400, 3))))
    expected = ref(queries)
    np.testing.assert_allclose(
        [fast(*map(float, q)) for q in queries], expected, atol=1e-12, rtol=0
    )
    np.testing.assert_allclose(fast(*queries.T), expected, atol=0, rtol=0)

    double = interpolate_3d(
        {"points": points, "values": 2 * grid.ravel()}, locator=fast.locator
    )
    assert double.locator is fast.locator
    first, second = (0.15, 0.08, 0.07), (0.151, 0.08, 0.07)
    assert double(*first) == pytest.approx(2 * fast(*first), abs=1e-12, rel=0.0)
    assert double(*second) == pytest.approx(2 * float(ref(second)), abs=1e-12, rel=0.0)

    with pytest.raises(ValueError, match="out of bounds"):
        fast(0.0, 0.0, -1e-10)


@pytest.mark.parametrize("dimension", [2, 3])
def test_cell_derivative_matches_differences_confined_to_the_cell(dimension):
    axis = [0.0, 0.5, 1.0]
    points = np.array(list(product(axis, repeat=dimension)))
    shape = (3,) * dimension
    values = np.random.default_rng(1902).uniform(-1, 1, shape)
    data = {"points": points, "values": values.ravel()}
    if dimension == 2:
        fast = interpolate_2d(data)
        slow = LinearNDInterpolator(points, values.ravel())
    else:
        fast = interpolate_3d(data)
        regular = RegularGridInterpolator((axis,) * dimension, values)

        def slow(*place):
            return regular(place)

    ranges = [(0.0, 1.0)] * dimension
    inside = (0.17, 0.31, 0.27)[:dimension]
    for place in (inside, (0.499999, *inside[1:]), (0.500001, *inside[1:])):
        offsets = 1e-7 * np.eye(dimension)
        expected = [(slow(*(place + h)) - slow(*(place - h))) / 2e-7 for h in offsets]
        np.testing.assert_allclose(
            gradient(fast, place, ranges, cell_gradient=fast.cell_gradient),
            expected,
            rtol=0.0,
            atol=5e-9,
        )


def test_3d_exact_nodes_return_exact_stored_values_at_high_dynamic_range():
    width = 0.0019
    points = np.array(list(product([0.0, width], repeat=3)))
    base = np.where(points[:, 0] == 0.0, 1e19, 0.0)
    for extra in (0.0, 1e18):
        values = base.copy()
        values[1] += extra
        fast = interpolate_3d({"points": points, "values": values})
        ref = RegularGridInterpolator(([0.0, width],) * 3, values.reshape(2, 2, 2))
        for point, expected in zip(points, values):
            assert fast(*point) == expected
            assert fast(*point) == float(ref(point).item())


def test_2d_coplanar_dropped_vertices_match_array_triangulation():
    points = np.array(list(product([0.0, 1e-14, 1.0], [0.0, 0.5, 1.0])))
    values = np.array([float(x == 1e-14) for x, _ in points])
    fast = interpolate_2d({"points": points, "values": values})
    query = (1e-14, 0.25)
    assert fast(*query) == float(fast(np.array([query[0]]), np.array([query[1]])))
    array_result = fast(np.array([query[0], 0.5]), np.array([query[1], 0.5]))
    assert fast(*query) == float(array_result[0])


def test_gradient_accepts_ulp_rounding_at_periodic_boundary_consistently():
    low = 3.0e-4
    high = float(np.nextafter(low + 25.0e-4, -np.inf))
    value = low + 25.0e-4
    assert value > high
    grad = gradient(lambda z, x: 57.0 * z / 0.005, [0.0025, value], [(0.0, 0.005), (low, high)])
    assert grad[0] == pytest.approx(57.0 / 0.005, rel=1e-12, abs=0)
    assert grad[1] == pytest.approx(0.0, abs=1e-12)


def test_gradient_rejects_nan_coordinate():
    with pytest.raises(OutOfMeshError, match="outside the mesh"):
        gradient(lambda z: -200.0 * z, [float("nan")], [(0.0, 0.005)])


def test_2d_interpolation_defers_and_reuses_array_interpolator():
    points = np.array([[0.0, 0.0], [1.0, 0.0], [0.0, 1.0], [1.0, 1.0], [0.4, 0.6]])
    values_a = np.array([1.0, 2.0, 4.0, 5.0, 3.2])
    values_b = 3.0 * values_a + 1.0
    tri = Delaunay(points)
    ref_a = LinearNDInterpolator(tri, values_a)
    ref_b = LinearNDInterpolator(tri, values_b)

    built = []

    def counting_nd(mesh, vals):
        obj = LinearNDInterpolator(mesh, vals)
        built.append(obj)
        return obj

    with mock.patch.object(interpolation_module, "LinearNDInterpolator", counting_nd):
        interp_a = interpolate_2d({"points": points, "values": values_a}, triangles=tri)
        interp_b = interpolate_2d_on_hull(
            {"points": points, "values": values_b}, triangles=tri
        )
        assert len(built) == 0

        # Scalar lookups (node, interior, out-of-bounds, NaN) and cell_gradient do not build it.
        for x, y in [(0.0, 0.0), (0.25, 0.25), (2.0, 2.0), (float("nan"), 0.5)]:
            scalar = interp_a(x, y)
            expected = float(ref_a(x, y))
            if np.isnan(expected):
                assert np.isnan(scalar)
            else:
                assert scalar == pytest.approx(expected, rel=0.0, abs=1e-12)
        _ = interp_a.cell_gradient(0.25, 0.25)
        _ = interp_b(0.25, 0.25)
        assert len(built) == 0

        # First array query builds once and matches bit-for-bit (including out-of-bounds NaN).
        qx = np.array([0.0, 0.25, 0.4, 2.0, float("nan")])
        qy = np.array([0.0, 0.25, 0.6, 2.0, 0.5])
        first = interp_a(qx, qy)
        np.testing.assert_array_equal(first, ref_a(qx, qy))
        assert len(built) == 1

        # Second array query reuses the instance-local interpolator.
        second = interp_a(qx[:3], qy[:3])
        np.testing.assert_array_equal(second, ref_a(qx[:3], qy[:3]))
        assert len(built) == 1

        # A distinct interpolator instance builds its own LinearNDInterpolator without cross-talk.
        other = interp_b(qx, qy)
        np.testing.assert_array_equal(other, ref_b(qx, qy))
        assert len(built) == 2

        # Mismatched length still fails eagerly at construction time.
        with pytest.raises(ValueError, match="different number of values and points"):
            interpolate_2d({"points": points, "values": values_a[:-1]}, triangles=tri)
        with pytest.raises(ValueError, match="different number of values and points"):
            interpolate_2d(
                {"points": points, "values": np.append(values_a, 9.0)}, triangles=tri
            )
        # Non-1D values preserve eager construction and validation.
        vec = np.column_stack([values_a, values_b])
        vec_interp = interpolate_2d({"points": points, "values": vec}, triangles=tri)
        assert len(built) == 3
        np.testing.assert_array_equal(
            vec_interp(0.25, 0.25), LinearNDInterpolator(tri, vec)(0.25, 0.25)
        )
        with pytest.raises(ValueError, match="different number of values and points"):
            interpolate_2d({"points": points, "values": vec[:-1]}, triangles=tri)

        # SolverTriangles path stays independent of LinearNDInterpolator.
        solver_tri = SolverTriangles(points, tri.simplices)
        solver_interp = interpolate_2d(
            {"points": points, "values": values_a}, triangles=solver_tri
        )
        np.testing.assert_allclose(
            solver_interp(qx[:3], qy[:3]), ref_a(qx[:3], qy[:3]), atol=1e-12
        )
        assert len(built) == 3

        # Non-contiguous 1D views snapshot at construction (matching SciPy),
        # while contiguous views keep SciPy's shared-buffer behavior.
        strided = np.arange(10.0)[::2]
        interp_strided = interpolate_2d(
            {"points": points, "values": strided}, triangles=tri
        )
        strided += 10.0
        assert interp_strided(0.25, 0.25) == pytest.approx(
            float(interp_strided(np.array([0.25]), np.array([0.25])))
        )
        contig = np.arange(5.0)
        interp_contig = interpolate_2d(
            {"points": points, "values": contig}, triangles=tri
        )
        contig += 10.0
        assert float(
            interp_contig(np.array([0.25]), np.array([0.25]))
        ) == pytest.approx(float(LinearNDInterpolator(tri, contig)(0.25, 0.25)))

        # In-place reshape of a contiguous source array does not break lazy array queries.
        reshaped = np.arange(4.0)
        inc_pts = np.array([[0.0, 0.0], [1.0, 0.0], [0.0, 1.0], [0.2, 0.2]])
        interp_reshaped = interpolate_2d({"points": inc_pts, "values": reshaped})
        reshaped.shape = (2, 2)
        assert float(interp_reshaped([0.25], [0.25])) == pytest.approx(2.75)

        # Joggled collinear or near-collinear (including large-offset) external Delaunay
        # still raises QhullError at construction.
        for collinear in (
            np.column_stack((np.arange(4.0), [0.0, 1.0, 2.0, 3.0])),
            np.column_stack((np.arange(4.0), [0.0, 1.0, 2.0, 3.0 + 1e-15])),
            np.column_stack((np.arange(4.0), [0.0, 0.1, 0.2, 0.3])),
            1e7 + np.array([[0.0, 0.0], [1.0, 1.0], [2.0, 2.0], [3.0, 3.00000006]]),
        ):
            joggled = Delaunay(collinear, qhull_options="QJ")
            with pytest.raises(QhullError):
                interpolate_2d(
                    {"points": collinear, "values": np.arange(4.0)}, triangles=joggled
                )
            with pytest.raises(QhullError):
                interpolate_2d_on_hull(
                    {"points": collinear, "values": np.arange(4.0)}, triangles=joggled
                )

        # Incremental Delaunay preserves eager construction so later add_points matches baseline.
        inc_tri = Delaunay(inc_pts, incremental=True)
        interp_inc = interpolate_2d(
            {"points": inc_pts, "values": np.arange(4.0)}, triangles=inc_tri
        )
        inc_tri.add_points([[0.7, 0.1]])
        assert float(interp_inc([0.25], [0.25])) == pytest.approx(2.75)

        # Unsupported triangle objects still fail through SciPy's original validation.
        with pytest.raises(TypeError):
            interpolate_2d({"points": points, "values": values_a}, triangles=object())
        with pytest.raises(TypeError):
            interpolate_2d(
                {"points": points, "values": values_a},
                triangles=SimpleNamespace(points=points),
            )


def test_2d_devsim_field_load_avoids_eager_array_triangulations(tmp_path: Path):
    same_dir = tmp_path / "same_mesh"
    same_dir.mkdir()
    _solved_2d_triangle(same_dir)

    diff_dir = tmp_path / "diff_mesh"
    diff_dir.mkdir()
    _solved_2d_triangle(diff_dir)
    alt_points = np.array([(0.0, 0.0), (100.0, 0.0), (0.0, 100.0), (25.0, 25.0)]) * 1e-4
    (diff_dir / "NetDoping_0V.pkl").write_bytes(
        pickle.dumps(
            {
                "points": alt_points,
                "values": np.full(len(alt_points), 1e12),
                "metadata": {"dimension": 2},
            }
        )
    )

    nd_calls = []
    tri_calls = []

    def count_nd(mesh, vals):
        obj = LinearNDInterpolator(mesh, vals)
        nd_calls.append(obj)
        return obj

    def count_delaunay(pts):
        tri = Delaunay(pts)
        tri_calls.append(tri)
        return tri

    with (
        mock.patch.object(devsim_field_module, "Delaunay", count_delaunay),
        mock.patch.object(interpolation_module, "Delaunay", count_delaunay),
        mock.patch.object(interpolation_module, "LinearNDInterpolator", count_nd),
    ):
        same = _field(same_dir)
        assert len(tri_calls) == 1
        assert len(nd_calls) == 0
        _ = same.get_e_field(10.0, 0.0, 10.0)
        _ = same.get_doping(10.0, 0.0, 10.0)
        _ = same.get_trap_e(10.0, 0.0, 10.0)
        _ = same.get_trap_h(10.0, 0.0, 10.0)
        _ = same.get_w_p(10.0, 0.0, 10.0, 0)
        assert len(nd_calls) == 0

        # Different doping mesh still builds its own independent Delaunay triangulation.
        tri_calls.clear()
        diff = _field(diff_dir)
        assert len(tri_calls) == 2
        assert len(nd_calls) == 0
        assert diff.get_doping(10.0, 0.0, 10.0) == pytest.approx(1e12)
