from types import SimpleNamespace

import numpy as np
import pytest

from raser.core.deposit.along_beam import parse_along_beam
from raser.core.deposit.simulate_deposits import simulate_deposits
from raser.core.deposit.simulate_deposits import g4_configuration
from raser.core.deposit.simulate_deposits import layout_of
from raser.core.deposit.simulate_deposits import generated_fraction
from raser.core.deposit.simulate_deposits import world_half_side
from raser.core.deposit.simulate_deposits import WORLD_HALF_SIDE
from raser.core.deposit.source_pose import axis_and_plane
from raser.core.deposit.source_pose import source_of

SOURCE = {
    "name": "pion",
    "kind": "beam",
    "par_type": "pi-",
    "par_energy": 1000.0,
}
# the source is 1 mm in front of the device and aims through its front face
G4SETUP = {
    "name": "time_resolution",
    "geant4_model": "time_resolution",
    "total_events": 10000,
    "objects": {},
    "world": "G4_Galactic",
    "maxstep": 2,
    "par_energy": 5.0,
    "along_beam": ["source", {"gap": 1000}, {"slot": "Device"}],
}
SLAB = SimpleNamespace(l_x=100.0, l_y=100.0, l_z=50.0, material="Si", direct_edep=False)
DEVICES = {"Device": SLAB}
WINDOWS = {"Device": (None, None)}


def _layout(setup=G4SETUP, devices=DEVICES):
    return parse_along_beam(setup, devices)


def _configuration(source=SOURCE, setup=G4SETUP, events=1, windows=WINDOWS, **more):
    return g4_configuration(
        source, setup, _layout(setup), events, windows, "all", None, **more,
        generated_limit=10_000_000,
    )


def test_experiment_overrides_source_overrides_g4setup() -> None:
    configuration = _configuration(events=3, windows={"Device": (None, 0.1)})

    # of the experiment, whatever the files say
    # 3 events to record, generated until there are that many
    assert configuration["recorded_events"] == 3
    assert configuration["total_events"] == 10_000_000
    counted = _configuration(events=None, generated=5)
    assert (counted["recorded_events"], counted["total_events"]) == (None, 5)
    assert configuration["windows"] == {"Device": (None, 0.1)}
    assert (
        configuration["require"] == "all"
        and configuration["coincidence_window_ns"] is None
    )
    # the particle is of the source
    assert configuration["par_energy"] == 1000.0
    # the surroundings are of the g4setup; the names of the files are gone
    assert configuration["geant4_model"] == "time_resolution"
    assert configuration["objects"] == {}
    assert "name" not in configuration and "kind" not in configuration
    # the source is at the origin and aims at the front face of the first slot
    assert configuration["par_in"] == [0, 0, 0] and configuration["par_out"] == [
        0,
        0,
        1000,
    ]
    with pytest.raises(ValueError, match="par_in"):
        _configuration({**SOURCE, "par_in": [0, 0, 1000]})


def test_the_source_aims_at_the_front_of_the_first_slot_along_the_beam() -> None:
    setup = {
        **G4SETUP,
        "along_beam": ["source", {"gap": 300}, {"slot": "ref"}, {"slot": "dut"}],
    }
    devices = {"ref": SLAB, "dut": SLAB}
    layout = _layout(setup, devices)

    configuration = g4_configuration(
        SOURCE,
        setup,
        layout,
        1,
        {"ref": (None, None), "dut": (None, None)},
        "any",
        None, generated_limit=10_000_000,
    )

    assert configuration["par_out"] == [0, 0, 300]
    # a slot right at the source leaves no direction to aim along
    touching = {**G4SETUP, "along_beam": ["source", {"slot": "Device"}]}
    with pytest.raises(ValueError, match="no direction"):
        g4_configuration(SOURCE, touching, _layout(touching), 1, WINDOWS, "all", None, generated_limit=10_000_000)


def test_source_of_an_unknown_kind_is_refused() -> None:
    with pytest.raises(ValueError, match="laser"):
        simulate_deposits(DEVICES, {"kind": "laser"}, None, 1, 0, WINDOWS, "all", None, generated_limit=10_000_000)


def test_slots_of_the_g4setup_and_the_devices_must_be_the_same() -> None:
    setup = {**G4SETUP, "along_beam": ["source", {"slot": "ref"}, {"slot": "dut"}]}
    source = {"kind": "toy_mip", "landau_sampling": False}
    with pytest.raises(
        ValueError, match=r"places \['ref', 'dut'\], the devices are \['Device'\]"
    ):
        simulate_deposits(DEVICES, source, setup, 1, 0, WINDOWS, "all", None, generated_limit=10_000_000)
    with pytest.raises(
        ValueError, match=r"places \['Device'\], the devices are \['ref', 'dut'\]"
    ):
        simulate_deposits(
            {"ref": SLAB, "dut": SLAB},
            source,
            None,
            1,
            0,
            {"ref": (None, None), "dut": (None, None)},
            "any",
            None, generated_limit=10_000_000,
        )


def test_conditions_that_do_not_fit_the_slots_are_refused_before_the_run() -> None:
    source = {"kind": "toy_mip", "landau_sampling": False}
    for windows, require, window, message in (
        ({"Other": (None, None)}, "all", None, "energy windows are for"),
        ({"Device": (0.5, 0.1)}, "all", None, "edep_min"),
        (WINDOWS, "Device AND Other", None, "unknown slot 'Other'"),
        (WINDOWS, "all", 0, "must be positive"),
    ):
        with pytest.raises(ValueError, match=message):
            simulate_deposits(DEVICES, source, None, 1, 0, windows, require, window, generated_limit=10_000_000)


@pytest.mark.parametrize(
    "operation, arguments",
    [
        (simulate_deposits, (DEVICES, {"kind": "toy_mip", "landau_sampling": False}, None, 1, 0, WINDOWS, "all", None)),
        (g4_configuration, (SOURCE, G4SETUP, _layout(G4SETUP), 1, WINDOWS, "all", None)),
    ],
)
def test_the_generated_limit_is_given_explicitly(operation, arguments) -> None:
    with pytest.raises(TypeError, match="generated_limit"):
        operation(*arguments)


def test_the_generated_limit_is_positive() -> None:
    source = {"kind": "toy_mip", "landau_sampling": False}
    with pytest.raises(ValueError, match="the generated_limit asked for are 0: at least 1"):
        simulate_deposits(
            DEVICES, source, None, 1, 0, WINDOWS, "all", None, generated_limit=0
        )


DEVICE = SimpleNamespace(l_x=100.0, l_y=100.0, l_z=300.0, material="Si", direct_edep=False)


def test_toy_mip_takes_the_step_limit_of_the_g4setup() -> None:
    device = {"Device": DEVICE}
    source = {"kind": "toy_mip", "landau_sampling": False}

    alone = simulate_deposits(device, source, None, 1, 0, WINDOWS, "all", None, generated_limit=10_000_000)
    coarse = simulate_deposits(
        device, source, {**G4SETUP, "maxstep": 50}, 1, 0, WINDOWS, "all", None,
        generated_limit=10_000_000,
    )

    assert len(alone.events[0].e) == 150
    assert len(coarse.events[0].e) == 6


def test_world_source_can_aim_back_through_tilted_slots():
    setup = {
        **G4SETUP,
        "source": {"at": [0, 0, 80000], "towards": [0, 0, 1000]},
        "along_beam": [
            "source",
            {"gap": 1000},
            {"slot": "ref"},
            {"slot": "dut", "rotation_y": 30},
        ],
    }
    layout = _layout(setup, {"ref": SLAB, "dut": SLAB})
    placed = g4_configuration(SOURCE, setup, layout, 1, {}, "any", None, generated_limit=10_000_000)
    assert placed["par_in"] == [0, 0, 80000]
    assert placed["par_out"] == [0, 0, 1000]
    assert world_half_side(layout, placed) > 80000
    assert axis_and_plane(placed["par_in"], placed["par_out"]) == (
        [0, 0, -1],
        [1, 0, 0],
        [0, -1, 0],
    )


@pytest.mark.parametrize(
    "placement",
    [
        {"at": [0, 0, 0]},
        {"at": [0, 0, 0], "towards": [0, 0, 0]},
        {"at": [0, 0, 0], "towards": [0, 1]},
        {"at": [0, 0, 0], "towards": [0, 0, float("inf")]},
        {"at": [False, 0, 0], "towards": [0, 0, 1]},
    ],
)
def test_source_rejects_two_points_without_a_finite_axis(placement):
    with pytest.raises(ValueError, match=r"source\.(at|towards)"):
        _configuration(setup={**G4SETUP, "source": placement})


@pytest.mark.parametrize("angle", [0, -30])
@pytest.mark.parametrize("kind", ["beam", "toy_mip"])
def test_legacy_angle_fails_before_transport(angle, kind):
    setup = {**G4SETUP, "source": {"angle": angle}}
    with pytest.raises(ValueError, match=r"source\.angle has been removed.*source\.at"):
        simulate_deposits(DEVICES, {"kind": kind}, setup, 1, 0, WINDOWS, "all", None, generated_limit=10_000_000)


def test_gdml_requires_both_world_points():
    placement = {"at": [0, 0, -1000]}
    setup = {"geant4_model": "gdml_import", "source": placement}
    layout = layout_of(DEVICES, setup)
    with pytest.raises(ValueError, match="give both"):
        g4_configuration(SOURCE, setup, layout, 1, WINDOWS, "all", None, generated_limit=10_000_000)
    placement["towards"] = [0, 0, 0]
    assert g4_configuration(SOURCE, setup, layout, 1, WINDOWS, "all", None, generated_limit=10_000_000)[
        "par_in"
    ] == [0, 0, -1000]


def test_source_resolution_keeps_only_particle_settings():
    setup = {
        "source": {
            "name": "decay/Am241",
            "at": [0, 0, 1000],
            "towards": [0, 0, 0],
            "par_cone": 2,
        }
    }
    source = source_of(setup)
    assert source["nuclides"] == [[95, 241]]
    assert source["par_cone"] == 2
    assert not {"at", "towards", "angle"}.intersection(source)
    with pytest.raises(ValueError, match="belong to the g4setup"):
        _configuration({**SOURCE, "particles": [{"at": [0, 0, 0]}]})


def test_explicit_toy_mip_ray_runs_backwards_in_the_device():
    setup = {**G4SETUP, "source": {"at": [10, 0, 2000], "towards": [10, 0, 1000]}}
    result = simulate_deposits(
        DEVICES,
        {"kind": "toy_mip", "landau_sampling": False},
        setup,
        1,
        0,
        WINDOWS,
        "all",
        None,
        fano=False, generated_limit=10_000_000,
    )
    (event,) = result.events
    assert event.x == pytest.approx([60] * len(event.x))
    assert event.z == sorted(event.z, reverse=True)
    assert event.z[0] > 45 and event.z[-1] < 5


def test_every_particle_takes_from_the_source_what_it_does_not_give() -> None:
    source = {**SOURCE, "particles": [{}, {"offset": [30, 0, 0], "par_energy": 80.0}]}
    first, second = _configuration(source)["particles"]
    assert first["par_in"] == [0, 0, 0] and first["par_energy"] == 1000.0
    assert second["par_in"] == [30, 0, 0] and second["par_energy"] == 80.0
    assert second["par_out"] == [30, 0, 1000] and second["par_type"] == "pi-"
    # At +x incidence the local x/y axes are world +y/+z.
    setup = {**G4SETUP, "source": {"at": [-1000, 0, 1050], "towards": [0, 0, 1050]}}
    placed = _configuration(source, setup)["particles"][1]
    assert placed["par_in"] == [-1000, 30, 1050]
    assert placed["par_out"] == [0, 30, 1050]


def _wide(side_x, side_y=100.0, l_z=50.0):
    return SimpleNamespace(l_x=side_x, l_y=side_y, l_z=l_z, material="Si", direct_edep=False)


def _box(side_x, offset_x=0.0, side_z=10.0):
    return {
        "box": {"shape": "box", "size": [side_x, 10, side_z], "material": "G4_Al"}
    }, {"object": "box", "offset": [offset_x, 0]}


def test_world_holds_the_column_the_objects_and_the_source() -> None:
    small = {"Device": _wide(1300, 1300)}
    setup = {**G4SETUP, "along_beam": ["source", {"gap": 17000}, {"slot": "Device"}]}
    layout = _layout(setup, small)

    # what fits is the cube it always had, about the middle of the column; the
    # world is about the origin, so half the column is added
    assert (
        world_half_side(layout, {"par_radius": 2500})
        == WORLD_HALF_SIDE + layout.length / 2
    )
    # a device wider than the world: its edge is inside, with room around
    wide = {"Device": _wide(96791)}
    assert (
        world_half_side(_layout(setup, wide), {})
        == 96791 + _layout(setup, wide).length / 2
    )
    # an object that starts beyond the world
    objects, item = _box(2000, 29000)
    far = {
        **setup,
        "objects": objects,
        "along_beam": ["source", {"gap": 17000}, item, {"slot": "Device"}],
    }
    far_layout = _layout(far, small)
    assert world_half_side(far_layout, {}) == 60000 + far_layout.length / 2
    # a disk of a source reaches by its radius
    assert world_half_side(layout, {"par_radius": 30000}) == 60000 + layout.length / 2
    # a column longer than the cube is wide
    long = {**setup, "along_beam": ["source", {"gap": 60000}, {"slot": "Device"}]}
    long_layout = _layout(long, small)
    assert (
        world_half_side(long_layout, {})
        == 2 * (long_layout.length / 2) + long_layout.length / 2
    )


def test_world_reaches_the_outer_radius_of_a_tube() -> None:
    small = {"Device": _wide(1300, 1300)}
    pipe = {"shape": "tube", "outer_radius": 30000, "length": 10, "material": "G4_Al"}
    setup = {
        **G4SETUP,
        "objects": {"pipe": pipe},
        "along_beam": ["source", "pipe", {"slot": "Device"}],
    }
    layout = _layout(setup, small)

    # the tube reaches 30000 um from the axis: twice that, with the half of the column
    assert world_half_side(layout, {}) == 60000 + layout.length / 2


def test_generated_fraction_is_the_solid_angle_of_the_cone() -> None:
    sr90 = {"nuclides": [[38, 90]], "par_cone": 15}
    # (1 - cos 15 degrees) / 2 of all directions
    assert generated_fraction(sr90) == pytest.approx(0.017037, rel=1e-4)
    assert generated_fraction({"nuclides": [[38, 90]]}) == 1.0
    assert generated_fraction(SOURCE) == 1.0


def test_an_event_draws_the_same_pairs_whatever_else_is_recorded() -> None:
    from raser.supports import seeding

    device = {"Device": DEVICE}
    source = {"kind": "toy_mip", "landau_sampling": True}
    runs = []
    for edep_min in (None, 0.124):  # about half of the tracks lose more
        seeding.seed_generators(4)
        deposits = simulate_deposits(
            device,
            source,
            None,
            None,
            0,
            {"Device": (edep_min, None)},
            "all",
            None,
            generated=40, generated_limit=10_000_000,
        )
        runs.append({event.event: event.pairs for event in deposits.events})
    everything, some = runs
    # the window drops some tracks; those it keeps drew the same pairs
    assert 0 < len(some) < len(everything)
    assert all(some[number] == everything[number] for number in some)


def test_par_num_validation_and_conflicts() -> None:
    assert _configuration({**SOURCE})["par_num"] == 1
    assert _configuration({**SOURCE, "par_num": 1})["par_num"] == 1
    assert _configuration({**SOURCE, "par_num": np.int64(4)})["par_num"] == 4

    for bad in (0, -2, True, False, 1.5, "3", None):
        with pytest.raises(ValueError, match="par_num"):
            _configuration({**SOURCE, "par_num": bad})

    for conflicting in (1, 2, 3):
        with pytest.raises(ValueError, match="particles"):
            _configuration(
                {**SOURCE, "par_num": conflicting, "particles": [{}, {}]}
            )

    with pytest.raises(ValueError, match="par_num"):
        _configuration({**SOURCE, "particles": [{"par_num": 2}]})

    with pytest.raises(ValueError, match="nuclides"):
        _configuration(
            {
                "kind": "decay_source",
                "nuclides": [[95, 241]],
                "par_num": 2,
            }
        )


def test_null_particles_conflicts_with_explicit_par_num():
    with pytest.raises(ValueError, match="par_num"):
        _configuration({**SOURCE, "par_num": 1, "particles": None})


def test_default_sr90_cannot_bypass_emission_replay():
    source = source_of({"source": {"name": "decay/Sr90"}})
    with pytest.raises(ValueError, match="emission_probability"):
        generated_fraction(source)
    with pytest.raises(ValueError, match="emission replay stream"):
        simulate_deposits(DEVICES, source, None, 1, 7, WINDOWS, "any", None, generated_limit=1)
