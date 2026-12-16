from __future__ import annotations

import json

import matplotlib.pyplot as plt
import numpy as np
import pytest
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.colors import AsinhNorm
from matplotlib.colors import to_rgb
from matplotlib.figure import Figure
from matplotlib.patches import Circle

from raser.cli.raser import main
from raser.core.device.build_device import Detector
from raser.core.device.build_device import device_file
from raser.core.device.draw import doping
from raser.core.device.draw import doping_at
from raser.core.device.draw import doping_expressions
from raser.core.device.draw import doping_profile
from raser.core.device.draw import doping_section
from raser.core.device.draw import draw_inputs
from raser.core.device.draw import figure_names
from raser.core.device.draw import geometry
from raser.core.device.draw import strip_bands_um
from raser.core.device.geometry import physical_electrodes
from raser.supports import figures


@pytest.fixture
def drawn(monkeypatch, tmp_path):
    saved = []
    monkeypatch.setattr(figures, "save", lambda fig, *args: saved.append(fig))

    def capture(plot, device):
        plot(device, tmp_path)
        return saved[-1]

    yield capture
    for fig in saved:
        plt.close(fig)


@pytest.mark.parametrize(
    "name,lower", [("HPK-Si-PiN", 1e11), ("SCIPP-DJ-LGAD-1D", 1e9)]
)
def test_doping_keeps_zero_steps_and_clips_only_the_view(drawn, name, lower):
    device = Detector(name)
    axis = drawn(doping, device).axes[0]
    _, donors, acceptors = doping_profile(device)
    assert axis.get_yscale() == "log"
    assert axis.get_ylim() == pytest.approx((lower, 10**19.5))
    for line, samples in zip(axis.lines, (donors, acceptors), strict=True):
        np.testing.assert_array_equal(line.get_ydata(), samples)
    zero_y = axis.transData.transform((10, 0))[1]
    assert np.isfinite(zero_y) and zero_y < axis.bbox.ymin


@pytest.mark.parametrize(
    "value,scale,limits",
    [("0", "linear", None), ("1e12", "log", (1e11, 1e13)), ("1e8", "log", (1e7, 1e9))],
)
def test_uniform_doping(drawn, value, scale, limits):
    device = Detector("HPK-Si-PiN")
    device.device_dict["doping"] = {"Donors": value, "Acceptors": "0"}
    axis = drawn(doping, device).axes[0]
    assert axis.get_yscale() == scale
    if limits:
        assert axis.get_ylim() == pytest.approx(limits)
    else:
        assert axis.get_ylim()[0] < 0 < axis.get_ylim()[1]
    np.testing.assert_array_equal(axis.lines[1].get_ydata(), 0)


@pytest.mark.parametrize("name", ["3d_column_series", "TAICHU3", "Su2020-Diamond"])
def test_net_doping_preserves_concentrations_and_marks_symmetric_decades(drawn, name):
    device = Detector(name)
    axis, bar = drawn(doping, device).axes
    image = axis.collections[0]
    _, _, net = doping_section(device)
    np.testing.assert_array_equal(image.get_array(), net)
    assert isinstance(image.norm, AsinhNorm)
    assert bar.get_ylabel() == r"Net doping $N_D - N_A$ [$\mathrm{cm}^{-3}$]"
    ticks = bar.get_yticks()
    np.testing.assert_array_equal(ticks, -ticks[::-1])
    assert 0 in ticks
    if net.any():
        positive = ticks[ticks > 0]
        assert positive[0] == pytest.approx(10 * image.norm.linear_width)
        assert positive[-1] == 10 ** np.ceil(np.log10(abs(net).max()))
        assert np.all(np.log10(positive) == np.round(np.log10(positive)))
    else:
        assert image.get_clim() == (-1, 1)
        assert image.norm.linear_width == 1
        assert list(ticks) == [0]


@pytest.mark.parametrize("name", ["AlGaN_GaN_HEMT_TRANSPORT_V1", "pCT_calorimeter"])
def test_devices_without_one_doping_pair_still_raise(name):
    with pytest.raises(ValueError, match="not one expression pair"):
        doping_expressions(Detector(name))


@pytest.mark.parametrize(
    "name,width,height,markers",
    [
        ("HPK-Si-PiN", 1300, 1300, ""),
        ("Su2020-Diamond", 4600, 4600, ""),
        ("3D-LGAD", 35, 35, ""),
        ("ITk-Si-strip", 453, 453, "⋯⋮"),
        ("TAICHU3", 150, 150, "⋯⋮"),
        ("SCIPP-DJ-LGAD-3x3-pixel", 58, 58, ""),
        ("3d_column_series", 50, 50, ""),
        ("ATLAS18LS", 453, 453, ""),
        ("ATLAS18SS", 453, 453, ""),
    ],
)
def test_geometry_uses_physical_scales_and_marks_both_ends(
    drawn, name, width, height, markers
):
    device = Detector(name)
    fig = drawn(geometry, device)
    volume, plan = fig.axes
    assert volume.name == "3d"
    box = volume.get_box_aspect()
    assert box / box[0] == pytest.approx([1, height / width, device.l_z / width])
    assert volume.get_xlim() == pytest.approx((0, width))
    assert volume.get_ylim() == pytest.approx((0, height))
    assert volume.get_zlim() == pytest.approx((device.l_z, 0))
    assert plan.get_aspect() == 1
    assert [t.get_text() for t in fig.legends[0].texts] == [
        "Readout electrode",
        "Substrate / inter-electrode gap",
        "Backplane / bias contact",
    ]
    for marker in "⋯⋮":
        positions = [t.get_position() for t in plan.texts if t.get_text() == marker]
        if marker in markers:
            assert len(positions) == 2
            coord = 0 if marker == "⋯" else 1
            assert positions[0][coord] < 0.5 < positions[1][coord]
        else:
            assert not positions
    if device.electrodes == "pad" or name == "3D-LGAD":
        assert plan.get_ylim() == pytest.approx((device.l_z, 0))
        assert plan.get_ylabel() == figures.label("z", "um")
        if name == "Su2020-Diamond":
            assert plan.lines[1].get_xdata() == pytest.approx((300, 4300))
            assert plan.lines[1].get_ydata() == pytest.approx((300, 300))
            assert plan.texts[1].get_text() == "Readout electrode"
    elif "layout" in device.device_dict:
        rows = device.layout["rows"]
        assert plan.get_xlim() == pytest.approx((0, device.l_x / 1000))
        assert plan.get_ylim() == pytest.approx((0, device.l_y / 1000))
        assert len(plan.patches) == len(rows) + 1
        for rect, row in zip(plan.patches[:-1], rows, strict=True):
            assert [rect.get_y(), rect.get_y() + rect.get_height()] == pytest.approx(
                np.array(row["y_um"]) / 1000
            )
        locator = plan.patches[-1]
        assert locator.get_center() == pytest.approx(
            (device.l_x / 2000, np.mean(rows[0]["y_um"]) / 1000)
        )
        assert (locator.get_width(), locator.get_height()) == pytest.approx(
            (0.453, 0.453)
        )
        assert any(t.get_text() == "3D slice" for t in plan.texts)
        assert all(
            f"{device.p_y / 1000:.1f} mm" in t.get_text()
            and "1280 strips" in t.get_text()
            for t in plan.texts[: len(rows)]
        )
    else:
        assert plan.get_xlim() == pytest.approx((0, width))
        assert plan.get_ylim() == pytest.approx((0, height))
        if name == "ITk-Si-strip":
            assert len(plan.patches) == 6
            assert plan.patches[0].get_width() == pytest.approx(16)
        if name == "TAICHU3":
            assert len(plan.patches) == 36
            assert plan.patches[0].get_width() == device.e_width_x


def test_inset_readout_is_visible_only_in_the_cross_section(drawn):
    fig = drawn(geometry, Detector("Su2020-Diamond"))
    canvas = FigureCanvasAgg(fig)
    canvas.draw()
    rgb = np.asarray(canvas.buffer_rgba())[::-1, :, :3]
    readout = np.round(255 * np.array(to_rgb(figures.ELECTRON)))
    blue = np.all(rgb == readout, axis=2)
    volume, section = fig.axes
    for axis, visible in ((volume, False), (section, True)):
        x0, y0, x1, y1 = map(round, axis.bbox.extents)
        assert bool(blue[y0:y1, x0:x1].any()) == visible


def test_column_dimensions_follow_the_file_and_change_the_draw_node(drawn):
    device = Detector("3d_column_series")
    original = draw_inputs(device)
    device.device_dict["column_radius_um"] = 2.5
    assert draw_inputs(device) != original
    plan = drawn(geometry, device).axes[1]
    circles = [p for p in plan.patches if isinstance(p, Circle)]
    assert {tuple(c.center) for c in circles} == {
        (device.readout_column_x_um, device.readout_column_y_um),
        *map(tuple, device.ground_columns_um),
    }
    assert all(c.radius == 2.5 for c in circles)


def test_step_and_the_doping_profile_of_a_known_device() -> None:
    assert doping_at("step(x-1e-4)", np.array([0.5e-4, 2e-4])) == pytest.approx([0.0, 1.0])

    content = json.loads(device_file("HPK-Si-PiN").read_text(encoding="utf-8"))
    donors_expression = content["doping"]["Donors"]
    acceptors_expression = content["doping"]["Acceptors"]
    donors_on_the_n_side = float(donors_expression.split("*")[0])
    acceptors_in_the_bulk = float(acceptors_expression.split("*")[0].strip())

    depth_um, donors, acceptors = doping_profile(Detector("HPK-Si-PiN"))
    at_half_um = np.argmin(np.abs(depth_um - 0.5))
    at_ten_um = np.argmin(np.abs(depth_um - 10.0))

    assert donors[at_half_um] == pytest.approx(donors_on_the_n_side, rel=1e-12, abs=0)
    assert acceptors[at_ten_um] == pytest.approx(acceptors_in_the_bulk, rel=1e-12, abs=0)
    assert donors[at_ten_um] == pytest.approx(0.0, rel=1e-12, abs=0)


def _device_file_like_itk(tmp_path, change):
    content = json.loads(device_file("ITk-Si-strip").read_text(encoding="utf-8"))
    change(content)
    path = tmp_path / "strip.json"
    path.write_text(json.dumps(content), encoding="utf-8")
    return Detector(str(path))


def test_repeated_strip_windows_include_the_die_margin(drawn, tmp_path):
    device = _device_file_like_itk(
        tmp_path, lambda data: data.update(read_ele_num=3, l_x=300)
    )
    plan = drawn(geometry, device).axes[1]
    expected = [e.extent_x for e in physical_electrodes(device)]
    assert expected[0] == pytest.approx((66.5, 82.5))
    for patch, extent in zip(plan.patches, expected, strict=True):
        assert patch.get_bbox().intervalx == pytest.approx(extent)


@pytest.mark.parametrize(
    "starts,cells,die_width,offset,width",
    [
        ([1, 6, 11], 15, 350, 0, 350),
        ([1, 6, 11, 16, 21, 26, 31], 35, 700, 0, 600),
        ([1, 6, 10, 15, 21, 26, 32, 37], 41, 820, 100, 620),
    ],
)
def test_resistive_window_follows_physical_strips_instead_of_rc_pitch(
    drawn, tmp_path, starts, cells, die_width, offset, width
):
    data = json.loads(device_file("Virtual-HEPHY-SiC-AC-LGAD").read_text())
    data.update(l_x=die_width, read_ele_num=cells)
    layer = data["resistive_layer"]
    layer["strips"] = {
        f"pad{i}": [start, start + 2] for i, start in enumerate(starts, 1)
    }
    layer["grounded"]["right"] = [cells - 1] * 2
    path = tmp_path / "device.json"
    path.write_text(json.dumps(data))
    device = Detector(str(path))
    volume, plan = drawn(geometry, device).axes
    assert volume.get_xlim() == pytest.approx((0, width))
    assert plan.get_xlim() == pytest.approx((0, width))
    first = max(0, (len(starts) - 6) // 2)
    electrodes = physical_electrodes(device)[first : first + 6]
    for patch, electrode in zip(plan.patches, electrodes, strict=True):
        low, high = patch.get_bbox().intervalx
        assert 0 <= low < high <= width
        assert (low + offset, high + offset) == pytest.approx(electrode.extent_x)


def test_the_strip_of_a_single_read_out_electrode_is_that_electrode() -> None:
    bands = strip_bands_um(Detector("ITk-Si-strip"))

    assert len(bands) == 1
    assert bands[0] == pytest.approx((29.75, 45.75), rel=1e-12, abs=0)


def test_the_strips_of_several_read_out_electrodes_are_those_electrodes(tmp_path) -> None:
    def several_contacts(content):
        mesh = content["mesh"]["2D_mesh"]
        top, bottom = mesh["contact"]
        contacts = [
            {**top, "name": "top1", "yl": 0.006, "yh": 0.012},
            {**top, "name": "top2", "yl": 0.018, "yh": 0.024},
            {**top, "name": "top3", "yl": 0.030, "yh": 0.036},
        ]
        mesh["contact"] = [*contacts, bottom]
        content["read_out_contact"] = [{"name": contact["name"]} for contact in contacts]

    bands = strip_bands_um(_device_file_like_itk(tmp_path, several_contacts))

    assert len(bands) == 3
    for band, expected in zip(bands, [(60.0, 120.0), (180.0, 240.0), (300.0, 360.0)]):
        assert band == pytest.approx(expected, rel=1e-12, abs=0)


def test_the_strips_of_a_resistive_layer_span_their_cells() -> None:
    bands = strip_bands_um(Detector("SiC_DC-RSD_strip"))

    assert len(bands) == 3
    for band, expected in zip(bands, [(60.0, 120.0), (180.0, 240.0), (300.0, 360.0)]):
        assert band == pytest.approx(expected, rel=1e-12, abs=0)


def test_a_device_whose_mesh_is_a_tdr_file_does_not_place_its_strips(tmp_path) -> None:
    def from_tdr(content):
        content["mesh"] = {"tcad_mesh": {"file": "strip.tdr"}}

    device = _device_file_like_itk(tmp_path, from_tdr)

    with pytest.raises(ValueError, match="read-out electrodes have no lateral extent"):
        strip_bands_um(device)


def test_the_command_draws_the_geometry_and_the_doping(
    tmp_path, monkeypatch, capsys
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MPLBACKEND", "Agg")

    assert main(["device", "--draw", "HPK-Si-PiN"]) == 0

    (node_json,) = (tmp_path / "HPK-Si-PiN" / "device_draw").glob("*/node.json")
    record = json.loads(node_json.read_text(encoding="utf-8"))
    assert record["stage"] == "device_draw"
    assert record["state"] == "done"
    assert node_json.parent.name == record["fingerprint"][:12]
    plots = node_json.parent / "plots"
    assert (plots / "geometry.png").is_file()
    assert (plots / "doping.png").is_file()
    public = tmp_path / "HPK-Si-PiN" / "device_draw" / "plots"
    assert public.is_symlink() and public.resolve(strict=True) == plots
    out = capsys.readouterr().out
    assert str(public / "geometry.png") in out and node_json.parent.name not in out
    assert not (tmp_path / "HPK-Si-PiN" / "plots").exists()

    depth_um, donors, acceptors = doping_profile(Detector("HPK-Si-PiN"))
    net = donors - acceptors
    assert net[np.argmin(np.abs(depth_um - 0.5))] > 0
    assert net[np.argmin(np.abs(depth_um - 10.0))] < 0


@pytest.mark.parametrize(
    "name",
    ["pCT_tracker", "pCT_calorimeter", "AlGaN_GaN_HEMT_TRANSPORT_V1", "Su2020-Diamond"],
)
def test_a_device_without_a_doping_profile_has_only_its_geometry_drawn(
    name, tmp_path, monkeypatch, capsys
) -> None:
    # pCT_tracker: one acceptor concentration everywhere; pCT_calorimeter: no
    # doping; the HEMT: doping by region; the diamond: none of either sign.
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MPLBACKEND", "Agg")

    assert main(["device", "--draw", name]) == 0
    assert main(["device", "--draw", name]) == 0  # the whole node is found again

    (node_json,) = (tmp_path / name / "device_draw").glob("*/node.json")
    record = json.loads(node_json.read_text(encoding="utf-8"))
    assert record["notes"]["plots"] == ["geometry.png"]
    assert record["inputs"]["figures"] == ["geometry"]
    assert sorted(path.name for path in (node_json.parent / "plots").iterdir()) == [
        "geometry.pdf",
        "geometry.png",
    ]
    assert f"{name} gives no doping profile" in capsys.readouterr().out


@pytest.mark.parametrize("name", ["HPK-Si-PiN", "ITk-Si-strip", "3d_column_series"])
def test_a_doping_that_changes_in_space_keeps_its_figure_and_its_node(name) -> None:
    device = Detector(name)
    assert figure_names(device) == ("geometry", "doping")
    assert "figures" not in draw_inputs(device)


def test_device_draw_diverging_inputs_and_external_path_stay_isolated(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MPLBACKEND", "Agg")
    supplier = tmp_path / "supplier"
    supplier.mkdir()
    content = json.loads(device_file("HPK-Si-PiN").read_text(encoding="utf-8"))
    dev_path = supplier / "device.json"
    dev_path.write_text(json.dumps(content), encoding="utf-8")

    assert main(["device", "--draw", "./supplier/device.json"]) == 0
    (first_json,) = (supplier / "device_draw").glob("*/node.json")
    assert not (tmp_path / "HPK-Si-PiN").exists()
    assert not (supplier / "plots").exists()

    changed = json.loads(json.dumps(content))
    changed["l_z"] = 100
    dev_path.write_text(json.dumps(changed), encoding="utf-8")
    assert main(["device", "--draw", "./supplier/device.json"]) == 0
    nodes_after = sorted(
        p.parent for p in (supplier / "device_draw").glob("*/node.json")
    )
    assert len(nodes_after) == 2
    assert first_json.parent in nodes_after
    public = supplier / "device_draw" / "plots"
    (second,) = set(nodes_after) - {first_json.parent}
    assert public.resolve(strict=True) == second / "plots"
    dev_path.write_text(json.dumps(content), encoding="utf-8")
    assert main(["device", "--draw", "./supplier/device.json"]) == 0
    assert public.resolve(strict=True) == first_json.parent / "plots"
    for node_dir in nodes_after:
        assert (node_dir / "plots" / "geometry.png").is_file()
        assert (node_dir / "plots" / "doping.png").is_file()


def _spatial_scales(monkeypatch):
    """Record, for each figure saved, the scale of every axis labelled in um."""
    scales: list[tuple[str, str, str]] = []
    save = figures.save

    def recording_save(figure, folder, name, *suffixes):
        for axis in figure.axes:
            for label, scale in (
                (axis.get_xlabel(), axis.get_xscale()),
                (axis.get_ylabel(), axis.get_yscale()),
            ):
                if figures.label("", "um").strip() in label:
                    scales.append((name, label, scale))
        return save(figure, folder, name, *suffixes)

    monkeypatch.setattr(figures, "save", recording_save)
    return scales


@pytest.mark.parametrize("device", ["HPK-Si-PiN", "ITk-Si-strip", "SCIPP-DJ-LGAD-3x3-pixel"])
def test_every_length_axis_of_the_device_figures_is_linear(device, tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MPLBACKEND", "Agg")
    scales = _spatial_scales(monkeypatch)

    assert main(["device", "--draw", device]) == 0

    assert {name for name, _, _ in scales} == {"geometry", "doping"}
    assert [entry for entry in scales if entry[2] != "linear"] == []


@pytest.mark.parametrize("device", ["HPK-Si-PiN", "ITk-Si-strip"])
def test_the_doping_figure_is_titled_with_the_device(device, tmp_path, monkeypatch) -> None:
    import matplotlib.pyplot as plt

    monkeypatch.setenv("MPLBACKEND", "Agg")
    saved: dict[str, Figure] = {}
    monkeypatch.setattr(
        figures,
        "save",
        lambda figure, folder, name, *suffixes: saved.setdefault(name, figure),
    )
    my_d = Detector(device)

    doping(my_d, tmp_path)

    try:
        assert saved["doping"].axes[0].get_title() == my_d.det_name
    finally:
        plt.close(saved["doping"])


def test_geometry_leaves_no_open_figure_when_strip_extent_is_missing(tmp_path) -> None:
    import matplotlib.pyplot as plt

    from raser.core.device.draw import geometry

    def missing_yl(content):
        content["mesh"]["2D_mesh"]["contact"][0]["yl"] = None

    device = _device_file_like_itk(tmp_path, missing_yl)
    before = list(plt.get_fignums())

    with pytest.raises(ValueError, match="read-out electrodes have no lateral extent"):
        geometry(device, tmp_path)

    assert list(plt.get_fignums()) == before


def test_prefix_logical_not_evaluates_without_indentation_error() -> None:
    values = np.array([0.0, 1.0, 2.0])
    assert doping_at("!x", values) == pytest.approx([1.0, 0.0, 0.0])
    assert doping_at("!(x > 0.5)", values) == pytest.approx([1.0, 0.0, 0.0])
    assert doping_at("!(x != 0)", values) == pytest.approx([1.0, 0.0, 0.0])


def test_lateral_2d_device_doping_uses_xy_plane(tmp_path, monkeypatch) -> None:
    import matplotlib.pyplot as plt

    monkeypatch.setenv("MPLBACKEND", "Agg")
    device = Detector("3d_column_series")
    y_um, x_um, net = doping_section(device, depths=51, across=51)

    assert (x_um[0], x_um[-1]) == pytest.approx((0.0, 50.0))
    assert (y_um[0], y_um[-1]) == pytest.approx((0.0, 50.0))
    assert net[25, 25] < -1e18
    assert net[0, 0] > 1e18

    saved: dict[str, Figure] = {}
    monkeypatch.setattr(
        figures,
        "save",
        lambda figure, folder, name, *suffixes: saved.setdefault(name, figure),
    )
    doping(device, tmp_path)
    try:
        axis = saved["doping"].axes[0]
        assert axis.get_xlim() == pytest.approx((0.0, 50.0))
        assert axis.get_ylim() == pytest.approx((0.0, 50.0))
        assert axis.get_xlabel() == figures.label("x", "um")
        assert axis.get_ylabel() == figures.label("y", "um")
    finally:
        plt.close(saved["doping"])


def test_doping_rejects_non_finite_values_in_1d_and_2d(tmp_path) -> None:
    import matplotlib.pyplot as plt

    pin = json.loads(device_file("HPK-Si-PiN").read_text(encoding="utf-8"))
    pin["doping"]["Donors"] = "0/x"
    pin["doping"]["Acceptors"] = "0"
    pin_path = tmp_path / "nan_pin.json"
    pin_path.write_text(json.dumps(pin), encoding="utf-8")

    before = list(plt.get_fignums())
    with pytest.raises(ValueError, match="HPK-Si-PiN.*Donors.*finite"):
        doping(Detector(str(pin_path)), tmp_path)
    assert list(plt.get_fignums()) == before

    strip = json.loads(device_file("ITk-Si-strip").read_text(encoding="utf-8"))
    strip["doping"]["Donors"] = "1/x"
    strip["doping"]["Acceptors"] = "0"
    strip_path = tmp_path / "inf_strip.json"
    strip_path.write_text(json.dumps(strip), encoding="utf-8")

    with pytest.raises(ValueError, match="ITk-Si-strip.*NetDoping.*finite"):
        doping(Detector(str(strip_path)), tmp_path)
    assert list(plt.get_fignums()) == before
