"""Deposits of a toy MIP: a straight track with a fixed energy loss per um."""

from __future__ import annotations

import math

import numpy as np

from raser.supports.seeding import (
    MAX_INT64,
    as_positive_seed,
    current_seed,
    event_seed as derive_event_seed,
    generator_for_seed,
    stream,
    subprocess_seed,
)

from .deposits import Deposits, EventDeposits
from .along_beam import Layout, PlacedSlot
from .generation import generation
from .ionization import PAIR_ENERGY_EV
from .recording import event_recorded, parse_require
from .source_pose import axis_and_plane

# Electron-hole pairs a MIP creates per um of track.
PAIRS_PER_UM = {"Si": 80.0, "SiC": 55.0}
# Landau scale per unit track length [MeV/um], Eq. (4a) of
# docs/cn/core/deposit.md: w = (K/2) <Z/A> rho / beta^2 with beta = 1,
# K/2 = 0.1535 MeV cm^2/g, from the definition of xi = (K/2) <Z/A> z^2 x / beta^2
# immediately following Eq. (34.12) in PDG 2024 Sec. 34.2.9 (x in g/cm^2);
# 10^-4 turns per cm into per um.
LANDAU_WIDTH_MEV_PER_UM = {"Si": 1.78e-5, "SiC": 2.46e-5}

_SOURCE_KEYS = {
    "name",
    "kind",
    "description",
    "start",
    "end",
    "position_range_um",
    "direction_sigma_mrad",
    "packets",
    "landau_sampling",
}


def mip_deposits(
    devices,
    layout: Layout | None,
    source: dict,
    events: int | None,
    max_step: float,
    windows,
    require: str,
    coincidence_window_ns: float | None,
    generated: int | None = None,
    *,
    generated_limit: int,
    seed: int | None = None,
    start_event: int = 0,
    event_seed: int | None = None,
    source_points: tuple[list[float], list[float]] | None = None,
) -> Deposits:
    """Deposits of straight tracks through the devices: `events` recorded
    ones, generated until there are that many, or those recorded of
    `generated` tracks; one of the two is None. More than generated_limit
    tracks for the `events` asked for is an error.

    With one untilted slot, the track runs in the coordinates of its device.
    A tilted single slot raises ValueError. Keys of source:
        landau_sampling       whether the energy of each deposit fluctuates
        start, end            ends of the track [um]; without them the track
                              goes through the centre from z = 0 to z = l_z
        position_range_um     {"x": [lo, hi], "y": [lo, hi]}: the start is
                              drawn uniformly in it
        direction_sigma_mrad  {"x": sigma, "y": sigma}: the slopes dx/dz and
                              dy/dz are drawn around 0
        packets               number of deposits of a track, a positive
                              integer; without it the track is cut into
                              pieces no longer than max_step [um]
    With a position range or a drawn slope the end follows from the start
    and the slope. Only the part of the track inside the active box
    [0, l_x] x [0, l_y] x [0, l_z] of the device deposits: it is cut into the
    pieces and its length sets their energy; a track that misses the box
    deposits nothing.

    With more than one slot or explicit source_points, the track follows
    the world ray of the source (by default from the origin along +z), with
    slopes in its local plane. start, end and position_range_um are errors.
    The ray is clipped to each slot's active box in device coordinates
    before splitting it into pieces. A slot the ray misses has no deposits.

    All deposits of a track are at time 0. An event is recorded when the
    slots hit (the energy [MeV] of the pieces of the slot above 0 and in its
    window) satisfy `require` (see raser.core.deposit.recording); every slot
    keeps its pieces.

    `seed` is the seed of the job: the track of event `number` draws from
    subprocess_seed(event_seed(seed, number), "toy_mip"), and keeps that
    event seed. Without it the job seed that `current_seed` reports is used;
    without either, one unseeded stream draws every track.
    """
    unknown = sorted(set(source) - _SOURCE_KEYS)
    if unknown:
        raise ValueError(
            f"keys {unknown} of the toy MIP source are not read; "
            f"known: {sorted(_SOURCE_KEYS)}"
        )
    if "landau_sampling" not in source:
        raise ValueError("the toy MIP source must say landau_sampling: true or false")
    if "packets" in source:
        _packets(source)
    slots = list(devices)
    for slot in slots:
        material = devices[slot].material
        if material not in PAIRS_PER_UM:
            raise ValueError(
                f"no toy MIP energy loss for the material {material!r}; "
                f"known: {sorted(PAIRS_PER_UM)}"
            )
    world_ray = len(slots) > 1 or source_points is not None
    if world_ray:
        if layout is None:
            raise ValueError("a world ray for toy MIP requires a g4setup layout")
        given = sorted({"start", "end", "position_range_um"} & set(source))
        if given:
            raise ValueError(
                f"keys {given} of the toy MIP source are not read with a world ray: "
                "the track starts at the source of the g4setup"
            )
    elif layout is not None and slots and layout.slot(slots[0]).tilted:
        raise ValueError(
            f"single-slot toy MIP does not tilt slot {slots[0]!r}: "
            "use Geant4, or set the slot tilt to zero and give start/end in device coordinates"
        )
    tree = parse_require(require, slots)
    if (
        isinstance(start_event, (bool, np.bool_))
        or not isinstance(start_event, (int, np.integer))
        or int(start_event) < 0
    ):
        raise ValueError(
            f"start_event must be a non-negative integer, not {start_event!r}"
        )
    first_event = int(start_event)
    replay_seed = (
        None
        if event_seed is None
        else as_positive_seed(event_seed, max_value=MAX_INT64)
    )
    if replay_seed is not None and (events is not None or generated != 1):
        raise ValueError(
            "event_seed replays a single generated event: set generated=1 and events=None"
        )
    slice_seed = (
        None if seed is None else as_positive_seed(seed, max_value=MAX_INT64)
    )
    if slice_seed is None and replay_seed is None:
        job_seed = current_seed()
        slice_seed = (
            None
            if job_seed is None
            else as_positive_seed(job_seed, max_value=MAX_INT64)
        )

    origin, aim = source_points or ([0.0, 0.0, 0.0], [0.0, 0.0, 1.0])
    frame = axis_and_plane(origin, aim)

    recorded: list[EventDeposits] = []
    generated_count = 0
    for offset in generation(events, generated, generated_limit, lambda: len(recorded)):
        number = first_event + offset
        generated_count = offset + 1
        ev_seed = (
            replay_seed
            if replay_seed is not None
            else (
                None if slice_seed is None else derive_event_seed(slice_seed, number)
            )
        )
        if ev_seed is None:
            generator = stream("toy_mip")
        else:
            generator = generator_for_seed(subprocess_seed(ev_seed, "toy_mip"))
        if world_ray:
            record = _world_ray_event(
                number, devices, layout, source, generator, max_step, windows, tree,
                coincidence_window_ns, origin, frame,
            )
        else:
            record = _single_slot_event(
                number, slots[0], devices[slots[0]], source, generator, max_step, windows,
                tree, coincidence_window_ns, layout,
            )
        if record is not None:
            record.event_seed = ev_seed
            recorded.append(record)
    return Deposits(
        generated_count, dict(windows), require, coincidence_window_ns, recorded, seed=slice_seed,
        primary_schema="directions",
    )


def _energies(material, source, generator, count, piece):
    """The energies [MeV] of `count` pieces of a track, each `piece` [um] long."""
    energy_per_um = PAIRS_PER_UM[material] * PAIR_ENERGY_EV[material] * 1.0e-6
    width_per_um = LANDAU_WIDTH_MEV_PER_UM[material]
    if source["landau_sampling"]:
        draws = generator.Landau(energy_per_um * piece, width_per_um * piece, size=count)
        return [float(energy) for energy in np.maximum(0.0, draws)]
    return [energy_per_um * piece] * count


def _packets(source):
    """The positive integer number of segments source asks for."""
    value = source["packets"]
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(
            f"packets of the toy MIP source must be a positive integer, not {value!r}"
        )
    return value


def _count(source, length, max_step):
    if "packets" in source:
        return _packets(source)
    return math.ceil(length / max_step)


def _clip(start, end, sizes):
    """The part of the segment from start to end inside the box
    [0, l_x] x [0, l_y] x [0, l_z] of `sizes` (the slab method), or None when
    no length of it is inside."""
    direction = [b - a for a, b in zip(start, end)]
    interval = _clip_interval(start, direction, sizes, 1.0, 0.0)
    if interval is None:
        return None
    lo, hi = interval
    first, last = _along(start, end, lo), _along(start, end, hi)
    return first, last, math.dist(first, last)


def _clip_interval(origin, direction, sizes, hi, tolerance):
    """Intersect the track's parameter interval [0, hi] with the box slabs."""
    lo = 0.0
    for start, velocity, size in zip(origin, direction, sizes):
        if abs(velocity) <= tolerance:
            if not 0.0 <= start <= size:
                return None
            continue
        near, far = sorted((-start / velocity, (size - start) / velocity))
        lo, hi = max(lo, near), min(hi, far)
    if hi - lo <= tolerance:
        return None
    return lo, hi


def _along(start, end, fraction):
    return [a + fraction * (b - a) for a, b in zip(start, end)]


def _pieces(slot, my_d, segment, source, generator, max_step):
    """Split the clipped track into (slot, middle, begin, energy) pieces."""
    if segment is None:
        return []
    first, last, length = segment
    if length <= 0:
        return []
    count = _count(source, length, max_step)
    energies = _energies(my_d.material, source, generator, count, length / count)
    return [
        (slot, _along(first, last, (k + 0.5) / count), _along(first, last, k / count), energy)
        for k, energy in enumerate(energies)
    ]


def _event(number, pieces, direction):
    """The deposits of an event of pieces (slot, middle, begin, energy); each
    piece starts where the one before it ends, all at time 0."""
    x, y, z = ([middle[axis] for _, middle, _, _ in pieces] for axis in range(3))
    x_start, y_start, z_start = ([begin[axis] for _, _, begin, _ in pieces] for axis in range(3))
    return EventDeposits(
        number, [slot for slot, *_ in pieces], x, y, z,
        [0.0] * len(pieces), [energy for *_, energy in pieces],
        x_start=x_start, y_start=y_start, z_start=z_start,
        primary_count=1,
        primary_dx=[direction[0]], primary_dy=[direction[1]], primary_dz=[direction[2]],
    )


def _single_slot_event(
    number, slot, my_d, source, generator, max_step, windows, tree, coincidence_window_ns, layout
):
    start, end = _track_ends(my_d, source, generator)
    segment = _clip(start, end, (my_d.l_x, my_d.l_y, my_d.l_z))
    pieces = _pieces(slot, my_d, segment, source, generator, max_step)
    energy = sum(piece[3] for piece in pieces)
    if not event_recorded(
        tree, [slot], windows, {slot: energy}, {slot: 0.0}, coincidence_window_ns
    ):
        return None
    length = math.dist(start, end)
    direction = tuple((b - a) / length for a, b in zip(start, end))
    if layout is not None:
        matrix = layout.slot(slot).matrix
        direction = tuple(sum(c * d for c, d in zip(row, direction)) for row in matrix)
    return _event(number, pieces, direction)


def _world_ray_event(
    number, devices, layout, source, generator, max_step, windows, tree, coincidence_window_ns,
    origin, frame,
):
    slope_x, slope_y = _slopes(source, generator)
    norm = math.hypot(slope_x, slope_y, 1.0)
    direction = tuple(
        (a + slope_x * x + slope_y * y) / norm for a, x, y in zip(*frame)
    )
    pieces, energies = [], {}
    for slot, my_d in devices.items():
        segment = _box_segment(layout.slot(slot), origin, direction)
        slot_pieces = _pieces(slot, my_d, segment, source, generator, max_step)
        energies[slot] = sum(piece[3] for piece in slot_pieces)
        pieces += slot_pieces
    if not event_recorded(
        tree, list(devices), windows, energies, dict.fromkeys(devices, 0.0), coincidence_window_ns
    ):
        return None
    return _event(number, pieces, direction)


def _box_segment(
    slot: PlacedSlot, world_origin: list[float], direction: tuple[float, ...]
) -> tuple[tuple[float, ...], tuple[float, ...], float] | None:
    """Clip a world ray with a unit direction to the active box.

    Return the endpoints in device coordinates and the chord length, all in um.
    """
    origin = slot.to_device(*world_origin)
    matrix = slot.matrix
    local_direction = tuple(
        sum(row[axis] * component for row, component in zip(matrix, direction))
        for axis in range(3)
    )
    sizes = (slot.l_x, slot.l_y, slot.l_z)
    interval = _clip_interval(origin, local_direction, sizes, math.inf, 1e-12)
    if interval is None:
        return None
    enter, leave = interval
    # Clamp endpoints to remove roundoff at the box faces.
    endpoints = [
        tuple(
            min(max(start + distance * velocity, 0.0), size)
            for start, velocity, size in zip(origin, local_direction, sizes)
        )
        for distance in (enter, leave)
    ]
    return endpoints[0], endpoints[1], leave - enter


def _slopes(source: dict, generator) -> list[float]:
    """The slopes dx/dz and dy/dz of a track, drawn around 0 as the
    direction_sigma_mrad of the source says."""
    slopes = [0.0, 0.0]
    if "direction_sigma_mrad" in source:
        for axis, name in enumerate(("x", "y")):
            sigma = source["direction_sigma_mrad"][name] * 1.0e-3
            if sigma > 0:
                slopes[axis] = generator.Gaus(0.0, sigma)
    return slopes


def _track_ends(my_d, source: dict, generator) -> tuple[list[float], list[float]]:
    start = [float(v) for v in source.get("start", [my_d.l_x / 2, my_d.l_y / 2, 0.0])]
    end = [float(v) for v in source.get("end", [my_d.l_x / 2, my_d.l_y / 2, my_d.l_z])]
    drawn = False
    if "position_range_um" in source:
        start[0] = generator.Uniform(*source["position_range_um"]["x"])
        start[1] = generator.Uniform(*source["position_range_um"]["y"])
        drawn = True
    slopes = [0.0, 0.0]
    if "direction_sigma_mrad" in source:
        for axis, name in enumerate(("x", "y")):
            sigma = source["direction_sigma_mrad"][name] * 1.0e-3
            if sigma > 0:
                slopes[axis] = generator.Gaus(0.0, sigma)
                drawn = True
    if drawn:
        end[0] = start[0] + slopes[0] * (end[2] - start[2])
        end[1] = start[1] + slopes[1] * (end[2] - start[2])
    return start, end
