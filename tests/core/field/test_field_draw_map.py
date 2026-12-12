from pathlib import Path
import shutil
import subprocess
import sys

import numpy as np
import pytest

from raser.core.device.build_device import Detector, device_file
from raser.core.field import devsim_draw


# The solve switch a mesh build reads; no field is solved here.
MESH_ONLY = {"weightfield": False}


def _column_series_detector(folder: Path) -> Detector:
    """3d_column_series with the Gmsh mesh made by the script beside its json,
    written into `folder` rather than into the device library."""
    folder.mkdir()
    source = Path(device_file("3d_column_series")).parent
    for name in ("3d_column_series.json", "3d_column_series.py"):
        shutil.copy(source / name, folder / name)
    made = subprocess.run(
        [sys.executable, str(folder / "3d_column_series.py")],
        check=True,
        capture_output=True,
        text=True,
    )
    assert "nodes" in made.stdout
    return Detector(str(folder / "3d_column_series.json"))


def _real_mesh(detector: Detector):
    """The nodes [cm], elements and net doping of the device's own mesh, as
    DEVSIM built it from the library device json."""
    import devsim

    from raser.core.field.create_mesh import DevsimMesh

    DevsimMesh(detector, MESH_ONLY).mesh_define(write=False)
    try:
        points = np.column_stack(
            [
                np.asarray(
                    devsim.get_node_model_values(
                        device=detector.device, region=detector.region, name=name
                    )
                )
                for name in "xyz"[: detector.dimension]
            ]
        )
        elements = np.asarray(
            devsim.get_element_node_list(device=detector.device, region=detector.region),
            dtype=int,
        )
        values = np.asarray(
            devsim.get_node_model_values(
                device=detector.device, region=detector.region, name="NetDoping"
            )
        )
    finally:
        devsim.delete_device(device=detector.device)
        devsim.delete_mesh(mesh=detector.device)
    return points, elements, values


def _capture_aspect(monkeypatch, call):
    captured = []

    def save(figure, folder, name, *suffixes):
        slice_axis = figure.axes[0]
        captured.append((slice_axis.get_aspect(), slice_axis.get_adjustable()))
        devsim_draw.figures.plt.close(figure)

    monkeypatch.setattr(devsim_draw.figures, "save", save)
    call()
    assert len(captured) == 1
    return captured[0]


@pytest.mark.parametrize(
    ("axes", "dx", "dy", "equal"),
    [
        (("x", "y"), 6.0, 1.0, True),  # a lateral cross section is always equal
        (("z", "x"), 4.0, 1.0, True),  # the limit itself is equal
        (("z", "x"), 4.001, 1.0, False),
        (("z", "x"), 1.0, 4.001, False),
        (("z", "x"), 0.0, 1.0, False),
        (("z", "x"), 1.0, 0.0, False),
        (("z", "x"), 0.0, 0.0, False),
        (("z", "x"), float("nan"), 1.0, False),
        (("z", "x"), 1.0, float("nan"), False),
    ],
)
def test_a_slice_is_equal_up_to_four_to_one_and_only_for_positive_finite_spans(
    axes, dx, dy, equal
) -> None:
    assert devsim_draw._should_use_equal_aspect(axes, dx, dy) is equal


def test_the_spans_of_a_3d_slice_are_x_and_z_not_the_slice_normal_y() -> None:
    # The corners of a box 100 x 20 x 50 um in x, y, z. Taking y for z would
    # give 100 and 20 um (5:1, auto); the x-z slice gives 100 and 50 um (2:1).
    points = np.array(
        [
            [x, y, z]
            for x in (0.0, 100e-4)
            for y in (0.0, 20e-4)
            for z in (0.0, 50e-4)
        ],
        dtype=float,
    )
    spans = devsim_draw._slice_spans(("x", "y", "z"), points)
    assert spans == (100e-4, 50e-4)
    assert devsim_draw._should_use_equal_aspect(("x", "y", "z"), *spans)


@pytest.mark.devsim
@pytest.mark.parametrize(
    ("name", "axes", "spans_um", "aspect"),
    [
        ("3d_column_series", ("x", "y"), (50.0, 50.0), 1.0),
        # The 60 um wide strip device is three 20 um pitches, and its 2D mesh
        # is one pitch: 50 um in depth and 20 um across, 2.5:1.
        ("SCIPP-DJ-LGAD-3-strip", ("z", "x"), (20.0, 50.0), 1.0),
        ("Virtual-HEPHY-SiC-AC-LGAD", ("z", "x"), (300.0, 45.0), "auto"),
    ],
)
def test_draw_field_map_takes_the_aspect_of_a_real_device_mesh(
    name, axes, spans_um, aspect, tmp_path: Path, monkeypatch
) -> None:
    from raser.core.device.geometry import mesh_axes

    detector = (
        _column_series_detector(tmp_path / "column")
        if name == "3d_column_series"
        else Detector(name)
    )
    assert mesh_axes(detector) == axes
    points, elements, values = _real_mesh(detector)

    across, along = axes.index("x"), axes.index("z" if "z" in axes else "y")
    dx, dy = float(np.ptp(points[:, across])), float(np.ptp(points[:, along]))
    assert (dx * 1e4, dy * 1e4) == pytest.approx(spans_um, rel=0, abs=1e-6)

    shown, adjustable = _capture_aspect(
        monkeypatch,
        lambda: devsim_draw.draw_field_map(
            points,
            elements,
            values,
            axes,
            "Electric field [kV/cm]",
            str(tmp_path),
            "electric_field",
            (0, "V"),
        ),
    )
    assert shown == aspect
    if aspect == 1.0:
        assert adjustable == "box"
