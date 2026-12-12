"""Contact footprints, integration weights and the biased field of 3D-LGAD."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

from raser.core.device.build_device import Detector, device_file, device_json

pytestmark = pytest.mark.devsim
NAME = "3D-LGAD"
TOL = 1e-8  # um


@pytest.fixture(scope="module")
def mesh(tmp_path_factory: pytest.TempPathFactory) -> dict:
    import devsim

    from raser.core.field.create_mesh import DevsimMesh

    path = tmp_path_factory.mktemp("column") / "mesh" / "3D-LGAD.msh"
    script = Path(device_file(NAME)).with_suffix(".py")
    subprocess.run([sys.executable, str(script), "--output", str(path)], check=True)
    with path.open() as source:
        assert source.readline().strip() == "$MeshFormat"
        assert source.readline().startswith("2.2 ")
    device = device_json(NAME)
    device["mesh"]["gmsh_mesh"]["file"] = str(path)
    detector = Detector(NAME, device)
    keys = dict(device=NAME, region=NAME)
    DevsimMesh(detector, {"weightfield": False}).mesh_define(write=False)
    try:

        def values(name):
            return np.asarray(devsim.get_node_model_values(**keys, name=name))

        points = np.column_stack([values(axis) for axis in "xyz"]) * 1e4
        return dict(
            device=device,
            points=points,
            cells=np.asarray(devsim.get_element_node_list(**keys)),
            doping=values("NetDoping"),
            couples=np.asarray(devsim.get_edge_model_values(**keys, name="EdgeCouple")),
            contacts={
                name: np.asarray(devsim.get_element_node_list(**keys, contact=name))
                for name in devsim.get_contact_list(device=NAME)
            },
        )
    finally:
        devsim.delete_device(device=NAME)
        devsim.delete_mesh(mesh=NAME)


def _area(faces: np.ndarray) -> float:
    cross = np.cross(faces[:, 1] - faces[:, 0], faces[:, 2] - faces[:, 0])
    return float(np.linalg.norm(cross, axis=1).sum() / 2)


def test_center_stays_on_the_column(mesh: dict) -> None:
    nodes = np.unique(mesh["contacts"]["center"])
    depth, x, y = mesh["points"][nodes].T
    assert np.all(abs(depth) < TOL)
    assert np.all(np.hypot(x - 17.5, y - 17.5) <= 0.25 + TOL)
    np.testing.assert_allclose(mesh["doping"][nodes], 2e20, rtol=1e-3)


def test_center_covers_the_disk(mesh: dict) -> None:
    faces = mesh["points"][mesh["contacts"]["center"]]
    assert 0.98 < _area(faces) / (np.pi * 0.25**2) <= 1


def test_trench_covers_the_front_ring_and_back(mesh: dict) -> None:
    indices = mesh["contacts"]["trench"]
    faces = mesh["points"][indices]
    front = np.all(abs(faces[:, :, 0]) < TOL, axis=1)
    back = np.all(abs(faces[:, :, 0] - 35) < TOL, axis=1)
    assert np.all(front | back)
    # Each front triangle belongs to a single straight side of the ring.
    lateral = faces[front, :, 1:]
    inside = np.all(lateral <= 0.25 + TOL, axis=1) | np.all(
        lateral >= 34.75 - TOL, axis=1
    )
    assert np.all(inside.any(axis=1))
    assert _area(faces[front]) == pytest.approx(35**2 - 34.5**2)
    assert _area(faces[back]) == pytest.approx(35**2)
    assert np.all(mesh["doping"][indices] < -1.9e19)


def test_doping_follows_the_column_shell_and_spherical_tip(mesh: dict) -> None:
    depth, x, y = mesh["points"].T
    r = np.hypot(x - 17.5, y - 17.5)
    column = (depth <= 25 + TOL) & (r <= 0.25 + TOL)
    tip = (np.hypot(depth - 24.75, r) <= 0.75 + TOL) & ~column
    side = (depth <= 24.75 + TOL) & (r <= 0.75 + TOL) & ~column & ~tip
    heavy = (depth >= 30 - TOL) | (
        np.minimum.reduce([x, y, 35 - x, 35 - y]) <= 0.25 + TOL
    )
    assert np.any(tip & (depth < 24.75 - TOL))
    assert np.any(tip & (abs(depth - 25.5) < TOL) & (r < TOL))
    expected = np.select(
        [column, tip, side, heavy], [2e20, 3e17, 5e17, -2e19], default=-2e13
    )
    np.testing.assert_allclose(mesh["doping"], expected, rtol=1e-3)


def test_tetrahedra_fill_the_pixel_to_the_trench_bottom(mesh: dict) -> None:
    vertices = mesh["points"][mesh["cells"]]
    volume = np.abs(np.linalg.det(vertices[:, 1:] - vertices[:, :1])) / 6
    assert np.all(volume > 0)
    assert volume.sum() == pytest.approx(35**3, rel=1e-9)


def test_edge_couplings_are_nonnegative(mesh: dict) -> None:
    couples = mesh["couples"]
    assert np.all(np.isfinite(couples)) and np.any(couples > 0)
    assert np.all(couples >= 0)


@pytest.mark.slow
def test_peak_field_around_the_column_at_57_volts(mesh: dict, tmp_path: Path) -> None:
    import devsim

    from raser.core.field import solver_section

    try:
        solver_section.main(
            dict(
                target=NAME,
                bias=57.0,
                cv=False,
                wf=False,
                irradiation_flux=None,
                _field_directory=str(tmp_path),
                _files={"device": mesh["device"]},
            )
        )
        potential = np.array(
            devsim.get_node_model_values(device=NAME, region=NAME, name="Potential")
        )
    finally:
        solver_section._empty_devsim()
    _check_angular_peaks(mesh["points"], potential)


def _check_angular_peaks(points: np.ndarray, potential: np.ndarray) -> None:
    # Native radial differences at mid-column. Compare all 32 directions,
    # including each with its quarter-turn around the square pixel.
    depth, x, y = points.T
    r = np.hypot(x - 17.5, y - 17.5)
    angle = np.arctan2(y - 17.5, x - 17.5)
    rings = []
    for radius in np.arange(0.55, 0.96, 0.1):
        take = (abs(r - radius) < TOL) & (abs(depth - 12) < TOL)
        assert take.sum() == 32
        rings.append(potential[take][np.argsort(angle[take])])
    peak = np.max(abs(np.diff(rings, axis=0)) / 1e-5, axis=0)  # V/cm
    assert peak.min() > 1e5
    assert np.ptp(peak) / peak.mean() < 0.1
    np.testing.assert_allclose(peak, np.roll(peak, 8), rtol=1e-4)
