"""Drift and electrostatic continuity at finite strip terminations."""

import math
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest
from matplotlib.patches import Wedge

from raser.cli.raser import main
from raser.core.current.drift import Cluster, advance
from raser.core.device.build_device import Detector
from raser.core.device.draw import _regional_doping, doping, doping_at, geometry
from raser.core.device.geometry import OutsideSection
from raser.core.device.strip_sections import local_devices
from raser.core.field import gmsh_mesh
from raser.core.field.strip_assembly import StripAssembly
from raser.supports import figures


def test_cnm_uses_a_single_mesh_across_the_gain_boundary(tmp_path):
    device = Detector("CNM-Run9088-S1M-2")
    filename = device.device_dict["mesh"]["gmsh_mesh"]["file"]
    path = tmp_path / filename
    assert gmsh_mesh.generate_mesh(filename, device.device_dict, path)["nodes"] > 0
    from raser.core.device.outer_edge import audit_msh

    summary = audit_msh(path, device.device_dict)
    assert summary["total_area_um2"] == pytest.approx(750 * 45)
    r = np.array([490, 510, 570, 620, 725]) / 1e4
    net = doping_at(device.doping["Donors"], 0.3e-4, r) - doping_at(
        device.doping["Acceptors"], 0.3e-4, r
    )
    assert np.sign(net).tolist() == [1, 1, -1, 1, -1]
    assert doping_at(device.doping["Acceptors"], 1.3e-4, 490e-4) > 1e16
    assert doping_at(device.doping["Acceptors"], 1.3e-4, 510e-4) < 2e12


def test_regional_doping_uses_the_two_physical_layers():
    barrier, buffer = _regional_doping(Detector("AlGaN_GaN_HEMT_TRANSPORT_V1"))
    assert barrier[2][-1] == pytest.approx(buffer[2][0])
    assert buffer[2][0] == pytest.approx(0.02)
    assert np.all(barrier[3] == 0)
    assert np.all(buffer[3] == 1e15)


def test_direct_deposit_writes_and_reuses_geometry_alone(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    for _ in range(2):
        assert main(["device", "--draw", "pCT_calorimeter"]) == 0
        assert "no doping" in capsys.readouterr().out
    assert [file.name for file in tmp_path.rglob("*.png")] == ["geometry.png"]


@pytest.mark.parametrize("name", ["ATLAS18SS", "ATLAS18LS"])
def test_cut_doping_and_shaping_ground(name):
    detector = Detector(name)
    cuts = local_devices(
        detector.device_dict, {"voltage": -30, "irradiation_flux": 1.7e15}
    )
    assert ("rail" in cuts) == (name == "ATLAS18SS")
    assert doping_at(cuts["gap"]["doping"]["Donors"], 0.0, 160e-4) == 0
    assert doping_at(cuts["gap"]["doping"]["Donors"], 0.0, 120e-4) > 0
    if "rail" in cuts:
        assert doping_at(cuts["rail"]["doping"]["Donors"], 0.0, 160e-4) > 0
    assert doping_at(cuts["side"]["doping"]["Donors"], 0.0, 617.25e-4) > 0
    assert cuts["side"]["read_out_contact"] == [{"name": "readout"}]


def test_blend_includes_potential_derivative_and_reverses_normal():
    device = Detector("ATLAS18SS")
    base = SimpleNamespace(
        get_potential=lambda x, y, z: -0.5 * z, get_e_field=lambda *args: (0, 0, 5000)
    )
    local = SimpleNamespace(
        get_potential=lambda x, y, z: -0.5 * z + 2, get_e_field=base.get_e_field
    )
    joined = StripAssembly(
        device, base, dict.fromkeys(("gap", "rail", "end", "side"), local)
    )
    for x, y, axis in [(692.75, 12000, 0), (49012.75, 24510.25, 1), (49012.75, 570, 1)]:
        point = np.array([x, y, 100])
        h = np.eye(3)[axis] * 1e-4
        field = joined.electric(*point)
        derivative = (
            joined.scalar("get_potential", *(point - h))
            - joined.scalar("get_potential", *(point + h))
        ) * 5e7
        assert abs(field[axis]) > 300
        assert field[axis] == pytest.approx(derivative, rel=1e-6)
        assert field[2] == pytest.approx(5000)
    assert (
        joined.electric(692.75, 12000, 100)[0]
        == -joined.electric(device.l_x - 692.75, 12000, 100)[0]
    )
    with pytest.raises(OutsideSection):
        joined.electric(692.75, 12000, 306)


def test_carrier_can_drift_past_the_nominal_row_boundary():
    device = Detector("ATLAS18LS")
    field = SimpleNamespace(
        joined=True,
        get_e_field=lambda *p: (0, 1e4, 0),
        get_doping=lambda *p: -3.2e12,
        get_conductive=lambda *p: False,
    )
    cluster = Cluster.starting(49012.75, 48809.5, 25, 0, 1)
    advance(cluster, device, field, lambda *args: 1000, 3e-11, 1e-10, diffusion=False)
    assert math.isclose(cluster.position[1], 48812.5)
    assert cluster.reason is None


def test_outer_pad_geometry_preserves_mask_radii(monkeypatch, tmp_path):
    saved: dict[str, Any] = {}
    monkeypatch.setattr(
        figures, "save", lambda fig, path, name: saved.setdefault(name, fig)
    )
    device = Detector("CNM-Run9088-S1M-2")
    geometry(device, tmp_path)
    fig = saved["geometry"]
    try:
        volume, plan = fig.axes
        assert volume.name == "3d"
        assert abs(np.diff(volume.get_zlim())[0]) == pytest.approx(351)
        assert plan.get_aspect() == 1
        assert not plan.containers
        rings = [
            (patch.r - patch.width, patch.r)
            for patch in plan.patches
            if isinstance(patch, Wedge) and patch.width is not None
        ]
        assert rings == [
            (0, 750),
            (0, 400),
            (420, 495),
            (500, 535),
            (565, 575),
            (600, 640),
            (605, 635),
            (710, 740),
        ]
    finally:
        figures.plt.close(fig)


def test_hemt_doping_profile_resolves_interface_and_contacts(monkeypatch, tmp_path):
    saved: dict[str, Any] = {}
    monkeypatch.setattr(
        figures, "save", lambda fig, path, name: saved.setdefault(name, fig)
    )
    device = Detector("AlGaN_GaN_HEMT_TRANSPORT_V1")
    doping(device, tmp_path)
    fig = saved["doping"]
    try:
        profile, detail = fig.axes
        assert profile.get_xlim() == pytest.approx([0, 2000])
        assert detail.get_xlim() == pytest.approx([0, 80])
        x, y = detail.lines[-1].get_data()
        (crossing,) = np.flatnonzero(np.diff(y))
        assert x[crossing : crossing + 2] == pytest.approx([20, 20])
        assert y[crossing : crossing + 2] == pytest.approx([0, 1e15])
        contacts = profile.child_axes[0].lines
        assert contacts[0].get_ydata() == pytest.approx([0.02, 2])
        assert contacts[1].get_xdata() == pytest.approx([2, 3])
        assert contacts[2].get_xdata() == pytest.approx([5, 5])
    finally:
        figures.plt.close(fig)
