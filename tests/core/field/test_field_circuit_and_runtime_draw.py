"""Regression tests for runtime mesh/doping plotting, pure Gmsh mesh plots,
device equivalent-circuit figures, and solve/find _solve_device parity."""

from __future__ import annotations

import json
from contextlib import nullcontext
from pathlib import Path

import pytest

from raser.core.device.build_device import Detector
from raser.core.device.build_device import device_json
from raser.core.field import circuit_draw
from raser.core.field import mesh_draw
from raser.core.field.assets import bias_file_name
from raser.core.field.assets import field_pickle_path
from raser.core.field.reading import Reading
from raser.stages import field as field_stage


def _write_json(path: Path, data: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def _write_minimal_2d_msh(path: Path) -> Path:
    text = "\n".join(
        [
            "$MeshFormat",
            "2.2 0 8",
            "$EndMeshFormat",
            "$PhysicalNames",
            "3",
            '1 1 "readout"',
            '1 2 "ground"',
            '2 3 "bulk"',
            "$EndPhysicalNames",
            "$Nodes",
            "4",
            "1 0 0 0",
            "2 0.005 0 0",
            "3 0 0.005 0",
            "4 0.005 0.005 0",
            "$EndNodes",
            "$Elements",
            "4",
            "1 1 2 1 1 1 2",
            "2 1 2 2 2 3 4",
            "3 2 2 3 3 1 2 3",
            "4 2 2 3 3 2 4 3",
            "$EndElements",
            "",
        ]
    )
    path.write_text(text, encoding="ascii")
    return path


def test_device_circuit_planar_with_undepleted_and_bias_coupling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MPLBACKEND", "Agg")
    content = device_json("HPK-Si-PiN")
    content["bias_resistance_ohm"] = 1e6
    content["coupling_capacitance_pF"] = 100.0
    dev_path = _write_json(tmp_path / "pin.json", content)
    det = Detector(str(dev_path))

    node = tmp_path / "field_node"
    _write_json(
        node / "node.json", {"solved": {"undepleted": [-20.0], "weighting": [-20.0]}}
    )
    _write_json(
        field_pickle_path(
            node / "weightingfield" / "top", "Capacitance", -20.0
        ).with_suffix(".json"),
        {"unit": "F/cm^2", "of": "top", "total": 2.1e-10, "to": {"bot": 2.1e-10}},
    )
    _write_json(
        node / bias_file_name(-20.0, ".undepleted.json"),
        {
            "voltage_V": -20.0,
            "undepleted_width_um": 12.5,
            "specific_resistance_ohm_cm2": 18.0,
            "specific_capacitance_pF": 840.0,
            "per": "cm^2",
        },
    )

    reading = Reading(det)
    before_read = json.loads(json.dumps(reading.read))
    png = circuit_draw.maybe_draw_device_circuit(reading, node, bias=-20.0)
    assert png is not None
    assert png == node / "plots" / "device_circuit_-20V.png"
    assert png.is_file()
    assert png.with_suffix(".pdf").is_file()
    assert reading.read == before_read


def test_device_circuit_strip_row_with_interstrip_coupling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MPLBACKEND", "Agg")
    det = Detector("ITk-Si-strip")
    node = tmp_path / "strip_node"
    _write_json(
        node / "node.json", {"solved": {"undepleted": [-300.0], "weighting": [-300.0]}}
    )
    _write_json(
        field_pickle_path(
            node / "weightingfield" / "top", "Capacitance", -300.0
        ).with_suffix(".json"),
        {
            "unit": "F/cm",
            "of": "top",
            "total": 1.2e-12,
            "to": {"bot": 3.0e-13, "neighbour1": 3.5e-13, "neighbour2": 1.0e-13},
            "neighbours_coupled": 2,
        },
    )
    _write_json(
        node / bias_file_name(-300.0, ".undepleted.json"),
        {
            "voltage_V": -300.0,
            "undepleted_width_um": 0.0,
            "specific_resistance_ohm_cm2": 0.0,
            "specific_capacitance_pF": None,
            "per": "cm^2",
        },
    )

    png = circuit_draw.maybe_draw_device_circuit(det, node, bias=-300.0)
    assert png == node / "plots" / "device_circuit_-300V.png"
    assert png.is_file()

    # Repeated strip row imported from TCAD does not store inter-strip couplings: explicit skip.
    assert (
        circuit_draw.maybe_draw_device_circuit(det, node, bias=-300.0, is_tcad=True)
        is None
    )


@pytest.mark.parametrize(
    "device_name", ["SiC_DC-RSD_strip", "Virtual-HEPHY-SiC-AC-LGAD"]
)
def test_device_circuit_resistive_layer_dc_and_ac(
    device_name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MPLBACKEND", "Agg")
    det = Detector(device_name)
    contact = det.device_dict["resistive_layer"]["contact"]
    assert det.voltage is not None
    bias = float(det.voltage)
    node = tmp_path / device_name
    _write_json(
        node / "node.json", {"solved": {"undepleted": [bias], "weighting": [bias]}}
    )
    _write_json(
        field_pickle_path(
            node / "weightingfield" / contact, "Capacitance", bias
        ).with_suffix(".json"),
        {"unit": "F/cm", "of": contact, "total": 4.5e-12, "to": {"bot": 4.5e-12}},
    )
    _write_json(
        node / bias_file_name(bias, ".undepleted.json"),
        {
            "voltage_V": bias,
            "undepleted_width_um": 0.0,
            "specific_resistance_ohm_cm2": 0.0,
            "specific_capacitance_pF": None,
            "per": "cm^2",
        },
    )

    png = circuit_draw.maybe_draw_device_circuit(det, node, bias=bias)
    assert png is not None
    assert png.is_file()
    assert png.with_suffix(".pdf").is_file()


def test_device_circuit_skips_hemt_explicitly(tmp_path: Path) -> None:
    det = Detector("AlGaN_GaN_HEMT_TRANSPORT_V1")
    assert circuit_draw.maybe_draw_device_circuit(det, tmp_path, bias=0.0) is None


def test_pure_gmsh_mesh_plot_reads_msh_without_doping(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("gmsh")
    monkeypatch.setenv("MPLBACKEND", "Agg")
    msh = _write_minimal_2d_msh(tmp_path / "mini.msh")
    det = Detector("3d_column_series")
    plots = tmp_path / "plots"

    out = mesh_draw.draw_msh(msh, plots, det)
    assert out == plots / "mesh.png"
    assert out.is_file()
    assert out.with_suffix(".pdf").is_file()
    assert not (plots / "mesh_doping.png").exists()


def test_solve_passes_solve_device_to_ready_mesh_matching_find(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    raw = device_json("HPK-Si-PiN")
    sentinel = {**raw, "det_name": "normalized_section_sentinel"}
    seen: list[str] = []

    monkeypatch.setattr(field_stage, "_solve_device", lambda device, asked: sentinel)

    def capture_ready_mesh(my_d):
        seen.append(my_d.det_name)
        return nullcontext({})

    monkeypatch.setattr(field_stage, "_ready_mesh", capture_ready_mesh)
    monkeypatch.setattr(field_stage, "_solve_into", lambda *args, **kwargs: tmp_path)
    monkeypatch.setattr(field_stage, "_view", lambda *args, **kwargs: None)

    field_stage.solve(
        {
            "mode": "full",
            "det_name": "HPK-Si-PiN",
            "input": None,
            "bias": -100.0,
            "irradiation_flux": None,
            "umf": False,
            "flip": False,
            "tcad_trapping": None,
            "own": None,
            "_files": {"device": raw},
        }
    )
    assert seen == ["normalized_section_sentinel"]


@pytest.mark.devsim
@pytest.mark.parametrize(
    ("device_name", "expect_1d_doping"),
    [("HPK-Si-PiN", True), ("ITk-Si-strip", False)],
)
def test_runtime_draw_doping_writes_mesh_and_mesh_doping_for_1d_and_2d(
    device_name: str,
    expect_1d_doping: bool,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import devsim

    from raser.core.field.create_mesh import DevsimMesh

    monkeypatch.setenv("MPLBACKEND", "Agg")
    det = Detector(device_name)
    out_dir = tmp_path / device_name
    try:
        DevsimMesh(
            det, {"weightfield": False}, output_directory=str(out_dir)
        ).mesh_define(write=True)
    finally:
        if det.device in devsim.get_device_list():
            devsim.delete_device(device=det.device)
        if det.device in devsim.get_mesh_list():
            devsim.delete_mesh(mesh=det.device)

    plots = out_dir / "plots"
    # One dimension has no mesh figure: mesh_doping marks its nodes.
    assert (plots / "mesh.png").is_file() is not expect_1d_doping
    assert (plots / "mesh_doping.png").is_file()
    assert (plots / "doping.png").is_file() is expect_1d_doping


def _write_minimal_3d_gmsh_device(tmp_path: Path) -> Path:
    layers = (0.0, 1e-4, 2e-4)
    nodes_3d = [(depth, x, y) for depth in layers for x in layers for y in layers]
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
                tetrahedra.extend(tuple(corner[n] for n in tetra) for tetra in kuhn)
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
        str(len(nodes_3d)),
        *[f"{n} {d!r} {x!r} {y!r}" for n, (d, x, y) in enumerate(nodes_3d, start=1)],
        "$EndNodes",
    ]
    elements: list[tuple[int, int, tuple[int, ...]]] = [
        (2, tag, corners) for tag, corners in triangles
    ]
    elements.extend((4, 3, tetra) for tetra in tetrahedra)
    lines.extend(["$Elements", str(len(elements))])
    lines.extend(
        " ".join(str(v) for v in (n, kind, 2, tag, tag, *corners))
        for n, (kind, tag, corners) in enumerate(elements, start=1)
    )
    lines.append("$EndElements")
    (tmp_path / "tiny_3d.msh").write_text("\n".join(lines) + "\n", encoding="ascii")
    return _write_json(
        tmp_path / "tiny_3d.json",
        {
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
            "doping": {"Donors": "1e16*step(1e-4-x)", "Acceptors": "1e15*step(x-1e-4)"},
            "bias": {"electrode": "bot", "voltage": -10.0},
            "temperature": 300.0,
            "area_factor": 1,
            "read_out_contact": [{"name": "top", "x_span": 0, "y_span": 0}],
            "mesh": {
                "gmsh_mesh": {
                    "file": "tiny_3d.msh",
                    "region": [
                        {
                            "region": "tiny_3d",
                            "material": "Silicon",
                            "gmsh_name": "tiny_3d",
                        }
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
        },
    )


@pytest.mark.devsim
def test_runtime_draw_doping_writes_3d_mesh_and_mesh_doping(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import devsim

    from raser.core.field.create_mesh import DevsimMesh

    monkeypatch.setenv("MPLBACKEND", "Agg")
    det = Detector(str(_write_minimal_3d_gmsh_device(tmp_path)))
    out_dir = tmp_path / "node_3d"
    try:
        DevsimMesh(
            det, {"weightfield": False}, output_directory=str(out_dir)
        ).mesh_define(write=True)
    finally:
        if det.device in devsim.get_device_list():
            devsim.delete_device(device=det.device)
        if det.device in devsim.get_mesh_list():
            devsim.delete_mesh(mesh=det.device)

    plots = out_dir / "plots"
    assert (plots / "mesh.png").is_file()
    assert (plots / "mesh_doping.png").is_file()


@pytest.mark.devsim
def test_full_1d_field_solve_writes_runtime_mesh_and_device_circuit_plots(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from raser.cli.raser import main
    from raser.core.field import solver_section

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MPLBACKEND", "Agg")

    solver_section._empty_devsim()
    try:
        assert main(["field", "HPK-Si-PiN", "-bias", "20"]) == 0
    finally:
        solver_section._empty_devsim()

    (node_json,) = (tmp_path / "HPK-Si-PiN" / "field" / "nodes").glob("*/node.json")
    plots = node_json.parent / "plots"
    assert not (plots / "mesh.png").exists()
    for name in (
        "doping.png",
        "mesh_doping.png",
        "iv.png",
        "cv.png",
        "potential_20V.png",
        "electric_field_20V.png",
        "weighting_potential_top_20V.png",
        "weighting_field_top_20V.png",
        "device_circuit_20V.png",
        "device_circuit_20V.pdf",
    ):
        assert (plots / name).is_file(), f"missing {name} in {plots}"


def test_circuit_schematics_match_spice_netlist_branches_and_connections(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import numpy as np

    monkeypatch.setenv("MPLBACKEND", "Agg")
    # 1. Planar without R_bias/C_cpl: continuous top wire from pad (3.0) to Readout (4.6)
    pin = Detector("HPK-Si-PiN")
    el_pin = circuit_draw.channel_names(pin)
    net_pin, vals_pin = circuit_draw.device_circuit_of(
        pin, el_pin, None, None, None, None
    )
    fig, ax = circuit_draw.plt.subplots()
    try:
        circuit_draw._draw_planar_schematic(ax, el_pin, net_pin, vals_pin)
        top_segments = [
            tuple(np.round(line.get_xdata(), 4))
            for line in ax.lines
            if len(line.get_xdata()) == 2 and np.allclose(line.get_ydata(), 3.2)
        ]
        assert (1.4, 3.0) in top_segments
        assert (3.0, 4.6) in top_segments
        labels = [t.get_text() for t in ax.texts]
        assert any("Readout (top_pad)" in text for text in labels)
    finally:
        circuit_draw.plt.close(fig)

    # 2. Strip row: per-strip C_back matches netlist (4.68, 3.84, 3.6 pF) and optional R_bias/C_cpl appear
    dd_strip = dict(
        device_json("ITk-Si-strip"),
        bias_resistance_ohm=1e6,
        coupling_capacitance_pF=100.0,
    )
    strip = Detector("ITk-Si-strip", device_dict=dd_strip)
    row = {
        "unit": "F/cm",
        "total": 1.2e-12,
        "to": {"neighbour1": 3.5e-13, "neighbour2": 1.0e-13},
        "neighbours_coupled": 2,
    }
    el_s = circuit_draw.channel_names(strip)
    net_s, vals_s = circuit_draw.device_circuit_of(strip, el_s, None, row, None, None)
    fig, ax = circuit_draw.plt.subplots()
    try:
        circuit_draw._draw_strip_row_schematic(ax, el_s, net_s, vals_s)
        labels = [t.get_text().replace("\n", " ") for t in ax.texts]
        assert "C_back 4.68 pF" in labels
        assert "C_back 3.84 pF" in labels
        assert "C_back 3.6 pF" in labels
        assert "R_bias 1 MΩ" in labels
        assert "C_cpl 100 pF" in labels
        assert not any("5.76 pF" in text for text in labels)
    finally:
        circuit_draw.plt.close(fig)

    # 3. Resistive layer: schematic note + representative SPICE branch resistor value
    for dev_name, expected_r in (
        ("SiC_DC-RSD_strip", "47.62 Ω"),
        ("Virtual-HEPHY-SiC-AC-LGAD", "233.3 Ω"),
    ):
        det_r = Detector(dev_name)
        el_r = circuit_draw.channel_names(det_r)
        net_r, vals_r = circuit_draw.device_circuit_of(
            det_r, el_r, None, None, None, None
        )
        fig, ax = circuit_draw.plt.subplots()
        try:
            circuit_draw._draw_resistive_schematic(
                ax, det_r.device_dict["resistive_layer"], net_r, vals_r
            )
            labels = [t.get_text().replace("\n", " ") for t in ax.texts]
            assert any("Schematic RC ladder" in text for text in labels)
            assert any(expected_r in text for text in labels)
        finally:
            circuit_draw.plt.close(fig)


def test_circuit_applicability_and_missing_recorded_undepleted_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MPLBACKEND", "Agg")
    # direct_edep with default bias=None must return None without TypeError
    assert (
        circuit_draw.maybe_draw_device_circuit(Detector("pCT_calorimeter"), tmp_path)
        is None
    )

    det = Detector("HPK-Si-PiN")
    # Missing weighting in solved -> returns None (not solved yet)
    unsolved_wf = tmp_path / "no_wf"
    _write_json(
        unsolved_wf / "node.json", {"solved": {"undepleted": [20.0], "weighting": []}}
    )
    assert circuit_draw.maybe_draw_device_circuit(det, unsolved_wf, bias=20.0) is None

    # Recorded undepleted in node.json but 20.0V.undepleted.json deleted -> must raise FileNotFoundError!
    corrupt = tmp_path / "corrupt"
    _write_json(
        corrupt / "node.json",
        {"solved": {"undepleted": [20.0], "weighting": [20.0]}},
    )
    _write_json(
        field_pickle_path(
            corrupt / "weightingfield" / "top", "Capacitance", 20.0
        ).with_suffix(".json"),
        {"unit": "F/cm^2", "of": "top", "total": 2.1e-10, "to": {"bot": 2.1e-10}},
    )
    with pytest.raises(FileNotFoundError, match=r"20\.0V\.undepleted\.json"):
        circuit_draw.maybe_draw_device_circuit(det, corrupt, bias=20.0)


@pytest.mark.devsim
def test_circuit_param_change_reuses_field_node_and_preserves_both_circuit_plots(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import hashlib
    import os

    from raser.cli.raser import main
    from raser.core.field import solver_section

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MPLBACKEND", "Agg")

    solver_section._empty_devsim()
    try:
        assert main(["field", "HPK-Si-PiN", "-bias", "20"]) == 0
        dev_path = tmp_path / "HPK-Si-PiN" / "device.json"
        dev_path.write_text(json.dumps(device_json("HPK-Si-PiN")), encoding="utf-8")
        assert main(["field", "./HPK-Si-PiN/device.json", "-bias", "20"]) == 0

        link_png = next(
            (tmp_path / "HPK-Si-PiN").glob("field/nodes/*/plots/device_circuit_20V.png")
        )
        target_1 = os.readlink(link_png)
        hash_1 = hashlib.sha256(link_png.read_bytes()).hexdigest()

        updated = dict(
            json.loads(dev_path.read_text(encoding="utf-8")),
            bias_resistance_ohm=1e6,
            coupling_capacitance_pF=100.0,
        )
        dev_path.write_text(json.dumps(updated), encoding="utf-8")
        assert main(["field", "./HPK-Si-PiN/device.json", "-bias", "20"]) == 0

        nodes_found = list((tmp_path / "HPK-Si-PiN").glob("field/nodes/*/node.json"))
        assert len(nodes_found) == 1
        target_2 = os.readlink(link_png)
        hash_2 = hashlib.sha256(link_png.read_bytes()).hexdigest()
        assert target_1 != target_2
        assert hash_1 != hash_2
        assert (link_png.parent / target_1).is_file()
        assert (link_png.parent / target_2).is_file()
        assert (link_png.parent / target_2).with_suffix(".json").is_file()
    finally:
        solver_section._empty_devsim()


@pytest.mark.devsim
def test_runtime_draw_doping_slices_unstructured_3d_mesh_and_preserves_reading(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from raser.core.field import solver_section
    from raser.core.field.create_mesh import DevsimMesh

    monkeypatch.setenv("MPLBACKEND", "Agg")
    dev_path = _write_minimal_3d_gmsh_device(tmp_path)
    msh = tmp_path / "tiny_3d.msh"
    lines = msh.read_text(encoding="ascii").splitlines()
    for i in range(2, 28, 3):
        k = lines.index("$Nodes") + 1 + i
        lines[k] = lines[k].rsplit(" ", 1)[0] + " " + str(1e-4 + (i - 14) * 1e-7)
    msh.write_text("\n".join(lines) + "\n", encoding="ascii")

    det = Detector(str(dev_path))
    out_dir = tmp_path / "runtime_unstructured_3d"
    solver_section._empty_devsim()
    try:
        DevsimMesh(
            Reading(det), {"weightfield": False}, output_directory=str(out_dir)
        ).mesh_define(write=True)
        wrapped = Reading(det)
        mesh_draw.draw_devsim(wrapped, tmp_path / "direct_wrapped")
        assert wrapped.read == {"attributes": {}, "keys": {}, "files": {}}
    finally:
        solver_section._empty_devsim()

    assert (out_dir / "plots" / "mesh.png").is_file()
    assert (out_dir / "plots" / "mesh_doping.png").is_file()
    assert (out_dir / "tiny_3d.dat").is_file()


def test_mesh_data_from_msh_rejects_partial_missing_groups_and_degenerate_elements(
    tmp_path: Path,
) -> None:
    msh = _write_minimal_2d_msh(tmp_path / "mini.msh")
    with pytest.raises(ValueError, match="missing physical group"):
        mesh_draw.mesh_data_from_msh(msh, 2, ("x", "y"), ["bulk", "missing"])

    # Collapse node 3 onto the x-axis -> zero-area triangle
    msh.write_text(
        msh.read_text(encoding="ascii").replace("3 0 0.005 0", "3 0.002 0 0"),
        encoding="ascii",
    )
    with pytest.raises(ValueError, match="degenerate zero-area"):
        mesh_draw.mesh_data_from_msh(msh, 2, ("x", "y"), ["bulk"])


@pytest.mark.devsim
def test_corrupt_draw_caches_rejected_across_all_three_entries_and_legacy_gmsh_backfilled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import shutil

    from raser.cli.raser import main

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MPLBACKEND", "Agg")

    # 1. Corrupt cache rejected for model, device, field --draw (both .png and .pdf)
    for argv, glob_pat in (
        (["model", "--draw", "Diamond"], "model/Diamond/*/plots"),
        (["device", "--draw", "HPK-Si-PiN"], "HPK-Si-PiN/device_draw/*/plots"),
        (["field", "--draw", "HPK-Si-PiN"], "HPK-Si-PiN/field/mesh_check/*/plots"),
    ):
        assert main(argv) == 0
        (plots_dir,) = [
            p
            for p in sorted(tmp_path.glob(glob_pat))
            if p.is_dir()
            and not p.parent.name.startswith(".")
            and not p.parent.name.endswith(".part")
        ]
        victim = next(plots_dir.glob("*.pdf"))
        victim.unlink()
        with pytest.raises(RuntimeError, match="missing expected plot"):
            main(argv)

    # 2. Legacy Gmsh cache without notes.plot backfills plots/mesh.{png,pdf}; missing recorded plot raises
    legacy_root = tmp_path / "legacy"
    legacy_root.mkdir()
    monkeypatch.chdir(legacy_root)
    mesh_root = legacy_root / "3d_column_series" / "field" / "mesh"
    mesh_root.mkdir(parents=True, exist_ok=True)
    # Leading-sorted hidden lock file and stale .part dir reproduce Linux ext4
    # iterdir ordering on macOS too and must never be mistaken for a node dir.
    (mesh_root / ".000000000000.lock").touch()
    (mesh_root / "000000000000.part").mkdir()
    assert main(["field", "--draw", "3d_column_series"]) == 0
    (mesh_dir,) = [
        p
        for p in sorted(mesh_root.iterdir())
        if p.is_dir()
        and not p.name.startswith(".")
        and not p.name.endswith(".part")
        and (p / "node.json").is_file()
    ]
    shutil.rmtree(mesh_dir / "plots")
    rec = json.loads((mesh_dir / "node.json").read_text(encoding="utf-8"))
    rec["notes"].pop("plot", None)
    (mesh_dir / "node.json").write_text(
        json.dumps(rec, indent=2) + "\n", encoding="utf-8"
    )

    assert main(["field", "--draw", "3d_column_series"]) == 0
    assert (mesh_dir / "plots" / "mesh.png").is_file()
    assert (mesh_dir / "plots" / "mesh.pdf").is_file()
    assert (
        json.loads((mesh_dir / "node.json").read_text(encoding="utf-8"))["notes"][
            "plot"
        ]
        == "plots/mesh.png"
    )

    (mesh_dir / "plots" / "mesh.png").unlink()
    with pytest.raises(RuntimeError, match="missing recorded mesh plot"):
        main(["field", "--draw", "3d_column_series"])


def test_model_draw_plot_is_deterministic_across_dict_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import hashlib

    from raser.core.model import draw as model_draw

    monkeypatch.setenv("MPLBACKEND", "Agg")
    d_a = tmp_path / "a"
    d_b = tmp_path / "b"
    model_draw.draw("Si", d_a)
    models = model_draw.AVALANCHE_MODELS["Si"]
    first = next(iter(models))
    models[first] = models.pop(first)
    try:
        model_draw.draw("Si", d_b)
    finally:
        while next(iter(models)) != first:
            k = next(iter(models))
            models[k] = models.pop(k)
    assert (
        hashlib.sha256((d_a / "ionization_coefficient.png").read_bytes()).hexdigest()
        == hashlib.sha256((d_b / "ionization_coefficient.png").read_bytes()).hexdigest()
    )


def test_resistive_layer_partial_depletion_excludes_undepleted_resistor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MPLBACKEND", "Agg")
    det = Detector("SiC_DC-RSD_strip")
    electrodes = circuit_draw.channel_names(det)
    net, vals = circuit_draw.device_circuit_of(
        det, electrodes, None, None, (1000.0, 1e-9), None
    )
    reps = circuit_draw._representative_resistors(net)
    assert len(reps) == 2
    assert all(val < 100.0 for val in reps)
    fig, ax = circuit_draw.plt.subplots()
    try:
        circuit_draw._draw_resistive_schematic(
            ax, det.device_dict["resistive_layer"], net, vals
        )
        seg_labels = [t.get_text() for t in ax.texts if "R_seg" in t.get_text()]
        assert seg_labels
        assert not any("kΩ" in text for text in seg_labels)
    finally:
        circuit_draw.plt.close(fig)


def test_strip_row_with_bias_resistor_has_zero_label_patch_overlap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MPLBACKEND", "Agg")
    node = tmp_path / "strip_node"
    _write_json(
        node / "node.json", {"solved": {"undepleted": [-300.0], "weighting": [-300.0]}}
    )
    _write_json(
        field_pickle_path(
            node / "weightingfield" / "top", "Capacitance", -300.0
        ).with_suffix(".json"),
        {
            "unit": "F/cm",
            "of": "top",
            "total": 1.2e-12,
            "to": {"bot": 3.0e-13, "neighbour1": 3.5e-13, "neighbour2": 1.0e-13},
            "neighbours_coupled": 2,
        },
    )
    _write_json(
        node / bias_file_name(-300.0, ".undepleted.json"),
        {
            "voltage_V": -300.0,
            "undepleted_width_um": 0.0,
            "specific_resistance_ohm_cm2": 0.0,
            "specific_capacitance_pF": None,
            "per": "cm^2",
        },
    )
    det = Detector(
        "ITk-Si-strip",
        device_dict=dict(
            device_json("ITk-Si-strip"),
            bias_resistance_ohm=1e6,
            coupling_capacitance_pF=100.0,
        ),
    )
    orig_save = circuit_draw.figures.save
    overlaps: list[tuple[str, list[float]]] = []

    def check_save(fig, *args):
        fig.canvas.draw()
        ax = fig.axes[0]
        for text in ax.texts:
            if text.get_text().startswith("C_back"):
                bb = text.get_window_extent()
                hits = [
                    bb.intersection(bb, patch.get_window_extent()).width
                    for patch in ax.patches
                    if bb.overlaps(patch.get_window_extent())
                ]
                overlaps.append((text.get_text(), hits))
        return orig_save(fig, *args)

    monkeypatch.setattr(circuit_draw.figures, "save", check_save)
    assert circuit_draw.maybe_draw_device_circuit(det, node, -300.0) is not None
    assert len(overlaps) == 3
    assert all(hits == [] for _, hits in overlaps)


@pytest.mark.devsim
def test_partially_coplanar_3d_mesh_slices_full_area_without_duplicates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import numpy as np

    monkeypatch.setenv("MPLBACKEND", "Agg")
    dev_path = _write_minimal_3d_gmsh_device(tmp_path)
    msh = tmp_path / "tiny_3d.msh"
    lines = msh.read_text(encoding="ascii").splitlines()
    k = lines.index("$Nodes") + 1 + 14
    lines[k] = lines[k].rsplit(" ", 1)[0] + " 0.00011"
    msh.write_text("\n".join(lines) + "\n", encoding="ascii")

    det = Detector(str(dev_path))
    data = mesh_draw.mesh_of(det)
    pts, els = data["points"], data["elements"]
    layer = float(np.unique(pts[:, 2])[1])
    h, v, tris, val = mesh_draw.slice_tetrahedra_on_plane(
        pts, els, pts[:, 0] + 3.0 * pts[:, 1], 2, layer, 1, 0
    )
    pts2 = np.column_stack([v, h])
    area = float(np.abs(np.linalg.det(pts2[tris[:, 1:]] - pts2[tris[:, :1]])).sum() / 2)
    assert len(tris) == 14
    assert area == pytest.approx(4.0, abs=1e-12)
    assert float(np.max(np.abs(val - v - 3.0 * h))) < 1e-14

    saved: dict[str, object] = {}
    monkeypatch.setattr(
        mesh_draw.figures,
        "save",
        lambda fig, folder, name, *suffixes: saved.setdefault(name, fig),
    )
    mesh_draw.mesh_doping(data, tmp_path, "mixed_3d")
    fig = saved["mesh_doping"]
    try:
        assert fig.axes[0].texts[0].get_text() == "slice at y = 1 um"  # type: ignore[attr-defined]
    finally:
        circuit_draw.plt.close(fig)  # type: ignore[arg-type]


@pytest.mark.devsim
def test_legacy_gmsh_backfill_refuses_symlink_into_templates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import shutil

    from raser.cli.raser import main
    from raser.supports import paths

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MPLBACKEND", "Agg")
    templates_copy = shutil.copytree(paths.TEMPLATES, tmp_path / "pkg" / "templates")
    monkeypatch.setattr(paths, "TEMPLATES", templates_copy)

    assert main(["field", "--draw", "3d_column_series"]) == 0
    node_json = next(tmp_path.glob("3d_column_series/field/mesh/*/node.json"))
    rec = json.loads(node_json.read_text(encoding="utf-8"))
    rec["notes"].pop("plot")
    old_text = json.dumps(rec)
    node_json.write_text(old_text, encoding="utf-8")
    (node_json.parent / "plots").rename(node_json.parent / "oldplots")
    (node_json.parent / "plots").symlink_to(templates_copy / "bmos")

    with pytest.raises(SystemExit):
        main(["field", "--draw", "3d_column_series"])
    assert list((templates_copy / "bmos").glob("mesh.*")) == []
    assert node_json.read_text(encoding="utf-8") == old_text


@pytest.mark.devsim
def test_partial_cv_completion_still_refreshes_device_circuit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os
    import subprocess
    import sys

    env = {
        **os.environ,
        "PYTHONPATH": str(Path(__file__).resolve().parents[3] / "src"),
        "MPLBACKEND": "Agg",
    }
    r1 = subprocess.run(
        [
            sys.executable,
            "-c",
            'from raser.cli.raser import main; raise SystemExit(main(["field","HPK-Si-PiN","-bias","20","-iv","-wf"]))',
        ],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
    )
    assert r1.returncode == 0, r1.stderr
    link_png = next(
        (tmp_path / "HPK-Si-PiN").glob("field/nodes/*/plots/device_circuit_20V.png")
    )
    target_1 = os.readlink(link_png)
    dev_path = tmp_path / "HPK-Si-PiN" / "device.json"
    dev_path.write_text(
        json.dumps(
            dict(
                device_json("HPK-Si-PiN"),
                bias_resistance_ohm=1e6,
                coupling_capacitance_pF=100.0,
            )
        ),
        encoding="utf-8",
    )
    r2 = subprocess.run(
        [
            sys.executable,
            "-c",
            'from raser.cli.raser import main; raise SystemExit(main(["field","./HPK-Si-PiN/device.json","-bias","20"]))',
        ],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
    )
    assert r2.returncode == 0, r2.stderr
    target_2 = os.readlink(link_png)
    assert target_1 != target_2
    assert (link_png.parent / target_1).is_file()
    assert (link_png.parent / target_2).is_file()
