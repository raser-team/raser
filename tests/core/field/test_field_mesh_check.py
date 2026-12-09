from __future__ import annotations

import copy
import json

import pytest

from raser.core.device.build_device import Detector
from raser.core.device.build_device import device_json
from raser.core.field.reading import Reading
from raser.supports.paths import DEFAULT_COMPONENT_ROOT

# create_mesh imports devsim at the top: imported in each test, so that a
# run without devsim collects this file.
pytestmark = pytest.mark.devsim

SOLVE = {"weightfield": False, "ac-weightfield": False}
LIBRARY = sorted(path.stem for path in (DEFAULT_COMPONENT_ROOT / "device").glob("*.json"))
# Library devices without a mesh devsim builds: none at all, or the sde mesher.
WITHOUT_MESH = {
    "3D-LGAD": ('no mesh.gmsh_mesh to build its 3D mesh', 'mesh.mesher = "sde"'),
    "TAICHU3": ("no mesh.gmsh_mesh to build its 3D mesh", "the device json has no mesh"),
    "pCT_tracker": ("no mesh.gmsh_mesh to build its 3D mesh", "the device json has no mesh"),
}


def _builds_its_mesh(name: str) -> bool:
    # A device declaring an external mesh (tcad_mesh, the sde mesher) or no
    # mesh at all has none for devsim to build.
    mesh = device_json(name).get("mesh")
    return (
        isinstance(mesh, dict)
        and "tcad_mesh" not in mesh
        and mesh.get("mesher") != "sde"
        and bool({"1D_mesh", "2D_mesh", "gmsh_mesh"} & set(mesh))
    )


MESHED = [name for name in LIBRARY if _builds_its_mesh(name)]


def _mesh(detector, cells: int = 0):
    from raser.core.field.create_mesh import DevsimMesh

    return DevsimMesh(detector, SOLVE, cells_either_side=cells)


def _defined(name: str, device: dict, cells: int = 0) -> None:
    _mesh(Detector(name, device), cells).mesh_define(write=False)


@pytest.mark.parametrize("name", sorted(WITHOUT_MESH))
def test_a_library_device_without_a_devsim_mesh_says_which_block_it_lacks(name: str) -> None:
    block, declared = WITHOUT_MESH[name]
    with pytest.raises(ValueError) as error:
        _defined(name, device_json(name))
    assert str(error.value).startswith(f"{name}: {block}")
    assert declared in str(error.value)
    assert f"raser field {name} -ext=<TCAD_FILE>" in str(error.value)


def test_a_tcad_mesh_alone_says_which_block_it_lacks() -> None:
    name = "SCIPP-DJ-LGAD-3-strip"
    device = copy.deepcopy(device_json(name))
    device["mesh"] = {"tcad_mesh": {"file": "strip.tdr"}}
    with pytest.raises(ValueError) as error:
        _defined(name, device)
    assert str(error.value).startswith(f"{name}: no mesh.2D_mesh to build its 2D mesh")
    assert 'mesh.tcad_mesh.file = "strip.tdr"' in str(error.value)
    assert f"raser field {name} -ext=<TCAD_FILE>" in str(error.value)


def test_every_other_device_of_the_library_passes_the_check_of_its_mesh() -> None:
    assert not set(WITHOUT_MESH) & set(MESHED)
    dimensions = {name: Detector(name).dimension for name in MESHED}
    assert {"HPK-Si-PiN", "SCIPP-DJ-LGAD-3-strip", "SCIPP-DJ-LGAD-3x3-pixel"} <= set(MESHED)
    assert set(dimensions.values()) == {1, 2, 3}
    for name in MESHED:
        _mesh(Detector(name))._check_mesh()  # no error


@pytest.mark.parametrize("name", MESHED)
def test_the_check_reads_no_key_of_the_mesh_that_its_build_does_not(name: str) -> None:
    # What a solve reads names its field node: a key the check alone read
    # would make every field solved before it out of date. Red when the
    # check asks a 1D or 3D device for mesh.gmsh_mesh or mesh.2D_mesh.
    detector = Detector(name)
    reading = Reading(detector)
    _mesh(reading)._check_mesh()
    mesh = detector.device_dict["mesh"]
    built = {1: {"1D_mesh"}, 2: {"gmsh_mesh"} | (set() if mesh.get("gmsh_mesh") else {"2D_mesh"}), 3: {"gmsh_mesh"}}
    assert set(reading.read["keys"]["mesh"]) == built[detector.dimension]


@pytest.mark.parametrize(
    ("mesh", "declared"),
    [(None, "its mesh is null"), ({}, "its mesh is {}"), ("absent", "the device json has no mesh")],
)
def test_a_null_empty_or_absent_mesh_is_a_value_error_not_an_attribute_or_key_error(mesh, declared) -> None:
    device = device_json("HPK-Si-LGAD")
    if mesh == "absent":
        del device["mesh"]
    else:
        device["mesh"] = mesh
    detector = Detector("HPK-Si-LGAD", device)  # builds: no AttributeError on a null mesh
    assert detector.mesher is None and not detector.is_plugin()
    with pytest.raises(ValueError, match=rf"^HPK-Si-LGAD: no mesh\.1D_mesh to build its 1D mesh in devsim; {declared}\."):
        _defined("HPK-Si-LGAD", device)


@pytest.mark.parametrize(
    ("name", "block", "key"),
    [
        ("HPK-Si-LGAD", "1D_mesh", "mesh_line"),
        ("HPK-Si-LGAD", "1D_mesh", "contact"),
        ("SCIPP-DJ-LGAD-3-strip", "2D_mesh", "region"),
        ("3d_column_series", "gmsh_mesh", "file"),
        ("SCIPP-DJ-LGAD-3x3-pixel", "gmsh_mesh", "contact"),
    ],
)
def test_a_mesh_block_without_a_key_it_needs_names_the_whole_key(name: str, block: str, key: str) -> None:
    device = copy.deepcopy(device_json(name))
    del device["mesh"][block][key]
    with pytest.raises(ValueError, match=rf"^{name}: the device json has no mesh\.{block}\.{key}$"):
        _defined(name, device)


def test_a_row_of_cells_is_checked_as_its_cell() -> None:
    device = device_json("SCIPP-DJ-LGAD-3-strip")
    device["mesh"] = {"tcad_mesh": {"file": "cell.tdr"}}
    with pytest.raises(ValueError, match=r'its mesh gives mesh\.tcad_mesh\.file = "cell\.tdr"'):
        _defined("SCIPP-DJ-LGAD-3-strip", device, cells=2)


def test_a_two_dimensional_device_with_a_gmsh_block_needs_that_block_only() -> None:
    device = json.loads(json.dumps(device_json("3d_column_series")))
    assert "2D_mesh" not in device["mesh"]
    _mesh(Detector("3d_column_series", device))._check_mesh()  # no error: gmsh_mesh is the mesh
