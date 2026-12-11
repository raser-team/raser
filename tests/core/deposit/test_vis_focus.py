"""The framing of the off-screen Geant4 view, without Geant4."""

import dataclasses
import math
from pathlib import Path

import pytest

from raser.core.deposit.along_beam import Layout
from raser.core.deposit.along_beam import PlacedObject
from raser.core.deposit.along_beam import PlacedSlot
from raser.core.deposit.simulate_deposits import world_half_side
from raser.core.deposit.vis_focus import BACKGROUND_RGB
from raser.core.deposit.vis_focus import LINE_SEGMENTS_PER_CIRCLE
from raser.core.deposit.vis_focus import MAX_ZOOM
from raser.core.deposit.vis_focus import MIN_ZOOM
from raser.core.deposit.vis_focus import TARGET_FILL
from raser.core.deposit.vis_focus import VIEWPOINT_THETA_PHI
from raser.core.deposit.vis_focus import apparatus_bounds
from raser.core.deposit.vis_focus import camera_focus
from raser.core.deposit.vis_focus import geant4_volumes
from raser.core.deposit.vis_focus import object_volume_name
from raser.core.deposit.vis_focus import object_volume_names
from raser.core.deposit.vis_focus import offscreen_focus_commands
from raser.core.deposit.vis_focus import scene_radius_um
from raser.core.deposit.vis_focus import world_half_side_for_vis
from raser.core.device.build_device import MetalLayer


def _slot(name, z, l_x, l_y, l_z, offset=(0.0, 0.0), rotation_z=0, facing="upstream"):
    return PlacedSlot(
        name, z, offset, facing, rotation_z, (1.0, 0.1, 0.8), l_x, l_y, l_z, 0.0
    )


def _object(name, z, side, thickness, offset=(0.0, 0.0)):
    return PlacedObject(name, z, offset, thickness, side)


def _fraction(layout, world_half_side_um, zoom):
    """The part of the visible scene sphere that the apparatus sphere covers."""
    bounds = apparatus_bounds(layout)
    extent = scene_radius_um(layout, world_half_side_um)
    assert bounds is not None and extent is not None
    lower, upper = bounds
    radius = 0.5 * math.hypot(
        upper[0] - lower[0], upper[1] - lower[1], upper[2] - lower[2]
    )
    return radius * zoom / extent


def test_a_chip_one_metre_from_the_source_is_framed_without_the_beam_gap():
    layout = Layout((), (_slot("Device", 1_000_000, 1000, 1000, 75.8),), 1_000_075.8)
    world = world_half_side(layout, {"par_radius": 0})

    assert apparatus_bounds(layout) == (
        (-500.0, -500.0, 1_000_000.0),
        (500.0, 500.0, 1_000_075.8),
    )
    target, zoom = camera_focus(layout, world)
    assert target == pytest.approx((0.0, 0.0, 1_000_037.9))
    assert zoom == pytest.approx(479.89, rel=1e-3)
    assert _fraction(layout, world, zoom) == pytest.approx(TARGET_FILL)
    assert 0.60 <= _fraction(layout, world, zoom) <= 0.75
    assert MIN_ZOOM < zoom < MAX_ZOOM


def test_the_device_alone_at_seventeen_millimetres_is_framed():
    layout = Layout((), (_slot("Device", 17000, 1300, 1300, 50),), 17050)
    world = world_half_side(layout, {"par_radius": 0})

    assert world == 33525
    target, zoom = camera_focus(layout, world)
    assert target == pytest.approx((0.0, 0.0, 17025.0))
    assert zoom == pytest.approx(6.340, rel=1e-3)
    assert _fraction(layout, world, zoom) == pytest.approx(TARGET_FILL)


def test_slots_and_a_large_head_together_bound_the_view():
    head = _object("head", 5_000_000, (240_000, 250_000), 192_000)
    # the first tracker reaches farther across the beam than the head, the
    # calorimeter farther on the other side: both must enter the bounds
    slots = tuple(
        _slot(
            f"tracker{i}",
            5_192_000 + 50 * i,
            1000,
            1000,
            50,
            offset=(-130_000, 0) if i == 0 else (0, 0),
        )
        for i in range(6)
    )
    calorimeter = _slot(
        "calorimeter", 5_192_300, 10_000, 10_000, 1000, offset=(300_000, 350_000)
    )
    layout = Layout((head,), (*slots, calorimeter), 5_193_300)
    world = world_half_side(layout, {"par_radius": 0})

    assert world == 7_789_950
    assert apparatus_bounds(layout) == (
        (-130_500.0, -125_000.0, 5_000_000.0),
        (305_000.0, 355_000.0, 5_193_300.0),
    )
    target, zoom = camera_focus(layout, world)
    assert target == pytest.approx((87_250.0, 115_000.0, 5_096_650.0))
    assert zoom == pytest.approx(5.260, rel=1e-3)
    assert _fraction(layout, world, zoom) == pytest.approx(TARGET_FILL)


@pytest.mark.parametrize(
    "layout", [None, Layout((), (), 0.0)], ids=["no-layout", "no-item"]
)
def test_an_empty_layout_falls_back_to_the_whole_scene(layout):
    assert apparatus_bounds(layout) is None
    assert scene_radius_um(layout, 1_000_000) is None
    assert camera_focus(layout, 1_000_000) == ((0.0, 0.0, 0.0), 1.0)
    assert offscreen_focus_commands(layout, 1_000_000) == [
        "/vis/viewer/set/background 1 1 1",
        "/vis/geometry/set/visibility world 0 false",
        f"/vis/viewer/set/lineSegmentsPerCircle {LINE_SEGMENTS_PER_CIRCLE}",
        "/vis/viewer/set/viewpointThetaPhi 70 25",
    ]


def test_gdml_import_preserves_macro_viewpoint_and_zoom():
    layout = Layout((), (_slot("Device", 0.0, 1300, 1300, 50),), 0.0)
    gdml = {
        "geant4_model": "gdml_import",
        "world_half_size_um": 2_000_000,
        "par_in": [0.0, 0.0, 0.0],
    }

    assert world_half_side_for_vis(layout, gdml) is None
    commands = offscreen_focus_commands(
        layout, world_half_side_for_vis(layout, gdml), gdml=True
    )
    # vis_pcb.mac sets the viewpoint and zoom for GDML assemblies; offscreen
    # commands only apply the white background and the circle facets.
    assert commands == [
        "/vis/viewer/set/background 1 1 1",
        f"/vis/viewer/set/lineSegmentsPerCircle {LINE_SEGMENTS_PER_CIRCLE}",
    ]


def test_vis_pcb_macro_is_found_without_bench_component_roots(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from raser.supports import paths as raser_paths

    monkeypatch.setenv("RASER_PROJECT_PATH", str(tmp_path))
    monkeypatch.delenv("RASER_COMPONENT_PATH", raising=False)
    macro = raser_paths.component_path("g4macro", "vis_pcb.mac")
    assert macro == raser_paths.DEFAULT_COMPONENT_ROOT / "g4macro" / "vis_pcb.mac"
    assert macro.is_file()
    assert not (
        raser_paths.app_component_root("raser_bench/signal") / "g4macro" / "vis_pcb.mac"
    ).exists()


def test_zero_radius_falls_back_to_min_zoom_and_invalid_parameters_are_refused():
    zero = Layout((), (_slot("Device", 0.0, 0.0, 0.0, 0.0),), 0.0)
    assert apparatus_bounds(zero) == ((0.0, 0.0, 0.0), (0.0, 0.0, 0.0))
    assert camera_focus(zero, 1_000_000) == ((0.0, 0.0, 0.0), MIN_ZOOM)

    small = Layout((), (_slot("Device", 10_000.0, 100, 100, 1),), 10_001.0)
    center, zoom = camera_focus(small, None)
    assert center == pytest.approx((0.0, 0.0, 10_000.5))
    assert zoom > MIN_ZOOM

    for bad in (0.0, -5.0, float("nan"), float("inf")):
        with pytest.raises(ValueError, match="world_half_side_um"):
            camera_focus(small, bad)
        with pytest.raises(ValueError, match="world_half_side_um"):
            scene_radius_um(small, bad)
    with pytest.raises(ValueError, match="fill"):
        camera_focus(small, 1_000_000, fill=float("nan"))
    with pytest.raises(ValueError, match="min_zoom"):
        camera_focus(small, 1_000_000, min_zoom=10.0, max_zoom=5.0)


def test_the_zoom_is_clamped_at_both_ends():
    tiny = Layout((), (_slot("Device", 1_000_000.0, 1.0, 1.0, 1.0),), 1_000_001.0)
    assert camera_focus(tiny, 2_000_000.0)[1] == MAX_ZOOM

    # the apparatus sits at the origin, so the visible scene sphere equals the
    # apparatus sphere and fill * 1.0 is clamped up to MIN_ZOOM
    close = Layout((), (_slot("Device", 0.0, 100, 100, 1),), 1.0)
    assert camera_focus(close, 40.0)[1] == MIN_ZOOM


def test_a_rotated_slot_and_an_offset_object_meet_in_one_bounds():
    rotated = _slot("rotated", 100, 60, 40, 30, offset=(10, -5), rotation_z=90)
    plate = _object("plate", 200, (20, 10), 5, offset=(-8, 12))
    layout = Layout((plate,), (rotated,), 205)

    assert apparatus_bounds(layout) == (
        (-18.0, -35.0, 100.0),
        (30.0, 25.0, 205.0),
    )
    assert camera_focus(layout, 1000)[0] == pytest.approx((6.0, -5.0, 152.5))


def test_the_commands_carry_the_background_and_the_view_of_the_module():
    layout = Layout((), (_slot("Device", 17_000.0, 1000, 1000, 50),), 17_050.0)
    commands = offscreen_focus_commands(layout, 500_000)

    assert BACKGROUND_RGB == (1.0, 1.0, 1.0)
    assert VIEWPOINT_THETA_PHI == (70.0, 25.0)
    assert commands[0] == "/vis/viewer/set/background 1 1 1"
    assert commands[1] == "/vis/geometry/set/visibility world 0 false"
    assert (
        commands[2]
        == f"/vis/viewer/set/lineSegmentsPerCircle {LINE_SEGMENTS_PER_CIRCLE}"
    )
    assert commands[3] == "/vis/viewer/set/viewpointThetaPhi 70 25"
    assert commands[4].startswith("/vis/viewer/set/targetPoint ")
    assert commands[4].endswith(" um")
    assert commands[5].startswith("/vis/viewer/zoomTo ")


def test_only_the_objects_are_drawn_as_wireframes_and_only_off_screen_commands_set_it():
    device = _slot("Device", 1000.0, 1000, 1000, 50)
    front = _object("FrontAu", 999.8, (4500.0, 4500.0), 0.2)
    back = _object("BackAu", 1050.0, (4500.0, 4500.0), 0.2)
    layout = Layout((front, back), (device,), 1050.2)

    wireframes = [
        command
        for command in offscreen_focus_commands(layout, 500_000)
        if command.startswith("/vis/geometry/set/forceWireframe")
    ]
    assert wireframes == [
        "/vis/geometry/set/forceWireframe FrontAu 0 true",
        "/vis/geometry/set/forceWireframe BackAu 0 true",
    ]
    # gdml_import keeps the style of its own macro
    assert not any(
        "forceWireframe" in command
        for command in offscreen_focus_commands(layout, None, gdml=True)
    )


def test_an_object_name_with_a_space_or_the_word_all_selects_only_that_object():
    # Geant4 splits a command at spaces, and reads the volume name `all` as
    # every volume: the commands name the volume that Geant4 builds instead.
    device = _slot("Device", 1000.0, 1000, 1000, 50)
    shield = _object("Copper shield", 900.0, (4500.0, 4500.0), 10.0)
    every = _object("all", 1100.0, (4500.0, 4500.0), 10.0)
    layout = Layout((shield, every), (device,), 1110.0)

    wireframes = [
        command
        for command in offscreen_focus_commands(layout, 500_000)
        if command.startswith("/vis/geometry/set/forceWireframe")
    ]
    assert wireframes == [
        "/vis/geometry/set/forceWireframe Copper%20shield 0 true",
        "/vis/geometry/set/forceWireframe %61%6C%6C 0 true",
    ]
    # the name, depth and flag are three parameters; none selects every volume
    assert all(len(command.split()) == 4 for command in wireframes)
    assert [command.split()[1] for command in wireframes] == [
        object_volume_name("Copper shield"),
        object_volume_name("all"),
    ]
    assert object_volume_names(layout) == {
        "Copper shield": "Copper%20shield",
        "all": "%61%6C%6C",
    }
    # a plain name is the volume name itself; a name that already looks
    # escaped stays distinct from the name it would decode to
    assert object_volume_name("FrontAu") == "FrontAu"
    assert object_volume_name("Copper%20shield") == "Copper%2520shield"
    assert object_volume_name("All") == "All"
    # gdml_import still sets no wireframe
    assert not any(
        "forceWireframe" in command
        for command in offscreen_focus_commands(layout, None, gdml=True)
    )


def test_a_shell_of_an_ellipsoids_object_is_a_wireframe_too():
    # detector_construction builds the shells of an ellipsoids object as
    # `<volume>.shell<index>`; the inner shells must not stay solid
    device = _slot("Device", 5_000.0, 1000, 1000, 50)
    head = _object("head", 1_000.0, (120_000.0, 140_000.0), 192_000.0)
    layout = Layout((head,), (device,), 5_050.0)
    objects = {
        "head": {
            "shape": "ellipsoids",
            "shells": [
                {"semi_axes": [60_000, 70_000, 96_000], "material": "G4_Galactic"},
                {"semi_axes": [50_000, 60_000, 80_000], "material": "G4_Galactic"},
                {"semi_axes": [40_000, 50_000, 60_000], "material": "G4_Galactic"},
            ],
        }
    }

    wireframes = [
        command
        for command in offscreen_focus_commands(layout, 500_000, objects=objects)
        if command.startswith("/vis/geometry/set/forceWireframe")
    ]
    assert wireframes == [
        "/vis/geometry/set/forceWireframe head 0 true",
        "/vis/geometry/set/forceWireframe head.shell1 0 true",
        "/vis/geometry/set/forceWireframe head.shell2 0 true",
    ]


@pytest.mark.parametrize(
    ("object_name", "slot_name"),
    [("Copper shield", "Copper%20shield"), ("world", "Device")],
)
def test_an_object_whose_volume_name_is_a_slot_or_the_world_is_refused(
    object_name, slot_name
):
    # steps in the object would count as steps in the slot of that name, or
    # the object would be hidden with the world
    slot = _slot(slot_name, 1000.0, 1000, 1000, 50)
    layout = Layout(
        (_object(object_name, 900.0, (4500.0, 4500.0), 10.0),), (slot,), 1050.0
    )

    with pytest.raises(ValueError, match="rename the object"):
        object_volume_names(layout)
    with pytest.raises(ValueError, match="rename the object"):
        offscreen_focus_commands(layout, 500_000)


# a gold layer 1 um thick on the front face of a 1000 x 1000 um device
_GOLD = MetalLayer("Au", "G4_Au", (1000.0, 1000.0, 1.0), (500.0, 500.0, -0.5))


def _two_shells(outer_z, inner_z):
    return {
        "shape": "ellipsoids",
        "shells": [
            {"semi_axes": [5000, 5000, outer_z], "material": "G4_Galactic"},
            {"semi_axes": [4000, 4000, inner_z], "material": "G4_WATER"},
        ],
    }


def test_every_geant4_volume_belongs_to_the_slot_or_object_it_was_built_for():
    # the observers see a step under the owner of its volume: an encoded
    # name, the inner shell of an ellipsoid, and a box that only looks like a
    # shell each belong to their own object
    device = _slot("ref", 2000.0, 1000, 1000, 50)
    device = dataclasses.replace(device, front_layers=(_GOLD,))
    items = [
        _object(name, 100.0 * k, (10_000.0, 10_000.0), 100.0)
        for k, name in enumerate(["Copper shield", "all", "head", "head.shell1"])
    ]
    layout = Layout(tuple(items), (device,), 2050.0)
    objects = {"Copper shield": _two_shells(50, 25)}

    assert geant4_volumes(layout, objects) == {
        "world": None,
        "ref": "ref",
        "ref:Au": None,
        "Copper%20shield": "Copper shield",
        "Copper%20shield.shell1": "Copper shield",
        "%61%6C%6C": "all",
        "head": "head",
        "head.shell1": "head.shell1",
    }
    wireframes = [
        command.split()[1]
        for command in offscreen_focus_commands(layout, 500_000, objects=objects)
        if command.startswith("/vis/geometry/set/forceWireframe")
    ]
    # the off-screen commands draw the same object volumes, the slot and its
    # metal layer stay solid
    assert wireframes == [
        "Copper%20shield",
        "Copper%20shield.shell1",
        "%61%6C%6C",
        "head",
        "head.shell1",
    ]


def test_an_inner_shell_named_as_a_slot_is_refused():
    # the inner shell of "Copper shield" is built as Copper%20shield.shell1:
    # its steps would count in the slot of that name
    slot = _slot("Copper%20shield.shell1", 2000.0, 1000, 1000, 50)
    shield = _object("Copper shield", 100.0, (10_000.0, 10_000.0), 100.0)
    layout = Layout((shield,), (slot,), 2050.0)
    objects = {"Copper shield": _two_shells(50, 25)}

    message = (
        "shell 1 of object 'Copper shield' would be the Geant4 volume "
        "'Copper%20shield.shell1', which is also slot 'Copper%20shield.shell1'; "
        "rename the object"
    )
    with pytest.raises(ValueError) as refused:
        geant4_volumes(layout, objects)
    assert str(refused.value) == message
    with pytest.raises(ValueError) as refused:
        offscreen_focus_commands(layout, 500_000, objects=objects)
    assert str(refused.value) == message


def test_a_slot_named_as_the_metal_layer_of_another_slot_is_refused():
    first = dataclasses.replace(
        _slot("ref", 2000.0, 1000, 1000, 50), front_layers=(_GOLD,)
    )
    second = _slot("ref:Au", 3000.0, 1000, 1000, 50)
    layout = Layout((), (first, second), 3050.0)

    with pytest.raises(
        ValueError,
        match="slot 'ref:Au' would be the Geant4 volume 'ref:Au', which is also "
        "metal layer 'Au' of slot 'ref'; rename the slot",
    ):
        geant4_volumes(layout)
