"""Front detail panels on the device and on the solved mesh."""

import matplotlib.pyplot as plt
import numpy as np
import pytest
from matplotlib.colors import AsinhNorm

from raser.core.device.build_device import Detector
from raser.core.device.draw import doping, doping_section, draw_inputs
from raser.core.field import mesh_draw
from raser.lifecycle import nodes
from raser.stages.field import _mesh_check_inputs
from raser.supports import figures


@pytest.fixture
def capture(monkeypatch, tmp_path):
    saved = []
    monkeypatch.setattr(figures, "save", lambda fig, *args: saved.append(fig))

    def draw(plot, device, *args):
        plot(device, tmp_path, *args)
        return saved[-1]

    yield draw
    for fig in saved:
        plt.close(fig)


@pytest.mark.parametrize(
    "name",
    [
        "ATLAS18SS",
        "ATLAS18LS",
        "ITk-Si-strip",
        "SCIPP-DJ-LGAD-3-strip",
        "SCIPP-DJ-LGAD-3x3-pixel",
        "X1",
        "Virtual-HEPHY-SiC-AC-LGAD",
        "SiC_DC-RSD_strip",
    ],
)
def test_front_implants_are_resampled_with_the_full_section_scale(capture, name):
    device = Detector(name)
    full, zoom, bar = capture(doping, device).axes
    assert full.get_ylim() == (device.l_z, 0)
    end, top = zoom.get_ylim()
    assert top == 0 < end < 0.25 * device.l_z
    assert zoom.get_title() == "Front implants"
    original, detail = full.collections[0], zoom.collections[0]
    assert original.norm is detail.norm
    assert bar.get_ylabel().startswith("Net doping")
    assert isinstance(detail.norm, AsinhNorm)
    _, _, net = doping_section(device, end_um=end)
    np.testing.assert_array_equal(detail.get_array(), net)
    assert np.ptp(net) > 0


def test_front_layout_invalidates_both_single_panel_caches():
    device = Detector("ITk-Si-strip")
    geometry = draw_inputs(device)
    assert geometry["geometry_version"] == 2
    for inputs in (geometry, _mesh_check_inputs(device, {})):
        previous = inputs.copy()
        assert previous.pop("doping_layout") == "front_implants"
        assert nodes.node_of(previous) != nodes.node_of(inputs)


@pytest.mark.parametrize("width", [0.15, 0.3])
def test_deep_layers_do_not_trigger_front_zoom(capture, width):
    device = Detector("ITk-Si-strip")
    device.device_dict["doping"] = {
        "Donors": f"1e18*step({width * device.l_z * 1e-4}-x)",
        "Acceptors": "1e13",
    }
    assert len(capture(doping, device).axes) == 2


@pytest.mark.devsim
def test_mesh_front_uses_same_interpolated_doping_and_colour_scale(capture):
    device = Detector("ITk-Si-strip")
    data = mesh_draw.mesh_of(device)
    full, zoom, bar = capture(mesh_draw.mesh_doping, data, device.det_name).axes
    assert full.get_ylim() == pytest.approx((305, 0))
    assert zoom.get_title() == "Front implants"
    assert 1 < zoom.get_ylim()[0] < 10
    assert zoom.get_ylim()[1] == 0
    assert zoom.get_xlim() == full.get_xlim()
    original, detail = full.images[0], zoom.images[0]
    assert original.norm is detail.norm
    assert isinstance(detail.norm, AsinhNorm)
    assert bar.get_ylabel().startswith("Net doping")
    rows = detail.get_array()
    np.testing.assert_array_equal(rows, original.get_array()[: len(rows)])
    assert rows[0].min() < 0 < rows[0].max()
    assert rows[-1].max() < 0
