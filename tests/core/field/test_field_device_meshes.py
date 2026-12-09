from __future__ import annotations

import numpy as np
import pytest

from raser.core.device.build_device import Detector

# The renamed devices whose mesh is built from their own 1D/2D mesh blocks.
# A region left under the old name fails the solver, which installs the doping
# on `Detector.region`, the device name.
BUILT_IN_MESH_DEVICES = (
    "IMB-CNM-iLGAD",
    "SCIPP-DJ-LGAD-1D",
    "SCIPP-DJ-LGAD-3-strip",
)

NO_DOPING_SOLVE = {"weightfield": False, "ac-weightfield": False}


def _clear() -> None:
    """devsim without its devices and meshes; its solver stays as loaded."""
    import devsim

    for device in devsim.get_device_list():
        devsim.delete_device(device=device)
    for mesh in devsim.get_mesh_list():
        devsim.delete_mesh(mesh=mesh)


@pytest.mark.devsim
@pytest.mark.parametrize("name", BUILT_IN_MESH_DEVICES)
def test_a_renamed_device_builds_its_mesh_and_doping_under_its_own_name(
    name: str,
) -> None:
    import devsim

    from raser.core.field.create_mesh import DevsimMesh

    detector = Detector(name)
    try:
        DevsimMesh(detector, NO_DOPING_SOLVE).mesh_define(write=False)

        assert detector.region == detector.det_name == name
        assert name in devsim.get_region_list(device=name)
        net_doping = devsim.get_node_model_values(
            device=name, region=name, name="NetDoping"
        )
        assert len(net_doping) > 0
    finally:
        _clear()


@pytest.mark.devsim
def test_dj_lgad_mesh_resolves_both_gain_layers_at_uniform_spacing() -> None:
    import devsim

    from raser.core.field.create_mesh import DevsimMesh

    detector = Detector("SCIPP-DJ-LGAD-1D")
    try:
        DevsimMesh(detector, NO_DOPING_SOLVE).mesh_define(write=False)
        depth_cm = np.sort(
            devsim.get_node_model_values(
                device=detector.device, region=detector.region, name="x"
            )
        )
        gain_nodes_cm = depth_cm[
            (depth_cm > 3.5e-4 - 1e-12) & (depth_cm < 6.0e-4 + 1e-12)
        ]

        np.testing.assert_allclose(
            gain_nodes_cm, np.linspace(3.5e-4, 6.0e-4, 51), rtol=0, atol=1e-12
        )
    finally:
        _clear()
