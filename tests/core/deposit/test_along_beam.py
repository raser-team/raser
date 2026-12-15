import importlib.util
import math
from math import cos, radians, sin
from types import SimpleNamespace

import pytest

from raser.core.deposit import along_beam
from raser.core.deposit.along_beam import ellipsoid_path_lengths
from raser.core.deposit.along_beam import parse_along_beam
from raser.core.deposit.along_beam import slot_names
from raser.core.deposit.simulate_deposits import layout_of
from raser.core.device.build_device import Detector, device_json
from raser.supports.paths import app_component_root

OBJECTS = {
    "A": {"shape": "box", "size": [100, 100, 5], "material": "G4_Al"},
    "B": {"shape": "box", "size": [100, 100, 40], "material": "G4_Al"},
    "C": {"shape": "box", "size": [100, 100, 11], "material": "G4_Al"},
}


def _device(l_x=60.0, l_y=40.0, l_z=30.0):
    return SimpleNamespace(l_x=l_x, l_y=l_y, l_z=l_z)


def _setup(column):
    return {"objects": OBJECTS, "along_beam": column}


def test_fronts_of_the_time_resolution_setup_add_up_along_the_beam() -> None:
    path = app_component_root("raser_bench/timeres") / "g4setup" / "time_resolution.py"
    spec = importlib.util.spec_from_file_location("time_resolution_setup", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    devices = {"ref": _device(1300, 1300, 50), "dut": _device(1300, 1300, 50)}

    layout = parse_along_beam(module.G4SETUP, devices)

    items: list[along_beam.PlacedObject | along_beam.PlacedSlot] = [*layout.objects, *layout.slots]
    fronts = {item.name: item.z for item in items}
    assert fronts == {
        "Al": 1990,
        "ref": 2000,
        "pcb1": 2050,
        "dut": 4050,
        "pcb2": 4100,
    }


def test_a_list_side_by_side_takes_the_thickest_item() -> None:
    devices = {"s": _device(l_z=30)}
    # 10 gap, A 5 thick, then the slot (30) beside B (40): C behind the thickest
    column = [
        "source",
        {"gap": 10},
        "A",
        [{"slot": "s", "offset": [-200, 0]}, "B"],
        "C",
    ]
    layout = parse_along_beam(_setup(column), devices)
    items: list[along_beam.PlacedObject | along_beam.PlacedSlot] = [*layout.objects, *layout.slots]
    assert {item.name: item.z for item in items} == {
        "A": 10,
        "s": 15,
        "B": 15,
        "C": 55,
    }
    assert layout.length == 66

    thick = parse_along_beam(_setup(column), {"s": _device(l_z=60)})
    assert thick.objects[-1].z == 75


FRONT = {"name": "front", "material": "G4_Au", "size": [20, 10, 2], "offset": [7, -3]}
BACK = {"name": "back", "material": "G4_Au", "size": [30, 20, 5], "offset": [0, 0]}


def _coated(**faces):
    data = device_json("HPK-Si-PiN")
    data.update(l_x=60, l_y=40, l_z=30, metal_layers=faces)
    return Detector("HPK-Si-PiN", data)


def test_layers_around_the_active_one_add_to_the_thickness_of_the_slot() -> None:
    second = {**FRONT, "name": "second", "size": [15, 8, 1]}
    device = _coated(front=[FRONT, second], back=[BACK])
    layout = parse_along_beam(
        _setup(
            [
                "source",
                {"gap": 100},
                {"slot": "up"},
                {"slot": "down", "facing": "downstream", "rotation_z": 90},
                "A",
            ]
        ),
        {"up": device, "down": device},
    )
    up, down = layout.slots
    assert (up.z, down.z, layout.objects[0].z, layout.length) == (100, 138, 176, 181)
    assert up.active_z == (103, 133)
    assert up.front == (0, 0, 103)
    assert down.active_z == (143, 173)
    assert down.front == (0, 0, 173)
    assert down.side == (40, 60)
    layers = dict(down.metal_volumes())
    assert set(layers) == {"down:front", "down:second", "down:back"}
    assert up.to_world(*layers["down:second"].centre) == pytest.approx((7, -3, 100.5))
    assert down.to_world(*layers["down:front"].centre) == pytest.approx((3, -7, 174))
    assert down.to_device(3, -7, 174) == pytest.approx((37, 17, -1))


def test_tilted_metal_centres_and_slot_envelope_share_the_same_pose() -> None:
    device = _coated(front=[FRONT], back=[BACK])
    layout = parse_along_beam(
        _setup(
            ["source", {"gap": 10}, {"slot": "s", "rotation_x": 30, "rotation_y": 20}]
        ),
        {"s": device},
    )
    slot = layout.slot("s")
    a, b = radians(30), radians(20)
    extent = 60 * sin(b) + 40 * cos(b) * sin(a) + 37 * cos(b) * cos(a)
    assert layout.length == pytest.approx(10 + extent)
    layer = dict(slot.metal_volumes())["s:front"]
    x, y, z = 7, -3, -17.5
    y1, z1 = y * cos(a) - z * sin(a), y * sin(a) + z * cos(a)
    centre = (
        x * cos(b) + z1 * sin(b),
        y1,
        10 + extent / 2 - x * sin(b) + z1 * cos(b),
    )
    assert slot.to_world(*layer.centre) == pytest.approx(centre)
    assert slot.to_device(*centre) == pytest.approx(layer.centre)


@pytest.mark.parametrize(
    ("faces", "message"),
    [
        ({"front": [{**FRONT, "size": [20, 10, 0]}]}, "positive"),
        ({"front": [{**FRONT, "size": [20, 10, float("inf")]}]}, "finite"),
        ({"front": [{**FRONT, "offset": [float("nan"), 0]}]}, "finite"),
        ({"front": [{**FRONT, "offset": [21, 0]}]}, "outside"),
        ({"front": [FRONT], "back": [FRONT]}, "duplicate"),
        ({"side": []}, "front and/or back"),
    ],
)
def test_invalid_metal_layers_are_rejected(faces, message) -> None:
    with pytest.raises(ValueError, match=message):
        _coated(**faces)


def test_metal_volume_cannot_take_another_slots_name() -> None:
    with pytest.raises(ValueError, match="metal volume name 's:front' collides"):
        parse_along_beam(
            _setup(["source", {"slot": "s"}, {"slot": "s:front"}]),
            {"s": _coated(front=[FRONT]), "s:front": _device()},
        )


def test_gdml_does_not_accept_devices_declaring_metal_layers() -> None:
    setup = {"geant4_model": "gdml_import"}
    with pytest.raises(ValueError, match="GDML imports take no device metal_layers"):
        layout_of({"Device": _coated(front=[FRONT])}, setup)
    for uncoated in (_coated(), _coated(comment="uncoated")):
        slot = layout_of({"Device": uncoated}, setup).slot("Device")
        assert slot.active_z == (0.0, 30.0)
        assert list(slot.metal_volumes()) == []


@pytest.mark.parametrize("rotation_z", [0, 90, 180, 270])
@pytest.mark.parametrize("facing", ["upstream", "downstream"])
def test_the_device_and_the_world_are_the_same_point_both_ways(
    facing, rotation_z
) -> None:
    layout = parse_along_beam(
        _setup(
            [
                "source",
                {"gap": 50},
                {
                    "slot": "s",
                    "facing": facing,
                    "rotation_z": rotation_z,
                    "offset": [11, -7],
                },
            ]
        ),
        {"s": _device(60, 40, 30)},
    )
    slot = layout.slots[0]
    point = (13.0, 31.0, 4.0)

    assert slot.to_device(*slot.to_world(*point)) == pytest.approx(point, abs=1e-9)
    assert slot.to_world(*slot.to_device(*point)) == pytest.approx(point, abs=1e-9)


def test_the_front_face_of_a_downstream_device_is_on_its_downstream_side() -> None:
    upstream, downstream = parse_along_beam(
        _setup(
            [
                "source",
                {"gap": 50},
                {"slot": "u"},
                {"slot": "d", "facing": "downstream"},
            ]
        ),
        {"u": _device(60, 40, 30), "d": _device(60, 40, 30)},
    ).slots

    # z = 0 of the device is the front face: upstream at the front of the slot,
    # downstream at its back, and z grows against the beam
    assert upstream.to_world(30, 20, 0) == (0, 0, 50)
    assert upstream.to_world(30, 20, 10) == (0, 0, 60)
    assert downstream.to_world(30, 20, 0) == (0, 0, 110)
    assert downstream.to_world(30, 20, 10) == (0, 0, 100)
    # x turns over with it, y does not
    assert downstream.to_world(40, 25, 0) == (-10, 5, 110)


def test_rotation_about_z_turns_the_device_about_the_middle_of_its_face() -> None:
    slot = parse_along_beam(
        _setup(
            ["source", {"gap": 50}, {"slot": "s", "rotation_z": 90, "offset": [5, 1]}]
        ),
        {"s": _device(60, 40, 30)},
    ).slots[0]

    # +x of the device runs along +y of the world
    assert slot.to_world(40, 20, 0) == (5, 11, 50)
    assert slot.to_world(30, 30, 0) == (-5, 1, 50)
    # the footprint swaps its sides
    assert slot.side == (40, 60)


@pytest.mark.parametrize(
    ("column", "message"),
    [
        ([{"gap": 5}, {"slot": "s"}], "first item of along_beam must be 'source'"),
        (["source", {"gap": -1}, {"slot": "s"}], "gap must be non-negative"),
        (["source", "Z", {"slot": "s"}], "object 'Z' is not in objects"),
        (["source", "A", "A", {"slot": "s"}], "duplicate 'A' in along_beam"),
        (["source", {"slot": "s"}, {"slot": "s"}], "duplicate 's' in along_beam"),
        (["source", {"slot": "s", "facing": "left"}], "slot 's' has facing 'left'"),
        (["source", {"slot": "s", "rotation_z": 45}], "slot 's' has rotation_z 45"),
        (["source", [{"slot": "s"}, "A"]], "side-by-side items overlap"),
        (["source", {"slot": "s"}, {"slot": "t"}], r"the g4setup places \['s', 't'\]"),
    ],
)
def test_a_column_that_cannot_be_laid_out_is_refused(column, message) -> None:
    with pytest.raises(ValueError, match=message):
        parse_along_beam(_setup(column), {"s": _device()})


def test_items_side_by_side_may_touch_but_not_overlap() -> None:
    devices = {"s": _device(60, 40, 30)}
    # the slot spans x -30..30 and A is 100 wide: centres 80 apart touch, 79 apart overlap
    touching = parse_along_beam(
        _setup(["source", [{"slot": "s"}, {"object": "A", "offset": [80, 0]}]]), devices
    )
    assert len(touching.objects) == 1
    with pytest.raises(ValueError, match="overlap"):
        parse_along_beam(
            _setup(["source", [{"slot": "s"}, {"object": "A", "offset": [79, 0]}]]),
            devices,
        )


def test_the_slots_are_named_in_the_order_of_the_column() -> None:
    column = ["source", {"slot": "second"}, "A", {"slot": "first"}]
    assert slot_names(_setup(column)) == ["second", "first"]


def test_a_tube_takes_its_length_along_z_and_its_diameter_across() -> None:
    objects = {
        **OBJECTS,
        "pipe": {
            "shape": "tube",
            "inner_radius": 10,
            "outer_radius": 30,
            "length": 200,
            "material": "G4_Al",
        },
    }
    devices = {"s": _device()}
    layout = parse_along_beam(
        {"objects": objects, "along_beam": ["source", "A", "pipe", {"slot": "s"}]}, devices
    )

    pipe = layout.objects[1]
    # A takes size[2] = 5 and the pipe its length, 200
    assert pipe.z == 5
    assert layout.slots[0].z == 205
    assert pipe.thickness == 200
    # the width is twice the outer radius, not the inner one nor the radius
    assert pipe.side == (60, 60)


_BOX = {"shape": "box", "size": [100, 80, 10], "material": "G4_Al"}
_TUBE = {"shape": "tube", "outer_radius": 30, "length": 200, "material": "G4_Al"}


@pytest.mark.parametrize(
    ("objects", "materials", "message"),
    [
        ({"x": {**_BOX, "shape": "sphere"}}, {}, "object 'x' has unknown shape 'sphere'"),
        ({"x": {"shape": "box", "material": "G4_Al"}}, {}, "object 'x' is missing required key 'size'"),
        ({"x": {"shape": "tube", "length": 5, "material": "G4_Al"}}, {}, "missing required key 'outer_radius'"),
        ({"x": {"shape": "tube", "outer_radius": 5, "material": "G4_Al"}}, {}, "missing required key 'length'"),
        ({"x": {"shape": "box", "size": [1, 1, 1]}}, {}, "missing required key 'material'"),
        ({"x": {**_BOX, "size": [100, 0, 10]}}, {}, "dimensions of object 'x' must be positive"),
        ({"x": {**_TUBE, "length": -1}}, {}, "dimensions of object 'x' must be positive"),
        ({"x": {**_BOX, "hole": 0}}, {}, "dimensions of object 'x' must be positive"),
        ({"x": {**_BOX, "hole": 40}}, {}, r"hole radius \(40 um\) of object 'x' must be less than half"),
        ({"x": {**_BOX, "hole": 39}}, {}, None),
        ({"x": {**_TUBE, "inner_radius": 30}}, {}, r"inner_radius \(30 um\) of object 'x' must be less than outer_radius \(30 um\)"),
        ({"x": {**_TUBE, "inner_radius": 29}}, {}, None),
        ({"x": {**_BOX, "material": "SiO2"}}, {}, "unknown material 'SiO2' for object 'x'"),
        ({"x": {**_BOX, "material": "SiO2"}}, {"SiO2": {"density": 2.2, "elements": {"Si": 1, "O": 2}}}, None),
        ({}, {"X": {"density": 0, "elements": {"Si": 1}}}, "density of material 'X' must be positive"),
        ({}, {"X": {"density": 1, "elements": {"Si": 0}}}, "element share of 'Si' in material 'X' must be positive"),
    ],
)
def test_objects_and_materials_that_cannot_be_built_are_refused(objects, materials, message) -> None:
    setup = {
        "objects": objects,
        "materials": materials,
        "along_beam": ["source", {"slot": "s"}],
    }
    if message is None:
        parse_along_beam(setup, {"s": _device()})
        return
    with pytest.raises(ValueError, match=message):
        parse_along_beam(setup, {"s": _device()})


@pytest.mark.parametrize(
    ("material", "message"),
    [
        ({"density": 0, "elements": {"O": 1}}, "density"),
        ({"density": True, "elements": {"O": 1}}, "density"),
        ({"density": float("inf"), "elements": {"O": 1}}, "density"),
        ({"density": 1, "elements": {"O": True}}, "element share"),
        ({"density": 1, "elements": {"": 1}}, "element symbol"),
        ({"density": 1}, "exactly one"),
        ({"density": 1, "elements": {"H": 2}, "nist": "G4_WATER"}, "exactly one"),
        (
            {"density": 1, "elements": {"O": 1}, "mass_fractions": {"O": 1}},
            "exactly one",
        ),
        ({"density": 1, "mass_fractions": {"O": 1}, "nist": "G4_WATER"}, "exactly one"),
        ({"density": 1, "nist": ""}, "non-empty"),
        ({"density": 1, "nist": "G4_WATER", "densty": 2}, "unknown keys"),
        ({"density": 1, "mass_fractions": {}}, "no mass_fractions"),
        ({"density": 1, "mass_fractions": {"H": 0, "O": 1}}, "mass fraction of 'H'"),
        (
            {"density": 1, "mass_fractions": {"H": -0.1, "O": 1.1}},
            "mass fraction of 'H'",
        ),
        ({"density": 1, "mass_fractions": {"H": True}}, "mass fraction of 'H'"),
        ({"density": 1, "mass_fractions": {"H": float("nan")}}, "mass fraction of 'H'"),
        ({"density": 1, "mass_fractions": {"H": float("inf")}}, "mass fraction of 'H'"),
        ({"density": 1, "mass_fractions": {"H": 0.2, "O": 0.7}}, "must equal 1"),
        (
            {"density": 1, "mass_fractions": {"H": 0.5, "O": 0.5 + 2e-12}},
            "must equal 1",
        ),
        ({"density": 1, "mass_fractions": {"H": 1e308, "O": 1e308}}, "must equal 1"),
        ({"density": 1, "mass_fractions": {"O": 1 + 5e-13}}, "must be at most 1"),
    ],
)
def test_invalid_material_definition_is_rejected(material, message) -> None:
    setup = {"materials": {"mix": material}, "along_beam": ["source", {"slot": "s"}]}
    with pytest.raises(ValueError, match=message):
        parse_along_beam(setup, {"s": _device()})


@pytest.mark.parametrize(
    "excitation", [None, False, True, 0, -75, "75", float("nan"), float("inf")]
)
def test_excitation_energy_must_be_positive_and_finite(excitation) -> None:
    setup = {
        "materials": {
            "mix": {"density": 1, "mass_fractions": {"O": 1}, "I_eV": excitation}
        },
        "along_beam": ["source", {"slot": "s"}],
    }
    with pytest.raises(
        ValueError, match="I_eV of material 'mix' must be positive and finite"
    ):
        parse_along_beam(setup, {"s": _device()})


@pytest.mark.parametrize("total", [1.0 - 5e-13, 1.0, 1.0 + 5e-13])
def test_mass_fraction_tolerance_is_absolute(total) -> None:
    setup = {
        "materials": {
            "mix": {
                "density": 1,
                "mass_fractions": {"H": 0.25, "O": total - 0.25},
                "I_eV": 75,
            }
        },
        "along_beam": ["source", {"slot": "s"}],
    }
    assert parse_along_beam(setup, {"s": _device()}).slot("s").z == 0


_SHELLS = [
    {"semi_axes": [100, 120, 300], "material": "G4_Al"},
    {"semi_axes": [80, 100, 200], "material": "G4_WATER"},
    {"semi_axes": [50, 60, 100], "material": "G4_AIR"},
]


def test_ellipsoid_layout_and_chords_use_the_outer_dimensions() -> None:
    head = {"shape": "ellipsoids", "shells": _SHELLS}
    setup = {
        "objects": {"head": head},
        "along_beam": [
            "source",
            {"gap": 10},
            {"object": "head", "offset": [30, -40]},
            {"slot": "s"},
        ],
    }
    layout = parse_along_beam(setup, {"s": _device()})
    assert layout.objects[0] == along_beam.PlacedObject(
        "head", 10, (30, -40), 600, (200, 240)
    )
    assert layout.reach == 160
    assert layout.slot("s").z == 610

    assert ellipsoid_path_lengths(head, 0, 0) == pytest.approx([200, 200, 200])
    outer = 600 * math.sqrt(1 - (60 / 100) ** 2)
    middle = 400 * math.sqrt(1 - (60 / 80) ** 2)
    assert ellipsoid_path_lengths(head, 60, 0) == pytest.approx(
        [outer - middle, middle, 0]
    )
    assert ellipsoid_path_lengths(head, 100, 0) == pytest.approx([0, 0, 0])
    assert ellipsoid_path_lengths(head, 1e308, 0) == pytest.approx([0, 0, 0])


@pytest.mark.parametrize(
    ("shells", "message"),
    [
        (None, "at least one shell"),
        ([], "at least one shell"),
        ([None], "must be a mapping"),
        ([{"material": "G4_Al"}], "missing required key 'semi_axes'"),
        ([{"semi_axes": [100, 120, 300]}], "missing required key 'material'"),
        ([{**_SHELLS[0], "semi_axes": None}], "three positive finite lengths"),
        ([{**_SHELLS[0], "semi_axes": "123"}], "three positive finite lengths"),
        ([{**_SHELLS[0], "semi_axes": [100, 120]}], "three positive finite lengths"),
        ([{**_SHELLS[0], "semi_axes": [100, 120, 0]}], "three positive finite lengths"),
        (
            [{**_SHELLS[0], "semi_axes": [100, -120, 300]}],
            "three positive finite lengths",
        ),
        (
            [{**_SHELLS[0], "semi_axes": [100, 120, True]}],
            "three positive finite lengths",
        ),
        (
            [{**_SHELLS[0], "semi_axes": [float("nan"), 120, 300]}],
            "three positive finite lengths",
        ),
        (
            [{**_SHELLS[0], "semi_axes": [100, 120, float("inf")]}],
            "three positive finite lengths",
        ),
        ([{**_SHELLS[0], "semi_axes": [100, 120, 1e308]}], "finite diameters"),
        (
            [_SHELLS[0], {**_SHELLS[1], "semi_axes": [100, 100, 200]}],
            "not strictly inside shell 0",
        ),
        ([_SHELLS[0], _SHELLS[2], _SHELLS[1]], "not strictly inside shell 1"),
        (
            [_SHELLS[0], {**_SHELLS[1], "material": "missing"}],
            "unknown material 'missing' for shell 1",
        ),
    ],
)
def test_invalid_ellipsoids_are_rejected(shells, message) -> None:
    setup = {
        "objects": {"head": {"shape": "ellipsoids", "shells": shells}},
        "along_beam": ["source", "head", {"slot": "s"}],
    }
    with pytest.raises(ValueError, match=message):
        parse_along_beam(setup, {"s": _device()})


def test_layout_rejects_a_slot_using_an_inner_shell_name() -> None:
    setup = {
        "objects": {"head": {"shape": "ellipsoids", "shells": _SHELLS}},
        "along_beam": ["source", "head", {"slot": "head.shell1"}],
    }
    with pytest.raises(
        ValueError, match=r"conflict with ellipsoid shell volumes.*head\.shell1"
    ):
        parse_along_beam(setup, {"head.shell1": _device()})


def test_layout_checks_encoded_inner_shell_and_metal_volume_names() -> None:
    # "Copper shield" builds Geant4 volumes Copper%20shield and Copper%20shield.shell1:
    # a slot of the encoded shell name collides, while a slot of the unencoded name does not.
    colliding = {
        "objects": {"Copper shield": {"shape": "ellipsoids", "shells": _SHELLS}},
        "along_beam": ["source", "Copper shield", {"slot": "Copper%20shield.shell1"}],
    }
    with pytest.raises(
        ValueError,
        match=r"conflict with ellipsoid shell volumes.*Copper%20shield\.shell1",
    ):
        parse_along_beam(colliding, {"Copper%20shield.shell1": _device()})

    distinct_shell = {
        "objects": {"Copper shield": {"shape": "ellipsoids", "shells": _SHELLS}},
        "along_beam": ["source", "Copper shield", {"slot": "Copper shield.shell1"}],
    }
    layout_shell = parse_along_beam(
        distinct_shell, {"Copper shield.shell1": _device()}
    )
    assert [s.name for s in layout_shell.slots] == ["Copper shield.shell1"]

    # An object named "ref:Au" builds Geant4 volume ref%3AAu, distinct from slot ref's metal volume ref:Au.
    distinct_metal = {
        "objects": {
            "ref:Au": {
                "shape": "box",
                "size": [1000, 1000, 10],
                "material": "G4_Al",
            }
        },
        "along_beam": ["source", "ref:Au", {"slot": "ref"}],
    }
    layout_metal = parse_along_beam(
        distinct_metal,
        {"ref": _coated(front=[{**FRONT, "name": "Au"}])},
    )
    assert [o.name for o in layout_metal.objects] == ["ref:Au"]
    assert [s.name for s in layout_metal.slots] == ["ref"]


def test_a_slot_turns_its_pose_once_and_maps_every_point_by_it(monkeypatch) -> None:
    turned = []
    pose = along_beam.pose

    def counted(*args):
        turned.append(args)
        return pose(*args)

    monkeypatch.setattr(along_beam, "pose", counted)
    slot = parse_along_beam(
        _setup(
            [
                "source",
                {"gap": 50},
                {"slot": "s", "facing": "downstream", "rotation_x": 30, "rotation_y": 20, "offset": [11, -7]},
            ]
        ),
        {"s": _device(60, 40, 30)},
    ).slots[0]
    points = [(13.0, 31.0, 4.0), (0.0, 0.0, 0.0), (60.0, 40.0, 30.0)]

    world = [slot.to_world(*point) for point in points]
    back = [slot.to_device(*point) for point in world]
    slot.crossing(world[0], (0.0, 0.0, 1.0))

    # the layout and every point after it use the one turn of the slot
    assert turned == [(30, 20, 0, "downstream")]
    m = pose(30, 20, 0, "downstream")
    centre = (11, -7, slot.z + slot.thickness / 2)
    assert slot.matrix == m and slot._centre == centre
    for point, mapped in zip(points, world):
        a = (point[0] - 30, point[1] - 20, point[2] - 15)
        assert mapped == tuple(centre[i] + sum(m[i][j] * a[j] for j in range(3)) for i in range(3))
    for point, returned in zip(points, back):
        assert returned == pytest.approx(point, abs=1e-9)
