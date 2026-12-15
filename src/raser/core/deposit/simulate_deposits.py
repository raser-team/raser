"""The energy-deposition stage: the Deposits of one job, and their file."""

from __future__ import annotations

import copy
import math
from collections.abc import Mapping
from typing import Any

import numpy as np

from raser.supports.seeding import (
    MAX_INT64,
    as_positive_seed,
    current_seed,
    event_seed as derive_event_seed,
)

from .along_beam import SLOT_COLOUR, Layout, PlacedSlot, parse_along_beam
from .deposits import Deposits
from .deposits import write_deposits
from .emission import Replay, parse_collimator
from .generation import asked, validate_par_num
from .ionization import ionized_pairs
from .mip_track import mip_deposits
from .recording import check_condition
from .source_pose import SOURCE_PLACEMENT_KEYS, axis_and_plane, source_points, vector3

# Kinds of source that Geant4 simulates.
G4_KINDS = ("beam", "decay_source")

# Without a g4setup the device stands alone in vacuum, the source 17 mm
# in front of its front face and aimed at the middle of it.
DEVICE_ALONE: dict[str, Any] = {
    "geant4_model": "device",
    "materials": {},
    "objects": {},
    "world": "G4_Galactic",
    "maxstep": 2,
    "source": {"name": "decay/Sr90"},
    "along_beam": ["source", {"gap": 17000}, {"slot": "Device"}],
}

# Half the side of the Geant4 world [um] when nothing reaches farther.
WORLD_HALF_SIDE = 25000

_DESCRIPTIVE_KEYS = ("name", "kind", "description")
_PARTICLE_KEYS = ("par_in", "par_out", "par_randx", "par_randy", "par_type", "par_energy")
# Where a source sits and where it aims belong to the g4setup.
_PLACEMENT_KEYS = (*SOURCE_PLACEMENT_KEYS, "angle", "par_in", "par_out", "par_angle")


def layout_of(devices: Mapping, g4setup: dict | None) -> Layout:
    """Where the slots and objects of the g4setup lie in the Geant4 world
    (`parse_along_beam`), for the devices of its slots. A g4setup that
    imports a GDML file takes no device metal_layers; without along_beam it
    takes no objects, and its one slot, "Device", has the face z = 0 of its
    device at the origin, facing the source."""
    setup = DEVICE_ALONE if g4setup is None else g4setup
    if setup.get("geant4_model") != "gdml_import":
        return parse_along_beam(setup, devices)
    for my_d in devices.values():
        if getattr(my_d, "metal_layers", None) is not None:
            raise ValueError("GDML imports take no device metal_layers; include metal in the GDML")
    if "along_beam" in setup:
        return parse_along_beam(setup, devices)
    if list(devices) != ["Device"]:
        raise ValueError(
            f"the g4setup places ['Device'], the devices are {list(devices)}"
        )
    if setup.get("objects"):
        raise ValueError(
            "the objects of a g4setup of geant4_model 'gdml_import' without "
            "along_beam have no place: list them in along_beam, or let the GDML "
            "file hold the surroundings"
        )
    my_d = devices["Device"]
    return Layout(
        (),
        (
            PlacedSlot(
                "Device", 0.0, (0.0, 0.0), "upstream", 0, SLOT_COLOUR,
                float(my_d.l_x), float(my_d.l_y), float(my_d.l_z),
            ),
        ),
        0.0,
    )


def g4_configuration(
    source: dict,
    g4setup: dict | None,
    layout: Layout,
    events: int | None,
    windows: Mapping,
    require: str,
    coincidence_window_ns: float | None,
    generated: int | None = None,
    *,
    generated_limit: int,
) -> dict:
    """The configuration Geant4 runs with, in the coordinates of Geant4: the
    along_beam column starts at the origin and extends along world +z.

    The g4setup gives the surroundings, the step limit and the column along
    the beam. Its source.at and source.towards are points [um] giving
    par_in and par_out. The default source sits at the origin and aims
    along +z. The source component gives what it emits, and no
    place or direction. A source with "particles" fires all of them in
    every event: each takes from the source what it does not give itself
    (par_randx, par_randy, par_type, par_energy) and is moved by its "offset"
    [um] in the source frame. The events and the conditions on the energy deposited in the
    slots (`windows` [MeV], require, coincidence_window_ns) are of the
    experiment and replace whatever the two files say: recorded_events is
    `events`, None when `generated` events are asked for; total_events is
    the events to generate, `generated` or at most generated_limit.
    """
    asked(events, generated, generated_limit)
    if "collimator" in source:
        parse_collimator(source)
    if "par_num" in source and "particles" in source:
        raise ValueError("source cannot specify both 'par_num' and 'particles'")
    placed = sorted(
        {key for one in (source, *source.get("particles", ())) for key in one}
        & set(_PLACEMENT_KEYS)
    )
    if placed:
        raise ValueError(
            f"the source {source.get('name')!r} gives {placed}: where a source sits "
            "and where it aims belong to the g4setup: give source.at and source.towards"
        )
    configuration = copy.deepcopy(DEVICE_ALONE if g4setup is None else g4setup)
    points = source_points(configuration)
    configuration.pop("source", None)
    configuration.pop("along_beam", None)
    configuration.update(copy.deepcopy(source))
    for key in _DESCRIPTIVE_KEYS:
        configuration.pop(key, None)
    if points is None:
        front = layout.slots[0].z
        if front <= 0:
            raise ValueError(
                f"the first slot {layout.slots[0].name!r} of the g4setup is at z = {front} um: "
                "the source has no direction to the face of the first slot"
            )
        points = ([0.0, 0.0, 0.0], [0.0, 0.0, float(front)])
    at, towards = points
    configuration["par_in"], configuration["par_out"] = at, towards
    if "nuclides" in configuration and "par_num" in configuration:
        raise ValueError("par_num cannot be used with nuclides")
    if "particles" in configuration:
        if "par_num" in configuration:
            raise ValueError("source cannot specify both 'par_num' and 'particles'")
        axis, first, second = axis_and_plane(at, towards)
        particles = []
        for one in configuration["particles"]:
            one = dict(one)
            if "par_num" in one:
                raise ValueError("particle entries in 'particles' cannot specify 'par_num'")
            x, y, z = vector3(one.pop("offset", [0, 0, 0]), "particle offset")
            offset = [x * a + y * b + z * c for a, b, c in zip(first, second, axis)]
            particles.append(
                {
                    **{key: configuration[key] for key in _PARTICLE_KEYS if key in configuration},
                    **one,
                    "par_in": [a + b for a, b in zip(at, offset)],
                    "par_out": [a + b for a, b in zip(towards, offset)],
                }
            )
        configuration["particles"] = particles
    elif "nuclides" not in configuration:
        configuration["par_num"] = validate_par_num(configuration.get("par_num", 1))
    configuration["recorded_events"] = None if events is None else int(events)
    configuration["total_events"] = int(generated_limit if generated is None else generated)
    configuration["windows"] = dict(windows)
    configuration["require"] = require
    configuration["coincidence_window_ns"] = coincidence_window_ns
    return configuration


def generated_fraction(source: dict) -> float:
    """The part of what the source emits that is generated: of a source of
    nuclides with par_cone [degree], the directions within the cone."""
    if "collimator" in source:
        raise ValueError("collimated replay uses emission_probability")
    if "nuclides" in source and source.get("par_cone") is not None:
        return (1 - math.cos(math.radians(source["par_cone"]))) / 2
    return 1.0


def world_half_side(layout: Layout, configuration: dict) -> float:
    """Half the side [um] of the cube of the Geant4 world, which Geant4
    centres on the world origin.

    A cube centred on the middle of the column along the beam has half the
    side WORLD_HALF_SIDE, unless half the length of the column, the reach of
    an item of it across the axis (the offset of its centre and half its
    width along x or y) or an emission point (including the disk radius) reaches
    farther: then it is twice that reach, so that it holds them with room
    around. The world is the cube about the origin that holds that one, so
    half the length of the column is added to its half side.
    """
    radius = configuration.get("par_radius", 0)
    source_reach = max(
        abs(c) + radius
        for one in (configuration, *configuration.get("particles", ()))
        for c in one.get("par_in", (0.0,))
    )
    reach = max(layout.length / 2, layout.reach, source_reach)
    half = WORLD_HALF_SIDE if reach <= WORLD_HALF_SIDE else 2 * reach
    return half + layout.length / 2


class WatchedEnergy:
    """The energy deposited [MeV] and the earliest deposition time [s] in
    each of the watched objects or slots.

    After the run, ``energies[event][name]`` and ``first_times[event][name]``
    hold the recorded events only, keyed by the Geant4 event number; an event
    without a step in a name holds 0.0 there, and one without a step that
    deposited energy there holds nan as its time. A step cannot know whether
    its event will be recorded, so the observer keeps data for every event
    and drops the events that were not recorded when the run says so.
    """

    def __init__(self, names):
        self.watched = tuple(names)
        self.energies: dict[int, dict[str, float]] = {}
        self.first_times: dict[int, dict[str, float]] = {}

    def step(self, event, volume, e, x, y, z, t):
        energies = self.energies.setdefault(event, {})
        energies[volume] = energies.get(volume, 0.0) + e
        first_times = self.first_times.setdefault(event, {})
        # a step that deposited nothing does not count as a deposition
        if e > 0 and (volume not in first_times or t < first_times[volume]):
            first_times[volume] = t

    def event(self, event, energies, first_times):
        return None

    def recorded(self, event: int, kept: bool) -> None:
        """Called by the run at the end of every event, after it decided
        whether the event is recorded: keep the event's data if it is
        recorded, drop it otherwise."""
        if not kept:
            self.energies.pop(event, None)
            self.first_times.pop(event, None)
            return
        energies = self.energies.setdefault(event, {})
        first_times = self.first_times.setdefault(event, {})
        for name in self.watched:
            energies.setdefault(name, 0.0)
            first_times.setdefault(name, math.nan)


class PrimaryStart:
    """The primary particles launched in each recorded event.

    After the run, ``starts[event]`` is the list of
    ``(particle, x, y, z, dx, dy, dz, ekin, t)`` tuples sent to Geant4 in
    that event, after every observer with a primary method dropped its own,
    keyed by the Geant4 event number, for the recorded events only. A
    primary cannot know whether its event will be recorded, so the observer
    keeps data for every event and drops the events that were not recorded
    when the run says so.
    """

    def __init__(self):
        self.starts: dict[int, list] = {}

    def launched(self, event, particles):
        self.starts[event] = list(particles)

    def recorded(self, event: int, kept: bool) -> None:
        """Called by the run at the end of every event, after it decided
        whether the event is recorded: keep the event's data if it is
        recorded, drop it otherwise."""
        if not kept:
            self.starts.pop(event, None)


def simulate_deposits(
    devices: Mapping,
    source: dict,
    g4setup: dict | None,
    events: int | None,
    g4_seed: int,
    windows: Mapping,
    require: str,
    coincidence_window_ns: float | None,
    fano: bool = True,
    generated: int | None = None,
    *,
    generated_limit: int,
    picture: str | None = None,
    drawn: int = 0,
    observers=None,
    start_event: int = 0,
    event_seed: int | None = None,
    replay: Replay | None = None,
) -> Deposits:
    """Deposits of `source` in the devices, each with the electron-hole pairs
    it created in the material of its device: `events` recorded events,
    generated until there are that many, or those recorded of `generated`
    events; one of the two is None. More than generated_limit events
    generated for the `events` asked for is an error.

    devices maps the name of each slot of the g4setup to its device, in the
    order of the deposits of an event. source and g4setup are the contents
    of the component files; g4setup None is the device alone in vacuum, in
    the slot "Device". windows maps each slot to the bounds (edep_min,
    edep_max) [MeV] of the energy deposited in it, None for a side that is
    not checked; an event is recorded when the logic expression `require`
    over the slots it hits holds, in the window coincidence_window_ns [ns]
    in time, None for any time (see raser.core.deposit.recording).
    fano draws the number of pairs of each deposit with the Fano variance;
    without, it is energy / pair energy. Direct-deposit devices keep their
    energy deposits with zero pairs and skip Fano sampling.
    g4_seed is the seed of the job, a non-negative integer: a positive one is
    the seed itself, and 0 takes the job seed that `current_seed` reports. It
    seeds Geant4's engine and the toy MIP, and every event derives its own
    event_seed from it, so an event draws the same whatever else is recorded.
    A toy MIP takes only the step limit from the g4setup. The g4setup places
    the source, see `g4_configuration`.
    picture is the path, without its extension, of a png of the Geant4
    geometry and the first `drawn` recorded events, drawn during the run;
    a toy MIP draws none.
    observers are the entry points of experiment scripts, called by the
    Geant4 run (see docs/en/core/deposit.md).
    replay supplies a collimated source one exit row at a time, starting
    at start_event. Only a source with a collimator takes this stream.
    """
    if "collimator" in source:
        parse_collimator(source)
        if replay is None:
            raise ValueError("a collimator requires an emission replay stream")
    elif replay is not None:
        raise ValueError("emission replay requires a collimator")
    first_event = _start_event(start_event)
    replay_seed = (
        None
        if event_seed is None
        else as_positive_seed(event_seed, max_value=MAX_INT64)
    )
    if replay_seed is not None:
        if events is not None or generated != 1:
            raise ValueError(
                "event_seed replays a single generated event: set generated=1 and events=None"
            )
        slice_seed = _explicit_slice_seed(g4_seed)
        if slice_seed is not None and derive_event_seed(slice_seed, first_event) != replay_seed:
            raise ValueError(
                f"event_seed {replay_seed} does not match event_seed({slice_seed}, {first_event})"
            )
    else:
        slice_seed = _slice_seed(g4_seed)
    deposits = _energy_deposits(
        devices, source, g4setup, events, g4_seed, slice_seed, windows, require,
        coincidence_window_ns, generated, generated_limit, picture, drawn,
        observers, start_event=first_event, event_seed=replay_seed, replay=replay,
    )
    if replay is None:
        deposits.generated_fraction = generated_fraction(source)
    materials = {
        slot: None if my_d.direct_edep else my_d.material
        for slot, my_d in devices.items()
    }
    for event in deposits.events:
        ev_seed = (
            replay_seed
            if replay_seed is not None
            else (
                None if slice_seed is None else derive_event_seed(slice_seed, event.event)
            )
        )
        event.event_seed = ev_seed
        if ev_seed is None:
            event.pairs, _ = ionized_pairs(event, materials, fano)
        else:
            event.pairs, _ = ionized_pairs(event, materials, fano, seed=ev_seed)
    deposits.seed = slice_seed
    return deposits


def _start_event(start_event) -> int:
    if (
        isinstance(start_event, (bool, np.bool_))
        or not isinstance(start_event, (int, np.integer))
        or int(start_event) < 0
    ):
        raise ValueError(
            f"start_event must be a non-negative integer, not {start_event!r}"
        )
    return int(start_event)


def _explicit_slice_seed(g4_seed) -> int | None:
    if (
        isinstance(g4_seed, (bool, np.bool_))
        or not isinstance(g4_seed, (int, np.integer))
        or int(g4_seed) < 0
    ):
        raise ValueError(f"g4_seed must be a non-negative integer, not {g4_seed!r}")
    return as_positive_seed(g4_seed, max_value=MAX_INT64) if g4_seed else None


def _slice_seed(g4_seed) -> int | None:
    """The seed of the job, from the non-negative `g4_seed`: 0 takes the seed
    the job was seeded with."""
    explicit = _explicit_slice_seed(g4_seed)
    if explicit is not None:
        return explicit
    job_seed = current_seed()
    return None if job_seed is None else as_positive_seed(job_seed, max_value=MAX_INT64)


def _energy_deposits(
    devices, source, g4setup, events, g4_seed, slice_seed, windows, require,
    coincidence_window_ns, generated, generated_limit, picture=None, drawn=0,
    observers=None, *, start_event: int = 0, event_seed: int | None = None, replay=None,
) -> Deposits:
    kind = source.get("kind")
    if kind != "toy_mip" and kind not in G4_KINDS:
        raise ValueError(
            f"no simulation of deposits for a source of kind {kind!r}; "
            f"known: {['toy_mip', *G4_KINDS]}"
        )
    asked(events, generated, generated_limit)
    layout = layout_of(devices, g4setup)
    check_condition(list(devices), windows, require, coincidence_window_ns)
    setup = DEVICE_ALONE if g4setup is None else g4setup
    if kind == "toy_mip":
        if observers is not None:
            raise ValueError("observers need a Geant4 source")
        max_step = float(setup["maxstep"])
        return mip_deposits(
            devices, layout, source, events, max_step, windows, require,
            coincidence_window_ns, generated, generated_limit=generated_limit,
            seed=slice_seed, start_event=start_event, event_seed=event_seed,
            source_points=source_points(setup),
        )
    configuration = g4_configuration(
        source, g4setup, layout, events, windows, require, coincidence_window_ns,
        generated=generated, generated_limit=generated_limit,
    )
    # Import only after validating the setup: g4ppyy creates the Geant4 managers.
    from .geant4.interaction import GeneralG4Interaction

    my_g4 = GeneralG4Interaction(
        devices, layout, configuration,
        0 if slice_seed is None else slice_seed,
        picture=picture, drawn=drawn, seed=slice_seed,
        start_event=start_event, event_seed=event_seed, observers=observers,
        **({"replay": replay} if replay is not None else {}),
    )
    try:
        return my_g4.deposits()
    finally:
        my_g4.close()


def write_simulated_deposits(
    deposits_path,
    devices: Mapping,
    source: dict,
    g4setup: dict | None,
    events: int | None,
    g4_seed: int,
    windows: Mapping,
    require: str,
    coincidence_window_ns: float | None,
    fano: bool = True,
    generated: int | None = None,
    *,
    generated_limit: int,
    picture: str | None = None,
    drawn: int = 0,
    observers=None,
    start_event: int = 0,
    event_seed: int | None = None,
    replay: Replay | None = None,
) -> int:
    """simulate_deposits, written to the deposits file; a file an earlier
    start left there is replaced. Returns the number of recorded events."""
    deposits = simulate_deposits(
        devices, source, g4setup, events, g4_seed, windows, require, coincidence_window_ns,
        fano, generated, generated_limit=generated_limit, picture=picture, drawn=drawn,
        observers=observers, start_event=start_event, event_seed=event_seed,
        **({"replay": replay} if replay is not None else {}),
    )
    write_deposits(deposits_path, deposits)
    return len(deposits.events)
