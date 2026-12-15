"""The Gmsh meshes RASER makes: what names a mesh, the check of a mesh file,
and the column cell its generator writes."""

from __future__ import annotations

import copy
import math
import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path

import numpy as np
import pytest

from raser.core.device.build_device import device_file
from raser.core.device.build_device import device_json
from raser.core.field import gmsh_mesh
from raser.core.field.gmsh_mesh.validator import validate_msh
from raser.lifecycle import nodes

NAME = "3d_column_series.msh"
REPOSITORY = Path(__file__).resolve().parents[3]


def _fingerprint(device: dict) -> str:
    return nodes.fingerprint(gmsh_mesh.mesh_fingerprint_inputs(NAME, device))


@pytest.mark.parametrize(
    ("change", "same"),
    [
        (lambda device: device["bias"].update(voltage=-10), True),
        (
            lambda device: device.update(l_z=300),
            True,
        ),  # a key the generator does not read
        (lambda device: device["doping"].update(Donors="2e13"), True),
        (lambda device: device.update(column_radius_um=4), False),
        (lambda device: device.update(ground_columns_um=[[0, 0], [50, 50]]), False),
        (
            lambda device: device["mesh"]["gmsh_mesh"]["region"][0].update(
                gmsh_name="body"
            ),
            False,
        ),
    ],
)
def test_a_mesh_is_named_by_the_keys_its_generator_reads_and_no_other(
    change, same
) -> None:
    device = device_json("3d_column_series")
    changed = copy.deepcopy(device)
    change(changed)
    assert (_fingerprint(changed) == _fingerprint(device)) is same


def test_no_mesh_of_a_registered_name_is_in_the_library_or_its_package() -> None:
    components = device_file("3d_column_series").parents[1]
    assert (
        sorted(
            str(path)
            for name in gmsh_mesh.GENERATORS
            for root in (components, components.parent / "templates")
            for path in root.rglob(name)
        )
        == []
    )
    # Both component and template files are shipped.
    package = tomllib.loads((REPOSITORY / "pyproject.toml").read_text())["tool"][
        "setuptools"
    ]["package-data"]
    assert package["raser"] == ["components/**/*", "templates/**/*"]
    assert "*.msh" in (REPOSITORY / ".gitignore").read_text().split()


_MSH = """$MeshFormat
{version} 0 8
$EndMeshFormat
$PhysicalNames
2
1 1 "readout"
2 2 "bulk"
$EndPhysicalNames
$Nodes
4
1 0 0 0
2 1 0 0
3 0 1 0
4 {x4} {y4} 0
$EndNodes
$Elements
3
1 1 2 1 1 1 2
2 2 2 2 1 1 2 3
3 2 2 2 1 2 4 3
$EndElements
"""

GMSH_MESH = {"region": [{"gmsh_name": "bulk"}], "contact": [{"gmsh_name": "readout"}]}


def _msh(tmp_path: Path, version="2.2", x4=1, y4=1) -> Path:
    path = tmp_path / "cell.msh"
    path.write_text(_MSH.format(version=version, x4=x4, y4=y4))
    return path


def test_a_mesh_with_the_groups_of_its_device_passes_and_is_counted(
    tmp_path: Path,
) -> None:
    pytest.importorskip("gmsh")
    summary = validate_msh(_msh(tmp_path), GMSH_MESH, 2)
    assert (summary["nodes"], summary["elements"]) == (4, 3)
    assert summary["physical_groups"] == {
        "readout": {"dim": 1, "elements": 1},
        "bulk": {"dim": 2, "elements": 2},
    }


@pytest.mark.parametrize(
    ("written", "gmsh_mesh_of", "dimension", "match"),
    [
        ({"version": "4.1"}, GMSH_MESH, 2, "MSH 4.1, not MSH 2.2"),
        (
            {"x4": 0.5, "y4": 0.5},
            GMSH_MESH,
            2,
            "1 elements of dimension 2 are degenerate",
        ),
        ({"x4": "nan"}, GMSH_MESH, 2, "not finite"),
        (
            {},
            {**GMSH_MESH, "contact": [{"gmsh_name": "ground"}]},
            2,
            "no physical group 'ground'",
        ),
        ({}, GMSH_MESH, 3, "physical group 'bulk' has 2 elements of dimension 2"),
    ],
)
def test_a_mesh_unlike_its_device_is_refused(
    tmp_path: Path, written, gmsh_mesh_of, dimension, match
) -> None:
    pytest.importorskip("gmsh")
    with pytest.raises(ValueError, match=match):
        validate_msh(_msh(tmp_path, **written), gmsh_mesh_of, dimension)


@pytest.mark.slow
def test_the_column_cell_is_the_cell_less_its_columns_in_cm(tmp_path: Path) -> None:
    """Heavy: runs Gmsh. The cell is 50 x 50 um less a column of radius 3 um
    in its middle and a quarter of one on each corner: 2500 - 18 pi um^2."""
    gmsh = pytest.importorskip("gmsh")
    device = device_json("3d_column_series")
    path = tmp_path / NAME
    summary = gmsh_mesh.generate_mesh(NAME, device, path)

    assert path.read_text().startswith("$MeshFormat\n2.2 ")
    groups = summary["physical_groups"]
    assert {name: group["dim"] for name, group in groups.items()} == {
        "bulk": 2,
        "readout": 1,
        "ground": 1,
    }
    gmsh.initialize()
    try:
        gmsh.open(str(path))
        tags, coordinates, _ = gmsh.model.mesh.getNodes()
        points = np.asarray(coordinates).reshape(-1, 3) * 1e4  # um
        index = {tag: number for number, tag in enumerate(tags)}
        triangles = np.asarray(gmsh.model.mesh.getElementsByType(2)[1]).reshape(-1, 3)
    finally:
        gmsh.finalize()
    assert points[:, 0].max() == pytest.approx(50.0, abs=1e-9)
    corners = points[np.vectorize(index.get)(triangles)]
    edges = corners[:, 1:] - corners[:, :1]
    area = 0.5 * np.abs(np.cross(edges[:, 0], edges[:, 1])[:, 2]).sum()
    ideal = 2500 - 18 * math.pi
    # The circles are polygons inside them: a little more is left than the ideal.
    assert 0 < (area - ideal) / ideal < 1e-3


# Every key the column cell is made from: written out, so that a key dropped
# from geometry_keys is a test that fails, not one that is not run.
_CELL_KEYS = {
    "column_cell_x_um": 60,
    "column_cell_y_um": 60,
    "column_radius_um": 4,
    "readout_column_x_um": 20,
    "readout_column_y_um": 30,
    "ground_columns_um": [[0, 0], [0, 50], [50, 0]],
}


@pytest.mark.parametrize("key", sorted(_CELL_KEYS))
def test_every_key_of_the_cell_names_another_mesh(key: str) -> None:
    device = device_json("3d_column_series")
    changed = copy.deepcopy(device)
    changed[key] = _CELL_KEYS[key]
    assert _fingerprint(changed) != _fingerprint(device)


def _with_options_of_the_user(home: Path, text: str, code: str) -> tuple[bool, str]:
    """Run `code` in a process of its own whose HOME holds ~/.gmsh-options with
    `text`: whether Gmsh read that file, and what `code` printed. A process
    of its own, as Gmsh looks for HOME once a process."""
    marker = home / "read"
    (home / ".gmsh-options").write_text(f'Printf("read") > "{marker}";\n{text}')
    done = subprocess.run(
        [sys.executable, "-c", code],
        env={**os.environ, "HOME": str(home), "PYTHONPATH": str(REPOSITORY / "src")},
        capture_output=True,
        text=True,
        check=True,
    )
    return marker.exists(), done.stdout.strip()


def test_the_check_of_a_mesh_reads_no_options_of_the_user(tmp_path: Path) -> None:
    pytest.importorskip("gmsh")
    path = _msh(tmp_path)

    read, printed = _with_options_of_the_user(
        tmp_path,
        "",
        "from raser.core.field.gmsh_mesh.validator import validate_msh\n"
        f"s = validate_msh({str(path)!r}, {GMSH_MESH!r}, 2)\n"
        "print(s['nodes'], s['elements'])",
    )

    assert (read, printed) == (False, "4 3")
    # Gmsh reads it when it is let to: the marker is how that is seen.
    assert _with_options_of_the_user(
        tmp_path, "", "import gmsh; gmsh.initialize(); gmsh.finalize()"
    )[0]


def test_the_mesh_made_is_that_of_its_inputs_whatever_the_options_of_the_user(
    tmp_path: Path,
) -> None:
    pytest.importorskip("gmsh")
    plain = tmp_path / "plain.msh"
    gmsh_mesh.generate_mesh(NAME, device_json("3d_column_series"), plain)
    coarse = tmp_path / "coarse.msh"

    read, printed = _with_options_of_the_user(
        tmp_path,
        "Mesh.MeshSizeFactor = 2;\n",
        "from raser.core.device.build_device import device_json\n"
        "from raser.core.field import gmsh_mesh\n"
        f"s = gmsh_mesh.generate_mesh({NAME!r}, device_json('3d_column_series'), {str(coarse)!r})\n"
        "print(s['nodes'], s['elements'])",
    )

    assert (read, printed) == (False, "4525 8826")
    assert coarse.read_bytes() == plain.read_bytes()


def _group_nodes(path: Path, name: str) -> np.ndarray:
    """The nodes [um] of the elements of the physical group `name`."""
    import gmsh

    gmsh.initialize(readConfigFiles=False)
    try:
        gmsh.open(str(path))
        ((dim, tag),) = [
            (dim, tag)
            for dim, tag in gmsh.model.getPhysicalGroups()
            if gmsh.model.getPhysicalName(dim, tag) == name
        ]
        coordinates = gmsh.model.mesh.getNodesForPhysicalGroup(dim, tag)[1]
    finally:
        gmsh.finalize()
    return np.asarray(coordinates).reshape(-1, 3)[:, :2] * 1e4


def test_the_readout_and_ground_groups_are_on_their_own_columns(tmp_path: Path) -> None:
    """The group a contact names is the boundary of its columns: the read-out
    at (25, 25) um, the ground ones on the corners, radius 3 um."""
    pytest.importorskip("gmsh")
    device = device_json("3d_column_series")
    path = tmp_path / NAME
    gmsh_mesh.generate_mesh(NAME, device, path)

    readout = _group_nodes(path, "readout")
    assert np.allclose(np.hypot(*(readout - [25, 25]).T), 3, atol=1e-6)
    ground = _group_nodes(path, "ground")
    corners = np.array(device["ground_columns_um"], dtype=float)
    nearest = np.min(
        np.hypot(*(ground[:, None, :] - corners[None]).transpose(2, 0, 1)), axis=1
    )
    assert np.allclose(nearest, 3, atol=1e-6)


@pytest.mark.parametrize(
    ("gmsh_mesh_of", "key"),
    [
        ({"region": [{"gmsh_name": "bulk"}]}, "mesh.gmsh_mesh.contact"),
        ({"contact": [{"gmsh_name": "readout"}]}, "mesh.gmsh_mesh.region"),
        (
            {**GMSH_MESH, "contact": [{"name": "readout"}]},
            "mesh.gmsh_mesh.contact[0].gmsh_name",
        ),
    ],
)
def test_a_device_without_the_groups_to_check_is_refused_by_their_key(
    tmp_path: Path, gmsh_mesh_of: dict, key: str
) -> None:
    with pytest.raises(ValueError, match="gives no " + re.escape(key) + "$"):
        validate_msh(_msh(tmp_path), gmsh_mesh_of, 2)


def test_a_device_without_the_groups_is_refused_before_its_file_is_read(
    tmp_path: Path,
) -> None:
    # A file in another format: the key the device lacks is what is told.
    with pytest.raises(ValueError, match="gives no mesh.gmsh_mesh.region$"):
        validate_msh(
            _msh(tmp_path, version="4.1"), {"contact": GMSH_MESH["contact"]}, 2
        )


def test_a_mesh_gmsh_cannot_read_is_refused_with_its_path(tmp_path: Path) -> None:
    pytest.importorskip("gmsh")
    path = _msh(tmp_path)
    path.write_text(path.read_text().split("$Nodes")[0] + "$Nodes\n4\n1 0 0 0\n")

    with pytest.raises(ValueError, match=re.escape(f"{path}: Gmsh cannot read it: ")):
        validate_msh(path, GMSH_MESH, 2)


_STARTED = """
import gmsh
from raser.core.device.build_device import device_json
from raser.core.field import gmsh_mesh
from raser.core.field.gmsh_mesh.validator import validate_msh

gmsh.initialize()
gmsh.option.setNumber("Mesh.MeshSizeFactor", 2)
for check in (
    lambda: gmsh_mesh.generate_mesh({name!r}, device_json("3d_column_series"), {made!r}),
    lambda: validate_msh({given!r}, {groups!r}, 2),
):
    try:
        check()
    except RuntimeError as error:
        print("refused:", error)
print("initialized:", gmsh.isInitialized(), "factor:", gmsh.option.getNumber("Mesh.MeshSizeFactor"))
"""


def test_a_gmsh_already_started_in_the_process_is_refused_and_left_as_it_is(
    tmp_path: Path,
) -> None:
    pytest.importorskip("gmsh")
    made = tmp_path / NAME
    code = _STARTED.format(
        name=NAME, made=str(made), given=str(_msh(tmp_path)), groups=GMSH_MESH
    )
    done = subprocess.run(
        [sys.executable, "-c", code],
        env={**os.environ, "PYTHONPATH": str(REPOSITORY / "src")},
        capture_output=True,
        text=True,
        check=True,
    )

    lines = done.stdout.strip().splitlines()
    assert [line.split(":")[0] for line in lines] == [
        "refused",
        "refused",
        "initialized",
    ]
    assert all(
        "Gmsh is already initialized in this process" in line for line in lines[:2]
    )
    assert lines[2] == "initialized: 1 factor: 2.0"
    assert not made.exists()
