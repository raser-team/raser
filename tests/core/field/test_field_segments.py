import pickle
from itertools import product
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from raser.core.current.cal_current import CalCurrent
from raser.core.current.drift import Drifted, induced_charges
from raser.core.device.geometry import OutsideSection, Placement
from raser.core.field.devsim_field import DevsimField
from raser.core.field.gradient import OutOfMeshError
from raser.core.model.constants import ELEMENTARY_CHARGE_C


def _field(tmp_path: Path, points, values, axes=("x", "z"), *, row=None) -> DevsimField:
    field = object.__new__(DevsimField)
    field.axes = axes
    field.read_out_contact = []
    if row is not None:  # the keys of a row of equal electrodes
        field.read_out_contact = [{"name": "strip"}]
        field.bounds, field.pitch, field.electrode_counts = row
    path = tmp_path / "potential.pkl"
    path.write_bytes(
        pickle.dumps(
            dict(
                points=np.array(points) * 1e-4,
                values=values,
                metadata={"dimension": len(axes)},
            )
        )
    )
    field.set_potential(path)
    return field


def test_triangles_clip_a_segment_and_use_the_field_of_each_piece(
    tmp_path: Path,
) -> None:
    # Both triangles share the vertical edge; potentials are affine within each.
    field = _field(tmp_path, [(0, 0), (0, 1), (-2, 0.5), (3, 0.5)], [0, 1, 2.5, 6.5])
    start, end = (-3, 0, 0.5), (4, 0, 0.5)
    segments = np.array([(a, b, *e) for a, b, e, _ in field.field_segments(start, end)])
    assert segments == pytest.approx(
        np.array([[1 / 7, 3 / 7, 1e4, 0, -1e4], [3 / 7, 6 / 7, -2e4, 0, -1e4]])
    )
    reverse = np.array(
        [(1 - b, 1 - a, *e) for a, b, e, _ in field.field_segments(end, start)]
    )
    assert reverse[::-1] == pytest.approx(segments)
    # a triangle has one field: both ends of each piece carry the same vector
    assert all(first is last for _, _, first, last in field.field_segments(start, end))


def test_interval_fields_at_a_knot_and_on_both_sides(tmp_path: Path) -> None:
    field = _field(tmp_path, [2, 0, 1], [4, 0, 1], ("z",))
    for start, end in [(-1, 3), (3, -1)]:
        pieces = list(field.field_segments((0, 0, start), (0, 0, end)))
        assert len(pieces) == 2
        integral = sum(e[2] * (b - a) * (end - start) / 1e4 for a, b, e, _ in pieces)
        assert integral == pytest.approx(-4 if end > start else 4)
        for a, b, e, _ in pieces:
            for fraction in (0.01, 0.5, 0.99):
                z = start + (end - start) * (a + fraction * (b - a))
                assert field.get_e_field(0, 0, z) == tuple(e)
                assert e[2] == pytest.approx(-1e4 if z < 1 else -3e4)
    for z, expected in [(0, -1e4), (1, -3e4), (2 + 1e-12, -3e4)]:
        assert field.get_e_field(0, 0, z)[2] == pytest.approx(expected)
    with pytest.raises(OutOfMeshError):
        field.get_e_field(0, 0, 2 + 1e-10)


def test_triangle_fields_up_to_the_shared_edge_and_hull(tmp_path: Path) -> None:
    field = _field(tmp_path, [(0, 0), (0, 1), (-2, 0.5), (3, 0.5)], [0, 1, 2.5, 6.5])
    for x, expected in [(-0.01, 1e4), (0.01, -2e4), (0.75, -2e4)]:
        ((_, _, e, _),) = field.field_segments((x, 0, 0.49), (x, 0, 0.51))
        assert field.get_e_field(x, 0, 0.5) == tuple(e)
        assert e == pytest.approx((expected, 0, -1e4))
    for x, z in [(0, 0), (0, 0.5), (0, 1), (-2, 0.5), (1.5, 0.75)]:
        ex, ey, ez = field.get_e_field(x, 0, z)
        assert min(abs(ex - 1e4), abs(ex + 2e4)) < 1e-10
        assert (ey, ez) == pytest.approx((0, -1e4))
    with pytest.raises(OutOfMeshError):
        field.get_e_field(3.001, 0, 0.5)


def test_rounded_hull_vertex_uses_the_adjacent_triangle(tmp_path: Path) -> None:
    points = [(50, 60.001), (55, 55), (60, 50.001)]
    field = _field(tmp_path, points, [x for x, _ in points])
    assert field.get_e_field(55, 0, 55) == pytest.approx((-1e4, 0, 0), abs=1e-7)


def test_nonplanar_rectangle_uses_the_original_diagonal(tmp_path: Path) -> None:
    points = list(product((0, 1), repeat=2))
    field = _field(tmp_path, points, [x * z for x, z in points])
    # Approach both possible diagonals. Each short segment stays in its triangle.
    for x, z in [(0.49, 0.5), (0.51, 0.5), (0.8, 0.2 + 0.01)]:
        p = np.array([x, 0, z])
        step = np.array([0.001, 0, 0.002])
        ((_, _, e, _),) = field.field_segments(p - step, p + step)
        assert field.get_e_field(*p) == tuple(e)
        assert np.dot(e, 2 * step / 1e4) == pytest.approx(
            field.get_potential(*(p - step)) - field.get_potential(*(p + step))
        )
        assert not np.allclose(e, (-1e4 * z, 0, -1e4 * x))


def test_3d_point_field_uses_the_trilinear_potential(tmp_path: Path) -> None:
    points = list(product((0, 1, 2), (0, 1), (0, 1)))
    # Inside each box psi = interpolated(x^2) + xyz, coordinates in um.
    field = _field(
        tmp_path, points, [x * x + x * y * z for x, y, z in points], ("x", "y", "z")
    )
    for x in (0, 0.99, 1, 1.01, 2):
        y, z = 0.3, 0.7
        slope = 1 if x < 1 else 3
        assert field.get_e_field(x, y, z) == pytest.approx(
            -1e4 * np.array([slope + y * z, x * z, x * y])
        )
    start, end = np.array([0.43, 0.31, 0.75]), np.array([0.44, 0.32, 0.76])
    ((_, _, e, _),) = field.field_segments(start, end)
    assert not np.allclose(e, field.get_e_field(*((start + end) / 2)))
    mesh = field._simplex_field.mesh
    cell = mesh.find_simplex((start + end) / 2e4)
    vertices = mesh.simplices[cell]
    assert np.diff(mesh.points[vertices], axis=0) @ e == pytest.approx(
        -np.diff(field.potential_values[vertices])
    )


@pytest.mark.parametrize(
    "invalid, error", [(np.nan, ValueError), (np.inf, OverflowError)]
)
def test_a_planar_segment_still_checks_the_unused_coordinate(tmp_path, invalid, error):
    field = _field(tmp_path, [(0, 0), (0, 1), (1, 0)], [0, 1, 2])
    start, end = (0.1, 0, 0.25), (0.5, 0, 0.25)
    ((low, high, vector, _),) = field.field_segments(start, end)
    assert (low, high, *vector) == pytest.approx((0, 1, -2e4, 0, -1e4))
    with pytest.raises(error):
        list(field.field_segments(start, (end[0], invalid, end[2])))


def test_periodic_segment_keeps_each_side_of_a_pitch_boundary(tmp_path: Path) -> None:
    field = _field(
        tmp_path,
        [(x, z) for x in (0, 5, 10) for z in (0, 2)],
        [0, 0, 5, 5, 15, 15],
        row=({"x": (0, 20)}, {"x": 10}, {"x": 2}),
    )

    pieces = list(field.field_segments((9.9, 0, 1), (10.1, 0, 1)))
    assert np.array([(a, b, *e) for a, b, e, _ in pieces]) == pytest.approx(
        np.array([[0, 0.5, -2e4, 0, 0], [0.5, 1, -1e4, 0, 0]])
    )
    for x, piece in [(9.99, 0), (10.0, 1), (10.01, 1)]:
        assert field.get_e_field(x, 0, 1) == tuple(pieces[piece][2])


def test_a_periodic_segment_moves_a_copy_of_its_given_start(tmp_path: Path) -> None:
    # Backwards from 10.1 um, the first piece starts at the given start and is
    # moved one pitch back into the stored cell; the second piece is still
    # rebuilt from the start where it was given.
    field = _field(
        tmp_path,
        [(x, z) for x in (0, 5, 10) for z in (0, 2)],
        [0, 0, 5, 5, 15, 15],
        row=({"x": (0, 20)}, {"x": 10}, {"x": 2}),
    )
    start, end = np.array((10.1, 0.0, 1.0)), np.array((9.9, 0.0, 1.0))
    pieces = list(field.field_segments(start, end))
    assert [(a, b) for a, b, _, _ in pieces] == [(0.0, 0.5), (0.5, 1.0)]
    assert tuple(pieces[0][2]) == field.get_e_field(10.05, 0, 1) == (-1e4, 0.0, 0.0)
    assert tuple(pieces[1][3]) == field.get_e_field(9.9, 0, 1) == (-2e4, 0.0, 0.0)


def test_point_and_segment_queries_read_through_one_placement(tmp_path: Path) -> None:
    # the field of the two triangles, seen in a mirror at x = 10 um of the device
    field = _field(tmp_path, [(0, 0), (0, 1), (-2, 0.5), (3, 0.5)], [0, 1, 2.5, 6.5])
    field.placement = Placement(
        ("x", "z"),
        reference_um=(10.0, 0.0, 0.0),
        mirrored=("x",),
        valid_um=(("x", 7.0, 12.0),),
    )
    # a short segment inside the right-hand triangle, 1.5 to 1.0 um in the section
    start, end = np.array((8.5, 0.0, 0.4)), np.array((9.0, 0.0, 0.6))
    ((low, high, vector, _),) = field.field_segments(start, end)
    assert (low, high) == (0.0, 1.0)

    at_the_middle = field.get_e_field(*(start + end) / 2)
    assert vector == pytest.approx(at_the_middle, rel=1e-9, abs=1e-6)
    # in the section the field is (-2, -1) V/um; the mirror flips x alone
    assert vector == pytest.approx((2e4, 0.0, -1e4), rel=1e-9, abs=1e-6)
    drop = field.get_potential(*start) - field.get_potential(*end)
    assert np.dot(vector, (end - start) * 1e-4) == pytest.approx(drop, rel=1e-9, abs=0)

    with pytest.raises(OutsideSection):
        field.get_potential(13.0, 0.0, 0.5)
    with pytest.raises(OutsideSection):
        list(field.field_segments(start, (13.0, 0.0, 0.5)))


def test_a_weighting_potential_moved_to_another_electrode_is_covered_at_the_point(
    tmp_path: Path,
) -> None:
    # the section holds the electrode of the cell at x = 0..10 um; the placement
    # holds between x = 40 and 60 um, where the electrodes 40 and 50 um along are
    field = _field(
        tmp_path,
        [(x, z) for x in (0, 10) for z in (0, 2)],
        [0, 1, 0, 1],
    )
    field.placement = Placement(("x", "z"), valid_um=(("x", 40.0, 60.0),))
    field.read_out_contact, field.cells_either_side = [{"name": "strip"}], 0
    field.electrode_counts = {}
    field._weighting_ranges_list = [[(-100e-4, 100e-4), (0.0, 2e-4)]]
    field.WeightingPotential = [lambda x, z: 0.5 + 40.0 * x]
    path = np.array([(45.0, 0.0, 1.0, 0.0), (47.0, 0.0, 1.0, 1e-9)])

    # 40 um along: the potential is read at x = 5 and 7 um, outside the range
    charge = induced_charges(path, 1.0, field, 0, offset=(40.0, 0.0))

    assert charge.sum() / 1.602176634e-19 == pytest.approx(40.0 * 2e-4, rel=1e-9, abs=0)
    # a point outside is named as it is, not as moved to the electrode
    outside = np.array([(65.0, 3.0, 1.0, 0.0), (66.0, 3.0, 1.0, 1e-9)])
    with pytest.raises(OutsideSection, match=r"x, y, z = 65, 3, 1 um"):
        induced_charges(outside, 1.0, field, 0, offset=(40.0, 0.0))


@pytest.mark.parametrize("x, number, moved", [(5.0, 0, -10.0), (15.0, 1, 0.0)])
def test_the_strips_of_a_mirrored_section_are_moved_from_where_it_holds_one(
    x: float, number: int, moved: float
) -> None:
    # two strips at a pitch of 10 um; the section holds one at u = 0..10 um and
    # u = 20 - x, so that it sits on the second strip of the device
    field = object.__new__(DevsimField)
    field.read_out_contact = [{"name": "top"}]
    field.cells_either_side = 0
    field.placement = Placement(("x", "z"), reference_um=(20.0, 0.0, 0.0), mirrored=("x",))
    field.axes = ("x", "z")
    field._weighting_ranges_list = [[(0.0, 10e-4), (0.0, 10e-4)]]
    field.WeightingPotential = [lambda u, z: 1.0 - z / 10e-4]
    current = object.__new__(CalCurrent)
    current.read_out_contact = field.read_out_contact
    device = SimpleNamespace(l_x=20.0, p_x=10.0, x_ele_num=2, l_y=10.0, p_y=10.0, y_ele_num=1)

    ((found, in_field, offset),) = current.electrodes_near(x, 5.0, device, field)

    assert found == number
    assert offset == pytest.approx((moved, 0.0))
    assert field.get_w_p(x, 5.0, 2.0, in_field, offset) == pytest.approx(0.8)
    assert field.get_w_p(x, 5.0, 8.0, in_field, offset) == pytest.approx(0.2)
    path = np.array([(x, 5.0, 2.0, 0.0), (x, 5.0, 8.0, 1e-9)])
    charge = induced_charges(path, 1.0, field, in_field, offset).sum()
    assert charge / ELEMENTARY_CHARGE_C == pytest.approx(-0.6, rel=1e-9, abs=0)
    current.read_ele_num = 2
    current.t_start, current.t_end = 0.0, 1e-9
    current.n_bin, current.t_bin = 2, 0.5e-9
    rows = current.binned_sparse(device, field, Drifted([1.0], [path], ["collected"], [None]))
    assert list(rows) == [number]
    assert rows[number] * current.t_bin / ELEMENTARY_CHARGE_C == pytest.approx([0, -0.3, -0.3, 0])


@pytest.mark.parametrize(
    "contacts, i, offset, name",
    [
        # listed electrodes, each with its own potential
        (("C05", "C06"), 0, (0.0, 0.0), "C05"),
        (("C05", "C06"), 1, (0.0, 0.0), "C06"),
        # one listed electrode for three strips of 10 um: number 0 of the field
        (("top",), 0, (0.0, 0.0), "top1"),
        (("top",), 0, (20.0, 0.0), "top3"),
    ],
)
def test_a_point_without_weighting_potential_names_the_electrode(
    contacts: tuple[str, ...], i: int, offset: tuple[float, float], name: str
) -> None:
    field = object.__new__(DevsimField)
    field.read_out_contact = [{"name": contact} for contact in contacts]
    field.cells_either_side = 0
    field.pitch, field.electrode_counts = {"x": 10.0}, {"x": 3, "y": 1}
    field.bounds = {"x": (0.0, 30.0), "y": (0.0, 20.0)}
    field.placement = Placement(("x", "z"), valid_um=(("x", 300.0, 500.0),))

    with pytest.raises(OutsideSection, match=f"weighting potential of {name}: x, y, z = 501, 10, 2 um"):
        field.get_w_p(501.0, 10.0, 2.0, i, offset)


@pytest.mark.parametrize("bounds", [{}, {"x": (None, 30.0)}, {"x": (0.0, None)}])
def test_a_row_the_bounds_do_not_place_names_its_contact_and_the_shift(
    bounds: dict,
) -> None:
    field = object.__new__(DevsimField)
    field.read_out_contact = [{"name": "top"}]
    field.cells_either_side = 0
    field.pitch, field.electrode_counts = {"x": 10.0}, {"x": 3, "y": 1}
    field.bounds = bounds
    field.placement = Placement(("x", "z"), valid_um=(("x", 300.0, 500.0),))

    with pytest.raises(
        OutsideSection,
        match=r"weighting potential of top moved by \(20\.0, 0\.0\) um: x, y, z = 501, 10, 2 um",
    ):
        field.get_w_p(501.0, 10.0, 2.0, 0, (20.0, 0.0))
