import io
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import matplotlib.pyplot as plt
import numpy as np
import pytest

from raser.core.current.cal_current import electrode_names
from raser.core.device.build_device import Detector
from raser.core.device.build_device import device_file
from raser.core.field.circuit_parameters import device_grid
from raser.core.field.circuit_parameters import device_row
from raser.core.field.device_circuit import DeviceCircuit
from raser.core.field.resistive_layer import shares
from raser.core.readout import draw_network
from raser.core.readout.draw_network import layout
from raser.core.readout.draw_network import layout_geometry
from raser.core.readout.draw_network import schematic
from raser.core.readout.draw_network import waveforms

PNG = b"\x89PNG\r\n\x1a\n"


def _device(name):
    return json.loads(device_file(name).read_text(encoding="utf-8"))


def _strip_device(count=20, pitch=10.0, length_x=None, length_y=1000.0, **layer):
    """A strip device with `count` RC cells of `pitch` um on `length_x` um,
    its strips on the first and the last three cells."""
    content = _device("SiC_DC-RSD_strip")
    content.update(
        {
            "read_ele_num": count,
            "read_out_contact": [{"x_span": 0, "y_span": 0, "name": "node"}],
            "p_x": pitch,
            "l_x": count * pitch if length_x is None else length_x,
            "l_y": length_y,
            "capacitance_pF": 0.0123,
            "resistive_layer": {
                "sheet_resistance": 1000.0,
                "strips": {"left": [1, 3], "right": [count - 4, count - 2]},
                **layer,
            },
        }
    )
    return Detector("SiC_DC-RSD_strip", content)


def _grid_device(count, pitch=20.0, capacitance_pF=0.01):
    """A pixel device with a `count` by `count` resistive grid, its pads on
    the two inner diagonal cells and a grounded ring on the outer cells."""
    content = _device("LBNL-SiC-AC-LGAD")
    content.update(
        {
            "x_ele_num": count,
            "y_ele_num": count,
            "p_x": pitch,
            "p_y": pitch,
            "l_x": count * pitch,
            "l_y": count * pitch,
            "capacitance_pF": capacitance_pF,
            "resistive_layer": {
                "sheet_resistance": 630.0,
                "pads": {
                    "pad1": [1, 1, 1, 1],
                    "pad2": [count - 2, count - 2, count - 2, count - 2],
                },
                "grounded": {
                    "ring": [
                        [0, count - 1, 0, 0],
                        [0, count - 1, count - 1, count - 1],
                        [0, 0, 1, count - 2],
                        [count - 1, count - 1, 1, count - 2],
                    ]
                },
                "coupling": {"thickness": 0.3, "permittivity": 3.9},
            },
        }
    )
    return Detector("LBNL-SiC-AC-LGAD", content)


def _circuit(my_d):
    electrodes = electrode_names(my_d.read_out_contact, my_d.read_ele_num)
    build = device_grid if my_d.is_pixel else device_row
    circuit, _ = build(my_d, electrodes)
    return circuit


def _assert_figure(png, pdf):
    assert png.is_file() and png.stat().st_size > 0
    assert pdf.is_file() and pdf.stat().st_size > 0
    assert png.read_bytes()[:8] == PNG
    assert pdf.read_bytes()[:5] == b"%PDF-"


def _assert_png(png):
    assert png.is_file() and png.stat().st_size > 0
    assert png.read_bytes()[:8] == PNG


def test_pad_grid_layout_coordinates_match_resistive_layer_shares():
    my_d = Detector("LBNL-SiC-AC-LGAD", _device("LBNL-SiC-AC-LGAD"))

    geom = layout_geometry(my_d)

    assert geom["is_grid"] is True
    assert geom["x_bounds"] == pytest.approx((0.0, 1000.0))
    assert geom["y_bounds"] == pytest.approx((0.0, 1000.0))
    # pad1..pad4 sit on [4..5, 4..5], [14..15, 4..5], [14..15, 14..15], [4..5, 14..15]
    assert geom["readouts"]["pad1"] == pytest.approx((200.0, 300.0, 200.0, 300.0))
    assert geom["readouts"]["pad2"] == pytest.approx((700.0, 800.0, 200.0, 300.0))
    assert geom["readouts"]["pad3"] == pytest.approx((700.0, 800.0, 700.0, 800.0))
    assert geom["readouts"]["pad4"] == pytest.approx((200.0, 300.0, 700.0, 800.0))
    # Grounded ring covers the four outer 50 um strips of the 1000 x 1000 um frame.
    assert geom["grounded"]["ring"] == [
        pytest.approx((0.0, 1000.0, 0.0, 50.0)),
        pytest.approx((0.0, 1000.0, 950.0, 1000.0)),
        pytest.approx((0.0, 50.0, 50.0, 950.0)),
        pytest.approx((950.0, 1000.0, 50.0, 950.0)),
    ]
    # A point at the centre of every pad rectangle lands purely on the RC cells
    # declared under that pad in resistive_layer.shares().
    pads = my_d.device_dict["resistive_layer"]["pads"]
    ny = int(my_d.y_ele_num)
    for name, (x0, x1, y0, y1) in geom["readouts"].items():
        x_first, x_last, y_first, y_last = pads[name]
        received = shares(my_d, ((x0 + x1) / 2.0, (y0 + y1) / 2.0))
        assert received
        for node_idx in received:
            ix, iy = divmod(node_idx, ny)
            assert x_first <= ix <= x_last
            assert y_first <= iy <= y_last


def test_strip_row_layout_centres_rc_cells_when_device_is_wider_than_array():
    # 20 cells of 10 um = 200 um centred inside l_x = 250 um -> [25, 225] um.
    my_d = _strip_device(
        count=20,
        pitch=10.0,
        length_x=250.0,
        length_y=1000.0,
        grounded={"guard": [0, 0]},
    )

    geom = layout_geometry(my_d)

    assert geom["is_grid"] is False
    assert geom["x_bounds"] == pytest.approx((25.0, 225.0))
    # left strip is cells 1..3 -> [35, 65] um; right strip is cells 16..18 -> [185, 215] um
    assert geom["readouts"]["left"] == pytest.approx((35.0, 65.0, 0.0, 1000.0))
    assert geom["readouts"]["right"] == pytest.approx((185.0, 215.0, 0.0, 1000.0))
    assert geom["grounded"]["guard"] == [pytest.approx((25.0, 35.0, 0.0, 1000.0))]

    strips = my_d.device_dict["resistive_layer"]["strips"]
    for name, (x0, x1, y0, y1) in geom["readouts"].items():
        first, last = strips[name]
        received = shares(my_d, [(x0 + x1) / 2.0, (y0 + y1) / 2.0])
        assert received
        for node_idx in received:
            assert first <= node_idx <= last


def test_layout_of_a_pad_grid_draws_without_figure_suptitle(tmp_path, monkeypatch):
    my_d = Detector("LBNL-SiC-AC-LGAD", _device("LBNL-SiC-AC-LGAD"))
    captured = {}

    def spy_save(figure, folder, name, *suffixes):
        captured["suptitle"] = figure._suptitle
        captured["texts"] = [text.get_text() for text in figure.axes[0].texts]
        return real_save(figure, folder, name, *suffixes)

    from raser.supports import figures

    real_save = figures.save
    monkeypatch.setattr(figures, "save", spy_save)

    png = layout(
        my_d,
        tmp_path,
        point_um=(250.0, 750.0),
        sheet_ohm=500.0,
        scan_y_um=500.0,
    )

    assert png == tmp_path / "network_layout.png"
    _assert_figure(png, tmp_path / "network_layout.pdf")
    # Per docs/cn/supports/figures.md, figures carry no overall suptitle.
    assert captured["suptitle"] is None
    joined = "\n".join(captured["texts"])
    assert "R_s = 500" in joined
    assert "pF/mm²" in joined
    assert "Grounded: ring" in joined


def test_layout_of_a_strip_row_without_grounded_contact_notes_open_boundary(
    tmp_path, monkeypatch
):
    my_d = _strip_device(count=20, pitch=10.0)
    captured = {}

    from raser.supports import figures

    real_save = figures.save

    def spy_save(figure, folder, name, *suffixes):
        captured["texts"] = [text.get_text() for text in figure.axes[0].texts]
        return real_save(figure, folder, name, *suffixes)

    monkeypatch.setattr(figures, "save", spy_save)

    before = set(plt.get_fignums())
    png = layout(my_d, tmp_path, scan_y_um=500.0)

    assert png == tmp_path / "network_layout.png"
    _assert_figure(png, tmp_path / "network_layout.pdf")
    assert "No grounded contact" in "\n".join(captured["texts"])
    assert set(plt.get_fignums()) == before


def test_layout_moves_a_readout_label_away_from_the_impulse_star(tmp_path, monkeypatch):
    from raser.supports import figures

    my_d = Detector(
        "Virtual-HEPHY-SiC-AC-LGAD",
        _device("Virtual-HEPHY-SiC-AC-LGAD"),
    )
    captured = {}
    real_save = figures.save

    def spy_save(figure, folder, name, *suffixes):
        captured["texts"] = [
            (text.get_text(), text.get_position(), text.get_bbox_patch())
            for text in figure.axes[0].texts
        ]
        return real_save(figure, folder, name, *suffixes)

    monkeypatch.setattr(figures, "save", spy_save)
    png = layout(my_d, tmp_path, point_um=(150.0, 150.0), sheet_ohm=2000.0)
    _assert_figure(png, tmp_path / "network_layout.pdf")
    labels = {this: (pos, patch) for this, pos, patch in captured["texts"]}
    assert "pad2" in labels
    (x, y), patch = labels["pad2"]
    assert abs(y - 150.0) > 30.0
    assert patch is not None


def test_schematic_labels_all_real_outputs_and_spaces_columns(tmp_path, monkeypatch):
    content = json.loads(
        device_file("Virtual-HEPHY-SiC-AC-LGAD").read_text(encoding="utf-8")
    )
    my_d = Detector("Virtual-HEPHY-SiC-AC-LGAD", content)
    circuit, _ = device_row(
        my_d,
        electrode_names(my_d.read_out_contact, my_d.read_ele_num),
        solved_f=0.0123e-12,
        sheet_ohm=2000.0,
    )
    from raser.core.readout import schematic as schematic_module

    captured: list[str] = []
    monkeypatch.setattr(schematic_module.plt, "close", lambda figure=None: None)
    original_draw = schematic_module.draw

    def spy_draw(*args, **kwargs):
        result = original_draw(*args, **kwargs)
        for axis in schematic_module.plt.gcf().axes:
            captured.extend(text.get_text() for text in axis.texts)
        return result

    monkeypatch.setattr(schematic_module, "draw", spy_draw)
    png = schematic(circuit, tmp_path)
    try:
        assert png == tmp_path / "network_schematic.png"
        _assert_png(png)
        assert {"pad1", "pad2", "pad3"}.issubset(captured)
        assert "in" not in captured and "out" not in captured
        assert any(text.startswith("Rxlayer_node2\n") for text in captured)
        assert any(text.startswith("Cpad_node2\n") for text in captured)
    finally:
        schematic_module.plt.close("all")
    assert draw_network._hint("Rxlayer_node2 a b 1") == "Rxlayer_node2 a b 1 ; right 3"
    assert draw_network._hint("Cpad_node2 a b 1") == "Cpad_node2 a b 1 ; up 3"


def test_hephy_row_schematic_preserves_symmetry_and_all_components(
    tmp_path, monkeypatch
):
    from raser.core.readout import schematic as drawing
    from raser.core.readout.circuit import read_subcircuit_text

    device = Detector("Virtual-HEPHY-SiC-AC-LGAD", _device("Virtual-HEPHY-SiC-AC-LGAD"))
    circuit, _ = device_row(
        device, [f"node{k}" for k in range(1, 16)], solved_f=1.7168915175237016e-14
    )
    text = "\n".join(
        [
            ".subckt network pad1_port pad2_port",
            *map(draw_network._hint, circuit.lines),
            ".ends",
        ]
    )
    stage = read_subcircuit_text("network", text)
    nodes, placed = drawing.layout(
        stage, drawing.arrange(stage, drawing.read_hints_text("network", text))
    )
    centers = {
        name: tuple((a + b) / 2 for a, b in zip(*place["ends"]))
        for name, place in placed.items()
    }
    assert len(centers) == len(set(centers.values())) == 36
    axis = nodes["layer_node8"][0]
    for prefix, pairs in (
        ("Rxlayer_node", [(i, 15 - i) for i in range(1, 8)]),
        ("Clayer_node", [(i, 16 - i) for i in range(2, 8)]),
        ("Cpad_node", [(2, 14), (3, 13), (4, 12), (7, 9)]),
    ):
        for left, right in pairs:
            a, b = centers[f"{prefix}{left}"], centers[f"{prefix}{right}"]
            assert a[0] + b[0] == pytest.approx(2 * axis)
            assert a[1] == pytest.approx(b[1])
    assert nodes["pad1_port"][0] + nodes["pad3_port"][0] == pytest.approx(2 * axis)
    assert nodes["pad2_port"][0] == pytest.approx(axis)

    captured = []
    original_close = drawing.plt.close
    monkeypatch.setattr(drawing.plt, "close", lambda figure=None: None)
    try:
        _assert_png(schematic(circuit, tmp_path))
        captured = [text.get_text() for text in drawing.plt.gcf().axes[0].texts]
    finally:
        original_close("all")
    assert {"pad1", "pad2", "pad3"}.issubset(captured)
    assert all(
        any(label.startswith(f"Cpad_node{i}\n") for label in captured)
        for i in (2, 3, 4, 7, 8, 9, 12, 13, 14)
    )


def test_layout_of_a_device_without_a_resistive_layer_is_refused(tmp_path):
    my_d = Detector("HPK-Si-PiN", _device("HPK-Si-PiN"))

    with pytest.raises(ValueError, match="resistive_layer"):
        layout(my_d, tmp_path)


def test_layout_refuses_malformed_grounded_contact_format():
    bad_strip = _strip_device(
        count=10, pitch=20.0, grounded={"guard": [[0, 0], [9, 9]]}
    )
    with pytest.raises(ValueError, match="1D resistive layer"):
        layout_geometry(bad_strip)

    content = _device("LBNL-SiC-AC-LGAD")
    content["resistive_layer"]["grounded"] = {"ring": [0, 19, 0, 0]}
    bad_grid = Detector("LBNL-SiC-AC-LGAD", content)
    with pytest.raises(ValueError, match="2D resistive layer"):
        layout_geometry(bad_grid)


def test_waveforms_of_coincident_readouts_differ_in_linestyle(tmp_path, monkeypatch):
    """Pads symmetric about the impulse carry identical waveforms; the three
    lines must still differ in style, or the last one hides the first."""
    from raser.supports import figures

    captured = {}
    real_save = figures.save

    def spy_save(figure, folder, name, *suffixes):
        lines = figure.axes[0].get_lines()
        captured["linestyles"] = [line.get_linestyle() for line in lines]
        captured["waveforms"] = [np.array(line.get_ydata()) for line in lines]
        return real_save(figure, folder, name, *suffixes)

    monkeypatch.setattr(figures, "save", spy_save)

    bins = 40
    voltage = np.zeros((3, bins))
    # pad1 and pad3 are symmetric about the impulse and coincide; pad2 differs.
    voltage[0, 5] = 3.0e-3
    voltage[1, 5] = -1.0e-3
    voltage[2, 5] = 3.0e-3

    png = waveforms(voltage, ("pad1", "pad2", "pad3"), 5e-12, tmp_path)

    assert png == tmp_path / "network_waveforms.png"
    _assert_figure(png, tmp_path / "network_waveforms.pdf")
    assert len(captured["linestyles"]) == 3
    assert len(set(captured["linestyles"])) == 3
    assert np.array_equal(captured["waveforms"][0], captured["waveforms"][2])
    assert not np.array_equal(captured["waveforms"][0], captured["waveforms"][1])


def test_schematic_of_a_small_row_coupled_row_and_small_grid_is_drawn(tmp_path):
    row = _circuit(_strip_device(count=10, pitch=20.0))
    # A 1D strip row with dielectric coupling uses resistive_grid(n, 1) and
    # emits Rxlayer_ without Rylayer_: it must use the 1D limit (40), not 2D (16).
    coupled_row = _circuit(
        _strip_device(
            count=20,
            pitch=10.0,
            grounded={"guard": [19, 19]},
            coupling={"thickness": 0.5, "permittivity": 3.9},
        )
    )
    grid = _circuit(_grid_device(4))

    row_path = schematic(row, tmp_path / "row")
    coupled_path = schematic(coupled_row, tmp_path / "coupled_row")
    grid_path = schematic(grid, tmp_path / "grid")

    assert row_path == tmp_path / "row" / "network_schematic.png"
    assert coupled_path == tmp_path / "coupled_row" / "network_schematic.png"
    assert grid_path == tmp_path / "grid" / "network_schematic.png"
    _assert_png(row_path)
    _assert_png(coupled_path)
    _assert_png(grid_path)


@pytest.mark.parametrize("count", [6, 20])
def test_schematic_of_a_large_grid_is_skipped_with_an_info_line(
    count, tmp_path, capsys
):
    if count == 20:
        my_d = Detector("LBNL-SiC-AC-LGAD", _device("LBNL-SiC-AC-LGAD"))
    else:
        my_d = _grid_device(count)
    circuit = _circuit(my_d)

    path = schematic(circuit, tmp_path)

    assert path is None
    out = capsys.readouterr().out
    assert "INFO: readout: skipping network_schematic.png" in out
    assert f"{len(circuit.sources)} RC nodes" in out
    assert "network_layout.png" in out
    assert not (tmp_path / "network_schematic.png").exists()


def test_schematic_of_a_circuit_without_readouts_is_refused(tmp_path):
    circuit = DeviceCircuit(lines=(), sources={}, outputs={})

    with pytest.raises(ValueError, match="no read-out"):
        schematic(circuit, tmp_path)


def _standin_circuit(rc_nodes):
    """A stand-in circuit of `rc_nodes` RC nodes in a row, two read-outs."""
    return SimpleNamespace(
        lines=[f"Rxlayer_{k} n{k} n{k + 1} 1k" for k in range(rc_nodes - 1)],
        sources={f"cell{k}": (f"n{k}", "0") for k in range(rc_nodes)},
        outputs={"left": "n0", "right": f"n{rc_nodes - 1}"},
    )


SMALL = _standin_circuit(3)
LARGE = _standin_circuit(draw_network.MAX_SCHEMATIC_1D_NODES + 1)
SCAN_FIGURES = [
    f"{stem}{suffix}"
    for stem in ("network_layout", "network_waveforms", "network_sharing")
    for suffix in (".png", ".pdf")
]


def _node(folder, names):
    (folder / "plots").mkdir(parents=True)
    (folder / "network.h5").write_bytes(b"h5")
    for name in names:
        (folder / "plots" / name).write_text("old")
    return folder


def test_a_node_is_complete_only_with_every_figure_of_its_mode(tmp_path):
    assert draw_network.schematic_drawn(SMALL)
    assert not draw_network.schematic_drawn(LARGE)
    every = [*SCAN_FIGURES, "network_schematic.png"]

    assert draw_network.network_complete(_node(tmp_path / "all", every), "scan", SMALL)
    no_pdf = [name for name in every if name != "network_sharing.pdf"]
    assert not draw_network.network_complete(
        _node(tmp_path / "pdf", no_pdf), "scan", SMALL
    )
    no_schematic = _node(tmp_path / "schematic", SCAN_FIGURES)
    assert not draw_network.network_complete(no_schematic, "scan", SMALL)
    # a circuit too large for a schematic is complete without it
    assert draw_network.network_complete(no_schematic, "scan", LARGE)


def _draw_all(folder, my_d, circuit, points_um, voltage, mode, sheet_ohm, *, skip=()):
    folder.mkdir(parents=True, exist_ok=True)
    written = []
    for name in [*SCAN_FIGURES, "network_schematic.png"]:
        if name not in skip:
            (folder / name).write_text("new")
            written.append(folder / name)
    return written


def _replace(plots):
    return draw_network.replace_plots(plots, None, SMALL, None, None, "scan", 1000.0)


def test_replacing_the_figures_never_loses_the_old_ones(tmp_path, monkeypatch):
    every = [*SCAN_FIGURES, "network_schematic.png"]
    plots = _node(tmp_path / "node", every[:2]) / "plots"
    monkeypatch.setattr(draw_network, "draw_network_figures", _draw_all)

    # the rename of the new figures into place fails: the old ones come back
    real_replace = draw_network.os.replace

    def failing(source, target):
        if str(source).endswith("plots.part"):
            raise OSError("rename refused")
        return real_replace(source, target)

    monkeypatch.setattr(draw_network.os, "replace", failing)
    with pytest.raises(OSError, match="rename refused"):
        _replace(plots)
    assert sorted(path.name for path in plots.iterdir()) == sorted(every[:2])
    assert all(path.read_text() == "old" for path in plots.iterdir())
    assert not (plots.parent / "plots.old").exists()
    monkeypatch.setattr(draw_network.os, "replace", real_replace)

    # a figure that is not drawn stops the swap before the old ones are touched
    def drawn_without_a_pdf(*arguments):
        return _draw_all(*arguments, skip=("network_layout.pdf",))

    monkeypatch.setattr(draw_network, "draw_network_figures", drawn_without_a_pdf)
    with pytest.raises(RuntimeError, match="network_layout.pdf"):
        _replace(plots)
    assert all(path.read_text() == "old" for path in plots.iterdir())

    monkeypatch.setattr(draw_network, "draw_network_figures", _draw_all)
    _replace(plots)
    assert sorted(path.name for path in plots.iterdir()) == sorted(every)
    assert all(path.read_text() == "new" for path in plots.iterdir())
    assert not (plots.parent / "plots.part").exists()
    assert not (plots.parent / "plots.old").exists()


def _assert_lbnl_layout_clear(
    tmp_path, monkeypatch, point_um, *, expected_canvas=None, check_svg=False
):
    from matplotlib.transforms import Bbox
    from raser.supports import figures

    my_d = Detector("LBNL-SiC-AC-LGAD", _device("LBNL-SiC-AC-LGAD"))
    geom = layout_geometry(my_d)
    captured = {}
    real_save = figures.save

    def spy_save(figure, folder, name, *suffixes):
        if expected_canvas is not None:
            assert type(figure.canvas).__name__ == expected_canvas
        with draw_network._measurement_renderer(figure) as renderer:
            axis = figure.axes[0]
            axes_box = axis.get_window_extent(renderer)
            star_lines = [line for line in axis.get_lines() if line.get_marker() == "*"]
            assert len(star_lines) == 1
            sx_px, sy_px = axis.transData.transform(
                (
                    float(star_lines[0].get_xdata()[0]),
                    float(star_lines[0].get_ydata()[0]),
                )
            )
            star_r_px = (6.0 + 0.8) * figure.dpi / 72.0
            star_box = Bbox.from_extents(
                sx_px - star_r_px,
                sy_px - star_r_px,
                sx_px + star_r_px,
                sy_px + star_r_px,
            )
            pad_boxes = {}
            for pad_name, (x0, x1, y0, y1) in geom["readouts"].items():
                p0 = axis.transData.transform((x0, y0))
                p1 = axis.transData.transform((x1, y1))
                pad_boxes[pad_name] = Bbox.from_extents(
                    min(p0[0], p1[0]),
                    min(p0[1], p1[1]),
                    max(p0[0], p1[0]),
                    max(p0[1], p1[1]),
                )
            label_boxes = {}
            for text in axis.texts:
                label = text.get_text()
                if label in geom["readouts"]:
                    patch = text.get_bbox_patch()
                    assert patch is not None
                    label_boxes[label] = patch.get_window_extent(renderer)
            captured["axes_box"] = axes_box
            captured["star_box"] = star_box
            captured["pad_boxes"] = pad_boxes
            captured["label_boxes"] = label_boxes
        if check_svg:
            svg_buffer = io.BytesIO()
            figure.savefig(svg_buffer, format="svg", bbox_inches="tight")
            assert b"<svg" in svg_buffer.getvalue()
        return real_save(figure, folder, name, *suffixes)

    monkeypatch.setattr(figures, "save", spy_save)
    png = layout(my_d, tmp_path, point_um=point_um)
    _assert_figure(png, tmp_path / "network_layout.pdf")

    label_boxes = captured["label_boxes"]
    assert set(label_boxes) == set(geom["readouts"])
    axes_box = captured["axes_box"]
    star_box = captured["star_box"]
    pad_boxes = captured["pad_boxes"]
    for name, lbox in label_boxes.items():
        assert not lbox.overlaps(star_box), f"{name} overlaps star at {point_um}"
        assert lbox.x0 >= axes_box.x0 and lbox.x1 <= axes_box.x1
        assert lbox.y0 >= axes_box.y0 and lbox.y1 <= axes_box.y1
        for other_name, pbox in pad_boxes.items():
            if other_name != name:
                assert not lbox.overlaps(pbox), (
                    f"{name} overlaps {other_name} at {point_um}"
                )
        for other_name, other_lbox in label_boxes.items():
            if other_name != name:
                assert not lbox.overlaps(other_lbox), (
                    f"{name} label overlaps {other_name} label at {point_um}"
                )


@pytest.mark.parametrize(
    "point_um",
    [
        (
            250.0,
            325.0,
        ),  # edge-adjacent above pad1: previously overlapped star concentrically
        (250.0, 250.0),  # pad1 center
        (250.0, 300.0),  # pad1 top border
        (250.0, 200.0),  # pad1 bottom border
        (200.0, 250.0),  # pad1 left border
        (300.0, 250.0),  # pad1 right border
        (200.0, 200.0),  # pad1 bottom-left corner
        (750.0, 225.0),  # inside pad2
        (750.0, 750.0),  # center of pad3
    ],
)
def test_lbnl_layout_pad_labels_never_overlap_impulse_star_or_other_pads(
    tmp_path, monkeypatch, point_um
):
    _assert_lbnl_layout_clear(tmp_path, monkeypatch, point_um)


@pytest.mark.parametrize(
    ("backend", "expected_canvas"),
    [
        ("Agg", "FigureCanvasAgg"),
        ("pdf", "FigureCanvasPdf"),
        ("svg", "FigureCanvasSVG"),
    ],
)
def test_layout_draws_and_clears_star_across_matplotlib_backends(
    tmp_path, backend, expected_canvas
):
    repo_root = Path(__file__).resolve().parents[3]
    test_dir = Path(__file__).resolve().parent
    point_dir = tmp_path / "point"
    suptitle_dir = tmp_path / "suptitle"
    script = (
        "import sys\n"
        "from pathlib import Path\n"
        "import matplotlib\n"
        "import pytest\n"
        f"assert matplotlib.get_backend().lower() == {backend!r}.lower()\n"
        f"sys.path.insert(0, {str(test_dir)!r})\n"
        "import test_draw_network\n"
        "with pytest.MonkeyPatch.context() as mp:\n"
        f"    test_draw_network._assert_lbnl_layout_clear(Path({str(point_dir)!r}), mp, (250.0, 325.0), expected_canvas={expected_canvas!r}, check_svg=True)\n"
        "with pytest.MonkeyPatch.context() as mp:\n"
        f"    test_draw_network.test_layout_of_a_pad_grid_draws_without_figure_suptitle(Path({str(suptitle_dir)!r}), mp)\n"
    )
    completed = subprocess.run(
        [sys.executable, "-c", script],
        cwd=tmp_path,
        env={
            **os.environ,
            "PYTHONPATH": str(repo_root / "src"),
            "MPLBACKEND": backend,
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr


def test_hephy_resistive_schematic_marks_both_grounded_ends() -> None:
    from raser.core.field import circuit_draw

    det = Detector("Virtual-HEPHY-SiC-AC-LGAD")
    electrodes = circuit_draw.channel_names(det)
    net, vals = circuit_draw.device_circuit_of(det, electrodes, None, None, None, None)
    fig, ax = circuit_draw.plt.subplots()
    try:
        circuit_draw._draw_resistive_schematic(
            ax, det.device_dict["resistive_layer"], net, vals
        )
        labels = {text.get_text(): text.get_position() for text in ax.texts}
        assert labels["GND (left)"][0] < 1.5
        assert labels["GND (right)"][0] > 5.9
    finally:
        circuit_draw.plt.close(fig)
