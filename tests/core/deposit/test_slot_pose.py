"""Where a slot of the along_beam column sits when it is tilted."""

import math
from collections import UserDict
from types import SimpleNamespace

import numpy as np
import pytest

from raser.core.deposit.along_beam import parse_along_beam

ROTATIONS = {0: (1, 0), 90: (0, 1), 180: (-1, 0), 270: (0, -1)}


def _device(l_x=60.0, l_y=40.0, l_z=30.0):
    return SimpleNamespace(l_x=l_x, l_y=l_y, l_z=l_z)


def _slot(device=None, **keys):
    """The one slot of a column, 50 um behind the source, at offset (11, -7)."""
    item = {"slot": "s", "offset": [11.0, -7.0], **keys}
    layout = parse_along_beam(
        {"objects": {}, "along_beam": ["source", {"gap": 50.0}, item]},
        {"s": _device() if device is None else device},
    )
    return layout.slots[0]


def _independent_pose(rotation_x, rotation_y, rotation_z, facing):
    angles = np.radians([rotation_x, rotation_y, rotation_z])
    cx, cy, cz = np.cos(angles)
    sx, sy, sz = np.sin(angles)
    rx = np.array(((1, 0, 0), (0, cx, -sx), (0, sx, cx)))
    ry = np.array(((cy, 0, sy), (0, 1, 0), (-sy, 0, cy)))
    rz = np.array(((cz, -sz, 0), (sz, cz, 0), (0, 0, 1)))
    f = np.diag((-1, 1, -1)) if facing == "downstream" else np.eye(3)
    return rz @ ry @ rx @ f


def test_a_slot_tilted_about_y_is_as_deep_as_its_turned_bounding_box() -> None:
    """Thirty degrees about y makes the slot 60 sin30 + 10 cos30 um deep."""
    slot = _slot(_device(l_z=10.0), rotation_y=30.0)
    expected = 60.0 * math.sin(math.radians(30.0)) + 10.0 * math.cos(math.radians(30.0))
    assert slot.thickness == pytest.approx(expected, abs=1e-9)


def test_a_beam_parallel_line_crosses_a_tilted_layer_over_its_turned_depth() -> None:
    """A line along the beam meets a 30-degree layer over 10 / cos30 um."""
    slot = _slot(_device(l_z=10.0), rotation_y=30.0)
    first, second = slot.crossing((0.0, 0.0, 0.0), (0.0, 0.0, 1.0))
    assert second - first == pytest.approx(
        10.0 / math.cos(math.radians(30.0)), abs=1e-9
    )


@pytest.mark.parametrize(
    ("rotation_x", "rotation_y"), [(0.0, 0.0), (17.0, -23.0), (-45.0, 60.0)]
)
@pytest.mark.parametrize("rotation_z", [0, 90, 180, 270])
@pytest.mark.parametrize("facing", ["upstream", "downstream"])
def test_device_and_world_are_one_point_both_ways_with_a_tilt(
    rotation_x, rotation_y, rotation_z, facing
) -> None:
    """to_world then to_device gives back a point of a tilted device."""
    slot = _slot(
        _device(l_z=10.0),
        facing=facing,
        rotation_z=rotation_z,
        rotation_x=rotation_x,
        rotation_y=rotation_y,
    )
    for point in [(0.0, 0.0, 0.0), (60.0, 40.0, 10.0), (13.0, 31.0, 4.0)]:
        assert slot.to_device(*slot.to_world(*point)) == pytest.approx(point, abs=1e-9)


@pytest.mark.parametrize(
    ("rotation_x", "rotation_y", "rotation_z", "facing"),
    [
        (17.0, -23.0, 90, "downstream"),
        (-31.0, 12.0, 270, "upstream"),
        (15.0, 30.0, 0, "downstream"),
    ],
)
def test_a_slot_world_pose_matches_the_active_rotation(
    rotation_x, rotation_y, rotation_z, facing
) -> None:
    """A slot's corners and interior point use the documented active pose."""
    device = _device(l_x=60.0, l_y=40.0, l_z=30.0)
    slot = _slot(
        device,
        rotation_x=rotation_x,
        rotation_y=rotation_y,
        rotation_z=rotation_z,
        facing=facing,
    )
    matrix = _independent_pose(rotation_x, rotation_y, rotation_z, facing)
    sizes = np.array((device.l_x, device.l_y, device.l_z))
    # the slot starts 50 um behind the source and is as deep as its turned box
    centre = np.array((11.0, -7.0, 50.0 + np.abs(matrix[2]) @ sizes / 2))
    points = [
        (0.0, 0.0, 0.0),
        (device.l_x, device.l_y, device.l_z),
        (device.l_x, 0.0, device.l_z),
        (0.1 * device.l_x, 0.7 * device.l_y, 0.3 * device.l_z),
    ]
    for point in points:
        local = np.array(point) - sizes / 2
        expected = centre + matrix @ local
        assert slot.to_world(*point) == pytest.approx(tuple(expected), abs=1e-9)


@pytest.mark.parametrize("rotation_z", [0, 90, 180, 270])
@pytest.mark.parametrize("facing", ["upstream", "downstream"])
def test_an_untilted_slot_matches_the_quarter_turn_table(rotation_z, facing) -> None:
    """Without a tilt to_world is bit for bit the table of the parent commit."""
    slot = _slot(_device(l_z=10.0), facing=facing, rotation_z=rotation_z)
    cos, sin = ROTATIONS[rotation_z]
    front_z = slot.z if facing == "upstream" else slot.z + slot.thickness
    for x in (0.0, 60.0):
        for y in (0.0, 40.0):
            for z in (0.0, 10.0):
                u, v, w = x - slot.l_x / 2, y - slot.l_y / 2, z
                if facing == "downstream":
                    u, w = -u, -w
                expected = (
                    11.0 + cos * u - sin * v,
                    -7.0 + sin * u + cos * v,
                    front_z + w,
                )
                assert slot.to_world(x, y, z) == expected


def test_the_slots_block_is_merged_into_its_slot() -> None:
    """Keys of slots.<name> reach the slot inside the column."""
    setup = {
        "objects": {},
        "along_beam": ["source", {"slot": "s"}],
        "slots": {"s": {"rotation_y": 30.0, "offset": [4.0, 5.0]}},
    }
    slot = parse_along_beam(setup, {"s": _device()}).slots[0]
    assert slot.rotation_y == 30.0
    assert slot.offset == (4.0, 5.0)


@pytest.mark.parametrize(
    ("slots", "message"),
    [
        ({"t": {"rotation_y": 10.0}}, "not in along_beam"),
        ({"s": {"rotation_y": 90.0}}, "degrees below 90"),
        ({"s": {"slot": "s"}}, "keys of a slot"),
        ([], "must be a mapping"),
        ([("s", {"rotation_y": 10})], "must be a mapping"),
        (False, "must be a mapping"),
    ],
)
def test_an_invalid_slots_block_is_refused(slots, message) -> None:
    setup = {"objects": {}, "along_beam": ["source", {"slot": "s"}], "slots": slots}
    with pytest.raises(ValueError, match=message):
        parse_along_beam(setup, {"s": _device()})


@pytest.mark.parametrize(
    ("overrides", "rotation"), [(None, 0), (UserDict({"s": {"rotation_z": 90}}), 90)]
)
def test_slots_accepts_none_or_a_mapping(overrides, rotation) -> None:
    setup = {"along_beam": ["source", {"slot": "s"}], "slots": overrides}
    assert parse_along_beam(setup, {"s": _device()}).slot("s").rotation_z == rotation


@pytest.mark.parametrize("rotation", [False, True])
def test_rotation_z_rejects_booleans(rotation) -> None:
    with pytest.raises(ValueError, match=rf"rotation_z {rotation!r}"):
        _slot(rotation_z=rotation)
