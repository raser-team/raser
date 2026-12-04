import math
from types import SimpleNamespace
from unittest import mock

import numpy as np
import pytest

from raser.core import seeding
from raser.core.deposit import mip_track
from raser.core.deposit.generation import GENERATED_LIMIT
from raser.core.deposit.mip_track import mip_deposits


def _device(material: str) -> SimpleNamespace:
    return SimpleNamespace(l_x=1000.0, l_y=800.0, l_z=300.0, material=material)


def _mip(
    device,
    source,
    events,
    max_step,
    edep_min=None,
    edep_max=None,
    generated=None,
    generated_limit=GENERATED_LIMIT,
):
    """mip_deposits of the one slot "Device"."""
    return mip_deposits(
        {"Device": device},
        None,
        source,
        events,
        max_step,
        {"Device": (edep_min, edep_max)},
        "all",
        None,
        generated,
        generated_limit,
    )


@pytest.mark.parametrize(
    ("material", "energy_per_piece"),
    # 50 um pieces: 80 pairs/um * 3.6 eV and 55 pairs/um * 7.83 eV
    [("Si", 0.0144), ("SiC", 0.0215325)],
)
def test_track_without_fluctuation_loses_the_energy_of_the_material(
    material: str, energy_per_piece: float
) -> None:
    deposits = _mip(_device(material), {"landau_sampling": False}, 2, 50.0)

    assert deposits.generated_events == 2
    assert [event.event for event in deposits.events] == [0, 1]
    track = deposits.events[1]
    assert track.e == pytest.approx([energy_per_piece] * 6, rel=1e-12, abs=0)
    assert track.z == pytest.approx([25.0, 75.0, 125.0, 175.0, 225.0, 275.0])
    assert track.x == pytest.approx([500.0] * 6)
    assert track.y == pytest.approx([400.0] * 6)
    # each piece runs from its start through its middle: 50 um, one after another
    assert track.z_start == pytest.approx([0.0, 50.0, 100.0, 150.0, 200.0, 250.0])
    assert track.x_start == pytest.approx([500.0] * 6)


def test_energy_window_drops_the_track_and_keeps_the_generated_number() -> None:
    # the track loses 6 * 0.0144 = 0.0864 MeV
    source = {"landau_sampling": False}

    below = _mip(_device("Si"), source, None, 50.0, edep_min=0.09, generated=3)
    above = _mip(_device("Si"), source, None, 50.0, edep_max=0.08, generated=3)
    inside = _mip(_device("Si"), source, 3, 50.0, 0.08, 0.09)

    assert (below.generated_events, len(below.events)) == (3, 0)
    assert (above.generated_events, len(above.events)) == (3, 0)
    assert len(inside.events) == 3


def test_landau_total_energy_does_not_depend_on_the_number_of_pieces() -> None:
    seeding.seed_generators(5)
    medians, halves = {}, {}
    for packets in (1, 2, 10):
        source = {"landau_sampling": True, "packets": packets}
        events = _mip(_device("Si"), source, 6000, 50.0).events
        total = np.array([sum(event.e) for event in events])
        medians[packets] = float(np.median(total))
        low, high = np.percentile(total, [15.87, 84.13])
        halves[packets] = float((high - low) / 2)

    # 300 um: the median of a Landau lies 1.3558 widths above its location
    location = 80.0 * 3.6e-6 * 300.0
    width = 2.0e-5 * 300.0
    assert medians[1] == pytest.approx(location + 1.3558 * width, rel=0.02)
    for packets in (2, 10):
        assert medians[packets] == pytest.approx(medians[1], abs=2.0e-3)
        assert halves[packets] == pytest.approx(halves[1], rel=0.05)


def test_a_single_slot_track_outside_the_volume_is_no_hit() -> None:
    device = SimpleNamespace(l_x=10.0, l_y=10.0, l_z=10.0, material="Si")
    source = {
        "landau_sampling": False,
        "start": [11.0, 5.0, 0.0],
        "end": [11.0, 5.0, 10.0],
    }

    deposits = _mip(device, source, None, 2.0, generated=1)

    assert deposits.generated_events == 1
    assert deposits.events == []


def test_a_zero_length_segment_inside_the_volume_is_no_hit() -> None:
    device = SimpleNamespace(l_x=10.0, l_y=10.0, l_z=10.0, material="Si")
    source = {
        "landau_sampling": False,
        "start": [5.0, 5.0, 5.0],
        "end": [5.0, 5.0, 5.0],
    }

    deposits = _mip(device, source, None, 2.0, generated=1)

    assert deposits.events == []


def test_a_face_intersection_is_pinned_to_the_face() -> None:
    # the x range is [0, 10] and the track enters it from x = -1.3 at a
    # fraction whose rounded product is -2.22e-16, a hair outside the volume
    device = SimpleNamespace(l_x=10.0, l_y=10.0, l_z=10.0, material="Si")
    source = {
        "landau_sampling": False,
        "start": [-1.3, 5.0, 0.0],
        "end": [0.9, 5.0, 10.0],
    }

    event = _mip(device, source, 1, 2.0).events[0]

    assert event.x_start[0] == 0.0
    assert min(event.x_start) >= 0.0 and max(event.x_start) <= device.l_x


def test_a_single_slot_track_keeps_only_its_part_inside_the_volume() -> None:
    device = SimpleNamespace(l_x=10.0, l_y=10.0, l_z=10.0, material="Si")
    source = {
        "landau_sampling": False,
        "start": [5.0, 5.0, -5.0],
        "end": [5.0, 5.0, 15.0],
    }

    event = _mip(device, source, 1, 2.5).events[0]

    # 10 um inside the volume, in four pieces of 2.5 um
    assert event.e == pytest.approx([80 * 3.6e-6 * 2.5] * 4)
    assert event.z == pytest.approx([1.25, 3.75, 6.25, 8.75])
    assert event.z_start == pytest.approx([0.0, 2.5, 5.0, 7.5])
    assert event.x == pytest.approx([5.0] * 4)
    assert event.y == pytest.approx([5.0] * 4)


def test_drawn_track_starts_in_the_range_and_is_straight() -> None:
    seeding.seed_generators(5)
    source = {
        "landau_sampling": False,
        "start": [210.0, 270.0, 0.0],
        "end": [210.0, 270.0, 300.0],
        "position_range_um": {"x": [150.0, 270.0], "y": [270.0, 270.0]},
        "direction_sigma_mrad": {"x": 100.0, "y": 0.0},
    }

    tracks = _mip(_device("Si"), source, 50, 50.0).events

    starts = [t.x[0] - (t.x[1] - t.x[0]) / 2 for t in tracks]
    slopes = [(t.x[-1] - t.x[0]) / (t.z[-1] - t.z[0]) for t in tracks]
    assert min(starts) >= 150.0 and max(starts) <= 270.0
    assert np.std(starts) > 20.0  # uniform over 120 um: 34.6
    assert np.std(slopes) == pytest.approx(0.1, rel=0.35)
    assert all(t.y == pytest.approx([270.0] * len(t.y)) for t in tracks)
    for t in tracks:
        assert np.diff(t.x) == pytest.approx([np.diff(t.x)[0]] * (len(t.x) - 1))


def test_key_that_is_not_read_is_refused() -> None:
    source = {"landau_sampling": False, "pairs_per_um": 80.0}

    with pytest.raises(ValueError, match="pairs_per_um"):
        _mip(_device("Si"), source, 1, 50.0)


def test_tracks_are_generated_until_enough_are_recorded() -> None:
    # about half of the tracks lose more than 0.105 MeV
    source = {"landau_sampling": True}
    asked = _mip(_device("Si"), source, 20, 50.0, edep_min=0.105)
    assert len(asked.events) == 20
    assert 20 < asked.generated_events < 200
    # the last generated track is the last recorded one: nothing is thrown away
    assert asked.events[-1].event == asked.generated_events - 1

    counted = _mip(_device("Si"), source, None, 50.0, edep_min=0.105, generated=100)
    assert counted.generated_events == 100
    assert 0 < len(counted.events) < 100

    with pytest.raises(RuntimeError, match="0 of the 1 events"):
        _mip(_device("Si"), source, 1, 50.0, edep_min=100.0, generated_limit=50)
    with pytest.raises(ValueError, match="not both"):
        _mip(_device("Si"), source, 1, 50.0, generated=1)
    # nothing to record, nothing to generate, no room to generate: errors
    for counts in (
        {"events": 0},
        {"events": None, "generated": 0},
        {"events": 1, "generated_limit": 0},
    ):
        with pytest.raises(ValueError, match="at least 1"):
            _mip(_device("Si"), source, max_step=50.0, **counts)


def _column(**slots):
    """A layout of the slots (name -> options) 100 um apart along the beam, each
    100 x 100 x 50 um."""
    from raser.core.deposit.along_beam import parse_along_beam

    devices = {
        name: SimpleNamespace(l_x=100.0, l_y=100.0, l_z=50.0, material="Si")
        for name in slots
    }
    column: list = ["source"]
    for name, options in slots.items():
        column += [{"gap": 100}, {"slot": name, **options}]
    return devices, parse_along_beam({"objects": {}, "along_beam": column}, devices)


def _mip_slots(devices, layout, require, windows=None, source=None, generated=1):
    windows = windows or {name: (None, None) for name in devices}
    source = source or {"landau_sampling": False}
    return mip_deposits(
        devices, layout, source, None, 2.0, windows, require, None, generated=generated
    )


def test_a_track_through_slots_leaves_the_piece_of_each_in_its_own_coordinates() -> (
    None
):
    devices, layout = _column(ref={}, dut={"facing": "downstream"})

    event = _mip_slots(devices, layout, "ref AND dut").events[0]

    ref = [k for k, name in enumerate(event.detector) if name == "ref"]
    dut = [k for k, name in enumerate(event.detector) if name == "dut"]
    # 50 um in each, in pieces of 2 um, 80 pairs/um at 3.6 eV
    assert len(ref) == len(dut) == 25
    assert [event.e[k] for k in ref] == pytest.approx([80 * 3.6e-6 * 2] * 25)
    # the track runs along the axis: the middle of the face, x and y of the device
    assert [event.x[k] for k in ref + dut] == pytest.approx([50.0] * 50)
    assert [event.y[k] for k in ref + dut] == pytest.approx([50.0] * 50)
    # the front face of the upstream device meets the track first; the one of
    # the downstream device is the last it reaches
    assert [event.z[k] for k in ref[:2]] == pytest.approx([1.0, 3.0])
    assert [event.z[k] for k in dut[:2]] == pytest.approx([49.0, 47.0])
    assert [event.z_start[k] for k in dut[:2]] == pytest.approx([50.0, 48.0])
    # the slots follow each other as the devices are given
    assert ref == list(range(25)) and dut == list(range(25, 50))


def test_a_piece_of_the_track_outside_the_device_is_left_out_and_a_miss_is_no_hit() -> (
    None
):
    devices, layout = _column(ref={}, dut={"offset": [200, 0]})

    both = _mip_slots(devices, layout, "ref AND dut")
    anyone = _mip_slots(devices, layout, "any")

    # the second device lies 200 um off the axis: the track misses it
    assert both.events == []
    assert {name for event in anyone.events for name in event.detector} == {"ref"}
    assert len(anyone.events[0].e) == 25


def test_a_half_piece_outside_a_slot_keeps_the_landau_of_what_stays() -> None:
    # a track with slope 1 crosses the 100 x 100 x 50 um dut, placed 225 um
    # off the axis, and leaves half of each slot behind: one piece of two or
    # five pieces of ten, both 25 um * sqrt(2) long. The total must follow the
    # Landau parameters of that retained length, not of the whole slot.
    seeding.seed_generators(7)
    devices, layout = _column(ref={}, dut={"offset": [225, 0]})
    expected = (80 * 3.6e-6 + 1.3558 * 2.0e-5) * 25.0 * np.sqrt(2.0)
    medians = {}
    with mock.patch.object(mip_track, "_slopes", return_value=[1.0, 0.0]):
        for packets in (2, 10):
            deposits = _mip_slots(
                devices,
                layout,
                "any",
                source={"landau_sampling": True, "packets": packets},
                generated=2000,
            )
            totals = [
                sum(
                    energy
                    for energy, name in zip(event.e, event.detector)
                    if name == "dut"
                )
                for event in deposits.events
            ]
            kept = {
                sum(1 for name in event.detector if name == "dut")
                for event in deposits.events
            }
            assert kept == {packets // 2}
            medians[packets] = float(np.median(totals))

    for median in medians.values():
        assert median == pytest.approx(expected, rel=0.015)


def test_the_energy_window_of_each_slot_counts_only_the_pieces_inside_it() -> None:
    devices, layout = _column(ref={}, dut={})
    # 25 pieces of 5.76e-4 MeV: 0.0144 MeV in each slot
    inside = {"ref": (0.014, 0.015), "dut": (0.014, None)}
    ref_too_low = {"ref": (0.02, None), "dut": (None, None)}

    assert len(_mip_slots(devices, layout, "ref AND dut", inside).events) == 1
    assert _mip_slots(devices, layout, "ref AND dut", ref_too_low).events == []
    # one slot left in the window is enough for "any", and the other keeps its pieces
    kept = _mip_slots(devices, layout, "any", ref_too_low).events[0]
    assert set(kept.detector) == {"ref", "dut"}


def test_a_track_from_the_source_takes_no_start_nor_end() -> None:
    devices, layout = _column(ref={}, dut={})
    for key, value in (
        ("start", [0, 0, 0]),
        ("end", [0, 0, 1]),
        ("position_range_um", {}),
    ):
        with pytest.raises(ValueError, match=key):
            _mip_slots(
                devices, layout, "any", source={"landau_sampling": False, key: value}
            )


def test_the_slope_of_a_track_lengthens_its_piece_and_moves_it_across_the_device() -> (
    None
):
    seeding.seed_generators(3)
    devices, layout = _column(ref={}, dut={})
    source = {"landau_sampling": False, "direction_sigma_mrad": {"x": 100.0, "y": 0.0}}

    events = _mip_slots(devices, layout, "any", source=source, generated=40).events

    assert len(events) == 40
    for event in events:
        ref = [k for k, name in enumerate(event.detector) if name == "ref"]
        slope = (event.x[ref[-1]] - event.x[ref[0]]) / (
            event.z[ref[-1]] - event.z[ref[0]]
        )
        # the energy follows the length along the track, 50 um * sqrt(1 + slope^2)
        length = 50.0 * (1 + slope**2) ** 0.5
        assert sum(event.e[k] for k in ref) == pytest.approx(
            80 * 3.6e-6 * length, rel=1e-9
        )
        # the track leaves the axis in proportion to the distance from the source
        assert event.x[ref[0]] == pytest.approx(
            50 + slope * (100 + 25.0 / len(ref)), abs=1e-6
        )
    assert np.std([e.x[0] for e in events]) > 1.0


def test_single_slot_clipping_pins_entry_face_and_handles_extreme_external_start() -> None:
    device = SimpleNamespace(l_x=10.0, l_y=10.0, l_z=10.0, material="Si")
    exact_entry = _mip(
        device,
        {"landau_sampling": False, "start": [-0.1, 5.0, 0.0], "end": [0.7, 5.0, 10.0]},
        1,
        2.0,
    ).events[0]
    assert exact_entry.x_start[0] == 0.0

    extreme = _mip(
        device,
        {"landau_sampling": False, "start": [-1.0e20, 5.0, 0.0], "end": [0.9, 5.0, 10.0]},
        None,
        2.0,
        generated=1,
    )
    assert len(extreme.events) == 1
    assert extreme.events[0].x_start[0] == 0.0
    assert sum(extreme.events[0].e) == pytest.approx(80.0 * 3.6e-6 * 0.9, rel=1e-12)

    outside_subnormal = _mip(
        device,
        {
            "landau_sampling": False,
            "start": [-2.0e-200, 2.0, 5.0],
            "end": [-1.0e-200, 8.0, 5.0],
        },
        None,
        2.0,
        generated=1,
    )
    assert outside_subnormal.events == []

    symmetric_crossing = _mip(
        device,
        {
            "landau_sampling": False,
            "start": [-1.0e20, 5.0, 5.0],
            "end": [1.0e20, 5.0, 5.0],
        },
        None,
        2.0,
        generated=1,
    )
    assert len(symmetric_crossing.events) == 1
    assert symmetric_crossing.events[0].x_start[0] == 0.0
    assert sum(symmetric_crossing.events[0].e) == pytest.approx(
        80.0 * 3.6e-6 * 10.0, rel=1e-12
    )


def test_single_slot_tiny_positive_segment_does_not_divide_by_zero() -> None:
    device = SimpleNamespace(l_x=10.0, l_y=10.0, l_z=10.0, material="Si")
    underflow_e = _mip(
        device,
        {"landau_sampling": False, "start": [0.0, 5.0, 5.0], "end": [5.0e-324, 5.0, 5.0]},
        None,
        2.0,
        generated=1,
    )
    assert underflow_e.events == []

    tiny_positive = _mip(
        device,
        {"landau_sampling": False, "start": [0.0, 5.0, 5.0], "end": [1.0e-300, 5.0, 5.0]},
        None,
        1.0e300,
        generated=1,
    )
    assert len(tiny_positive.events) == 1
    assert len(tiny_positive.events[0].e) == 1
    assert tiny_positive.events[0].e[0] == pytest.approx(80.0 * 3.6e-6 * 1.0e-300, rel=1e-12)


def test_multi_slot_lateral_entry_clips_pieces_to_the_active_volume() -> None:
    from raser.core.deposit.along_beam import parse_along_beam

    devices = {
        name: SimpleNamespace(l_x=100.0, l_y=100.0, l_z=50.0, material="Si")
        for name in ("ref", "dut")
    }
    layout = parse_along_beam(
        {
            "objects": {},
            "along_beam": [
                "source",
                {"gap": 250},
                {"slot": "ref", "offset": [330, 0]},
                {"gap": 10},
                {"slot": "dut", "offset": [330, 0]},
            ],
        },
        devices,
    )
    with mock.patch.object(mip_track, "_slopes", return_value=[1.0, 0.0]):
        event = _mip_slots(
            devices,
            layout,
            "any",
            source={"landau_sampling": False, "packets": 2},
            generated=1,
        ).events[0]

    ref_idx = [i for i, name in enumerate(event.detector) if name == "ref"]
    assert len(ref_idx) == 1
    assert event.x_start[ref_idx[0]] == 0.0
    assert event.z_start[ref_idx[0]] == pytest.approx(30.0)
    assert event.x[ref_idx[0]] == pytest.approx(10.0)
    assert event.z[ref_idx[0]] == pytest.approx(40.0)
    assert sum(event.e[i] for i in ref_idx) == pytest.approx(
        80.0 * 3.6e-6 * 20.0 * math.sqrt(2.0), rel=1e-12
    )
