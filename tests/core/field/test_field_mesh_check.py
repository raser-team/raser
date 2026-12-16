from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from raser.core.device.build_device import Detector
from raser.core.device.build_device import device_json
from raser.core.field.reading import Reading
from raser.lifecycle.nodes import node_of
from raser.supports.paths import DEFAULT_COMPONENT_ROOT

# create_mesh imports devsim at the top: imported in each test, so that a
# run without devsim collects this file.
pytestmark = pytest.mark.devsim

SOLVE = {"weightfield": False}
LIBRARY = sorted(
    path.stem for path in (DEFAULT_COMPONENT_ROOT / "device").glob("*.json")
)
# Library devices without a mesh devsim builds: none at all, or the sde mesher.
WITHOUT_MESH = {
    "TAICHU3": (
        "no mesh.gmsh_mesh to build its 3D mesh",
        "the device json has no mesh",
    ),
    "pCT_tracker": (
        "no mesh.gmsh_mesh to build its 3D mesh",
        "the device json has no mesh",
    ),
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
def test_a_library_device_without_a_devsim_mesh_says_which_block_it_lacks(
    name: str,
) -> None:
    block, declared = WITHOUT_MESH[name]
    with pytest.raises(ValueError) as error:
        _defined(name, device_json(name))
    assert str(error.value).startswith(f"{name}: {block}")
    assert declared in str(error.value)
    assert f"raser field {name} -ext=<TCAD_FILE>" in str(error.value)


def test_a_device_with_the_sde_mesher_alone_says_which_block_it_lacks(
    tmp_path: Path,
) -> None:
    device = device_json("3D-LGAD")
    device["mesh"] = {"mesher": "sde"}
    path = tmp_path / "3D-LGAD.json"
    path.write_text(json.dumps(device))
    with pytest.raises(ValueError) as error:
        _defined(str(path), device)
    assert str(error.value).startswith(
        "3D-LGAD: no mesh.gmsh_mesh to build its 3D mesh"
    )
    assert 'mesh.mesher = "sde"' in str(error.value)
    assert "raser field 3D-LGAD -ext=<TCAD_FILE>" in str(error.value)


def test_every_other_device_of_the_library_passes_the_check_of_its_mesh() -> None:
    assert not set(WITHOUT_MESH) & set(MESHED)
    dimensions = {name: Detector(name).dimension for name in MESHED}
    assert {"HPK-Si-PiN", "SCIPP-DJ-LGAD-3-strip", "SCIPP-DJ-LGAD-3x3-pixel"} <= set(
        MESHED
    )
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
    built = {
        1: {"1D_mesh"},
        2: {"gmsh_mesh"} | (set() if mesh.get("gmsh_mesh") else {"2D_mesh"}),
        3: {"gmsh_mesh"},
    }
    assert set(reading.read["keys"]["mesh"]) == built[detector.dimension]


def test_a_two_dimensional_device_with_a_gmsh_block_needs_that_block_only() -> None:
    device = json.loads(json.dumps(device_json("3d_column_series")))
    assert "2D_mesh" not in device["mesh"]
    _mesh(
        Detector("3d_column_series", device)
    )._check_mesh()  # no error: gmsh_mesh is the mesh


def test_comment_only_gmsh_mesh_falls_back_to_2d_mesh_like_empty_dict() -> None:
    base = device_json("X1")
    empty_gmsh = json.loads(json.dumps(base))
    empty_gmsh["mesh"]["gmsh_mesh"] = {}
    commented_gmsh = json.loads(json.dumps(base))
    commented_gmsh["mesh"]["gmsh_mesh"] = {"comment": "备用网格未配置"}

    read_empty = Reading(Detector("X1", empty_gmsh))
    read_commented = Reading(Detector("X1", commented_gmsh))
    _mesh(read_empty)._check_mesh()
    _mesh(read_commented)._check_mesh()
    assert read_empty.read == read_commented.read

    partial_gmsh = json.loads(json.dumps(base))
    partial_gmsh["mesh"]["gmsh_mesh"] = {"file": "x1.msh", "comment": "incomplete"}
    with pytest.raises(ValueError, match="mesh.gmsh_mesh.region, mesh.gmsh_mesh.contact"):
        _mesh(Detector("X1", partial_gmsh))._check_mesh()


def test_x1_comment_on_absent_mesh_preserves_read_and_node(tmp_path, monkeypatch):
    from raser.core.field.solver_section import read_of

    monkeypatch.chdir(tmp_path)
    device = device_json("X1")
    assert "gmsh_mesh" not in device["mesh"]
    args = dict(
        target="X1",
        cv=None,
        wf=False,
        irradiation_flux=None,
        bias=None,
        _files={"device": device},
    )
    settings = {"voltage": -200.0, "irradiation_flux": 0.0, "mode": "full"}
    before = read_of(args)["read"]
    device["mesh"]["gmsh_mesh"] = {"comment": "备用网格未配置"}
    after = read_of(args)["read"]
    assert before == after
    assert node_of({"settings": settings, "read": before}) == node_of(
        {"settings": settings, "read": after}
    )


OXIDE_CM = 0.3e-4
SIC_CM = 45e-4
WEIGHTING = {"weightfield": True}


def _layered(interfaces: list[dict]) -> SimpleNamespace:
    """45 um of SiC under two 0.3 um oxide layers, a back electrode under the
    SiC, and the `mesh.2D_mesh.interface` entries of the test."""
    lines = [
        {"dir": "x", "pos": pos, "ps": ps}
        for pos, ps in ((-2 * OXIDE_CM, 1e-5), (-OXIDE_CM, 1.5e-5), (0.0, 1.5e-5), (SIC_CM, 2e-3))
    ]
    lines += [{"dir": "y", "pos": pos, "ps": 1e-4} for pos in (0.0, 12e-4)]
    return SimpleNamespace(
        device_dict={
            "mesh": {
                "2D_mesh": {
                    "mesh_line": lines,
                    "region": [
                        {"material": "SiliconCarbide", "region": "semi", "xl": 0.0, "xh": SIC_CM},
                        {"material": "Oxide", "region": "oxideA", "xl": -OXIDE_CM, "xh": 0.0},
                        {
                            "material": "Oxide",
                            "region": "oxideB",
                            "xl": -2 * OXIDE_CM,
                            "xh": -OXIDE_CM,
                        },
                    ],
                    "contact": [
                        {
                            "name": "bot",
                            "material": "metal",
                            "region": "semi",
                            "xl": SIC_CM,
                            "xh": SIC_CM,
                            "bloat": 1e-10,
                        }
                    ],
                    "interface": interfaces,
                }
            }
        },
        det_name="layers",
        dimension=2,
        device="layers",
        region="semi",
        file=None,
        p_x=12.0,
    )


def test_a_weighting_field_mesh_reports_two_oxides_with_no_interface_between_them() -> (
    None
):
    """oxideA spans the SiC and oxideB lies on oxideA alone: the two oxides
    share the whole edge x = -OXIDE_CM, and oxideB shares no edge with the
    SiC. Without an oxideA-oxideB interface that edge is reported; an
    interface between oxideB and the SiC, which share no edge, does not stand
    in for it."""
    from raser.core.field.create_mesh import DevsimMesh
    from raser.core.field.solver_section import _empty_devsim

    semiconductor_to_a = [
        {"name": "semi_oxideA", "region0": "oxideA", "region1": "semi"}
    ]
    semiconductor_to_b = {"name": "semi_oxideB", "region0": "oxideB", "region1": "semi"}
    try:
        with pytest.raises(ValueError, match=r"\(oxideA, oxideB\)"):
            DevsimMesh(_layered(semiconductor_to_a), WEIGHTING).create2DMesh()
        _empty_devsim()
        with pytest.raises(ValueError, match=r"\(oxideA, oxideB\)"):
            DevsimMesh(
                _layered([*semiconductor_to_a, semiconductor_to_b]), WEIGHTING
            ).create2DMesh()
    finally:
        _empty_devsim()


def test_a_weighting_field_mesh_reports_an_interface_of_a_region_it_does_not_have() -> None:
    from raser.core.field.create_mesh import DevsimMesh
    from raser.core.field.solver_section import _empty_devsim

    misspelt = [{"name": "oxide_semi", "region0": "oxideA", "region1": "semiC"}]
    try:
        with pytest.raises(ValueError, match="semiC"):
            DevsimMesh(_layered(misspelt), WEIGHTING).create2DMesh()
    finally:
        _empty_devsim()


def _device(mesh: dict, region: str, name: str) -> SimpleNamespace:
    """A detector whose weighting field is built from the 2D `mesh` block."""
    return SimpleNamespace(
        device_dict={"mesh": {"2D_mesh": mesh}},
        det_name=name,
        dimension=2,
        device=name,
        region=region,
        file=None,
        p_x=20.0,
    )


def _background(interfaces: list[dict], merged: bool = False) -> dict:
    """The semiconductor S omits xl/xh/yl/yh, so devsim reads it as the
    background under the two oxides A and B that are declared after it, side
    by side on it. With `merged`, A and B are one oxide A."""
    o = OXIDE_CM
    oxides = [
        {
            "material": "Oxide",
            "region": "A",
            "xl": -2 * o,
            "xh": -o,
            "yl": 0.5e-3,
            "yh": 1e-3,
        },
        {
            "material": "Oxide",
            "region": "B",
            "xl": -o,
            "xh": 0.0,
            "yl": 0.5e-3,
            "yh": 1e-3,
        },
    ]
    if merged:
        oxides = [dict(oxides[0], xh=0.0)]
    return {
        "mesh_line": [
            {"dir": "x", "pos": pos, "ps": ps}
            for pos, ps in ((-2 * o, 1e-5), (-o, 1e-5), (0.0, 1e-5), (1e-3, 2e-4))
        ]
        + [{"dir": "y", "pos": pos, "ps": 1e-4} for pos in (0.0, 0.5e-3, 1e-3)],
        "region": [{"material": "SiliconCarbide", "region": "S"}, *oxides],
        "contact": [],
        "interface": interfaces,
    }


def test_a_background_semiconductor_needs_the_interface_to_each_oxide_on_it() -> None:
    """S and A really share an edge, though no rectangle of S has a bound to
    compare: declaring S-B and B-A leaves the S-A pair uncovered, and that
    pair alone."""
    from raser.core.field.create_mesh import DevsimMesh
    from raser.core.field.solver_section import _empty_devsim

    s_b = {"name": "S_B", "region0": "S", "region1": "B"}
    b_a = {"name": "B_A", "region0": "B", "region1": "A"}
    try:
        with pytest.raises(ValueError, match=r"the solved regions \(A, S\) share"):
            DevsimMesh(
                _device(_background([s_b, b_a]), "S", "background"), WEIGHTING
            ).create2DMesh()
    finally:
        _empty_devsim()


def test_three_solved_regions_meeting_at_a_node_are_refused_in_any_order() -> None:
    """devsim puts the node where S, A and B meet on one interface only, so
    one of the three keeps a potential of its own there whatever the order of
    the declarations. Every interface declared is still refused, naming the
    place; A and B made one oxide pass."""
    from raser.core.field.create_mesh import DevsimMesh
    from raser.core.field.solver_section import _empty_devsim

    every = [
        {"name": "S_B", "region0": "S", "region1": "B"},
        {"name": "B_A", "region0": "B", "region1": "A"},
        {"name": "S_A", "region0": "S", "region1": "A"},
    ]
    try:
        for order in (every, every[::-1]):
            with pytest.raises(
                ValueError,
                match=r"at \(-3e-05, 0.0005\) cm the solved regions A, B, S meet",
            ):
                DevsimMesh(
                    _device(_background(order), "S", "junction"), WEIGHTING
                ).create2DMesh()
        merged = _background(
            [{"name": "S_A", "region0": "S", "region1": "A"}], merged=True
        )
        DevsimMesh(
            _device(merged, "S", "junction"), WEIGHTING
        ).create2DMesh()  # no error
    finally:
        _empty_devsim()


def test_an_air_slot_between_two_oxides_needs_no_interface_between_them() -> None:
    """A and B touch in their rectangles, but an `air` slot declared after them
    covers their nominal edge, so the final mesh shares none: S-A and S-B alone
    are enough and no A-B interface may be demanded."""
    from raser.core.field.create_mesh import DevsimMesh
    from raser.core.field.solver_section import _empty_devsim

    o = OXIDE_CM
    mesh = {
        "mesh_line": [
            {"dir": "x", "pos": pos, "ps": ps}
            for pos, ps in (
                (-2 * o, 1e-5),
                (-0.2 * o, 1e-5),
                (0.2 * o, 1e-5),
                (2 * o, 1e-5),
            )
        ]
        + [{"dir": "y", "pos": pos, "ps": 1e-4} for pos in (0.0, 0.5e-3, 1e-3)],
        "region": [
            {"material": "SiliconCarbide", "region": "S"},
            {"material": "Oxide", "region": "A", "xl": -2 * o, "xh": 0.0, "yl": 0.5e-3, "yh": 1e-3},
            {"material": "Oxide", "region": "B", "xl": 0.0, "xh": 2 * o, "yl": 0.5e-3, "yh": 1e-3},
            {"material": "air", "region": "slot", "xl": -0.2 * o, "xh": 0.2 * o, "yl": 0.5e-3, "yh": 1e-3},
        ],
        "contact": [],
        "interface": [
            {"name": "S_A", "region0": "S", "region1": "A"},
            {"name": "S_B", "region0": "S", "region1": "B"},
        ],
    }
    try:
        DevsimMesh(_device(mesh, "S", "slot"), WEIGHTING).create2DMesh()  # no error
    finally:
        _empty_devsim()


def test_an_interface_that_covers_only_part_of_a_shared_edge_is_refused() -> None:
    """S and ox share the whole line y=0.5e-3..1e-3, but the interface declares
    only its lower half through yl/yh: the upper half has no continuity."""
    from raser.core.field.create_mesh import DevsimMesh
    from raser.core.field.solver_section import _empty_devsim

    o = OXIDE_CM
    mesh = {
        "mesh_line": [
            {"dir": "x", "pos": pos, "ps": ps}
            for pos, ps in ((-2 * o, 1e-5), (0.0, 1e-5), (1e-3, 2e-4))
        ]
        + [{"dir": "y", "pos": pos, "ps": 1e-4} for pos in (0.0, 0.5e-3, 1e-3)],
        "region": [
            {"material": "SiliconCarbide", "region": "S"},
            {"material": "Oxide", "region": "ox", "xl": -2 * o, "xh": 0.0, "yl": 0.5e-3, "yh": 1e-3},
        ],
        "contact": [],
        "interface": [
            {
                "name": "S_ox",
                "region0": "S",
                "region1": "ox",
                "yl": 0.5e-3,
                "yh": 0.75e-3,
                "bloat": 1e-10,
            }
        ],
    }
    try:
        with pytest.raises(ValueError, match=r"\(S, ox\)"):
            DevsimMesh(_device(mesh, "S", "partial"), WEIGHTING).create2DMesh()
    finally:
        _empty_devsim()


def test_a_failed_interface_check_frees_the_mesh_name_for_a_retry() -> None:
    """A mesh check that fails after devsim built the device leaves nothing
    registered: the corrected input builds the same names without resetting
    devsim between the two calls."""
    from raser.core.field.create_mesh import DevsimMesh
    from raser.core.field.solver_section import _empty_devsim

    semi_a = {"name": "semi_oxideA", "region0": "oxideA", "region1": "semi"}
    a_b = {"name": "oxideA_oxideB", "region0": "oxideA", "region1": "oxideB"}
    try:
        with pytest.raises(ValueError, match=r"\(oxideA, oxideB\)"):
            DevsimMesh(_layered([semi_a]), WEIGHTING).create2DMesh()
        # No _empty_devsim between: the failed build freed "layers".
        DevsimMesh(_layered([semi_a, a_b]), WEIGHTING).create2DMesh()
    finally:
        _empty_devsim()


def _halves(interfaces: list[dict], stripe: bool = False) -> dict:
    """A background semiconductor S, 6 um wide and 7 um long, under the oxides
    A and B, side by side on y = 2..7 um; with `stripe`, an oxide C declared
    last over the whole width at y = 3..4 um."""
    um = 1e-4
    regions = [
        {"material": "SiliconCarbide", "region": "S"},
        {
            "material": "Oxide",
            "region": "A",
            "xl": -3 * um,
            "xh": 0.0,
            "yl": 2 * um,
            "yh": 7 * um,
        },
        {
            "material": "Oxide",
            "region": "B",
            "xl": 0.0,
            "xh": 3 * um,
            "yl": 2 * um,
            "yh": 7 * um,
        },
    ]
    if stripe:
        regions.append({"material": "Oxide", "region": "C", "yl": 3 * um, "yh": 4 * um})
    return {
        "mesh_line": [
            {"dir": axis, "pos": pos * um, "ps": um}
            for axis, positions in (("x", (-3, 0, 3)), ("y", (0, 2, 7)))
            for pos in positions
        ],
        "region": regions,
        "contact": [],
        "interface": interfaces,
    }


def test_a_shortened_interface_leaves_out_the_edges_it_does_not_reach() -> None:
    """A and B share the edge x = 0 from y = 2 um. An A-B interface from
    y = 3 um, or from y = 4 um with a stripe C whose junctions hold the ends of
    the short edge at y = 2..3 um, leaves that edge out; so does no A-B
    interface. No interface of another pair stands in for it."""
    from raser.core.field.create_mesh import DevsimMesh
    from raser.core.field.solver_section import _empty_devsim

    um = 1e-4

    def joined(*pairs: str) -> list[dict]:
        return [
            {"name": pair, "region0": pair[0], "region1": pair[1]} for pair in pairs
        ]

    cases = [
        _halves(
            [
                *joined("SA", "SB"),
                {"name": "AB", "region0": "A", "region1": "B", "yl": 3 * um},
            ]
        ),
        _halves(
            [
                *joined("SA", "SB", "AC", "BC"),
                {"name": "AB", "region0": "A", "region1": "B", "yl": 4 * um},
            ],
            stripe=True,
        ),
        _halves(joined("SA", "SB", "AC", "BC"), stripe=True),
    ]
    try:
        for mesh in cases:
            with pytest.raises(
                ValueError,
                match=r"\(A, B\).*\(the first from \(0, 0.0002\) cm to \(0, 0.0003\) cm",
            ):
                DevsimMesh(_device(mesh, "S", "short"), WEIGHTING).create2DMesh()
            assert "short" not in devsim_lists()
    finally:
        _empty_devsim()


def devsim_lists() -> tuple:
    """The names of the meshes and devices devsim holds."""
    import devsim

    return (*devsim.get_mesh_list(), *devsim.get_device_list())


def _strip(interfaces: list[dict]) -> SimpleNamespace:
    """An oxide ox, two OXIDE_CM thick, on a semiconductor S along y = 0..10 um."""
    o = OXIDE_CM
    mesh = {
        "mesh_line": [
            {"dir": "x", "pos": pos, "ps": ps}
            for pos, ps in ((-2 * o, 1e-5), (0.0, 1e-5), (1e-3, 2e-4))
        ]
        + [{"dir": "y", "pos": pos, "ps": 1e-4} for pos in (0.0, 1e-3)],
        "region": [
            {"material": "SiliconCarbide", "region": "S", "xl": 0.0, "xh": 1e-3},
            {"material": "Oxide", "region": "ox", "xl": -2 * o, "xh": 0.0},
        ],
        "contact": [],
        "interface": interfaces,
    }
    return _device(mesh, "S", "strip")


def test_two_declarations_that_meet_cover_one_shared_edge() -> None:
    """The S-ox edge declared in two pieces that meet at y = 5 um is covered;
    two pieces with the mesh edge y = 4..5 um between them are refused,
    though devsim ties both its ends, one by each piece."""
    from raser.core.field.create_mesh import DevsimMesh
    from raser.core.field.solver_section import _empty_devsim

    def pieces(upper: float, lower: float) -> list[dict]:
        return [
            {"name": "low", "region0": "S", "region1": "ox", "yh": upper},
            {"name": "high", "region0": "ox", "region1": "S", "yl": lower},
        ]

    try:
        DevsimMesh(_strip(pieces(0.5e-3, 0.5e-3)), WEIGHTING).create2DMesh()  # no error
        _empty_devsim()
        with pytest.raises(
            ValueError, match=r"\(S, ox\).*from \(0, 0.0004\) cm to \(0, 0.0005\) cm"
        ):
            DevsimMesh(_strip(pieces(0.4e-3, 0.5e-3)), WEIGHTING).create2DMesh()
    finally:
        _empty_devsim()


def test_a_declaration_covers_its_bounds_either_way_and_nothing_once_shrunk() -> None:
    """Bounds given high before low cover the whole S-ox edge, as devsim
    ties it. A declaration that a negative bloat shrinks past empty
    (y = 4.4..4.6 um less 0.4 um on each side) covers nothing, so the gap
    y = 4..5 um between two pieces is still refused."""
    from raser.core.field.create_mesh import DevsimMesh
    from raser.core.field.solver_section import _empty_devsim

    whole = {"name": "S_ox", "region0": "S", "region1": "ox"}
    gap = [
        {"name": "low", "region0": "S", "region1": "ox", "yh": 0.4e-3},
        {"name": "high", "region0": "ox", "region1": "S", "yl": 0.5e-3},
    ]
    shrunk = {**whole, "name": "mid", "yl": 0.44e-3, "yh": 0.46e-3, "bloat": -0.04e-3}
    try:
        for reversed_bounds in ({"xl": 1e-4, "xh": -1e-4}, {"yl": 1e-3, "yh": 0.0}):
            DevsimMesh(_strip([{**whole, **reversed_bounds}]), WEIGHTING).create2DMesh()
            _empty_devsim()
        with pytest.raises(
            ValueError, match=r"\(S, ox\).*from \(0, 0.0004\) cm to \(0, 0.0005\) cm"
        ):
            DevsimMesh(_strip([shrunk, *gap]), WEIGHTING).create2DMesh()
        assert devsim_lists() == ()
    finally:
        _empty_devsim()


def test_declarations_of_one_name_all_cover_and_only_what_devsim_ties_passes() -> None:
    """Two declarations named S_ox, the whole edge first and y <= 4 um after
    it, cover the edge together and devsim ties every node of the first: it
    passes. In the other order devsim builds only the short one, and the node
    at y = 5 um, where S and ox alone meet, is refused as tied by no
    interface; so is the end y = 0 of a declaration with no bloat."""
    from raser.core.field.create_mesh import DevsimMesh
    from raser.core.field.solver_section import _empty_devsim

    whole: dict = {"name": "S_ox", "region0": "S", "region1": "ox"}
    short = {**whole, "yh": 0.4e-3}
    untied = r"at \(0, {}\) cm the solved regions S and ox meet, but no interface devsim built"
    try:
        DevsimMesh(_strip([whole, short]), WEIGHTING).create2DMesh()  # no error
        _empty_devsim()
        for interfaces, place in (
            ([short, whole], "0.0005"),
            ([{**whole, "yl": 0.0, "yh": 1e-3, "bloat": 0.0}], "0"),
        ):
            with pytest.raises(ValueError, match=untied.format(place)):
                DevsimMesh(_strip(interfaces), WEIGHTING).create2DMesh()
            assert devsim_lists() == ()
    finally:
        _empty_devsim()


def test_every_part_of_an_oxide_reaches_the_semiconductor() -> None:
    """An oxide that air keeps off S is refused; one an air slot splits into
    two parts on S passes; with air also under the upper part, that part
    floats and is refused, naming a place of it."""
    from raser.core.field.create_mesh import DevsimMesh
    from raser.core.field.solver_section import _empty_devsim

    o = OXIDE_CM
    joined = [{"name": "S_ox", "region0": "S", "region1": "ox"}]
    slot = {
        "material": "air",
        "region": "slot",
        "xl": -2 * o,
        "xh": 0.0,
        "yl": 0.4e-3,
        "yh": 0.6e-3,
    }
    under = {"material": "air", "region": "under", "xl": -o, "xh": 0.0, "yl": 0.6e-3}
    apart = {"material": "air", "region": "apart", "xl": -o, "xh": 0.0}
    floating = (
        r"no interface joins the part of ox at \(-[0-9.e-]+, 0.000[6-9][0-9]*\) cm to S"
    )
    try:
        for regions, refused in (
            ([apart], r"no interface joins the part of ox at"),
            ([slot], None),
            ([slot, under], floating),
        ):
            built = _strip(joined)
            built.device_dict["mesh"]["2D_mesh"]["region"] += regions
            built.device_dict["mesh"]["2D_mesh"]["mesh_line"].append(
                {"dir": "x", "pos": -o, "ps": 1e-5}
            )
            if refused is None:
                DevsimMesh(built, WEIGHTING).create2DMesh()  # no error
            else:
                with pytest.raises(ValueError, match=refused):
                    DevsimMesh(built, WEIGHTING).create2DMesh()
            _empty_devsim()
    finally:
        _empty_devsim()


def test_a_failed_build_deletes_only_what_it_registered() -> None:
    """A region an air slot covers entirely is refused by its name, with its
    interface or without; so are an interface without a name and bounds that
    are not numbers. Nothing of the build is left: the corrected input builds
    the same name without resetting devsim. A device of that name registered
    before the build is kept."""
    import devsim

    from raser.core.field.create_mesh import DevsimMesh
    from raser.core.field.solver_section import _empty_devsim

    um = 1e-4
    joined = [{"name": "SA", "region0": "S", "region1": "A"}]
    hidden = _halves(joined)
    del hidden["region"][2]
    fixed = json.loads(json.dumps(hidden))
    hidden["region"].append(
        {"material": "air", "region": "slot", "yl": 2 * um, "yh": 7 * um}
    )
    dropped = json.loads(json.dumps(hidden))
    dropped["interface"] = []
    nameless = json.loads(json.dumps(fixed))
    del nameless["interface"][0]["name"]
    wordy = json.loads(json.dumps(fixed))
    wordy["interface"][0]["yl"] = "2 um"
    try:
        for mesh, refused in (
            (hidden, r"no region A left \(the interfaces SA name it\): a region"),
            (dropped, r"no region A left: a region declared after it covers all of it"),
            (nameless, r"mesh.2D_mesh.interface\[0\] lacks name"),
            (wordy, r"interface\[0\] \(SA\) has yl = '2 um', which is not a finite"),
        ):
            with pytest.raises(ValueError, match=refused):
                DevsimMesh(_device(mesh, "S", "short"), WEIGHTING).create2DMesh()
            assert devsim_lists() == ()
        DevsimMesh(_device(fixed, "S", "short"), WEIGHTING).create2DMesh()  # no error
        _empty_devsim()

        DevsimMesh(_device(fixed, "S", "other"), WEIGHTING).create2DMesh()
        devsim.create_device(mesh="other", device="short")
        with pytest.raises(devsim.error):
            DevsimMesh(_device(fixed, "S", "short"), WEIGHTING).create2DMesh()
        assert sorted(devsim.get_mesh_list()) == ["other"]
        assert sorted(devsim.get_device_list()) == ["other", "short"]
    finally:
        _empty_devsim()


@pytest.mark.parametrize(
    ("field", "value", "said"),
    [
        ("region0", None, r"interface\[0\] has region0 = None, which is not a"),
        ("name", "", r"interface\[0\] has name = '', which is not a non-empty string"),
        ("name", 42, r"interface\[0\] has name = 42, which is not a non-empty string"),
        ("yl", "2 um", r"interface\[0\] \(S_ox\) has yl = '2 um', which is not a"),
        ("bloat", True, r"interface\[0\] \(S_ox\) has bloat = True, which is not a"),
        ("yh", float("nan"), r"interface\[0\] \(S_ox\) has yh = nan, which is not a"),
    ],
)
def test_a_malformed_interface_field_is_refused_before_devsim_registers_a_mesh(
    monkeypatch, field, value, said
) -> None:
    """A name or region that is not a non-empty string, and a bound or bloat
    that is a boolean, text or not finite, are refused naming the entry,
    the field and the value before devsim is given a mesh; the same name then
    builds. A bloat of True would otherwise widen a short declaration by 1 cm
    over the whole edge."""
    import devsim

    from raser.core.field import create_mesh
    from raser.core.field.solver_section import _empty_devsim

    whole = {"name": "S_ox", "region0": "S", "region1": "ox"}
    given = {**whole, "yh": 0.4e-3, field: value}
    registered = []
    create = devsim.create_2d_mesh
    monkeypatch.setattr(
        create_mesh.devsim, "create_2d_mesh", lambda **named: registered.append(named)
    )
    try:
        with pytest.raises(ValueError, match=said):
            create_mesh.DevsimMesh(_strip([given]), WEIGHTING).create2DMesh()
        assert registered == []
        assert devsim_lists() == ()
        monkeypatch.setattr(create_mesh.devsim, "create_2d_mesh", create)
        create_mesh.DevsimMesh(_strip([whole]), WEIGHTING).create2DMesh()  # no error
    finally:
        _empty_devsim()


def _electroded(
    cover: str | None, keep_interface: bool = True, keep_pad: bool = True
) -> SimpleNamespace:
    """An oxide ox, OXIDE_CM thick, on a semiconductor S 10 um deep, between
    the air regions top and below; a pad on ox and a back electrode bot under
    S. An air slot declared last covers all of `cover`, ox or S, if given."""
    o = OXIDE_CM
    deep = 1e-3
    covers = {"ox": (-o, 0.0), "S": (0.0, deep)}
    mesh: dict[str, list[dict]] = {
        "mesh_line": [
            {"dir": "x", "pos": pos, "ps": ps}
            for pos, ps in (
                (-2 * o, 1e-5),
                (-o, 1e-5),
                (0.0, 1e-5),
                (deep, 2e-4),
                (deep + o, 2e-4),
            )
        ]
        + [{"dir": "y", "pos": pos, "ps": 2e-4} for pos in (0.0, 1e-3)],
        "region": [
            {"material": "air", "region": "top", "xl": -2 * o, "xh": -o},
            {"material": "Oxide", "region": "ox", "xl": -o, "xh": 0.0},
            {"material": "SiliconCarbide", "region": "S", "xl": 0.0, "xh": deep},
            {"material": "air", "region": "below", "xl": deep, "xh": deep + o},
        ],
        "contact": [
            {
                "name": "pad",
                "material": "metal",
                "region": "ox",
                "xl": -o,
                "xh": -o,
                "bloat": 1e-10,
            },
            {
                "name": "bot",
                "material": "metal",
                "region": "S",
                "xl": deep,
                "xh": deep,
                "bloat": 1e-10,
            },
        ],
        "interface": [{"name": "ox_S", "region0": "ox", "region1": "S"}],
    }
    if cover is not None:
        xl, xh = covers[cover]
        mesh["region"].append({"material": "air", "region": "slot", "xl": xl, "xh": xh})
    if not keep_interface:
        del mesh["interface"]
    if not keep_pad:
        mesh["contact"] = mesh["contact"][1:]
    return _device(mesh, "S", "electroded")


@pytest.mark.parametrize(
    ("cover", "keep_interface", "keep_pad", "said"),
    [
        (
            "ox",
            True,
            True,
            r"no region ox left \(the interfaces ox_S name it\): a region",
        ),
        ("ox", False, True, r"no region ox left: a region declared after it covers"),
        ("ox", False, False, r"no region ox left: a region declared after it covers"),
        ("S", False, True, r"no region S left: a region declared after it covers"),
    ],
)
def test_a_covered_region_is_named_while_an_electrode_still_stands_on_it(
    cover, keep_interface, keep_pad, said
) -> None:
    """An air slot covers all of the oxide, or all of the semiconductor, of a
    device that keeps its electrodes: devsim refuses the contact on the region
    that is gone, and the build says which region instead, with or without the
    interface that names it. Nothing of the build is left, and the same name
    then builds without resetting devsim."""
    import devsim

    from raser.core.field.create_mesh import DevsimMesh
    from raser.core.field.solver_section import _empty_devsim

    try:
        with pytest.raises(ValueError, match=said) as refused:
            DevsimMesh(
                _electroded(cover, keep_interface, keep_pad), WEIGHTING
            ).create2DMesh()
        # what devsim said is kept where it refused the device
        if keep_pad:
            assert isinstance(refused.value.__cause__, devsim.error)
        else:
            assert refused.value.__cause__ is None
        assert devsim_lists() == ()
        DevsimMesh(_electroded(None), WEIGHTING).create2DMesh()  # no error
        assert devsim_lists() == ("electroded", "electroded")
    finally:
        _empty_devsim()
