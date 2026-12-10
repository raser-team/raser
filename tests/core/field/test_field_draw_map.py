from pathlib import Path

import numpy as np

from raser.core.field import devsim_draw


def _rect_mesh_2d(x_um: float, second_um: float):
    """Minimal 2-triangle rectangle mesh [cm] spanning (0, x_um) x (0, second_um)."""
    points = np.array(
        [
            [0.0, 0.0],
            [x_um * 1e-4, 0.0],
            [x_um * 1e-4, second_um * 1e-4],
            [0.0, second_um * 1e-4],
        ],
        dtype=float,
    )
    elements = np.array([[0, 1, 2], [0, 2, 3]], dtype=int)
    values = np.array([0.0, 1.0, 2.0, 1.0], dtype=float)
    return points, elements, values


def _box_mesh_3d(x_um: float, y_um: float, z_um: float):
    """Minimal 6-tetrahedron box mesh [cm] spanning (0..x_um, 0..y_um, 0..z_um)."""
    grid = np.array([[0.0, 1.0]], dtype=float)
    xx, yy, zz = np.meshgrid(grid[0], grid[0], grid[0], indexing="ij")
    points = np.column_stack([xx.ravel(), yy.ravel(), zz.ravel()])
    points = points * np.array([x_um * 1e-4, y_um * 1e-4, z_um * 1e-4])
    index = np.arange(8).reshape(2, 2, 2)
    paths = ((0, 1, 2), (0, 2, 1), (1, 0, 2), (1, 2, 0), (2, 0, 1), (2, 1, 0))
    elements = []
    for path in paths:
        corner = [0, 0, 0]
        nodes = [index[tuple(corner)]]
        for axis in path:
            corner[axis] += 1
            nodes.append(index[tuple(corner)])
        elements.append(nodes)
    values = points[:, 2] * 1e4
    return points, np.array(elements, dtype=int), values


def _capture_slice_aspect(monkeypatch, call):
    captured = []

    def save(figure, folder, name, *suffixes):
        slice_axis = figure.axes[0]
        captured.append((slice_axis.get_aspect(), slice_axis.get_adjustable()))
        devsim_draw.figures.plt.close(figure)

    monkeypatch.setattr(devsim_draw.figures, "save", save)
    call()
    assert len(captured) == 1
    return captured[0]


def test_draw_field_map_uses_equal_aspect_for_xy_cross_section_and_compact_slices(
    tmp_path: Path, monkeypatch
) -> None:
    # 1:1 cross-section ("x", "y"): 50 x 50 um
    points_xy, elements_xy, values_xy = _rect_mesh_2d(50.0, 50.0)
    aspect, adjustable = _capture_slice_aspect(
        monkeypatch,
        lambda: devsim_draw.draw_field_map(
            points_xy,
            elements_xy,
            values_xy,
            ("x", "y"),
            "Electric field [kV/cm]",
            str(tmp_path),
            "electric_field",
            (20, "V"),
        ),
    )
    assert aspect == 1.0
    assert adjustable == "box"

    # Elongated ("x", "y") cross-section (6:1 > 4) still uses equal
    points_xy_wide, elements_xy_wide, values_xy_wide = _rect_mesh_2d(300.0, 50.0)
    aspect_xy_wide, _ = _capture_slice_aspect(
        monkeypatch,
        lambda: devsim_draw.draw_field_map(
            points_xy_wide,
            elements_xy_wide,
            values_xy_wide,
            ("x", "y"),
            "Electric field [kV/cm]",
            str(tmp_path),
            "electric_field",
            (20, "V"),
        ),
    )
    assert aspect_xy_wide == 1.0

    # 2D ("z", "x") with aspect = 2.0 <= 4.0 uses equal
    # Note: axes=("z", "x") means col 0 is z (depth), col 1 is x (lateral)
    points_zx_compact = _rect_mesh_2d(50.0, 100.0)[0]
    aspect_zx_compact, _ = _capture_slice_aspect(
        monkeypatch,
        lambda: devsim_draw.draw_field_map(
            points_zx_compact,
            elements_xy,
            values_xy,
            ("z", "x"),
            "Electric field [kV/cm]",
            str(tmp_path),
            "electric_field",
            (50, "V"),
        ),
    )
    assert aspect_zx_compact == 1.0

    # 2D ("z", "x") at exact boundary aspect = 4.0 (200 x 50 um) uses equal
    points_zx_boundary = _rect_mesh_2d(50.0, 200.0)[0]
    aspect_zx_boundary, _ = _capture_slice_aspect(
        monkeypatch,
        lambda: devsim_draw.draw_field_map(
            points_zx_boundary,
            elements_xy,
            values_xy,
            ("z", "x"),
            "Electric field [kV/cm]",
            str(tmp_path),
            "electric_field",
            (50, "V"),
        ),
    )
    assert aspect_zx_boundary == 1.0

    # 3D ("x", "y", "z") with x-z aspect = 2.0 <= 4.0 uses equal
    points_3d, elements_3d, values_3d = _box_mesh_3d(100.0, 40.0, 50.0)
    aspect_3d, _ = _capture_slice_aspect(
        monkeypatch,
        lambda: devsim_draw.draw_field_map(
            points_3d,
            elements_3d,
            values_3d,
            ("x", "y", "z"),
            "Electric field [kV/cm]",
            str(tmp_path),
            "electric_field",
            (50, "V"),
        ),
    )
    assert aspect_3d == 1.0


def test_draw_field_map_keeps_auto_aspect_for_elongated_depth_slices(
    tmp_path: Path, monkeypatch
) -> None:
    # 2D ("z", "x") strip device: 45 um deep x 300 um wide (aspect 6.67 > 4)
    points_zx = np.array(
        [
            [0.0, 0.0],
            [45e-4, 0.0],
            [45e-4, 300e-4],
            [0.0, 300e-4],
        ],
        dtype=float,
    )
    elements = np.array([[0, 1, 2], [0, 2, 3]], dtype=int)
    values = np.array([0.0, 1.0, 2.0, 1.0], dtype=float)
    aspect_2d, _ = _capture_slice_aspect(
        monkeypatch,
        lambda: devsim_draw.draw_field_map(
            points_zx,
            elements,
            values,
            ("z", "x"),
            "Electric field [kV/cm]",
            str(tmp_path),
            "electric_field",
            (100, "V"),
        ),
    )
    assert aspect_2d == "auto"

    # 3D ("x", "y", "z") elongated x-z slice: 300 x 45 um (aspect 6.67 > 4)
    points_3d, elements_3d, values_3d = _box_mesh_3d(300.0, 50.0, 45.0)
    aspect_3d, _ = _capture_slice_aspect(
        monkeypatch,
        lambda: devsim_draw.draw_field_map(
            points_3d,
            elements_3d,
            values_3d,
            ("x", "y", "z"),
            "Electric field [kV/cm]",
            str(tmp_path),
            "electric_field",
            (100, "V"),
        ),
    )
    assert aspect_3d == "auto"


def test_draw_field_map_handles_zero_span_without_zero_division(
    tmp_path: Path, monkeypatch
) -> None:
    points_zero_x = np.array(
        [
            [0.0, 0.0],
            [50e-4, 0.0],
            [50e-4, 0.0],
            [0.0, 0.0],
        ],
        dtype=float,
    )
    elements = np.array([[0, 1, 2], [0, 2, 3]], dtype=int)
    values = np.array([0.0, 1.0, 2.0, 1.0], dtype=float)
    aspect, _ = _capture_slice_aspect(
        monkeypatch,
        lambda: devsim_draw.draw_field_map(
            points_zero_x,
            elements,
            values,
            ("z", "x"),
            "Electric field [kV/cm]",
            str(tmp_path),
            "electric_field",
            (0, "V"),
        ),
    )
    assert aspect == "auto"
