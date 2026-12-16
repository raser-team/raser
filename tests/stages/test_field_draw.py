from __future__ import annotations

import json
from pathlib import Path

import pytest

from raser.cli.raser import main
from raser.core.device.build_device import Detector
from raser.supports import figures

pytestmark = pytest.mark.devsim


def _write_minimal_3d_gmsh_device(tmp_path: Path) -> Path:
    """Write a tiny three-dimensional device and its gmsh mesh beside it."""
    layers = (0.0, 1e-4, 2e-4)
    nodes = [(depth, x, y) for depth in layers for x in layers for y in layers]
    index = {
        (depth, x, y): depth * 9 + x * 3 + y + 1
        for depth in range(3)
        for x in range(3)
        for y in range(3)
    }
    kuhn = (
        (0, 1, 3, 7),
        (0, 1, 7, 5),
        (0, 2, 7, 3),
        (0, 2, 6, 7),
        (0, 4, 5, 7),
        (0, 4, 7, 6),
    )
    triangles: list[tuple[int, tuple[int, int, int]]] = []
    tetrahedra: list[tuple[int, ...]] = []
    for depth in range(2):
        for x in range(2):
            for y in range(2):
                corner = {
                    0: index[depth, x, y],
                    1: index[depth + 1, x, y],
                    2: index[depth, x + 1, y],
                    3: index[depth + 1, x + 1, y],
                    4: index[depth, x, y + 1],
                    5: index[depth + 1, x, y + 1],
                    6: index[depth, x + 1, y + 1],
                    7: index[depth + 1, x + 1, y + 1],
                }
                tetrahedra.extend(
                    tuple(corner[number] for number in tetra) for tetra in kuhn
                )
                if depth == 0:
                    triangles.append((1, (corner[0], corner[6], corner[2])))
                    triangles.append((1, (corner[0], corner[4], corner[6])))
                if depth == 1:
                    triangles.append((2, (corner[1], corner[3], corner[7])))
                    triangles.append((2, (corner[1], corner[7], corner[5])))

    lines = [
        "$MeshFormat",
        "2.2 0 8",
        "$EndMeshFormat",
        "$PhysicalNames",
        "3",
        '2 1 "top"',
        '2 2 "bot"',
        '3 3 "tiny_3d"',
        "$EndPhysicalNames",
        "$Nodes",
        str(len(nodes)),
    ]
    lines.extend(
        f"{number} {depth!r} {x!r} {y!r}"
        for number, (depth, x, y) in enumerate(nodes, start=1)
    )
    lines.append("$EndNodes")
    elements: list[tuple[int, int, tuple[int, ...]]] = [
        (2, tag, corners) for tag, corners in triangles
    ]
    elements.extend((4, 3, tetra) for tetra in tetrahedra)
    lines.extend(["$Elements", str(len(elements))])
    lines.extend(
        " ".join(str(value) for value in (number, kind, 2, tag, tag, *corners))
        for number, (kind, tag, corners) in enumerate(elements, start=1)
    )
    lines.append("$EndElements")
    (tmp_path / "tiny_3d.msh").write_text("\n".join(lines) + "\n", encoding="ascii")

    device = {
        "det_name": "tiny_3d",
        "det_model": "lgadpixel",
        "electrodes": "pixel",
        "material": "Si",
        "default_dimension": 3,
        "l_x": 2,
        "l_y": 2,
        "l_z": 2,
        "p_x": 2,
        "p_y": 2,
        "x_ele_num": 1,
        "y_ele_num": 1,
        "doping": {
            "Donors": "1e16*step(1e-4-x)",
            "Acceptors": "1e15*step(x-1e-4)",
        },
        "bias": {"electrode": "bot", "voltage": -10.0},
        "temperature": 300.0,
        "area_factor": 1,
        "read_out_contact": [{"name": "top", "x_span": 0, "y_span": 0}],
        "mesh": {
            "gmsh_mesh": {
                "file": "tiny_3d.msh",
                "region": [
                    {"region": "tiny_3d", "material": "Silicon", "gmsh_name": "tiny_3d"}
                ],
                "contact": [
                    {
                        "name": "top",
                        "region": "tiny_3d",
                        "material": "metal",
                        "gmsh_name": "top",
                    },
                    {
                        "name": "bot",
                        "region": "tiny_3d",
                        "material": "metal",
                        "gmsh_name": "bot",
                    },
                ],
            }
        },
    }
    path = tmp_path / "tiny_3d.json"
    path.write_text(json.dumps(device), encoding="utf-8")
    return path


def test_the_command_draws_the_mesh_and_the_doping_into_plots(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MPLBACKEND", "Agg")

    assert main(["field", "--draw", "HPK-Si-PiN"]) == 0

    (node_json,) = (tmp_path / "HPK-Si-PiN" / "field" / "mesh_check").glob(
        "*/node.json"
    )
    node_dir = node_json.parent
    record = json.loads(node_json.read_text(encoding="utf-8"))
    assert record["stage"] == "field_mesh_check"
    assert record["inputs"]["net_doping_scale"] == "asinh"
    assert record["state"] == "done"
    assert node_dir.name == record["fingerprint"][:12]
    plots = node_dir / "plots"
    # A one-dimensional mesh has no mesh figure: mesh_doping marks its nodes.
    assert record["inputs"]["figures"] == ["mesh_doping"]
    assert record["notes"]["plots"] == ["mesh_doping.png"]
    assert sorted(path.name for path in plots.iterdir()) == [
        "mesh_doping.pdf",
        "mesh_doping.png",
    ]
    public = tmp_path / "HPK-Si-PiN" / "field/mesh_check" / "plots"
    assert public.is_symlink() and public.resolve(strict=True) == plots
    out = capsys.readouterr().out
    assert str(public / "mesh_doping.png") in out and node_json.parent.name not in out
    assert not (tmp_path / "HPK-Si-PiN" / "plots").exists()
    assert (tmp_path / "HPK-Si-PiN" / "field" / "config.json").is_file()


def test_a_device_whose_mesh_is_read_from_a_tdr_file_cannot_be_drawn(
    tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MPLBACKEND", "Agg")
    device = Detector("3D-LGAD").device_dict
    device["mesh"] = {"mesher": "sde"}
    path = tmp_path / "3D-LGAD.json"
    path.write_text(json.dumps(device))

    with pytest.raises(SystemExit) as caught:
        main(["field", "--draw", str(path)])

    message = str(caught.value)
    assert "3D-LGAD" in message
    assert '"mesher": "sde"' in message
    plots = tmp_path / "3D-LGAD" / "plots"
    assert not plots.exists() or not any(plots.iterdir())


@pytest.mark.parametrize(
    "argv",
    [["field"], ["field", "HPK-Si-PiN", "--draw", "HPK-Si-PiN"]],
)
def test_the_command_needs_exactly_one_of_a_target_and_a_drawing(
    argv, tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)

    with pytest.raises(SystemExit) as caught:
        main(argv)

    assert isinstance(caught.value.code, str)
    assert "give a device or an experiment folder" in caught.value.code


def test_field_draw_ignores_config_json_in_current_directory(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MPLBACKEND", "Agg")
    experiment = tmp_path / "exp"
    experiment.mkdir()
    (experiment / "config.json").write_text(
        json.dumps({"workflow": "signal", "device": "HPK-Si-PiN"}), encoding="utf-8"
    )
    monkeypatch.chdir(experiment)

    assert main(["field", "--draw", "HPK-Si-PiN"]) == 0

    (node_json,) = (experiment / "HPK-Si-PiN" / "field" / "mesh_check").glob(
        "*/node.json"
    )
    plots = node_json.parent / "plots"
    assert not (plots / "mesh.png").exists()
    assert (plots / "mesh_doping.png").is_file()
    assert not (experiment / "HPK-Si-PiN" / "plots").exists()


@pytest.mark.parametrize("device", ["HPK-Si-PiN", "ITk-Si-strip", "3d_synthetic"])
def test_every_length_axis_of_the_mesh_figures_is_linear(device, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MPLBACKEND", "Agg")
    target = (
        str(_write_minimal_3d_gmsh_device(tmp_path))
        if device == "3d_synthetic"
        else device
    )
    length = figures.label("", "um").strip()
    scales: list[tuple[str, str, str]] = []
    save = figures.save

    def recording_save(figure, folder, name, *suffixes):
        for axis in figure.axes:
            pairs = [
                (axis.get_xlabel(), axis.get_xscale()),
                (axis.get_ylabel(), axis.get_yscale()),
            ]
            if hasattr(axis, "get_zlabel"):
                pairs.append((axis.get_zlabel(), axis.get_zscale()))
            scales.extend(
                (name, label, scale) for label, scale in pairs if length in label
            )
        return save(figure, folder, name, *suffixes)

    monkeypatch.setattr(figures, "save", recording_save)

    assert main(["field", "--draw", target]) == 0

    # One dimension draws no mesh figure; two and three draw both.
    expected = {"mesh_doping"} if device == "HPK-Si-PiN" else {"mesh", "mesh_doping"}
    assert {name for name, _, _ in scales} == expected
    assert [entry for entry in scales if entry[2] != "linear"] == []


def test_the_sections_of_the_strip_run_across_its_pitch_and_down_its_depth(
    tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MPLBACKEND", "Agg")
    saved = {}
    save = figures.save

    def recording_save(figure, folder, name, *suffixes):
        axis = figure.axes[0]
        saved[name] = (
            axis.get_xlim(),
            axis.get_ylim(),
            axis.get_xlabel(),
            axis.get_ylabel(),
            axis.dataLim.get_points(),
        )
        return save(figure, folder, name, *suffixes)

    monkeypatch.setattr(figures, "save", recording_save)

    assert main(["device", "--draw", "ITk-Si-strip"]) == 0
    assert main(["field", "--draw", "ITk-Si-strip"]) == 0

    for name in ("doping", "mesh", "mesh_doping"):
        xlim, ylim, xlabel, ylabel, drawn = saved[name]
        assert xlim == pytest.approx((0.0, 75.5), abs=1e-9)
        assert ylim == pytest.approx((305.0, 0.0), abs=1e-9)
        # What is drawn spans the pitch across and the thickness down; the
        # pixels of the doping image reach half a sample past each edge.
        assert drawn[:, 0] == pytest.approx((0.0, 75.5), abs=0.5)
        assert drawn[:, 1] == pytest.approx((0.0, 305.0), abs=0.5)
        assert xlabel == figures.label("x", "um")
        assert ylabel == figures.label("Depth", "um")


def test_field_draw_diverging_inputs_create_separate_nodes_and_reuse_identical(
    tmp_path, monkeypatch
):
    from raser.core.device.build_device import device_json

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MPLBACKEND", "Agg")
    supplier = tmp_path / "supplier"
    supplier.mkdir()
    content = device_json("HPK-Si-PiN")
    dev_path = supplier / "device.json"
    dev_path.write_text(json.dumps(content), encoding="utf-8")

    assert main(["field", "--draw", "./supplier/device.json"]) == 0
    (first_json,) = (supplier / "field" / "mesh_check").glob("*/node.json")
    first_node = first_json.parent
    assert not (tmp_path / "HPK-Si-PiN").exists()
    assert not (supplier / "plots").exists()

    # Modifying doping creates a second distinct 1:1 node without overwriting the first.
    changed = json.loads(json.dumps(content))
    changed["doping"]["Acceptors"] = "2e12*step(x-1e-4)"
    dev_path.write_text(json.dumps(changed), encoding="utf-8")
    assert main(["field", "--draw", "./supplier/device.json"]) == 0
    nodes_after = sorted(
        p.parent for p in (supplier / "field" / "mesh_check").glob("*/node.json")
    )
    assert len(nodes_after) == 2
    assert first_node in nodes_after
    public = supplier / "field" / "mesh_check" / "plots"
    (second,) = set(nodes_after) - {first_node}
    assert public.resolve(strict=True) == second / "plots"
    for node_dir in nodes_after:
        assert not (node_dir / "plots" / "mesh.png").exists()
        assert (node_dir / "plots" / "mesh_doping.png").is_file()

    # Reverting to original inputs reuses the first node without creating a third.
    dev_path.write_text(json.dumps(content), encoding="utf-8")
    assert main(["field", "--draw", "./supplier/device.json"]) == 0
    nodes_final = sorted(
        p.parent for p in (supplier / "field" / "mesh_check").glob("*/node.json")
    )
    assert nodes_final == nodes_after
    assert public.resolve(strict=True) == first_node / "plots"


def test_field_draw_external_path_unifies_gmsh_asset_and_mesh_check_in_one_project(
    tmp_path, monkeypatch
):
    pytest.importorskip("gmsh")
    from raser.core.device.build_device import device_json

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MPLBACKEND", "Agg")
    supplier = tmp_path / "supplier"
    supplier.mkdir()
    (supplier / "device.json").write_text(
        json.dumps(device_json("3d_column_series")), encoding="utf-8"
    )

    assert main(["field", "--draw", "./supplier/device.json"]) == 0

    (mesh_json,) = (supplier / "field" / "mesh").glob("*/node.json")
    mesh_dir = mesh_json.parent
    assert (mesh_dir / "3d_column_series.msh").is_file()
    assert (mesh_dir / "plots" / "mesh.png").is_file()
    assert not (mesh_dir / "plots" / "mesh_doping.png").exists()

    (check_json,) = (supplier / "field" / "mesh_check").glob("*/node.json")
    check_dir = check_json.parent
    assert (check_dir / "plots" / "mesh.png").is_file()
    assert (check_dir / "plots" / "mesh_doping.png").is_file()
    assert not (tmp_path / "3d_column_series").exists()
    assert not (supplier / "plots").exists()
