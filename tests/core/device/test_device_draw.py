from __future__ import annotations

import json

import numpy as np
import pytest
from matplotlib.figure import Figure

from raser.cli.raser import main
from raser.core.device.build_device import Detector
from raser.core.device.build_device import device_file
from raser.core.device.draw import doping
from raser.core.device.draw import doping_at
from raser.core.device.draw import doping_profile
from raser.core.device.draw import doping_section
from raser.core.device.draw import strip_bands_um
from raser.supports import figures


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
