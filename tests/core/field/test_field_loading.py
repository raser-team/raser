from __future__ import annotations

import json
import math
import os
import pickle
from pathlib import Path

import numpy as np
import pytest

from raser.core.device.build_device import Detector, device_json
from raser.core.field.assets import field_pickle_path
from raser.core.field.devsim_field import DevsimField
from raser.core.field.interpolation import interpolate_3d

FILES = {
    "Potential_57V.pkl": "potential",
    "NetDoping_0V.pkl": "net doping",
    "TrappingRate_p_57V.pkl": "hole trapping rate",
    "TrappingRate_n_57V.pkl": "electron trapping rate",
    "weightingfield/top/Potential_57V.pkl": "weighting potential of top",
    "Conductive_57V.pkl": "conductive part",
}


def _solved(folder: Path, axes: list[str]) -> None:
    """A one-dimensional field at 57 V with everything a solve leaves."""
    for name in FILES:
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        stored = {
            "points": [0.0, 0.005],
            "values": [0.0, 57.0],
            "metadata": {"dimension": 1},
        }
        (folder / name).write_bytes(pickle.dumps(stored))
    (folder / "node.json").write_text(json.dumps({"axes": axes}))


def _field(folder: Path) -> DevsimField:
    return DevsimField("device", 57, [{"name": "top"}], field_directory=folder)


@pytest.mark.parametrize("name", FILES)
def test_a_field_with_a_part_missing_is_not_loaded(tmp_path: Path, name: str) -> None:
    _solved(tmp_path, ["z"])
    assert _field(tmp_path).get_potential(0.0, 0.0, 25.0) == pytest.approx(28.5)

    (tmp_path / name).unlink()
    with pytest.raises(FileNotFoundError, match=f"the {FILES[name]} of device at 57 V"):
        _field(tmp_path)


@pytest.mark.parametrize("name", FILES)
@pytest.mark.parametrize("key", ["points", "values"])
@pytest.mark.parametrize("invalid", [[], [0.0, np.nan], [0.0, np.inf], [-np.inf, 0.0]])
def test_invalid_points_or_values_name_the_field_file(tmp_path, name, key, invalid):
    _solved(tmp_path, ["z"])
    path = tmp_path / name
    stored = pickle.loads(path.read_bytes())
    stored[key] = invalid
    path.write_bytes(pickle.dumps(stored))

    with pytest.raises(ValueError, match="nonempty, finite points and values") as error:
        _field(tmp_path)
    assert FILES[name] in str(error.value)
    assert str(path) in str(error.value)


@pytest.mark.parametrize("name", FILES)
@pytest.mark.parametrize(
    ("points", "bounds", "message"),
    [
        ([0.001, 0.005], (0.0, 50.0), "starts at 10 um"),
        ([0.0, 0.004], (0.0, 50.0), "ends at 40 um"),
        ([0.001, 0.005], (0.0, None), "starts at 10 um"),
        ([0.0, 0.004], (None, 50.0), "ends at 40 um"),
    ],
)
def test_wrong_mesh_extent_names_the_field_file(tmp_path, name, points, bounds, message):
    _solved(tmp_path, ["z"])
    path = tmp_path / name
    stored = pickle.loads(path.read_bytes())
    stored["points"] = points
    path.write_bytes(pickle.dumps(stored))

    with pytest.raises(ValueError, match=message) as error:
        DevsimField(
            "device", 57, [{"name": "top"}],
            bounds={"z": bounds}, field_directory=tmp_path,
        )
    assert FILES[name] in str(error.value)
    assert str(path) in str(error.value)


def test_conductive_and_weighting_meshes_may_extend_below_device_low_bound(
    tmp_path: Path,
) -> None:
    """TCAD imports store conductive flags and weighting potentials over non-semiconductor
    layers (e.g. surface oxide at z < 0) while semiconductor quantities start at z = 0."""
    _solved(tmp_path, ["z"])
    for rel, values in (
        ("Conductive_57V.pkl", [0.0, 0.0, 1.0]),
        ("weightingfield/top/Potential_57V.pkl", [1.0, 1.0, 0.0]),
    ):
        path = tmp_path / rel
        stored = pickle.loads(path.read_bytes())
        stored["points"] = [-0.0005, 0.0, 0.005]
        stored["values"] = values
        path.write_bytes(pickle.dumps(stored))

    field = DevsimField(
        "device",
        57,
        [{"name": "top"}],
        bounds={"z": (0.0, 50.0)},
        field_directory=tmp_path,
    )
    assert field.get_w_p(0.0, 0.0, 25.0, 0) == pytest.approx(0.5, rel=1e-12, abs=0)
    assert not field.get_conductive(0.0, 0.0, 25.0)

    # Semiconductor quantities still require matching the device low bound.
    doping_path = tmp_path / "NetDoping_0V.pkl"
    doping = pickle.loads(doping_path.read_bytes())
    doping["points"] = [-0.0005, 0.005]
    doping_path.write_bytes(pickle.dumps(doping))
    with pytest.raises(ValueError, match="starts at -5 um") as error:
        DevsimField(
            "device",
            57,
            [{"name": "top"}],
            bounds={"z": (0.0, 50.0)},
            field_directory=tmp_path,
        )
    assert "net doping" in str(error.value)
    assert str(doping_path) in str(error.value)


def test_folded_quantity_mesh_must_cover_middle_cell(tmp_path: Path) -> None:
    """Along a folded axis, non-weighting quantities must cover the folded middle cell."""
    _solved(tmp_path, ["z", "x"])
    for rel in (
        "Potential_57V.pkl",
        "NetDoping_0V.pkl",
        "TrappingRate_p_57V.pkl",
        "TrappingRate_n_57V.pkl",
        "Conductive_57V.pkl",
        "weightingfield/top/Potential_57V.pkl",
    ):
        _along_x(tmp_path, rel, cells=3)
    # Narrow doping to a single cell [0, 100] um while potential folds into [100, 200] um.
    _along_x(tmp_path, "NetDoping_0V.pkl", cells=1)

    with pytest.raises(ValueError, match="folded middle cell") as error:
        DevsimField(
            "device",
            57,
            [{"name": "top", "x_span": 1}],
            bounds={"x": (0.0, 1000.0), "z": (0.0, 50.0)},
            field_directory=tmp_path,
            pitch={"x": 100.0},
            electrode_counts={"x": 10},
        )
    assert "net doping" in str(error.value)
    assert str(tmp_path / "NetDoping_0V.pkl") in str(error.value)


def test_a_field_stored_in_fewer_dimensions_than_its_axes_is_not_loaded(
    tmp_path: Path,
) -> None:
    _solved(tmp_path, ["z", "x"])

    with pytest.raises(ValueError, match="has 1 dimensions, the field has 2"):
        _field(tmp_path)


def test_a_position_conducts_when_every_node_of_its_cell_does(
    tmp_path: Path,
) -> None:
    _solved(tmp_path, ["z"])
    nodes = {"points": [0.0, 0.001, 0.004, 0.005], "values": [1.0, 1.0, 0.0, 0.0]}
    (tmp_path / "Conductive_57V.pkl").write_bytes(
        pickle.dumps({**nodes, "metadata": {"dimension": 1}})
    )
    field = _field(tmp_path)

    # nodes at 0, 10, 40 and 50 um: the first two conduct
    assert field.get_conductive(0.0, 0.0, 5.0)
    # the interval from 10 to 40 um has one node that does not conduct
    assert not field.get_conductive(0.0, 0.0, 12.0)
    assert not field.get_conductive(0.0, 0.0, 26.0)
    assert not field.get_conductive(0.0, 0.0, 45.0)
    assert field.get_conductive(0.0, 0.0, -3.0)
    assert not field.get_conductive(0.0, 0.0, 58.0)


def _along_x(folder: Path, name: str, cells: int) -> None:
    """A stored quantity on a mesh of depth and x, 50 um deep and `cells`
    cells of 100 um wide, whose value is the place along x in um."""
    across = [0.0025 * step for step in range(4 * cells + 1)]
    stored = {
        "points": [[depth, x] for depth in (0.0, 0.0025, 0.005) for x in across],
        "values": [x * 1e4 for _ in range(3) for x in across],
        "metadata": {"dimension": 2},
    }
    (folder / name).write_bytes(pickle.dumps(stored))


@pytest.mark.parametrize("cells_of_the_field", [1, 3])
def test_the_electric_field_of_a_row_is_read_in_one_cell(
    tmp_path: Path, cells_of_the_field: int
) -> None:
    _solved(tmp_path, ["z", "x"])
    for name in FILES:
        # the weighting potential is on the cell and one on either side
        _along_x(tmp_path, name, 3 if "weightingfield" in name else cells_of_the_field)
    field = DevsimField(
        "device",
        57,
        [{"name": "top", "x_span": 1, "y_span": 0}],
        bounds={"x": [0.0, 1000.0], "z": [0.0, 50.0]},
        field_directory=tmp_path,
        pitch={"x": 100.0},
        electrode_counts={"x": 10},
    )

    # ten cells of 100 um: a place is read as far into the cell of the field
    # as it is into its own, the middle one where the field holds three
    first = 100.0 * (cells_of_the_field // 2)
    assert field.get_potential(30.0, 0.0, 25.0) == pytest.approx(first + 30.0)
    assert field.get_potential(250.0, 0.0, 25.0) == pytest.approx(first + 50.0)
    assert field.get_potential(970.0, 0.0, 25.0) == pytest.approx(first + 70.0)


@pytest.mark.parametrize(
    ("pitch_um", "said"),
    [
        (120.0, "less than the pitch"),  # the mesh of 100 um does not hold one cell
        (
            80.0,
            "whole number of pitches",
        ),  # 1.25 cells: no cell to take a place back into
    ],
)
def test_a_field_whose_mesh_does_not_fit_the_pitch_is_not_loaded(
    tmp_path: Path, pitch_um: float, said: str
) -> None:
    _solved(tmp_path, ["z", "x"])
    for name in FILES:
        _along_x(tmp_path, name, 1)

    with pytest.raises(ValueError, match=said):
        DevsimField(
            "device",
            57,
            [{"name": "top"}],
            bounds={"x": [0.0, 1000.0], "z": [0.0, 50.0]},
            field_directory=tmp_path,
            pitch={"x": pitch_um},
            electrode_counts={"x": round(1000.0 / pitch_um)},
        )


def test_a_place_is_taken_back_from_the_edge_of_the_first_electrode(
    tmp_path: Path,
) -> None:
    _solved(tmp_path, ["z", "x"])
    # one cell of 75.5 um, the potential the place along x in um
    across = [0.755e-2 * step / 4 for step in range(5)]
    for name in FILES:
        stored = {
            "points": [[depth, x] for depth in (0.0, 0.0025, 0.005) for x in across],
            "values": [x * 1e4 for _ in range(3) for x in across],
            "metadata": {"dimension": 2},
        }
        (tmp_path / name).write_bytes(pickle.dumps(stored))
    field = DevsimField(
        "device",
        57,
        [{"name": "top", "x_span": 0, "y_span": 0}],
        bounds={"x": [0.0, 3200.0], "z": [0.0, 50.0]},
        field_directory=tmp_path,
        pitch={"x": 75.5},
        electrode_counts={"x": 40},
    )

    # the first of the 40 electrodes begins at (3200 - 40 * 75.5) / 2 = 90 um:
    # the middle of the 13th, 90 + 12.5 * 75.5 = 1033.75 um, is the middle of
    # the cell; counted from the edge of the device it would be 52.25 um in
    assert field.get_potential(1033.75, 0.0, 25.0) == pytest.approx(37.75)


@pytest.mark.parametrize(("cells", "loaded"), [(3, True), (5, False)])
def test_a_weighting_potential_that_does_not_span_its_row_is_not_loaded(
    tmp_path: Path, cells: int, loaded: bool
) -> None:
    _solved(tmp_path, ["z", "x"])
    for name in FILES:
        _along_x(tmp_path, name, cells if "weightingfield" in name else 1)

    def load():
        return DevsimField(
            "device",
            57,
            [{"name": "top", "x_span": 1, "y_span": 0}],
            bounds={"x": [0.0, 1000.0], "z": [0.0, 50.0]},
            field_directory=tmp_path,
            pitch={"x": 100.0},
            electrode_counts={"x": 10},
        )

    if loaded:
        load()
    else:
        # one cell on either side: the row is 300 um, the mesh 500 um
        with pytest.raises(
            ValueError,
            match=r"device at 57 V spans 500 um along x.*100 um.*should span 300 um",
        ):
            load()


@pytest.mark.parametrize(("pitch_um", "loaded"), [(100.0, True), (50.0, False)])
def test_a_cell_whose_pitch_is_not_its_width_is_not_loaded(
    tmp_path: Path, pitch_um: float, loaded: bool
) -> None:
    # one read-out electrode on a device as wide as its mesh: nothing is
    # folded, and core/current moves the weighting potential by
    # (100 - 1 * pitch) / 2 along x, which is 25 um, half way out of the mesh,
    # for a pitch of 50 um
    _solved(tmp_path, ["z", "x"])
    for name in FILES:
        _along_x(tmp_path, name, 1)

    def load():
        return DevsimField(
            "device",
            57,
            [{"name": "top", "x_span": 0, "y_span": 0}],
            bounds={"x": [0.0, 100.0], "z": [0.0, 50.0]},
            field_directory=tmp_path,
            pitch={"x": pitch_um},
            electrode_counts={"x": 1},
        )

    if loaded:
        assert load().get_potential(30.0, 0.0, 25.0) == pytest.approx(30.0)
    else:
        with pytest.raises(
            ValueError, match=r"spans 100 um along x.*50 um.*should span 50 um"
        ):
            load()


@pytest.mark.parametrize(
    ("cells", "y_span", "pitch_um", "loaded"),
    [
        (3, 1, 100.0, True),
        (1, 0, 100.0, True),
        (1, 0, 50.0, False),
        (3, 0, 100.0, False),
    ],
)
def test_along_y_the_weighting_potential_spans_the_cells_of_its_y_span(
    tmp_path: Path, cells: int, y_span: int, pitch_um: float, loaded: bool
) -> None:
    # along y the cells either side of the electrode's own are its y_span, not
    # the cells of the row along x (x_span is 0 here)
    _solved(tmp_path, ["z", "y"])
    for name in FILES:
        _along_x(tmp_path, name, cells if "weightingfield" in name else 1)

    def load():
        return DevsimField(
            "device",
            57,
            [{"name": "top", "x_span": 0, "y_span": y_span}],
            bounds={"y": [0.0, 100.0], "z": [0.0, 50.0]},
            field_directory=tmp_path,
            pitch={"y": pitch_um},
            electrode_counts={"y": 1},
        )

    if loaded:
        assert load().get_potential(0.0, 30.0, 25.0) == pytest.approx(30.0)
    else:
        with pytest.raises(ValueError, match=r"along y.*should span"):
            load()


def test_the_weighting_potentials_of_several_electrodes_span_the_device(
    tmp_path: Path,
) -> None:
    # with several read-out electrodes listed none is moved: each weighting
    # potential covers the whole device, whatever the pitch
    _solved(tmp_path, ["z", "x"])
    for name in FILES:
        _along_x(tmp_path, name, 1)
    (tmp_path / "weightingfield/bottom").mkdir()
    _along_x(tmp_path, "weightingfield/bottom/Potential_57V.pkl", 1)

    field = DevsimField(
        "device",
        57,
        [
            {"name": "top", "x_span": 0, "y_span": 0},
            {"name": "bottom", "x_span": 0, "y_span": 0},
        ],
        bounds={"x": [0.0, 100.0], "z": [0.0, 50.0]},
        field_directory=tmp_path,
        pitch={"x": 50.0},
        electrode_counts={"x": 2},
    )

    assert field.get_potential(30.0, 0.0, 25.0) == pytest.approx(30.0)


@pytest.mark.parametrize(
    ("axis", "either_side", "start_um", "loaded"),
    [
        ("x", 0, 0.0, True),
        ("x", 0, -25.0, False),
        ("x", 0, 25.0, False),
        ("y", 0, -25.0, False),
        ("x", 1, -50.0, False),
    ],
)
def test_a_weighting_potential_that_does_not_start_at_0_is_not_loaded(
    tmp_path: Path, axis: str, either_side: int, start_um: float, loaded: bool
) -> None:
    # core/current moves the electrode and the pitches on either side of it onto
    # 0 to (2 either_side + 1) 50 um: a potential of one pitch from -25 to 25 um
    # would be read as 0 on half of it, one from 25 to 75 um on the other half
    _solved(tmp_path, ["z", axis])
    for name in FILES:
        _along_x(tmp_path, name, 1)
    span_um = (2 * either_side + 1) * 50.0
    across = [(start_um + 12.5 * step) * 1e-4 for step in range(round(span_um / 12.5) + 1)]
    stored = {
        "points": [[depth, place] for depth in (0.0, 0.0025, 0.005) for place in across],
        "values": [0.5 for _ in range(3) for _ in across],
        "metadata": {"dimension": 2},
    }
    (tmp_path / "weightingfield/top/Potential_57V.pkl").write_bytes(pickle.dumps(stored))

    def load():
        return DevsimField(
            "device",
            57,
            [{"name": "top", "x_span": 0, "y_span": 0, f"{axis}_span": either_side}],
            bounds={axis: [0.0, 100.0], "z": [0.0, 50.0]},
            field_directory=tmp_path,
            pitch={axis: 50.0},
            electrode_counts={axis: 2},
        )

    if loaded:
        assert load().get_w_p(40.0, 0.0, 25.0, 0) == pytest.approx(0.5)
    else:
        message = (
            rf"of device at 57 V starts at {start_um:g} um along {axis}, spans {span_um:g} um and the pitch is 50 um:"
        )
        with pytest.raises(ValueError, match=message):
            load()


def test_unstructured_3d_field_is_regularized_with_explicit_bins() -> None:
    points = np.asarray(
        [
            (0.0, 0.0, 0.0),
            (1.0, 0.0, 0.0),
            (0.0, 1.0, 0.0),
            (0.0, 0.0, 1.0),
            (1.0, 1.0, 1.0),
        ]
    )
    values = np.sum(points, axis=1)
    interpolation = interpolate_3d(
        {"points": points, "values": values},
        bins={"x": 5, "y": 5, "z": 5},
    )

    assert interpolation(0.0, 0.0, 0.0) == pytest.approx(0.0)
    assert interpolation(1.0, 1.0, 1.0) == pytest.approx(3.0)
    assert 0.0 < interpolation(0.5, 0.5, 0.5) < 3.0


def test_repeated_3d_points_do_not_leave_an_uninitialized_grid_cell() -> None:
    points = np.asarray(
        [
            (0.0, 0.0, 0.0),
            (0.0, 0.0, 0.0),
            (0.0, 1.0, 0.0),
            (0.0, 0.0, 1.0),
            (0.0, 1.0, 1.0),
            (1.0, 0.0, 0.0),
            (1.0, 1.0, 0.0),
            (1.0, 0.0, 1.0),
        ]
    )
    interpolation = interpolate_3d(
        {"points": points, "values": np.sum(points, axis=1)},
        bins={"x": 3, "y": 3, "z": 3},
    )

    assert np.isfinite(interpolation(1.0, 1.0, 1.0))


def _write_field_pickle(path: Path, points, values, *, voltage: float) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as stream:
        pickle.dump(
            {
                "points": np.asarray(points, dtype=float),
                "values": np.asarray(values, dtype=float),
                "metadata": {"voltage": voltage, "dimension": 3},
            },
            stream,
        )


def test_devsim_field_loads_unstructured_3d_assets(tmp_path: Path) -> None:
    points = np.asarray(
        [
            (0.0, 0.0, 0.0),
            (0.01, 0.0, 0.0),
            (0.0, 0.01, 0.0),
            (0.0, 0.0, 0.01),
            (0.01, 0.01, 0.01),
        ]
    )
    potential = np.sum(points, axis=1)
    _write_field_pickle(tmp_path / "Potential_57V.pkl", points, potential, voltage=57)
    _write_field_pickle(
        tmp_path / "NetDoping_0V.pkl", points, np.full(5, 1.0e12), voltage=0
    )
    _write_field_pickle(
        tmp_path / "TrappingRate_p_57V.pkl", points, np.zeros(5), voltage=57
    )
    _write_field_pickle(
        tmp_path / "TrappingRate_n_57V.pkl", points, np.zeros(5), voltage=57
    )
    _write_field_pickle(
        tmp_path / "Conductive_57V.pkl", points, np.zeros(5), voltage=57
    )
    _write_field_pickle(
        tmp_path / "weightingfield" / "center" / "Potential_57V.pkl",
        points,
        potential / 0.03,
        voltage=1,
    )

    (tmp_path / "node.json").write_text(json.dumps({"axes": ["x", "y", "z"]}))

    field = DevsimField(
        "synthetic-3d",
        57,
        [{"name": "center"}],
        bounds={"x": (0.0, 100.0), "y": (0.0, 100.0), "z": (0.0, 100.0)},
        field_directory=tmp_path,
    )

    assert field.get_potential(0.0, 0.0, 0.0) == pytest.approx(0.0)
    assert field.get_potential(100.0, 100.0, 100.0) == pytest.approx(0.03)
    assert field.get_w_p(100.0, 100.0, 100.0, 0) == pytest.approx(1.0)
    assert np.all(np.isfinite(field.get_e_field(50.0, 50.0, 50.0)))


def _write_field(directory: Path, points, potential, axes) -> None:
    flat = np.zeros(len(points))
    for name, values, voltage in (
        ("Potential_57V.pkl", potential, 57),
        ("NetDoping_0V.pkl", flat, 0),
        ("TrappingRate_p_57V.pkl", flat, 57),
        ("TrappingRate_n_57V.pkl", flat, 57),
        ("Conductive_57V.pkl", flat, 57),
        ("weightingfield/center/Potential_57V.pkl", flat, 1),
    ):
        _write_field_pickle(directory / name, points, values, voltage=voltage)
    if axes:
        (directory / "node.json").write_text(json.dumps({"axes": list(axes)}))


def _grid_3d():
    grid = np.linspace(0.0, 0.01, 3)
    return np.array([(a, b, c) for a in grid for b in grid for c in grid])


@pytest.mark.parametrize(
    ("axes", "along"),
    [(("x", "y", "z"), 0), (("z", "x", "y"), 1)],
)
def test_a_field_is_read_along_the_axes_its_folder_records(
    tmp_path: Path, axes, along
) -> None:
    points = _grid_3d()
    _write_field(tmp_path, points, 100.0 * points[:, along], axes)

    field = DevsimField("synthetic", 57, [{"name": "center"}], field_directory=tmp_path)

    assert field.get_potential(100.0, 50.0, 50.0) == pytest.approx(1.0)
    assert field.get_potential(0.0, 50.0, 50.0) == pytest.approx(0.0)
    assert field.get_e_field(50.0, 50.0, 50.0) == pytest.approx((-100.0, 0.0, 0.0))


def test_a_field_folder_without_its_record_is_refused(tmp_path: Path) -> None:
    points = _grid_3d()
    _write_field(tmp_path, points, points[:, 0], axes=None)

    with pytest.raises(FileNotFoundError, match="node.json is missing"):
        DevsimField("synthetic", 57, [{"name": "center"}], field_directory=tmp_path)


def _depth_profile(x, y, z):
    """Potential in V at positions in µm, with a steep change near 48 µm."""
    return 0.45 + 0.42 * np.tanh((z - 48) / 5) + 0.0002 * x + 0.0003 * y


@pytest.fixture
def depth_cloud():
    rng = np.random.default_rng(20261209)
    depth = np.linspace(0, 100, 40)
    points_um = np.array(
        [
            (x, y, z)
            for x in np.linspace(0, 100, 4)
            for y in np.linspace(0, 100, 4)
            for z in np.r_[0, depth[1:-1] + rng.uniform(-0.55, 0.55, 38), 100]
        ]
    )
    return points_um / 1e4, _depth_profile(*points_um.T)


DEPTH_BINS = {"x": 4, "y": 4, "z": 40}
DEPTH_QUERIES = [(45, 57, z) for z in (40, 48, 55)]


def test_3d_bins_follow_physical_axes(depth_cloud) -> None:
    points, values = depth_cloud
    default = interpolate_3d({"points": points, "values": values}, bins=DEPTH_BINS)
    xyz = interpolate_3d(
        {"points": points, "values": values}, bins=DEPTH_BINS, axes=("x", "y", "z")
    )
    zxy = interpolate_3d(
        {"points": points[:, [2, 0, 1]], "values": values},
        bins=DEPTH_BINS,
        axes=("z", "x", "y"),
    )

    for x, y, z in DEPTH_QUERIES:
        reference = xyz(x / 1e4, y / 1e4, z / 1e4)
        assert reference == pytest.approx(_depth_profile(x, y, z), abs=0.025)
        assert default(x / 1e4, y / 1e4, z / 1e4) == pytest.approx(reference)
        assert zxy(z / 1e4, x / 1e4, y / 1e4) == pytest.approx(reference)


@pytest.mark.parametrize(
    ("axes", "columns"),
    [(("x", "y", "z"), [0, 1, 2]), (("z", "x", "y"), [2, 0, 1])],
)
def test_3d_field_assets_use_physical_axis_bins(
    tmp_path: Path, depth_cloud, axes, columns
) -> None:
    points, potential = depth_cloud
    for name, values, voltage in (
        ("Potential_57V.pkl", potential, 57),
        ("NetDoping_0V.pkl", 1e12 * potential, 0),
        ("TrappingRate_p_57V.pkl", 2e9 * potential, 57),
        ("TrappingRate_n_57V.pkl", 3e9 * potential, 57),
        ("weightingfield/center/Potential_57V.pkl", 0.9 * potential, 57),
        ("Conductive_57V.pkl", np.zeros(len(points)), 57),
    ):
        _write_field_pickle(
            tmp_path / name, points[:, columns], values, voltage=voltage
        )
    (tmp_path / "node.json").write_text(json.dumps({"axes": axes}))
    field = DevsimField(
        "synthetic",
        57,
        [{"name": "center"}],
        field_directory=tmp_path,
        interpolation_bins=DEPTH_BINS,
    )

    for query in DEPTH_QUERIES:
        expected = pytest.approx(_depth_profile(*query), abs=0.025)
        assert field.get_potential(*query) == expected
        assert field.get_doping(*query) / 1e12 == expected
        assert field.get_trap_h(*query) / 2e9 == expected
        assert field.get_trap_e(*query) / 3e9 == expected
        assert field.get_w_p(*query, 0) / 0.9 == expected


@pytest.mark.parametrize("axes", [("x", "x", "z"), ("x", "z"), ("x", "y", "w")])
def test_3d_interpolation_rejects_invalid_axes(depth_cloud, axes) -> None:
    points, _ = depth_cloud
    with pytest.raises(ValueError, match="3D interpolation axes"):
        interpolate_3d({"points": points, "values": np.zeros(len(points))}, axes=axes)


def test_3d_field_rejects_repeated_axes(tmp_path: Path) -> None:
    points = _grid_3d()
    _write_field(tmp_path, points, points[:, 0], axes=("z", "x", "x"))

    with pytest.raises(ValueError, match="3D interpolation axes"):
        DevsimField("synthetic", 57, [{"name": "center"}], field_directory=tmp_path)


def test_3d_interpolation_bins_ignores_comment_key(depth_cloud) -> None:
    points, potential = depth_cloud
    name = "SCIPP-DJ-LGAD-3x3-pixel"
    device = device_json(name)
    device["field_interpolation_bins"] = {**DEPTH_BINS, "comment": "denser along depth"}
    bins = Detector(name, device).field_interpolation_bins
    interpolator = interpolate_3d({"points": points, "values": potential}, bins=bins)
    for query in DEPTH_QUERIES:
        x_cm, y_cm, z_cm = (coord * 1e-4 for coord in query)
        assert interpolator(x_cm, y_cm, z_cm) == pytest.approx(
            _depth_profile(*query), abs=0.025
        )


@pytest.mark.parametrize(
    ("bins", "message"),
    [
        ({"w": 3}, "Unknown interpolation axes"),
        ({"z": 1}, "at least two bins"),
        ({"z": True}, "must be integers"),
        ({"z": 4.5}, "must be integers"),
    ],
)
def test_unstructured_3d_interpolation_rejects_invalid_bins(
    depth_cloud, bins, message
) -> None:
    points, values = depth_cloud
    with pytest.raises(ValueError, match=message):
        interpolate_3d({"points": points, "values": values}, bins=bins)


def test_a_field_marked_without_trapping_loads_and_refuses_trapping_queries(
    tmp_path: Path,
) -> None:
    _solved(tmp_path, ["z"])
    (tmp_path / "TrappingRate_p_57V.pkl").unlink()
    (tmp_path / "TrappingRate_n_57V.pkl").unlink()
    (tmp_path / "node.json").write_text(
        json.dumps(
            {
                "axes": ["z"],
                "trapping": {"by_bias": {"57": {"available": False, "source": "none"}}},
            }
        )
    )

    field = _field(tmp_path)
    assert field.has_trapping is False
    assert field.TrappingRate_n is None
    assert field.TrappingRate_p is None
    assert field.get_potential(0.0, 0.0, 25.0) == pytest.approx(28.5)
    assert field.get_e_field(0.0, 0.0, 25.0)[2] == pytest.approx(-57.0 / 0.005)

    for method in (field.get_trap_e, field.get_trap_h):
        with pytest.raises(ValueError, match="has no .* trapping rate"):
            method(0.0, 0.0, 25.0)


@pytest.mark.parametrize(("name", "query"), [
    ("Doping", "get_doping"),
    ("TrappingRate_n", "get_trap_e"),
    ("TrappingRate_p", "get_trap_h"),
])
@pytest.mark.parametrize("result", [ValueError("interpolation failed"), np.nan, np.inf, -np.inf])
def test_local_queries_warn_and_return_zero_when_interpolation_fails(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, monkeypatch, name, query, result
) -> None:
    _solved(tmp_path, ["z"])
    field = _field(tmp_path)

    def broken(*position):
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(field, name, broken)
    assert getattr(field, query)(0.0, 0.0, 25.0) == 0.0
    assert "cannot be read at x, y, z = 0, 0, 25 um" in caplog.text
    assert str(result) in caplog.text


def test_trapping_queries_check_the_edge_after_an_in_range_lookup(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    _solved(tmp_path, ["z"])
    field = DevsimField(
        "device", 57, [{"name": "top"}],
        bounds={"z": (0.0, 50.0)}, field_directory=tmp_path,
    )

    expected = pytest.approx(57.0 * 49.99 / 50.0)
    for query in (field.get_trap_e, field.get_trap_h):
        assert query(0.0, 0.0, 49.99) == expected
        assert query(0.0, 0.0, 50.01) == 0.0
    assert caplog.text.count("outside its mesh along z") == 2


def _two_dimensional_field(tmp_path: Path) -> None:
    """A field on the triangle (z, x) = (0, 0), (0, 40), (40, 0) um."""
    points = [[0.0, 0.0], [0.0, 0.004], [0.004, 0.0]]
    for name in FILES:
        stored = {
            "points": points,
            "values": [1.0e8, 1.0e8, 1.0e8],
            "metadata": {"dimension": 2},
        }
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_bytes(pickle.dumps(stored))
    (tmp_path / "node.json").write_text(json.dumps({"axes": ["z", "x"]}))


def test_trapping_queries_check_the_convex_hull_after_an_in_range_lookup(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    _two_dimensional_field(tmp_path)
    field = _field(tmp_path)

    # The second point is across the hull edge, inside the same old cache bin.
    for query in (field.get_trap_e, field.get_trap_h):
        assert query(20.01, 0.0, 19.98) == pytest.approx(1.0e8)
        assert query(20.01, 0.0, 19.999) == 0.0
    assert caplog.text.count("interpolation result is not a finite number") == 2


def test_a_high_precision_bias_finds_the_record_of_the_label_its_files_keep(
    tmp_path: Path,
) -> None:
    _solved(tmp_path, ["z"])
    bias = -100.12345678901234
    label = "-100.123456789"
    for name in FILES:
        if "57V" not in name:
            continue
        target = tmp_path / name.replace("57V", f"{label}V")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((tmp_path / name).read_bytes())
        (tmp_path / name).unlink()
    for carrier in ("TrappingRate_p", "TrappingRate_n"):
        (tmp_path / f"{carrier}_{label}V.pkl").unlink()
    (tmp_path / "node.json").write_text(
        json.dumps(
            {
                "axes": ["z"],
                "trapping": {
                    "by_bias": {label: {"available": False, "source": "none"}}
                },
            }
        )
    )

    field = DevsimField("device", bias, [{"name": "top"}], field_directory=tmp_path)
    assert field.has_trapping is False
    with pytest.raises(ValueError, match="has no electron trapping rate"):
        field.get_trap_e(0.0, 0.0, 25.0)


def test_a_node_record_with_a_repeated_json_key_is_refused(tmp_path: Path) -> None:
    _solved(tmp_path, ["z"])
    (tmp_path / "node.json").write_text(
        '{"axes": ["z"], "trapping": {"by_bias": {}, "by_bias": {}}}'
    )

    with pytest.raises(
        ValueError, match="JSON key 'by_bias' is written more than once"
    ):
        _field(tmp_path)


def test_a_bias_key_is_matched_by_its_value_not_its_spelling(tmp_path: Path) -> None:
    _solved(tmp_path, ["z"])
    (tmp_path / "TrappingRate_p_57V.pkl").unlink()
    (tmp_path / "TrappingRate_n_57V.pkl").unlink()
    (tmp_path / "node.json").write_text(
        json.dumps(
            {
                "axes": ["z"],
                "trapping": {
                    "by_bias": {
                        "57.0": {"available": False, "source": "none"},
                        "114": {"available": True, "source": "tdr"},
                    }
                },
            }
        )
    )

    # the record of 57 V is the one spelled "57.0": its available=false is
    # honoured, and the residual files are not read as a field with trapping
    field = _field(tmp_path)
    assert field.has_trapping is False
    assert field.TrappingRate_n is None
    with pytest.raises(ValueError, match="has no electron trapping rate"):
        field.get_trap_e(0.0, 0.0, 25.0)


@pytest.mark.parametrize(
    ("trapping", "said"),
    [
        ([], "must be a table"),
        ({"available": False, "source": "none"}, "must be a table"),
        (
            {"by_bias": {"57": {"available": "false", "source": "none"}}},
            "available='false'",
        ),
        ({"by_bias": {"57": {"available": 0, "source": "none"}}}, "available=0"),
        (
            {"by_bias": {"57": {"available": False, "source": "tdr"}}},
            "available=False and source='tdr'",
        ),
        (
            {"by_bias": {"57": {"available": True, "source": "none"}}},
            "available=True and source='none'",
        ),
        (
            {"by_bias": {"not-a-bias": {"available": False, "source": "none"}}},
            "not named by a bias",
        ),
        (None, "must be a table"),
        ({"by_bias": {"nan": {"available": False, "source": "none"}}}, "finite bias"),
        ({"by_bias": {"inf": {"available": False, "source": "none"}}}, "finite bias"),
        ({"by_bias": {"-inf": {"available": False, "source": "none"}}}, "finite bias"),
        (
            {
                "by_bias": {
                    "57": {"available": False, "source": "none"},
                    "57.0": {"available": True, "source": "tdr"},
                }
            },
            "name the same bias",
        ),
        (
            {
                "by_bias": {
                    "-100.12345678901234": {"available": False, "source": "none"},
                    "-100.123456789": {"available": True, "source": "tdr"},
                }
            },
            "name the same bias",
        ),
    ],
)
def test_a_damaged_trapping_record_is_refused(
    tmp_path: Path, trapping, said: str
) -> None:
    _solved(tmp_path, ["z"])
    (tmp_path / "node.json").write_text(
        json.dumps({"axes": ["z"], "trapping": trapping})
    )

    with pytest.raises(ValueError, match=said):
        _field(tmp_path)


@pytest.mark.parametrize(
    ("written", "said"),
    [("{not json", "is not valid JSON"), ("[]", "not a JSON object")],
)
def test_a_damaged_node_record_is_refused_with_its_path(
    tmp_path: Path, written: str, said: str
) -> None:
    _solved(tmp_path, ["z"])
    (tmp_path / "node.json").write_text(written)

    with pytest.raises(ValueError, match=said) as raised:
        _field(tmp_path)
    assert str(tmp_path / "node.json") in str(raised.value)


def test_a_record_without_trapping_at_a_bias_does_not_hide_the_file_it_contradicts(
    tmp_path: Path,
) -> None:
    _solved(tmp_path, ["z"])
    (tmp_path / "node.json").write_text(
        json.dumps(
            {
                "axes": ["z"],
                "trapping": {"by_bias": {"57": {"available": False, "source": "none"}}},
            }
        )
    )

    with pytest.raises(
        ValueError, match=r"records no (electron|hole) trapping rate at 57 V"
    ):
        _field(tmp_path)


def test_each_bias_of_a_field_keeps_its_own_trapping_record(tmp_path: Path) -> None:
    _solved(tmp_path, ["z"])
    for name in list(FILES):
        content = (tmp_path / name).read_bytes()
        for bias in ("-100", "-200"):
            target = tmp_path / name.replace("57V", f"{bias}V")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
    (tmp_path / "node.json").write_text(
        json.dumps(
            {
                "axes": ["z"],
                "trapping": {
                    "by_bias": {
                        "-100": {"available": False, "source": "none"},
                        "-200": {"available": True, "source": "tdr"},
                    }
                },
            }
        )
    )
    (tmp_path / "TrappingRate_n_-100V.pkl").unlink()
    (tmp_path / "TrappingRate_p_-100V.pkl").unlink()

    without = DevsimField("device", -100, [{"name": "top"}], field_directory=tmp_path)
    assert without.has_trapping is False
    with pytest.raises(ValueError, match="has no electron trapping rate"):
        without.get_trap_e(0.0, 0.0, 25.0)

    with_trapping = DevsimField(
        "device", -200, [{"name": "top"}], field_directory=tmp_path
    )
    assert with_trapping.has_trapping is True
    assert with_trapping.get_trap_e(0.0, 0.0, 25.0) == pytest.approx(28.5)


def _on_mesh(folder: Path, axes: list[str], ends_um: dict[str, tuple[float, float]]) -> None:
    """Every stored quantity on a mesh from end to end along each axis [um],
    five nodes a side, whose value is the place along the last axis in um."""
    lines = [np.linspace(*ends_um[axis], 5) * 1e-4 for axis in axes]
    points = np.stack(np.meshgrid(*lines, indexing="ij"), axis=-1).reshape(-1, len(axes))
    for name in FILES:
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        stored = {
            "points": points[:, 0].tolist() if len(axes) == 1 else points.tolist(),
            "values": (points[:, -1] * 1e4).tolist(),
            "metadata": {"dimension": len(axes)},
        }
        (folder / name).write_bytes(pickle.dumps(stored))
    (folder / "node.json").write_text(json.dumps({"axes": axes}))


@pytest.mark.parametrize(
    ("axes", "mesh_um", "said"),
    [
        # drawn about 0: a deposit at 30 um would be read 30 um off its place
        (["z", "x"], {"z": (0.0, 50.0), "x": (-50.0, 50.0)}, "starts at -50 um along x, the device at 0 um"),
        (["z"], {"z": (-25.0, 25.0)}, "starts at -25 um along z, the device at 0 um"),
        # the last micrometre of the device has no field
        (["z"], {"z": (0.0, 49.0)}, "ends at 49 um along z, short of the device, which ends at 50 um"),
    ],
)
def test_a_field_whose_mesh_is_not_on_the_device_is_not_loaded(
    tmp_path: Path, axes: list[str], mesh_um: dict, said: str
) -> None:
    _on_mesh(tmp_path, axes, mesh_um)

    with pytest.raises(ValueError, match=f"the field of device at 57 V {said}"):
        DevsimField(
            "device", 57, [{"name": "top"}], bounds={"x": [0.0, 100.0], "z": [0.0, 50.0]}, field_directory=tmp_path
        )


def test_a_field_reaching_into_the_substrate_is_loaded(tmp_path: Path) -> None:
    # the device is the 50 um above a substrate of 100 um the field is solved on too
    _on_mesh(tmp_path, ["z"], {"z": (0.0, 150.0)})

    field = DevsimField("device", 57, [{"name": "top"}], bounds={"z": [0.0, 50.0]}, field_directory=tmp_path)

    assert field.get_potential(0.0, 0.0, 30.0) == pytest.approx(30.0)


def test_a_field_taken_back_by_the_pitch_is_loaded(tmp_path: Path) -> None:
    # the mesh is one pitch of a device two pitches wide: along x it ends half
    # way, and a place in the second pitch is read in the first
    _on_mesh(tmp_path, ["z", "x"], {"z": (0.0, 50.0), "x": (0.0, 50.0)})

    field = DevsimField(
        "device",
        57,
        [{"name": "top", "x_span": 0, "y_span": 0}],
        bounds={"x": [0.0, 100.0], "z": [0.0, 50.0]},
        field_directory=tmp_path,
        pitch={"x": 50.0},
        electrode_counts={"x": 2},
    )

    assert field.get_potential(80.0, 0.0, 25.0) == pytest.approx(30.0)


@pytest.mark.parametrize("ends_um", [(0.0, None), (None, 50.0), (None, None)])
def test_bounds_with_an_end_that_is_not_given_are_loaded(
    tmp_path: Path, ends_um: tuple[float | None, float | None]
) -> None:
    _on_mesh(tmp_path, ["z"], {"z": (0.0, 50.0)})

    field = DevsimField(
        "device",
        57,
        [{"name": "top"}],
        bounds={"z": ends_um},
        field_directory=tmp_path,
    )

    assert field.get_potential(0.0, 0.0, 30.0) == pytest.approx(30.0)


@pytest.mark.parametrize(
    ("ends_um", "mesh_um", "said"),
    [
        ((0.0, None), (-25.0, 25.0), "starts at -25 um along z, the device at 0 um"),
        (
            (None, 50.0),
            (0.0, 40.0),
            "ends at 40 um along z, short of the device, which ends at 50 um",
        ),
    ],
)
def test_the_end_that_bounds_gives_is_still_checked(
    tmp_path: Path, ends_um: tuple, mesh_um: tuple, said: str
) -> None:
    _on_mesh(tmp_path, ["z"], {"z": mesh_um})

    with pytest.raises(ValueError, match=f"the field of device at 57 V {said}"):
        DevsimField(
            "device",
            57,
            [{"name": "top"}],
            bounds={"z": ends_um},
            field_directory=tmp_path,
        )


def test_bounds_without_a_far_end_leave_the_row_unfolded(tmp_path: Path) -> None:
    # the device is two pitches wide and the mesh one: with both ends given a
    # place in the second pitch is read in the first; without a far end there
    # is no width to take it back into, and it stays outside the mesh
    _on_mesh(tmp_path, ["z", "x"], {"z": (0.0, 50.0), "x": (0.0, 50.0)})

    def load(x_end: float | None) -> DevsimField:
        return DevsimField(
            "device", 57, [{"name": "top", "x_span": 0, "y_span": 0}],
            bounds={"x": (0.0, x_end), "z": (0.0, 50.0)},
            field_directory=tmp_path, pitch={"x": 50.0}, electrode_counts={"x": 2},
        )  # fmt: skip

    assert load(100.0).get_potential(80.0, 0.0, 25.0) == pytest.approx(30.0)
    assert np.isnan(load(None).get_potential(80.0, 0.0, 25.0))


def test_electric_field_stays_undefined_outside_its_convex_hull(
    tmp_path: Path,
) -> None:
    # 2D mesh in [z, x] with a clipped corner at (z=0.005, x=0.010):
    # inside the convex hull the field is finite (-2e4 V/cm along z);
    # outside the convex hull (within the mesh bounding box) it is NaN
    points = [
        [0.0, 0.0],
        [0.005, 0.0],
        [0.0, 0.010],
        [0.005, 0.004],
        [0.002, 0.010],
    ]
    values = [2.0e4 * z for z, _ in points]
    for name in FILES:
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        stored = {
            "points": points,
            "values": values,
            "metadata": {"dimension": 2},
        }
        (tmp_path / name).write_bytes(pickle.dumps(stored))
    (tmp_path / "node.json").write_text(json.dumps({"axes": ["z", "x"]}))

    field = DevsimField(
        "device",
        57,
        [{"name": "top"}],
        bounds={"z": (0.0, 50.0), "x": (0.0, 100.0)},
        field_directory=tmp_path,
    )

    assert field.get_e_field(20.0, 0.0, 10.0) == pytest.approx((0.0, 0.0, -2.0e4))
    assert not all(np.isfinite(field.get_e_field(90.0, 0.0, 45.0)))
    assert field.get_e_field(20.0, 0.0, 10.0) == pytest.approx((0.0, 0.0, -2.0e4))


@pytest.mark.parametrize(
    ("axes", "ends_um"),
    [
        (["z"], {"z": (0.0, 50.0)}),
        (["z", "x"], {"z": (0.0, 50.0), "x": (0.0, 40.0)}),
        (["z", "x", "y"], {"z": (0.0, 50.0), "x": (0.0, 40.0), "y": (0.0, 40.0)}),
    ],
)
def test_get_w_p_clamps_out_of_mesh_coordinates_in_1d_2d_and_3d(
    tmp_path: Path, axes: list[str], ends_um: dict[str, tuple[float, float]]
) -> None:
    lines = [np.linspace(*ends_um[axis], 3) * 1e-4 for axis in axes]
    points = np.stack(np.meshgrid(*lines, indexing="ij"), axis=-1).reshape(-1, len(axes))
    z_index = axes.index("z")
    z_um = points[:, z_index] * 1e4
    weighting = 1.0 - z_um / 50.0
    for name in FILES:
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        values = weighting if "weightingfield" in name else z_um
        stored = {
            "points": points[:, 0].tolist() if len(axes) == 1 else points.tolist(),
            "values": values.tolist(),
            "metadata": {"dimension": len(axes)},
        }
        (tmp_path / name).write_bytes(pickle.dumps(stored))
    (tmp_path / "node.json").write_text(json.dumps({"axes": axes}))

    field = DevsimField(
        "synthetic-wp",
        57,
        [{"name": "top"}],
        bounds=ends_um,
        field_directory=tmp_path,
    )

    # Rounding just past z = 0 clamps to z = 0 (U_w = 1.0); well outside returns 0.0.
    assert field.get_w_p(20.0, 20.0, -3.47e-18, 0) == pytest.approx(1.0, rel=1e-12, abs=0)
    assert field.get_w_p(-5.0, -5.0, -1.0, 0) == 0.0
    # Rounding just past z = 50 um clamps to z = 50 um (U_w = 0.0); well outside returns 0.0.
    assert field.get_w_p(20.0, 20.0, 50.0 + 1.0e-12, 0) == pytest.approx(0.0, abs=1e-12)
    assert field.get_w_p(60.0, 60.0, 55.0, 0) == 0.0
    # Non-finite coordinates return 0.0 instead of raising.
    assert field.get_w_p(20.0, 20.0, float("nan"), 0) == 0.0
    assert field.get_w_p(20.0, 20.0, float("inf"), 0) == 0.0


def test_get_w_p_outside_finite_electrode_row_returns_zero_net_charge(
    tmp_path: Path,
) -> None:
    """Finite-row edge residuals must not be extrapolated onto distant grounded electrodes."""
    from raser.core.current.drift import induced_charges

    xs = np.arange(7) * 50.0
    top = [0.04, 0.0, 0.04, 1.0, 0.04, 0.0, 0.04]
    points = [[x * 1e-4, z * 1e-4] for x in xs for z in (0.0, 50.0)]
    values = [u for w in top for u in (w, 0.0)]
    for name in FILES:
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        stored = {
            "points": points,
            "values": values if "weightingfield" in name else [p[1] * 1e4 for p in points],
            "metadata": {"dimension": 2},
        }
        (tmp_path / name).write_bytes(pickle.dumps(stored))
    (tmp_path / "node.json").write_text(json.dumps({"axes": ["x", "z"]}))

    field = DevsimField(
        "finite-row",
        57,
        [{"name": "top"}],
        bounds={"x": (0.0, 300.0), "z": (0.0, 50.0)},
        field_directory=tmp_path,
    )
    assert field.get_w_p(350.0, 0.0, 0.0, 0) == 0.0
    start = (250.0, 0.0, 25.0, 0.0)
    q_net = (
        induced_charges([start, (350.0, 0.0, 0.0, 1e-9)], -1, field, 0)
        + induced_charges([start, (250.0, 0.0, 50.0, 1e-9)], +1, field, 0)
    ).sum()
    assert q_net == pytest.approx(0.0, abs=1e-30)


def test_file_dimension_mismatch_and_zero_span_potential_are_rejected_at_load(
    tmp_path: Path,
) -> None:
    _solved(tmp_path, ["z"])
    doping_path = tmp_path / "NetDoping_0V.pkl"
    doping_path.write_bytes(
        pickle.dumps(
            {
                "points": [[0.0, 0.0], [0.0, 0.005], [0.005, 0.0]],
                "values": [7.0, 7.0, 7.0],
                "metadata": {"dimension": 2},
            }
        )
    )
    with pytest.raises(ValueError, match="has 2 dimensions, the field has 1") as error:
        _field(tmp_path)
    assert str(doping_path) in str(error.value)

    _solved(tmp_path, ["z"])
    pot_path = tmp_path / "Potential_57V.pkl"
    pot_path.write_bytes(
        pickle.dumps(
            {"points": [0.0, 0.0], "values": [0.0, 1.0], "metadata": {"dimension": 1}}
        )
    )
    with pytest.raises(ValueError, match="has no span along z") as error:
        _field(tmp_path)
    assert str(pot_path) in str(error.value)


def test_potential_reload_revalidates_existing_quantities_and_preserves_state_on_failure(
    tmp_path: Path,
) -> None:
    _solved(tmp_path, ["z", "x"])
    for rel in (
        "Potential_57V.pkl",
        "NetDoping_0V.pkl",
        "TrappingRate_p_57V.pkl",
        "TrappingRate_n_57V.pkl",
        "Conductive_57V.pkl",
        "weightingfield/top/Potential_57V.pkl",
    ):
        _along_x(tmp_path, rel, cells=1)
    field = DevsimField(
        "device",
        57,
        [{"name": "top", "x_span": 0}],
        bounds={"x": (0.0, 1000.0), "z": (0.0, 50.0)},
        field_directory=tmp_path,
        pitch={"x": 100.0},
        electrode_counts={"x": 10},
    )
    before = field.get_doping(50.0, 0.0, 25.0)
    assert before == pytest.approx(50.0, rel=1e-12, abs=0)

    wide_pot = tmp_path / "Potential_wide.pkl"
    _along_x(tmp_path, "Potential_wide.pkl", cells=3)
    with pytest.raises(ValueError, match="folded middle cell"):
        field.set_potential(str(wide_pot))
    # Failed reload must leave the previous valid field state untouched.
    assert field.get_doping(50.0, 0.0, 25.0) == pytest.approx(before, rel=1e-12, abs=0)


def test_doping_reload_invalidates_drift_timeout_cache(tmp_path: Path) -> None:
    from types import SimpleNamespace

    from raser.core.current.drift import max_drift_time_of

    _solved(tmp_path, ["z"])
    field = _field(tmp_path)
    device = SimpleNamespace(l_x=10.0, l_y=10.0, l_z=50.0, temperature=300.0)

    def mobility(_temp, doping, _sign, _e):
        return 1000.0 / (1.0 + abs(doping) / 1e15)

    doping_path = tmp_path / "NetDoping_0V.pkl"
    doping_path.write_bytes(
        pickle.dumps(
            {"points": [0.0, 0.005], "values": [0.0, 0.0], "metadata": {"dimension": 1}}
        )
    )
    field.set_doping(str(doping_path))
    first = max_drift_time_of(device, field, mobility)

    doping_path.write_bytes(
        pickle.dumps(
            {
                "points": [0.0, 0.005],
                "values": [1e15, 1e15],
                "metadata": {"dimension": 1},
            }
        )
    )
    field.set_doping(str(doping_path))
    second = max_drift_time_of(device, field, mobility)
    assert second == pytest.approx(2.0 * first, rel=1e-12, abs=0)


@pytest.mark.parametrize(
    "name",
    ["Potential_57V.pkl", "NetDoping_0V.pkl", "weightingfield/top/Potential_57V.pkl"],
)
@pytest.mark.parametrize(
    ("lo", "hi"),
    [
        (1e-10, 0.005),
        (0.005 * 1e-12, 0.005 - 0.005 * 1e-12 / 2),
        (float(np.nextafter(0.005 * 1e-12, 0.0)), 0.005 - 0.005 * 1e-12 / 2),
    ],
)
def test_unfolded_mesh_gap_beyond_query_tolerance_is_rejected_at_load(
    tmp_path: Path, name: str, lo: float, hi: float
) -> None:
    """Any gap that exceeds the mesh-based 1e-12 query tolerance must be rejected at load."""
    _solved(tmp_path, ["z"])
    path = tmp_path / name
    stored = pickle.loads(path.read_bytes())
    stored["points"] = [lo, hi]
    path.write_bytes(pickle.dumps(stored))

    with pytest.raises(ValueError, match="starts at") as error:
        DevsimField(
            "device",
            57,
            [{"name": "top"}],
            bounds={"z": (0.0, 50.0)},
            field_directory=tmp_path,
        )
    assert str(path) in str(error.value)


def test_load_and_query_use_identical_um_to_cm_division_at_nonzero_and_upper_faces(
    tmp_path: Path,
) -> None:
    """Loading and runtime queries must use identical `/ 1e4` conversion at boundary limits."""
    # 3..53 um: low = 3*1e-4 + tol exceeds 3/1e4 + tol by 1 ULP -> rejected at load.
    _solved(tmp_path, ["z"])
    hi = 53.0 / 1e4
    edge_lo = 3.0 * 1e-4 + hi * 1e-12
    for name in FILES:
        path = tmp_path / name
        stored = pickle.loads(path.read_bytes())
        stored["points"] = [edge_lo, hi]
        path.write_bytes(pickle.dumps(stored))
    with pytest.raises(ValueError, match="starts at"):
        DevsimField(
            "device",
            57,
            [{"name": "top"}],
            bounds={"z": (3.0, 53.0)},
            field_directory=tmp_path,
        )

    # 0..48 um: high = 0.0047999999999952 satisfies 48/1e4 <= high + tol -> accepted & readable.
    _solved(tmp_path, ["z"])
    upper_hi = 0.0047999999999952
    for name in FILES:
        path = tmp_path / name
        stored = pickle.loads(path.read_bytes())
        stored["points"] = [0.0, upper_hi]
        stored["values"] = [1.0, 0.0] if "weightingfield" in name or "Potential" in name else [7.0, 7.0]
        path.write_bytes(pickle.dumps(stored))
    field = DevsimField(
        "device",
        57,
        [{"name": "top"}],
        bounds={"z": (0.0, 48.0)},
        field_directory=tmp_path,
    )
    assert field.get_doping(0.0, 0.0, 48.0) == pytest.approx(7.0, rel=1e-12, abs=0)
    assert field.get_w_p(0.0, 0.0, 48.0, 0) == 0.0
    assert math.isfinite(field.get_e_field(0.0, 0.0, 48.0)[2])


def test_devsim_field_requires_field_directory_and_drops_dead_set_and_flux_args(
    tmp_path: Path,
) -> None:
    with pytest.raises(ValueError, match="field_directory"):
        DevsimField("device", 57, [{"name": "top"}])

    _solved(tmp_path, ["z"])
    field = _field(tmp_path)
    assert not hasattr(field, "irradiation_flux")

    for removed in ("field_set", "irradiation_flux"):
        with pytest.raises(TypeError, match=removed):
            DevsimField(
                "device",
                57,
                [{"name": "top"}],
                field_directory=tmp_path,
                **{removed: "unused"},
            )


def test_net_doping_follows_explicit_provenance_and_refuses_missing_tcad_bias(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _write_1d(target: Path, values: list[float]) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        stored = {
            "points": [0.0, 0.005],
            "values": values,
            "metadata": {"dimension": 1},
        }
        target.write_bytes(pickle.dumps(stored))

    def _populate_1d(folder: Path, voltage: float, doping_val: float | None) -> None:
        _write_1d(
            Path(field_pickle_path(folder, "Potential", voltage)),
            [0.0, float(voltage)],
        )
        for prefix in ("Conductive", "TrappingRate_n", "TrappingRate_p"):
            _write_1d(
                Path(field_pickle_path(folder, prefix, voltage)),
                [0.0, 0.0],
            )
        _write_1d(
            Path(
                field_pickle_path(
                    folder / "weightingfield" / "top", "Potential", voltage
                )
            ),
            [0.0, 1.0],
        )
        if doping_val is not None:
            _write_1d(
                Path(field_pickle_path(folder, "NetDoping", voltage)),
                [doping_val, doping_val],
            )

    # 1. Direct TCAD multi-bias import (-100 V and -200 V) in forward and reverse listdir order
    tcad_dir = tmp_path / "tcad_direct"
    tcad_dir.mkdir()
    _populate_1d(tcad_dir, -100.0, -1.0e12)
    _populate_1d(tcad_dir, -200.0, -2.0e12)
    tcad_record = {
        "axes": ["z"],
        "read": {
            "attributes": {"det_name": "dev", "dimension": 1},
            "keys": {
                "bias": {"electrode": "top"},
                "read_out_contact": [{"name": "top"}],
            },
            "files": {},
        },
        "solved": {"potential": [-100.0, -200.0], "weighting": [-100.0, -200.0]},
        "trapping": {
            "by_bias": {
                "-100": {"available": True, "source": "tdr"},
                "-200": {"available": True, "source": "tdr"},
            }
        },
    }
    (tcad_dir / "node.json").write_text(json.dumps(tcad_record), encoding="utf-8")
    names = sorted(os.listdir(tcad_dir))
    real_listdir = os.listdir
    for listing in (names, list(reversed(names))):

        def _ordered_listdir(
            p: os.PathLike[str] | str, _l: list[str] = listing
        ) -> list[str]:
            if Path(p) == tcad_dir:
                return list(_l)
            return real_listdir(p)

        monkeypatch.setattr(os, "listdir", _ordered_listdir)
        loaded_200 = DevsimField(
            "dev",
            -200.0,
            [{"name": "top"}],
            bounds={"z": (0.0, 50.0)},
            field_directory=tcad_dir,
        )
        loaded_100 = DevsimField(
            "dev",
            -100.0,
            [{"name": "top"}],
            bounds={"z": (0.0, 50.0)},
            field_directory=tcad_dir,
        )
        assert loaded_200.get_doping(0.0, 0.0, 25.0) == pytest.approx(-2.0e12)
        assert loaded_100.get_doping(0.0, 0.0, 25.0) == pytest.approx(-1.0e12)
    monkeypatch.undo()

    # Missing target bias (-200 V) MUST raise FileNotFoundError even when 0 V and -100 V exist
    Path(field_pickle_path(tcad_dir, "NetDoping", -200.0)).unlink()
    _write_1d(Path(field_pickle_path(tcad_dir, "NetDoping", 0.0)), [-9.9e12, -9.9e12])
    with pytest.raises(FileNotFoundError, match=r"NetDoping_-200V\.pkl"):
        DevsimField(
            "dev",
            -200.0,
            [{"name": "top"}],
            bounds={"z": (0.0, 50.0)},
            field_directory=tcad_dir,
        )

    # 2. CLI DEVSIM solve (200 V, inputs.settings.imported is None) reads NetDoping_0V.pkl
    devsim_dir = tmp_path / "devsim_cli"
    devsim_dir.mkdir()
    _populate_1d(devsim_dir, 200.0, None)
    _write_1d(Path(field_pickle_path(devsim_dir, "NetDoping", 0.0)), [3.5e12, 3.5e12])
    (devsim_dir / "node.json").write_text(
        json.dumps(
            {
                "axes": ["z"],
                "inputs": {
                    "settings": {"imported": None, "umf": False},
                    "read": {"keys": {"doping": {}, "field": {}}},
                },
                "solved": {"potential": [200.0], "weighting": [200.0]},
            }
        ),
        encoding="utf-8",
    )
    loaded_devsim = DevsimField(
        "dev",
        200.0,
        [{"name": "top"}],
        bounds={"z": (0.0, 50.0)},
        field_directory=devsim_dir,
    )
    assert loaded_devsim.get_doping(0.0, 0.0, 25.0) == pytest.approx(3.5e12)

    # 3. CLI TCAD import (inputs.settings.imported is sha256) reads NetDoping_<V>V.pkl and refuses 0V fallback
    cli_tcad_dir = tmp_path / "tcad_cli"
    cli_tcad_dir.mkdir()
    _populate_1d(cli_tcad_dir, -200.0, -4.5e12)
    _write_1d(
        Path(field_pickle_path(cli_tcad_dir, "NetDoping", 0.0)), [-9.9e12, -9.9e12]
    )
    (cli_tcad_dir / "node.json").write_text(
        json.dumps(
            {
                "axes": ["z"],
                "inputs": {
                    "settings": {"imported": "sha256:deadbeef", "umf": False},
                    "read": {"keys": {"bias": {"electrode": "top"}}},
                },
                "solved": {"potential": [-200.0], "weighting": [-200.0]},
            }
        ),
        encoding="utf-8",
    )
    loaded_cli_tcad = DevsimField(
        "dev",
        -200.0,
        [{"name": "top"}],
        bounds={"z": (0.0, 50.0)},
        field_directory=cli_tcad_dir,
    )
    assert loaded_cli_tcad.get_doping(0.0, 0.0, 25.0) == pytest.approx(-4.5e12)
    Path(field_pickle_path(cli_tcad_dir, "NetDoping", -200.0)).unlink()
    with pytest.raises(FileNotFoundError, match=r"NetDoping_-200V\.pkl"):
        DevsimField(
            "dev",
            -200.0,
            [{"name": "top"}],
            bounds={"z": (0.0, 50.0)},
            field_directory=cli_tcad_dir,
        )

    # 4. Legacy node without explicit provenance: exact bias first, then 0 V, never another non-zero bias
    legacy_dir = tmp_path / "legacy_node"
    legacy_dir.mkdir()
    _populate_1d(legacy_dir, -200.0, -6.0e12)
    _write_1d(
        Path(field_pickle_path(legacy_dir, "NetDoping", -100.0)), [-1.1e12, -1.1e12]
    )
    _write_1d(Path(field_pickle_path(legacy_dir, "NetDoping", 0.0)), [-0.5e12, -0.5e12])
    (legacy_dir / "node.json").write_text(json.dumps({"axes": ["z"]}), encoding="utf-8")
    loaded_legacy_exact = DevsimField(
        "dev",
        -200.0,
        [{"name": "top"}],
        bounds={"z": (0.0, 50.0)},
        field_directory=legacy_dir,
    )
    assert loaded_legacy_exact.get_doping(0.0, 0.0, 25.0) == pytest.approx(-6.0e12)
    Path(field_pickle_path(legacy_dir, "NetDoping", -200.0)).unlink()
    loaded_legacy_zero = DevsimField(
        "dev",
        -200.0,
        [{"name": "top"}],
        bounds={"z": (0.0, 50.0)},
        field_directory=legacy_dir,
    )
    assert loaded_legacy_zero.get_doping(0.0, 0.0, 25.0) == pytest.approx(-0.5e12)
    Path(field_pickle_path(legacy_dir, "NetDoping", 0.0)).unlink()
    with pytest.raises(FileNotFoundError, match=r"NetDoping_-200V\.pkl"):
        DevsimField(
            "dev",
            -200.0,
            [{"name": "top"}],
            bounds={"z": (0.0, 50.0)},
            field_directory=legacy_dir,
        )

    # 5. Conflicting or malformed provenance MUST raise ValueError rather than silently falling back
    conflict_dir = tmp_path / "conflict_node"
    conflict_dir.mkdir()
    _populate_1d(conflict_dir, -200.0, -2.0e12)
    _write_1d(
        Path(field_pickle_path(conflict_dir, "NetDoping", 0.0)), [-9.9e12, -9.9e12]
    )
    bad_records: tuple[dict[str, object], ...] = (
        {
            "axes": ["z"],
            "inputs": {"settings": {"imported": None, "umf": False}},
            "read": {"keys": {"bias": {"electrode": "top"}}},
            "solved": {"potential": [-200.0], "weighting": [-200.0]},
        },
        {
            "axes": ["z"],
            "inputs": {"settings": {"imported": "sha256:deadbeef", "umf": False}},
            "read": {"keys": {"field": {}, "doping": {}}},
            "solved": {"potential": [-200.0], "weighting": [-200.0]},
        },
        {"axes": ["z"], "inputs": {"settings": {"imported": ""}}},
        {"axes": ["z"], "inputs": {"settings": {"imported": False}}},
        {"axes": ["z"], "read": [], "solved": {"potential": [-200.0]}},
        {"axes": ["z"], "read": {"keys": {}}, "solved": None},
        {"axes": ["z"], "read": {"keys": []}, "solved": {"potential": [-200.0]}},
        {"axes": ["z"], "read": {"keys": []}},
    )
    for remove_target in (False, True):
        if remove_target:
            Path(field_pickle_path(conflict_dir, "NetDoping", -200.0)).unlink()
        for bad_record in bad_records:
            (conflict_dir / "node.json").write_text(
                json.dumps(bad_record), encoding="utf-8"
            )
            with pytest.raises(ValueError, match=r"node\.json"):
                DevsimField(
                    "dev",
                    -200.0,
                    [{"name": "top"}],
                    bounds={"z": (0.0, 50.0)},
                    field_directory=conflict_dir,
                )
